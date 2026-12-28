"""LangGraph checkpointer that serializes checkpoints to disk and commits to Git."""

from __future__ import annotations

import asyncio
import base64
import json
import logging
from collections.abc import AsyncIterator, Callable, Iterator, Mapping, Sequence
from typing import Any
from uuid import UUID, uuid4

from ag_ui.core import (
    EventType,
    ReasoningMessageContentEvent,
    ReasoningMessageEndEvent,
    ReasoningMessageStartEvent,
    RunErrorEvent,
    RunFinishedEvent,
    RunStartedEvent,
    StepFinishedEvent,
    SubagentErrorEvent,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
    ToolCallArgsEvent,
    ToolCallEndEvent,
    ToolCallResultEvent,
    ToolCallStartEvent,
)
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.serde.types import _DeltaSnapshot
from langgraph.graph.message import add_messages

from seamus.domain.entities import Session
from seamus.domain.repositories import MountedRepositoryCheckpointRecord
from seamus.domain.resolution import parse_uuid
from seamus.persistence.external_repo import (
    ExternalRepositoryManager,
    calculate_mount_paths,
    get_external_repo_manager,
)
from seamus.persistence.git_lock import get_repo_lock
from seamus.persistence.sql_checkpointer import _run_coro_sync
from seamus.persistence.workspace import GitWorkspaceManager, get_workspace_manager

logger = logging.getLogger(__name__)


def _unwrap_message_list(raw_msgs: Any) -> list[Any]:
    """Unwrap plain message lists and LangGraph _DeltaSnapshot wrappers."""
    if isinstance(raw_msgs, _DeltaSnapshot):
        inner = raw_msgs.value
        return list(inner) if isinstance(inner, list) else []
    if isinstance(raw_msgs, list):
        return list(raw_msgs)
    return []


def _extract_text_content(content: Any) -> str:
    """Convert string or structured content blocks into display text."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                block_type = str(item.get("type") or "")
                if block_type in ("text", "input_text", "output_text", "") and item.get("text"):
                    parts.append(str(item["text"]))
        return "".join(parts)
    if content is None:
        return ""
    return str(content)


def _message_role(msg: Any) -> str:
    """Return normalized role string ('human', 'ai', 'tool', 'system', or 'unknown')."""
    if isinstance(msg, Mapping):
        raw = str(msg.get("role") or msg.get("type") or "unknown").lower()
    else:
        raw = str(getattr(msg, "type", None) or getattr(msg, "role", "unknown")).lower()
    if raw in ("user", "human"):
        return "human"
    if raw in ("assistant", "ai", "aimessage", "aimessagechunk"):
        return "ai"
    if raw in ("tool", "toolmessage"):
        return "tool"
    if raw in ("system", "systemmessage", "developer"):
        return "system"
    return raw


def _resolve_thread_storage_key(saver: MemorySaver, thread_id: str) -> str:
    """Resolve the freshest key under which thread_id is stored in saver.storage."""
    parsed = parse_uuid(thread_id)
    candidates: list[str] = []
    if parsed is not None:
        candidates.extend([parsed.hex, str(parsed)])
    if thread_id not in candidates:
        candidates.append(thread_id)
    present = [c for c in candidates if c in saver.storage]
    if not present:
        return thread_id
    if len(present) == 1:
        return present[0]
    preferred_hex = parsed.hex if parsed is not None else thread_id
    return max(
        present,
        key=lambda k: (
            max(saver.storage[k].get("", {}).keys(), default=""),
            len(saver.storage[k].get("", {})),
            k == preferred_hex,
        ),
    )


def _msg_id(msg: Any) -> str:
    raw = msg.get("id") if isinstance(msg, Mapping) else getattr(msg, "id", None)
    return str(raw) if raw else ""


def _msg_content(msg: Any) -> Any:
    return msg.get("content") if isinstance(msg, Mapping) else getattr(msg, "content", None)


def _msg_tool_call_id(msg: Any) -> str:
    raw = (
        msg.get("tool_call_id") if isinstance(msg, Mapping) else getattr(msg, "tool_call_id", None)
    )
    return str(raw) if raw else ""


def get_thread_seed_messages(saver: MemorySaver, thread_id: str) -> tuple[str | None, list[Any]]:
    """Return ``(seed_checkpoint_id, non_system_messages)`` if ``thread_id`` has an overlap seed."""
    resolved_key = _resolve_thread_storage_key(saver, thread_id)
    if resolved_key not in saver.storage:
        return None, []
    cps = list(
        MemorySaver.list(
            saver,
            {"configurable": {"thread_id": resolved_key, "checkpoint_ns": ""}},
        )
    )
    if not cps:
        return None, []
    oldest = cps[-1]
    if (
        oldest.parent_config is None
        and isinstance(oldest.metadata, Mapping)
        and oldest.metadata.get("source") == "update"
    ):
        seed_cp_id = str((oldest.config.get("configurable") or {}).get("checkpoint_id") or "")
        if seed_cp_id:
            seed_msgs = [
                m
                for m in resolve_checkpoint_messages(saver, resolved_key, seed_cp_id)
                if _message_role(m) != "system"
            ]
            return seed_cp_id, seed_msgs
    return None, []


def strip_seed_prefix(messages: Sequence[Any], seed_messages: Sequence[Any]) -> list[Any]:
    """Strip a matching leading overlap-seed prefix from ``messages``."""
    idx = 0
    while idx < len(messages) and idx < len(seed_messages):
        msg = messages[idx]
        seed = seed_messages[idx]
        mid = _msg_id(msg)
        smid = _msg_id(seed)
        if mid and smid:
            if mid != smid:
                break
        else:
            role_match = _message_role(msg) == _message_role(seed)
            content_match = _msg_content(msg) == _msg_content(seed)
            tc_match = (
                _msg_tool_call_id(msg) == _msg_tool_call_id(seed)
                if _message_role(msg) == "tool"
                else True
            )
            if not (role_match and content_match and tc_match):
                break
        idx += 1
    return list(messages[idx:])


def resolve_checkpoint_messages(
    saver: MemorySaver,
    thread_id: str,
    checkpoint_id: str | None = None,
) -> list[Any]:
    """Reconstruct the full ordered LangChain message list at a checkpoint (including deltas)."""
    resolved_key = _resolve_thread_storage_key(saver, thread_id)
    cfg: dict[str, Any] = {"thread_id": resolved_key, "checkpoint_ns": ""}
    if checkpoint_id:
        cfg["checkpoint_id"] = checkpoint_id
    config: RunnableConfig = {"configurable": cfg}

    cp_tuple = saver.get_tuple(config)
    if cp_tuple is None:
        return []

    cp = cp_tuple.checkpoint
    values = cp.get("channel_values", {}) if isinstance(cp, Mapping) else {}
    if isinstance(values, Mapping) and "messages" in values:
        return _unwrap_message_list(values.get("messages"))

    if hasattr(saver, "get_delta_channel_history"):
        hist_map = saver.get_delta_channel_history(config=cp_tuple.config, channels=["messages"])
        hist: Mapping[str, Any] = hist_map.get("messages") or {}
        msgs: list[Any] = _unwrap_message_list(hist.get("seed", []))
        for _tid, _ch, val in hist.get("writes", []):
            merged = add_messages(msgs, val)
            msgs = list(merged) if isinstance(merged, list) else [merged]
        return msgs

    return []


def get_head_checkpoint_error(saver: MemorySaver, thread_id: str) -> str | None:
    """Return error string if the head checkpoint has a pending __error__ write."""
    resolved_key = _resolve_thread_storage_key(saver, thread_id)
    cp_tuple = saver.get_tuple({"configurable": {"thread_id": resolved_key, "checkpoint_ns": ""}})
    if cp_tuple is None or not cp_tuple.pending_writes:
        return None
    for _tid, channel, value in cp_tuple.pending_writes:
        if channel == "__error__":
            if isinstance(value, Sequence) and not isinstance(value, (str, bytes)) and value:
                return ": ".join(str(part) for part in value if part)
            return str(value)
    return None


def format_readable_messages(raw_msgs: Sequence[Any]) -> list[dict[str, Any]]:
    """Format LangChain or dict messages into JSON-serializable inspection records."""
    result: list[dict[str, Any]] = []
    for msg in raw_msgs:
        if isinstance(msg, Mapping):
            role = str(msg.get("role") or msg.get("type") or "unknown")
            content = msg.get("content", "")
            id_val = msg.get("id")
            tool_calls = msg.get("tool_calls")
            tool_call_id = msg.get("tool_call_id")
            add_kwargs = msg.get("additional_kwargs")
        else:
            role = str(getattr(msg, "type", None) or getattr(msg, "role", "unknown"))
            content = getattr(msg, "content", "")
            id_val = getattr(msg, "id", None)
            tool_calls = getattr(msg, "tool_calls", None)
            tool_call_id = getattr(msg, "tool_call_id", None)
            add_kwargs = getattr(msg, "additional_kwargs", None)

        item: dict[str, Any] = {
            "id": id_val,
            "role": role,
            "content": _extract_text_content(content),
        }
        if isinstance(add_kwargs, Mapping) and add_kwargs.get("reasoning_content"):
            item["reasoning"] = str(add_kwargs["reasoning_content"])
        if tool_calls:
            item["tool_calls"] = tool_calls
        if tool_call_id:
            item["tool_call_id"] = tool_call_id
        result.append(item)
    return result


def extract_readable_messages(
    checkpoint: Checkpoint,
    *,
    saver: MemorySaver | None = None,
    config: RunnableConfig | None = None,
) -> list[dict[str, Any]]:
    """Extract a human-readable list of messages from checkpoint channel values or delta history."""
    values = checkpoint.get("channel_values", {}) if isinstance(checkpoint, dict) else {}
    raw_msgs = _unwrap_message_list(values.get("messages") if isinstance(values, dict) else None)

    if not raw_msgs and saver is not None and isinstance(config, Mapping):
        configurable = config.get("configurable", {})
        if isinstance(configurable, Mapping) and configurable.get("thread_id"):
            raw_msgs = resolve_checkpoint_messages(
                saver,
                str(configurable["thread_id"]),
                str(configurable["checkpoint_id"]) if configurable.get("checkpoint_id") else None,
            )

    return format_readable_messages(raw_msgs)


def extract_readable_todos(checkpoint: Checkpoint) -> list[dict[str, Any]]:
    """Extract a list of todo items from checkpoint channel values."""
    values = checkpoint.get("channel_values", {}) if isinstance(checkpoint, dict) else {}
    raw_todos = values.get("todos", []) if isinstance(values, dict) else []
    if isinstance(raw_todos, _DeltaSnapshot):
        raw_todos = raw_todos.value
    result: list[dict[str, Any]] = []
    if isinstance(raw_todos, list):
        for item in raw_todos:
            if isinstance(item, dict):
                content = str(item.get("content", ""))
                status = str(item.get("status", "pending"))
                result.append({"content": content, "status": status})
    return result


def _ev_field(ev: Any, *names: str) -> Any:
    """Read the first present field from a Pydantic event model or raw dict."""
    for name in names:
        val = getattr(ev, name, None)
        if val is None and isinstance(ev, Mapping):
            val = ev.get(name)
        if val is not None:
            if hasattr(val, "value"):
                return val.value
            return val
    return None


def sanitize_dangling_stream_events(events: Sequence[Any]) -> tuple[list[Any], bool]:
    """Close any unclosed streaming start events left behind by an abrupt crash."""
    cleaned = list(events)
    open_text_id: str | None = None
    open_reasoning_id: str | None = None
    open_tool_id: str | None = None
    open_subagent_ids: list[str] = []
    open_lane_steps: dict[tuple[str, str], None] = {}

    for ev in cleaned:
        ev_type = str(_ev_field(ev, "type", "event") or "").upper()
        if ev_type.startswith("EVENTTYPE."):
            ev_type = ev_type[len("EVENTTYPE.") :]

        lane_id = str(_ev_field(ev, "subagent_run_id", "subagentRunId") or "")
        if lane_id:
            if ev_type == "SUBAGENT_STARTED" and lane_id not in open_subagent_ids:
                open_subagent_ids.append(lane_id)
            elif ev_type in ("SUBAGENT_FINISHED", "SUBAGENT_ERROR", "RUN_FINISHED", "RUN_ERROR"):
                if lane_id in open_subagent_ids:
                    open_subagent_ids.remove(lane_id)
            elif ev_type == "STEP_STARTED":
                step_name = str(_ev_field(ev, "step_name", "stepName") or "")
                if step_name:
                    open_lane_steps[(lane_id, step_name)] = None
            elif ev_type == "STEP_FINISHED":
                step_name = str(_ev_field(ev, "step_name", "stepName") or "")
                open_lane_steps.pop((lane_id, step_name), None)
            # Lane-scoped text/reasoning/tool streams are closed by their run terminal.
            continue

        if ev_type == "TEXT_MESSAGE_START":
            open_text_id = str(_ev_field(ev, "message_id", "messageId") or "")
        elif ev_type == "TEXT_MESSAGE_END":
            open_text_id = None
        elif ev_type in ("REASONING_START", "REASONING_MESSAGE_START"):
            open_reasoning_id = str(_ev_field(ev, "message_id", "messageId") or "")
        elif ev_type in ("REASONING_END", "REASONING_MESSAGE_END"):
            open_reasoning_id = None
        elif ev_type == "TOOL_CALL_START":
            open_tool_id = str(_ev_field(ev, "tool_call_id", "toolCallId") or "")
        elif ev_type in ("TOOL_CALL_END", "TOOL_CALL_RESULT"):
            if str(_ev_field(ev, "tool_call_id", "toolCallId") or "") == open_tool_id:
                open_tool_id = None

    changed = False
    if open_reasoning_id:
        cleaned.append(
            ReasoningMessageEndEvent(
                type=EventType.REASONING_MESSAGE_END,
                message_id=open_reasoning_id,
            )
        )
        changed = True
    if open_text_id:
        cleaned.append(
            TextMessageEndEvent(
                type=EventType.TEXT_MESSAGE_END,
                message_id=open_text_id,
            )
        )
        changed = True
    if open_tool_id:
        cleaned.append(
            ToolCallEndEvent(
                type=EventType.TOOL_CALL_END,
                tool_call_id=open_tool_id,
            )
        )
        changed = True
    for lane_id, step_name in open_lane_steps:
        cleaned.append(
            StepFinishedEvent(
                type=EventType.STEP_FINISHED,
                subagent_run_id=lane_id,
                step_name=step_name,
            )
        )
        changed = True
    for lane_id in open_subagent_ids:
        cleaned.append(
            SubagentErrorEvent(
                type=EventType.SUBAGENT_ERROR,
                subagent_run_id=lane_id,
                message="Subagent run interrupted",
            )
        )
        changed = True
    return cleaned, changed


def reconstruct_agui_events_from_messages(
    messages: Sequence[Any],
    existing_events: Sequence[Any] | None = None,
    *,
    thread_id: str = "",
    error_message: str | None = None,
) -> tuple[list[Any], bool]:
    """Reconcile existing AG-UI events with LangGraph checkpoint messages.

    Preserves all existing events (including rich harness events such as artifacts and
    thread transitions) and appends canonical AG-UI events for any checkpointed messages,
    tool calls, tool results, or terminal errors missing from ``existing_events``.
    """
    events, changed = sanitize_dangling_stream_events(existing_events or [])

    seen_msg_ids: set[str] = set()
    seen_user_texts: list[str] = []
    seen_tool_starts: set[str] = set()
    seen_tool_results: set[str] = set()
    has_run_error = False

    active_user_id: str | None = None
    active_user_buf: list[str] = []

    for ev in events:
        ev_type = str(_ev_field(ev, "type", "event") or "").upper()
        if ev_type.startswith("EVENTTYPE."):
            ev_type = ev_type[len("EVENTTYPE.") :]
        lane_subagent_id = _ev_field(ev, "subagent_run_id", "subagentRunId")
        role = str(_ev_field(ev, "role") or "").lower()

        for id_attr in ("id", "message_id", "messageId", "parent_message_id", "parentMessageId"):
            raw_id = _ev_field(ev, id_attr)
            if raw_id:
                s_id = str(raw_id)
                seen_msg_ids.add(s_id)
                if s_id.startswith("reasoning-"):
                    seen_msg_ids.add(s_id[len("reasoning-") :])

        if ev_type == "USER_MESSAGE":
            txt = _extract_text_content(_ev_field(ev, "content", "text"))
            if txt:
                seen_user_texts.append(txt.strip())
        elif ev_type == "TEXT_MESSAGE_START" and role == "user":
            if active_user_id is not None and active_user_buf:
                seen_user_texts.append("".join(active_user_buf).strip())
            active_user_id = str(_ev_field(ev, "message_id", "messageId") or "")
            active_user_buf = []
        elif (
            ev_type in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK") and active_user_id is not None
        ):
            mid = str(_ev_field(ev, "message_id", "messageId") or "")
            if not mid or mid == active_user_id:
                delta = str(_ev_field(ev, "delta", "content", "text") or "")
                if delta:
                    active_user_buf.append(delta)
        elif ev_type == "TEXT_MESSAGE_END" and active_user_id is not None:
            seen_user_texts.append("".join(active_user_buf).strip())
            active_user_id = None
            active_user_buf = []
        elif ev_type == "TOOL_CALL_START" and not lane_subagent_id:
            tc_id = _ev_field(ev, "tool_call_id", "toolCallId")
            if tc_id:
                seen_tool_starts.add(str(tc_id))
        elif ev_type == "TOOL_CALL_RESULT" and not lane_subagent_id:
            tc_id = _ev_field(ev, "tool_call_id", "toolCallId")
            if tc_id:
                seen_tool_results.add(str(tc_id))
        elif ev_type == "RUN_ERROR":
            has_run_error = True

    if active_user_id is not None and active_user_buf:
        seen_user_texts.append("".join(active_user_buf).strip())

    unmatched_user_texts = list(seen_user_texts)
    open_run_id: str | None = None
    effective_thread_id = thread_id or str(uuid4())

    def ensure_run_open() -> str:
        nonlocal open_run_id, changed
        if open_run_id is None:
            open_run_id = str(uuid4())
            events.append(
                RunStartedEvent(
                    type=EventType.RUN_STARTED,
                    thread_id=effective_thread_id,
                    run_id=open_run_id,
                )
            )
            changed = True
        return open_run_id

    def close_run_if_open() -> None:
        nonlocal open_run_id, changed
        if open_run_id is not None:
            events.append(
                RunFinishedEvent(
                    type=EventType.RUN_FINISHED,
                    thread_id=effective_thread_id,
                    run_id=open_run_id,
                )
            )
            open_run_id = None
            changed = True

    for idx, msg in enumerate(messages):
        role = _message_role(msg)
        if role == "system":
            continue

        msg_id_raw = msg.get("id") if isinstance(msg, Mapping) else getattr(msg, "id", None)
        content_raw = (
            msg.get("content", "") if isinstance(msg, Mapping) else getattr(msg, "content", "")
        )
        text = _extract_text_content(content_raw)

        if role == "human":
            add_kwargs = (
                msg.get("additional_kwargs")
                if isinstance(msg, Mapping)
                else getattr(msg, "additional_kwargs", None)
            )
            if (
                isinstance(add_kwargs, Mapping)
                and bool(add_kwargs.get("supervision_directive"))
                and text
            ):
                from seamus.harness.supervision import format_supervisory_directive

                text = format_supervisory_directive(text)

            msg_id = str(msg_id_raw or f"recon-user-{idx}")
            already_seen = msg_id in seen_msg_ids
            if not already_seen and text.strip() and text.strip() in unmatched_user_texts:
                unmatched_user_texts.remove(text.strip())
                already_seen = True
            elif already_seen and text.strip() in unmatched_user_texts:
                unmatched_user_texts.remove(text.strip())

            if not already_seen:
                close_run_if_open()
                events.append(
                    TextMessageStartEvent(
                        type=EventType.TEXT_MESSAGE_START,
                        message_id=msg_id,
                        role="user",
                    )
                )
                if text:
                    events.append(
                        TextMessageContentEvent(
                            type=EventType.TEXT_MESSAGE_CONTENT,
                            message_id=msg_id,
                            delta=text,
                        )
                    )
                events.append(
                    TextMessageEndEvent(
                        type=EventType.TEXT_MESSAGE_END,
                        message_id=msg_id,
                    )
                )
                seen_msg_ids.add(msg_id)
                changed = True
            continue

        if role == "ai":
            msg_id = str(msg_id_raw or f"recon-ai-{idx}")
            add_kwargs = (
                msg.get("additional_kwargs")
                if isinstance(msg, Mapping)
                else getattr(msg, "additional_kwargs", None)
            )
            reasoning = (
                str(add_kwargs.get("reasoning_content") or "")
                if isinstance(add_kwargs, Mapping)
                else ""
            )
            tool_calls = (
                msg.get("tool_calls")
                if isinstance(msg, Mapping)
                else getattr(msg, "tool_calls", None)
            ) or []

            msg_already_seen = msg_id in seen_msg_ids
            missing_tcs = [
                tc
                for tc in tool_calls
                if isinstance(tc, Mapping) and str(tc.get("id") or "") not in seen_tool_starts
            ]

            if not msg_already_seen or missing_tcs:
                ensure_run_open()

                if reasoning and not msg_already_seen:
                    r_id = f"reasoning-{msg_id}"
                    events.append(
                        ReasoningMessageStartEvent(
                            type=EventType.REASONING_MESSAGE_START,
                            message_id=r_id,
                            role="reasoning",
                        )
                    )
                    events.append(
                        ReasoningMessageContentEvent(
                            type=EventType.REASONING_MESSAGE_CONTENT,
                            message_id=r_id,
                            delta=reasoning,
                        )
                    )
                    events.append(
                        ReasoningMessageEndEvent(
                            type=EventType.REASONING_MESSAGE_END,
                            message_id=r_id,
                        )
                    )
                    changed = True

                if text and not msg_already_seen:
                    events.append(
                        TextMessageStartEvent(
                            type=EventType.TEXT_MESSAGE_START,
                            message_id=msg_id,
                            role="assistant",
                        )
                    )
                    events.append(
                        TextMessageContentEvent(
                            type=EventType.TEXT_MESSAGE_CONTENT,
                            message_id=msg_id,
                            delta=text,
                        )
                    )
                    events.append(
                        TextMessageEndEvent(
                            type=EventType.TEXT_MESSAGE_END,
                            message_id=msg_id,
                        )
                    )
                    changed = True

                for tc_idx, tc in enumerate(tool_calls):
                    if not isinstance(tc, Mapping):
                        continue
                    tc_id = str(tc.get("id") or f"call-{msg_id}-{tc_idx}")
                    if tc_id in seen_tool_starts:
                        continue
                    tc_name = str(tc.get("name") or "tool")
                    tc_args = tc.get("args")
                    args_str = (
                        json.dumps(tc_args)
                        if isinstance(tc_args, (Mapping, list))
                        else str(tc_args or "{}")
                    )
                    events.append(
                        ToolCallStartEvent(
                            type=EventType.TOOL_CALL_START,
                            tool_call_id=tc_id,
                            tool_call_name=tc_name,
                            parent_message_id=msg_id,
                        )
                    )
                    events.append(
                        ToolCallArgsEvent(
                            type=EventType.TOOL_CALL_ARGS,
                            tool_call_id=tc_id,
                            delta=args_str,
                        )
                    )
                    events.append(
                        ToolCallEndEvent(
                            type=EventType.TOOL_CALL_END,
                            tool_call_id=tc_id,
                        )
                    )
                    seen_tool_starts.add(tc_id)
                    changed = True

                seen_msg_ids.add(msg_id)
            continue

        if role == "tool":
            tc_id_raw = (
                msg.get("tool_call_id")
                if isinstance(msg, Mapping)
                else getattr(msg, "tool_call_id", None)
            )
            tc_id = str(tc_id_raw or "")
            if tc_id and tc_id not in seen_tool_results:
                ensure_run_open()
                res_msg_id = str(msg_id_raw or f"tool-res-{tc_id}")
                events.append(
                    ToolCallResultEvent(
                        type=EventType.TOOL_CALL_RESULT,
                        message_id=res_msg_id,
                        tool_call_id=tc_id,
                        content=text,
                        role="tool",
                    )
                )
                seen_tool_results.add(tc_id)
                seen_msg_ids.add(res_msg_id)
                changed = True

    if error_message and not has_run_error:
        ensure_run_open()
        events.append(
            RunErrorEvent(
                type=EventType.RUN_ERROR,
                message=error_message,
            )
        )
        open_run_id = None
        changed = True
    elif open_run_id is not None:
        # Close synthesized run if the final message completed without pending tool calls
        non_sys = [m for m in messages if _message_role(m) != "system"]
        last_msg = non_sys[-1] if non_sys else None
        last_role = _message_role(last_msg) if last_msg is not None else ""
        last_tcs = (
            (
                last_msg.get("tool_calls")
                if isinstance(last_msg, Mapping)
                else getattr(last_msg, "tool_calls", None)
            )
            if last_msg is not None
            else None
        )
        if last_role == "ai" and not last_tcs:
            close_run_if_open()

    return events, changed


class GitCheckpointSaver(MemorySaver):
    """SQL-backed LangGraph checkpointer with local Git deliverable commits."""

    def __init__(
        self,
        agent_id: UUID,
        session_id: UUID,
        workspace_manager: GitWorkspaceManager | None = None,
        inner: BaseCheckpointSaver[Any] | None = None,
        session: Session | None = None,
        secret_versions_provider: Callable[[], Mapping[tuple[str, str], int]] | None = None,
        external_repo_manager: ExternalRepositoryManager | None = None,
    ) -> None:
        super().__init__()
        self.agent_id = agent_id
        self.session_id = session_id
        self.workspace_manager = workspace_manager or get_workspace_manager()
        self.inner = inner
        self.session = session
        self.secret_versions_provider = secret_versions_provider
        self.external_repo_manager = external_repo_manager
        self._last_repo_checkpoints: dict[str, MountedRepositoryCheckpointRecord] = {}
        self._last_checkpoint_id_by_thread: dict[str, str] = {}
        self._last_commit_sha_by_thread: dict[str, str] = {}
        self._pending_commit_sha_by_thread: dict[str, str] = {}
        self._last_persisted_cred_snapshot: dict[str, Any] | None = None
        from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver

        self._sql_saver = AsyncSqlCheckpointSaver()
        self._sql_saver._cache = self

    def _canonical_tid_key(self, thread_id: str | UUID) -> str:
        parsed = thread_id if isinstance(thread_id, UUID) else parse_uuid(str(thread_id))
        return parsed.hex if parsed is not None else str(thread_id)

    def get_last_commit_sha(self, thread_id: str | UUID) -> str | None:
        """Return the latest workspace commit SHA recorded for ``thread_id``."""
        return self._last_commit_sha_by_thread.get(self._canonical_tid_key(thread_id))

    def record_tool_commit_sha(self, thread_id: str | UUID, commit_sha: str) -> None:
        """Record a commit created by runner TOOL_CALL_RESULT so the next checkpoint attaches it."""
        key = self._canonical_tid_key(thread_id)
        self._last_commit_sha_by_thread[key] = commit_sha
        self._pending_commit_sha_by_thread[key] = commit_sha

    def get_last_checkpoint_id(self, thread_id: str | UUID) -> str | None:
        """Return the latest checkpoint_id recorded for ``thread_id``, if any."""
        parsed = thread_id if isinstance(thread_id, UUID) else parse_uuid(str(thread_id))
        candidates = [str(thread_id)]
        if parsed is not None:
            candidates.extend([parsed.hex, str(parsed)])
        for key in candidates:
            if key in self._last_checkpoint_id_by_thread:
                return self._last_checkpoint_id_by_thread[key]
        return None

    def evict_thread(self, thread_id: str | UUID) -> None:
        """Evict a closed/cold thread from the in-memory checkpoint cache."""
        self._sql_saver.evict_thread_from_cache(thread_id)

    def _ensure_thread_loaded_sync(self, thread_id: str | UUID) -> None:
        if thread_id and not self._sql_saver.is_thread_cached(thread_id):
            self._sql_saver.load_thread_from_sql_sync(thread_id)

    async def _ensure_thread_loaded(self, thread_id: str | UUID) -> None:
        if thread_id and not self._sql_saver.is_thread_cached(thread_id):
            await self._sql_saver.load_thread_from_sql(thread_id)

    def _copy_thread_memory(self, source_thread_id: str, target_thread_id: str) -> None:
        src_keys = [source_thread_id]
        src_uuid = parse_uuid(source_thread_id)
        if src_uuid:
            src_keys.extend([src_uuid.hex, str(src_uuid)])

        tgt_uuid = parse_uuid(target_thread_id)
        tgt_key_set: set[str] = {target_thread_id}
        if tgt_uuid:
            tgt_key_set.update([str(tgt_uuid), tgt_uuid.hex])
        canonical_tgt = self._canonical_tid_key(target_thread_id)

        resolved_src = _resolve_thread_storage_key(self, source_thread_id)
        found_src = resolved_src if resolved_src in self.storage else None

        src_storage = (
            {ns: dict(cps) for ns, cps in self.storage[found_src].items()}
            if found_src is not None
            else None
        )
        src_writes_exact: dict[tuple[str, str], dict[Any, Any]] = {}
        src_writes_fallback: dict[tuple[str, str], dict[Any, Any]] = {}
        for (t_id, ns, cp_id), w_dict in list(self.writes.items()):
            if t_id == found_src:
                src_writes_exact[(ns, cp_id)] = dict(w_dict)
            elif t_id in src_keys and (ns, cp_id) not in src_writes_fallback:
                src_writes_fallback[(ns, cp_id)] = dict(w_dict)

        src_blobs_exact: dict[tuple[str, str, Any], Any] = {}
        src_blobs_fallback: dict[tuple[str, str, Any], Any] = {}
        for (t_id, ns, ch, ver), blob in list(self.blobs.items()):
            if t_id == found_src:
                src_blobs_exact[(ns, ch, ver)] = blob
            elif t_id in src_keys and (ns, ch, ver) not in src_blobs_fallback:
                src_blobs_fallback[(ns, ch, ver)] = blob

        for tgt_k in tgt_key_set:
            self.storage.pop(tgt_k, None)
        for w_key in [k for k in self.writes if k[0] in tgt_key_set]:
            del self.writes[w_key]
        for b_key in [k for k in self.blobs if k[0] in tgt_key_set]:
            del self.blobs[b_key]

        if src_storage is not None:
            self.storage[canonical_tgt] = src_storage

        for (ns, cp_id), w_dict in src_writes_fallback.items():
            self.writes[(canonical_tgt, ns, cp_id)] = w_dict
        for (ns, cp_id), w_dict in src_writes_exact.items():
            self.writes[(canonical_tgt, ns, cp_id)] = w_dict

        for (ns, ch, ver), blob in src_blobs_fallback.items():
            self.blobs[(canonical_tgt, ns, ch, ver)] = blob
        for (ns, ch, ver), blob in src_blobs_exact.items():
            self.blobs[(canonical_tgt, ns, ch, ver)] = blob

        if found_src:
            self._sql_saver._touch_cached_thread(target_thread_id)

    def copy_thread(self, source_thread_id: str, target_thread_id: str) -> None:
        """Copy all checkpoints, writes, and content-addressed blob refs in memory & SQL."""
        self._ensure_thread_loaded_sync(source_thread_id)
        self._copy_thread_memory(source_thread_id, target_thread_id)
        try:
            self._sql_saver.copy_and_rewind_thread_sql_sync(source_thread_id, target_thread_id)
        except Exception:
            logger.debug(
                "SQL copy_thread failed for %s -> %s",
                source_thread_id,
                target_thread_id,
                exc_info=True,
            )

    async def acopy_thread(self, source_thread_id: str, target_thread_id: str) -> None:
        """Async copy checkpoints, writes, and content-addressed blob refs in memory & SQL."""
        await self._ensure_thread_loaded(source_thread_id)
        self._copy_thread_memory(source_thread_id, target_thread_id)
        try:
            await self._sql_saver.copy_and_rewind_thread_sql(source_thread_id, target_thread_id)
        except Exception:
            logger.debug(
                "Async SQL copy_thread failed for %s -> %s",
                source_thread_id,
                target_thread_id,
                exc_info=True,
            )

    def _compute_rewind_plan(
        self,
        target_thread_id: str,
        sliced_events: Sequence[Any],
        *,
        exclude_user_message_id: str | None = None,
        target_checkpoint_id: str | None = None,
    ) -> tuple[str | None, set[str], set[str]]:
        """Determine ``(selected_cp_id, keep_cps, strict_ancestors)`` and prune memory."""
        tgt_keys = [target_thread_id]
        tgt_uuid = parse_uuid(target_thread_id)
        if tgt_uuid is not None:
            tgt_keys.extend([str(tgt_uuid), tgt_uuid.hex])
        tgt_key_set = set(tgt_keys)

        resolved_tgt = _resolve_thread_storage_key(self, target_thread_id)
        if resolved_tgt not in self.storage:
            return None, set(), set()

        seed_cp_id, seed_msgs = get_thread_seed_messages(self, resolved_tgt)
        seed_human_ids: set[str] = {
            _msg_id(m) for m in seed_msgs if _message_role(m) == "human" and _msg_id(m)
        }

        allowed_msg_ids: set[str] = set()
        allowed_tool_starts: set[str] = set()
        completed_tool_results: set[str] = set()
        implicitly_completed_tools: set[str] = set()
        open_tool_starts: dict[str, str] = {}
        reasoning_bufs: dict[str, list[str]] = {}
        allowed_user_count = 0
        in_user_msg = False

        def close_open_tools(except_parent: str | None = None) -> None:
            for tid in list(open_tool_starts.keys()):
                if except_parent and open_tool_starts[tid] == except_parent:
                    continue
                implicitly_completed_tools.add(tid)
                del open_tool_starts[tid]

        for ev in sliced_events:
            ev_type = str(_ev_field(ev, "type", "event") or "").upper()
            if ev_type.startswith("EVENTTYPE."):
                ev_type = ev_type[len("EVENTTYPE.") :]
            if ev_type in (
                "HEALTH_SIGNAL",
                "HEALTH_INTERVENTION",
                "BUDGET_THRESHOLD",
                "BUDGET_EXHAUSTED",
                "BUDGET_EXTENDED",
                "BUDGET_RESET",
                "BUDGET_DISABLED",
            ):
                continue
            if _ev_field(ev, "subagent_run_id", "subagentRunId"):
                # Lane events must not complete the parent's `task` call or seed rewind state.
                continue
            role = str(_ev_field(ev, "role") or "").lower()

            for attr in (
                "id",
                "message_id",
                "messageId",
                "parent_message_id",
                "parentMessageId",
            ):
                raw_val = _ev_field(ev, attr)
                if raw_val:
                    s_val = str(raw_val)
                    if exclude_user_message_id and s_val == exclude_user_message_id:
                        continue
                    allowed_msg_ids.add(s_val)

            if ev_type in ("USER_MESSAGE", "USER_INPUT") or (
                ev_type == "TEXT_MESSAGE_START" and role == "user"
            ):
                close_open_tools()
                mid = str(_ev_field(ev, "message_id", "messageId", "id") or "")
                if not (exclude_user_message_id and mid == exclude_user_message_id) and (
                    mid not in seed_human_ids
                ):
                    allowed_user_count += 1
                in_user_msg = ev_type not in ("USER_MESSAGE", "USER_INPUT")
            elif ev_type == "TEXT_MESSAGE_END" and in_user_msg:
                in_user_msg = False
            elif ev_type == "TOOL_CALL_START":
                tc_id = _ev_field(ev, "tool_call_id", "toolCallId")
                pmid = str(_ev_field(ev, "parent_message_id", "parentMessageId") or "")
                if pmid:
                    close_open_tools(except_parent=pmid)
                if tc_id:
                    s_tc_id = str(tc_id)
                    allowed_tool_starts.add(s_tc_id)
                    open_tool_starts[s_tc_id] = pmid
            elif ev_type == "TOOL_CALL_RESULT":
                tc_id = _ev_field(ev, "tool_call_id", "toolCallId")
                if tc_id:
                    s_tc_id = str(tc_id)
                    completed_tool_results.add(s_tc_id)
                    open_tool_starts.pop(s_tc_id, None)
            elif ev_type == "STEP_FINISHED":
                step_name = str(_ev_field(ev, "step_name", "stepName") or "").lower()
                if step_name == "tools":
                    close_open_tools()
            elif ev_type == "RUN_FINISHED":
                close_open_tools()
            elif ev_type in ("TEXT_MESSAGE_START", "REASONING_START", "REASONING_MESSAGE_START"):
                mid = str(_ev_field(ev, "message_id", "messageId", "id") or "")
                close_open_tools(except_parent=mid or None)
            elif ev_type in ("REASONING_MESSAGE_CONTENT", "REASONING_MESSAGE_CHUNK"):
                r_mid = str(_ev_field(ev, "message_id", "messageId") or "")
                delta = str(_ev_field(ev, "delta", "content") or "")
                if delta:
                    reasoning_bufs.setdefault(r_mid, []).append(delta)

        effective_tool_results = completed_tool_results | implicitly_completed_tools
        allowed_reasoning_texts: set[str] = {
            "".join(parts).strip() for parts in reasoning_bufs.values() if "".join(parts).strip()
        }

        def clear_all_for_thread() -> None:
            for k in tgt_key_set:
                self.storage.pop(k, None)
            for w_key in list(self.writes.keys()):
                if w_key[0] in tgt_key_set:
                    del self.writes[w_key]
            for b_key in list(self.blobs.keys()):
                if b_key[0] in tgt_key_set:
                    del self.blobs[b_key]

        if (
            seed_cp_id is None
            and allowed_user_count == 0
            and not allowed_tool_starts
            and not effective_tool_results
            and not allowed_msg_ids
        ):
            clear_all_for_thread()
            return None, set(), set()

        _ = target_checkpoint_id
        selected_cp_id: str | None = None
        list_cfg: RunnableConfig = {
            "configurable": {"thread_id": resolved_tgt, "checkpoint_ns": ""}
        }
        cp_ids_ordered: list[str] = []
        for cp_tuple in super().list(list_cfg):
            cp_id_raw = cp_tuple.config.get("configurable", {}).get("checkpoint_id")
            if cp_id_raw and str(cp_id_raw) not in cp_ids_ordered:
                cp_ids_ordered.append(str(cp_id_raw))

        for cp_id in cp_ids_ordered:
            non_sys_msgs = [
                m
                for m in resolve_checkpoint_messages(self, resolved_tgt, cp_id)
                if _message_role(m) != "system"
            ]
            msgs = strip_seed_prefix(non_sys_msgs, seed_msgs) if seed_msgs else non_sys_msgs

            compatible = True
            human_seen = 0
            for msg in msgs:
                m_role = _message_role(msg)
                m_id_raw = msg.get("id") if isinstance(msg, Mapping) else getattr(msg, "id", None)
                m_id = str(m_id_raw) if m_id_raw else ""
                add_kwargs = (
                    msg.get("additional_kwargs")
                    if isinstance(msg, Mapping)
                    else getattr(msg, "additional_kwargs", None)
                )

                if m_role == "human":
                    if (
                        isinstance(add_kwargs, Mapping)
                        and add_kwargs.get("lc_source") == "summarization"
                    ):
                        continue
                    human_seen += 1
                    if exclude_user_message_id and m_id == exclude_user_message_id:
                        compatible = False
                        break
                    if human_seen > allowed_user_count:
                        compatible = False
                        break
                elif m_role == "tool":
                    tc_id_raw = (
                        msg.get("tool_call_id")
                        if isinstance(msg, Mapping)
                        else getattr(msg, "tool_call_id", None)
                    )
                    if str(tc_id_raw or "") not in effective_tool_results:
                        compatible = False
                        break
                elif m_role == "ai":
                    tcs = (
                        msg.get("tool_calls")
                        if isinstance(msg, Mapping)
                        else getattr(msg, "tool_calls", None)
                    ) or []
                    if tcs:
                        if any(
                            str(tc.get("id") or "") not in allowed_tool_starts
                            for tc in tcs
                            if isinstance(tc, Mapping)
                        ):
                            compatible = False
                            break
                    else:
                        raw_content = (
                            msg.get("content", "")
                            if isinstance(msg, Mapping)
                            else getattr(msg, "content", "")
                        )
                        text_str = _extract_text_content(raw_content).strip()
                        reasoning_str = (
                            str(add_kwargs.get("reasoning_content") or "").strip()
                            if isinstance(add_kwargs, Mapping)
                            else ""
                        )
                        if not text_str and not reasoning_str:
                            continue
                        id_matched = (
                            m_id in allowed_msg_ids or f"reasoning-{m_id}" in allowed_msg_ids
                        )
                        if not id_matched:
                            if not (
                                not text_str
                                and reasoning_str
                                and reasoning_str in allowed_reasoning_texts
                            ):
                                compatible = False
                                break

            if compatible:
                selected_cp_id = cp_id
                break

        if selected_cp_id is None:
            clear_all_for_thread()
            return None, set(), set()

        root_ns = self.storage.get(resolved_tgt, {}).get("", {})
        strict_ancestors: set[str] = set()
        cur = root_ns[selected_cp_id][2] if selected_cp_id in root_ns else None
        while cur is not None and cur in root_ns:
            strict_ancestors.add(cur)
            cur = root_ns[cur][2]
        keep_cps = strict_ancestors | {selected_cp_id}

        for k in tgt_key_set:
            if k not in self.storage:
                continue
            for ns in list(self.storage[k].keys()):
                if ns != "":
                    del self.storage[k][ns]
                    continue
                for cp_id in list(self.storage[k][ns].keys()):
                    if cp_id not in keep_cps:
                        del self.storage[k][ns][cp_id]

        for w_key in list(self.writes.keys()):
            t_id, ns, cp_id = w_key
            if t_id in tgt_key_set and (ns != "" or cp_id not in strict_ancestors):
                del self.writes[w_key]

        return selected_cp_id, keep_cps, strict_ancestors

    def rewind_thread_to_events(
        self,
        target_thread_id: str,
        sliced_events: Sequence[Any],
        *,
        exclude_user_message_id: str | None = None,
        target_checkpoint_id: str | None = None,
    ) -> str | None:
        """Prune checkpoints and pending writes on target_thread_id to match sliced_events."""
        self._ensure_thread_loaded_sync(target_thread_id)
        selected_cp_id, keep_cps, _strict = self._compute_rewind_plan(
            target_thread_id,
            sliced_events,
            exclude_user_message_id=exclude_user_message_id,
            target_checkpoint_id=target_checkpoint_id,
        )
        try:
            self._sql_saver.prune_checkpoints_sql_sync(
                target_thread_id,
                keep_cps,
                head_checkpoint_id=selected_cp_id,
            )
        except Exception:
            logger.debug("SQL prune_checkpoints failed for %s", target_thread_id, exc_info=True)
        return selected_cp_id

    async def arewind_thread_to_events(
        self,
        target_thread_id: str,
        sliced_events: Sequence[Any],
        *,
        exclude_user_message_id: str | None = None,
        target_checkpoint_id: str | None = None,
    ) -> str | None:
        """Async prune checkpoints and pending writes on target_thread_id to match sliced_events."""
        await self._ensure_thread_loaded(target_thread_id)
        selected_cp_id, keep_cps, _strict = self._compute_rewind_plan(
            target_thread_id,
            sliced_events,
            exclude_user_message_id=exclude_user_message_id,
            target_checkpoint_id=target_checkpoint_id,
        )
        try:
            await self._sql_saver.prune_checkpoints_sql(
                target_thread_id,
                keep_cps,
                head_checkpoint_id=selected_cp_id,
            )
        except Exception:
            logger.debug(
                "Async SQL prune_checkpoints failed for %s", target_thread_id, exc_info=True
            )
        return selected_cp_id

    async def acopy_and_rewind_thread(
        self,
        source_thread_id: str,
        target_thread_id: str,
        sliced_events: Sequence[Any],
        *,
        exclude_user_message_id: str | None = None,
        target_checkpoint_id: str | None = None,
    ) -> str | None:
        """Copy source checkpoints to target in memory + SQL, pruning post-slice state."""
        await self._ensure_thread_loaded(source_thread_id)
        self._copy_thread_memory(source_thread_id, target_thread_id)
        selected_cp_id, keep_cps, _strict = self._compute_rewind_plan(
            target_thread_id,
            sliced_events,
            exclude_user_message_id=exclude_user_message_id,
            target_checkpoint_id=target_checkpoint_id,
        )
        try:
            await self._sql_saver.copy_and_rewind_thread_sql(
                source_thread_id,
                target_thread_id,
                keep_checkpoint_ids=keep_cps,
                head_checkpoint_id=selected_cp_id,
            )
        except Exception:
            logger.debug(
                "Async copy_and_rewind_thread_sql failed for %s -> %s",
                source_thread_id,
                target_thread_id,
                exc_info=True,
            )
        return selected_cp_id

    def copy_and_rewind_thread(
        self,
        source_thread_id: str,
        target_thread_id: str,
        sliced_events: Sequence[Any],
        *,
        exclude_user_message_id: str | None = None,
        target_checkpoint_id: str | None = None,
    ) -> str | None:
        """Sync copy source checkpoints to target in memory + SQL, pruning post-slice state."""
        self._ensure_thread_loaded_sync(source_thread_id)
        self._copy_thread_memory(source_thread_id, target_thread_id)
        selected_cp_id, keep_cps, _strict = self._compute_rewind_plan(
            target_thread_id,
            sliced_events,
            exclude_user_message_id=exclude_user_message_id,
            target_checkpoint_id=target_checkpoint_id,
        )
        try:
            self._sql_saver.copy_and_rewind_thread_sql_sync(
                source_thread_id,
                target_thread_id,
                keep_checkpoint_ids=keep_cps,
                head_checkpoint_id=selected_cp_id,
            )
        except Exception:
            logger.debug(
                "Sync copy_and_rewind_thread_sql failed for %s -> %s",
                source_thread_id,
                target_thread_id,
                exc_info=True,
            )
        return selected_cp_id

    def dump_state(self, target_uuid: UUID | None = None) -> dict[str, Any]:
        """Serialize internal storage, writes, and blobs to a JSON-compatible dict."""
        storage_dump: dict[str, Any] = {}
        for t_id, ns_dict in list(self.storage.items()):
            t_uuid = parse_uuid(t_id)
            if target_uuid and t_uuid != target_uuid and t_id != str(target_uuid):
                continue
            storage_dump[t_id] = {}
            for ns, cp_dict in list(ns_dict.items()):
                storage_dump[t_id][ns] = {}
                for cp_id, (cp_tb, meta_tb, parent_id) in list(cp_dict.items()):
                    storage_dump[t_id][ns][cp_id] = [
                        [cp_tb[0], base64.b64encode(cp_tb[1]).decode("ascii")],
                        [meta_tb[0], base64.b64encode(meta_tb[1]).decode("ascii")],
                        parent_id,
                    ]

        writes_dump: list[dict[str, Any]] = []
        for (t_id, ns, cp_id), w_dict in list(self.writes.items()):
            t_uuid = parse_uuid(t_id)
            if target_uuid and t_uuid != target_uuid and t_id != str(target_uuid):
                continue
            for (task_id, idx), (_tid, ch, val_tb, path) in list(w_dict.items()):
                writes_dump.append(
                    {
                        "thread_id": t_id,
                        "checkpoint_ns": ns,
                        "checkpoint_id": cp_id,
                        "task_id": task_id,
                        "idx": idx,
                        "channel": ch,
                        "val_type": val_tb[0],
                        "val_blob": base64.b64encode(val_tb[1]).decode("ascii"),
                        "task_path": path,
                    }
                )

        blobs_dump: list[dict[str, Any]] = []
        for (t_id, ns, ch, ver), b_tb in list(self.blobs.items()):
            t_uuid = parse_uuid(t_id)
            if target_uuid and t_uuid != target_uuid and t_id != str(target_uuid):
                continue
            blobs_dump.append(
                {
                    "thread_id": t_id,
                    "checkpoint_ns": ns,
                    "channel": ch,
                    "version": ver,
                    "blob_type": b_tb[0],
                    "blob_data": base64.b64encode(b_tb[1]).decode("ascii"),
                }
            )

        return {
            "storage": storage_dump,
            "writes": writes_dump,
            "blobs": blobs_dump,
        }

    def load_state(self, data: dict[str, Any]) -> None:
        """Deserialize JSON-compatible dict into internal storage, writes, and blobs."""
        for t_id, ns_dict in data.get("storage", {}).items():
            for ns, cp_dict in ns_dict.items():
                for cp_id, (cp_data, meta_data, parent_id) in cp_dict.items():
                    self.storage[t_id][ns][cp_id] = (
                        (cp_data[0], base64.b64decode(cp_data[1])),
                        (meta_data[0], base64.b64decode(meta_data[1])),
                        parent_id,
                    )

        for w in data.get("writes", []):
            writes_key = (str(w["thread_id"]), str(w["checkpoint_ns"]), str(w["checkpoint_id"]))
            self.writes[writes_key][(str(w["task_id"]), int(w["idx"]))] = (
                str(w["task_id"]),
                str(w["channel"]),
                (str(w["val_type"]), base64.b64decode(w["val_blob"])),
                str(w["task_path"]),
            )

        for b in data.get("blobs", []):
            blob_key = (
                str(b["thread_id"]),
                str(b["checkpoint_ns"]),
                str(b["channel"]),
                b["version"],
            )
            self.blobs[blob_key] = (str(b["blob_type"]), base64.b64decode(b["blob_data"]))

    def _record_last_checkpoint_id(self, config: RunnableConfig, checkpoint: Checkpoint) -> None:
        """Record the most recent checkpoint_id for the thread in memory."""
        configurable = config.get("configurable", {}) if isinstance(config, dict) else {}
        thread_raw = configurable.get("thread_id")
        cp_id = str(configurable.get("checkpoint_id") or "") or (
            str(checkpoint.get("id") or "") if isinstance(checkpoint, dict) else ""
        )
        if not thread_raw or not cp_id:
            return
        parsed = parse_uuid(str(thread_raw))
        self._last_checkpoint_id_by_thread[str(thread_raw)] = cp_id
        if parsed is not None:
            self._last_checkpoint_id_by_thread[parsed.hex] = cp_id
            self._last_checkpoint_id_by_thread[str(parsed)] = cp_id

    def _snapshot_external_repositories(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
    ) -> tuple[UUID, str, dict[str, Any]] | None:
        """Capture snapshots for all mounted external repositories and return manifest."""
        if self.session is None or not self.session.config.repositories:
            return None

        session_dir = self.workspace_manager.get_session_workspace_path(
            self.agent_id, self.session_id
        )
        with get_repo_lock(session_dir):
            configurable = config.get("configurable", {}) if isinstance(config, dict) else {}
            thread_raw = configurable.get("thread_id")
            thread_uuid = parse_uuid(thread_raw) if thread_raw else self.session_id
            target_uuid = thread_uuid or self.session_id
            cp_id = str(checkpoint.get("id") or "none") if isinstance(checkpoint, dict) else "none"

            ext_mgr = self.external_repo_manager or get_external_repo_manager()
            mount_paths = calculate_mount_paths(self.session.config.repositories)
            manifest_records: dict[str, Any] = {}

            for repo_cfg in self.session.config.repositories:
                mount_name = mount_paths.get(repo_cfg.id, "repo")
                prev_rec = self._last_repo_checkpoints.get(repo_cfg.id)
                rec = ext_mgr.checkpoint_working_copy(
                    agent_id=self.agent_id,
                    session_id=self.session_id,
                    repo_config=repo_cfg,
                    mount_name=mount_name,
                    checkpoint_id=cp_id,
                    prev_record=prev_rec,
                )
                self._last_repo_checkpoints[repo_cfg.id] = rec
                manifest_records[repo_cfg.id] = rec.model_dump(mode="json")

            if not manifest_records:
                return None

            return (
                target_uuid,
                cp_id,
                {
                    "checkpoint_id": cp_id,
                    "repositories": manifest_records,
                },
            )

    async def _persist_external_manifest_sql(
        self,
        thread_id: UUID,
        checkpoint_id: str,
        manifest_dict: dict[str, Any],
    ) -> None:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        async with repo.db.transaction() as conn:
            await repo.upsert_external_checkpoint(
                conn,
                thread_id=thread_id,
                checkpoint_id=checkpoint_id,
                manifest_json=manifest_dict,
            )

    async def _persist_credentials_snapshot_sql(self) -> None:
        """Persist version-pinned credential metadata snapshot into SQL attempts table."""
        if self.session is None or self.secret_versions_provider is None:
            return
        from sqlalchemy import select, update

        from seamus.credentials.resolver import build_credential_snapshot
        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.db.tables import agents_table, attempts_table, sessions_table

        versions = self.secret_versions_provider()
        snap = build_credential_snapshot(self.session.config, version_map=versions).model_dump(
            mode="json", by_alias=True
        )
        if snap == self._last_persisted_cred_snapshot:
            return

        repo = SqlPersistenceRepository()
        att = self.session.head_attempt
        async with repo.db.transaction() as conn:
            res = await conn.execute(
                update(attempts_table)
                .where(attempts_table.c.id == att.id)
                .values(credentials_snapshot_json=snap)
            )
            if res.rowcount == 0:
                existing_agent = (
                    await conn.execute(
                        select(agents_table.c.id).where(agents_table.c.id == self.agent_id)
                    )
                ).first()
                if existing_agent is None:
                    await repo.upsert_agent(
                        conn,
                        agent_id=self.agent_id,
                        custom_name=None,
                        generated_name=f"agent-{self.agent_id.hex[:8]}",
                        config_json=self.session.config.model_dump(mode="json"),
                        credentials_snapshot_json=snap,
                        metadata_json=self.session.metadata.model_dump(mode="json"),
                        archived=False,
                        created_at=self.session.created_at,
                        updated_at=self.session.last_touched_at,
                    )
                existing_session = (
                    await conn.execute(
                        select(sessions_table.c.id).where(sessions_table.c.id == self.session.id)
                    )
                ).first()
                if existing_session is None:
                    await repo.upsert_session(
                        conn,
                        session_id=self.session.id,
                        agent_id=self.agent_id,
                        custom_name=self.session.custom_name,
                        daemon_name=self.session.daemon_name,
                        head_attempt_id=att.id,
                        config_json=self.session.config.model_dump(mode="json"),
                        status=self.session.status.value,
                        paused=self.session.paused,
                        position=self.session.position,
                        active_plan_id=self.session.active_plan_id,
                        provenance_json=None,
                        lineage_json=[],
                        total_exchange_count=self.session.total_exchange_count,
                        metadata_json=self.session.metadata.model_dump(mode="json"),
                        archived=False,
                        created_at=self.session.created_at,
                        touched_at=self.session.last_touched_at,
                    )
                await repo.upsert_attempt(
                    conn,
                    attempt_id=att.id,
                    session_id=self.session.id,
                    index=att.index,
                    parent_attempt_id=att.parent_attempt_id,
                    status=att.status.value,
                    trigger=(
                        att.trigger.value if hasattr(att.trigger, "value") else str(att.trigger)
                    ),
                    trigger_reason=att.trigger_reason,
                    failure_reason=att.failure_reason,
                    config_json=att.config.model_dump(mode="json"),
                    credentials_snapshot_json=snap,
                    active_plan_id=att.active_plan_id,
                    secret_versions_json=dict(att.secret_versions),
                    provenance_json=(
                        att.provenance.model_dump(mode="json") if att.provenance else None
                    ),
                    tip_commit=att.tip_commit,
                    created_at=att.created_at,
                    touched_at=att.last_touched_at,
                )
        self._last_persisted_cred_snapshot = snap

    def _persist_checkpoint_sync(
        self,
        res: RunnableConfig,
        orig_config: RunnableConfig,
        checkpoint: Checkpoint,
        new_versions: ChannelVersions,
    ) -> None:
        """Persist external repo snapshots, local data/ Git commit, and SQL checkpoint rows."""
        ext_snapshot: tuple[UUID, str, dict[str, Any]] | None = None
        if self.session is not None and self.session.config.repositories:
            try:
                ext_snapshot = self._snapshot_external_repositories(res, checkpoint)
            except Exception:
                logger.exception(
                    "Error checkpointing external repositories for agent %s session %s",
                    self.agent_id,
                    self.session_id,
                )

        configurable = res.get("configurable", {}) if isinstance(res, dict) else {}
        thread_raw = configurable.get("thread_id")
        thread_uuid = parse_uuid(thread_raw) if thread_raw else self.session_id
        local_sha = self.workspace_manager.commit_local_data_changes(
            self.agent_id,
            self.session_id,
            thread_uuid or self.session_id,
        )
        canon_tid = self._canonical_tid_key(thread_raw or self.session_id)
        if local_sha is not None:
            self._last_commit_sha_by_thread[canon_tid] = local_sha
            self._pending_commit_sha_by_thread.pop(canon_tid, None)
        effective_sha = local_sha or self._pending_commit_sha_by_thread.pop(canon_tid, None)

        try:
            _run_coro_sync(
                self._sql_saver._persist_put_sql(
                    res,
                    orig_config,
                    checkpoint,
                    new_versions,
                    git_commit_sha=effective_sha,
                )
            )
            if ext_snapshot is not None:
                ext_tid, ext_cp_id, ext_manifest = ext_snapshot
                _run_coro_sync(
                    self._persist_external_manifest_sql(ext_tid, ext_cp_id, ext_manifest)
                )
            if self.secret_versions_provider is not None:
                _run_coro_sync(self._persist_credentials_snapshot_sql())
        except Exception:
            logger.debug("Sync SQL checkpoint persist failed", exc_info=True)

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        session_dir = self.workspace_manager.get_session_workspace_path(
            self.agent_id, self.session_id
        )
        with get_repo_lock(session_dir):
            res = (
                self.inner.put(config, checkpoint, metadata, new_versions)
                if self.inner is not None
                else super().put(config, checkpoint, metadata, new_versions)
            )
        self._record_last_checkpoint_id(res, checkpoint)
        t_id = str((res.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            self._sql_saver._touch_cached_thread(t_id)
        self._persist_checkpoint_sync(res, config, checkpoint, new_versions)
        return res

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        session_dir = self.workspace_manager.get_session_workspace_path(
            self.agent_id, self.session_id
        )
        if self.inner is not None:
            res = await self.inner.aput(config, checkpoint, metadata, new_versions)
        else:
            with get_repo_lock(session_dir):
                res = super().put(config, checkpoint, metadata, new_versions)

        self._record_last_checkpoint_id(res, checkpoint)
        t_id = str((res.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            self._sql_saver._touch_cached_thread(t_id)

        ext_snapshot: tuple[UUID, str, dict[str, Any]] | None = None
        if self.session is not None and self.session.config.repositories:
            try:
                ext_snapshot = await asyncio.to_thread(
                    self._snapshot_external_repositories, res, checkpoint
                )
            except Exception:
                logger.exception(
                    "Error checkpointing external repositories for agent %s session %s",
                    self.agent_id,
                    self.session_id,
                )

        configurable = res.get("configurable", {}) if isinstance(res, dict) else {}
        thread_raw = configurable.get("thread_id")
        thread_uuid = parse_uuid(thread_raw) if thread_raw else self.session_id
        local_sha = await asyncio.to_thread(
            self.workspace_manager.commit_local_data_changes,
            self.agent_id,
            self.session_id,
            thread_uuid or self.session_id,
        )
        canon_tid = self._canonical_tid_key(thread_raw or self.session_id)
        if local_sha is not None:
            self._last_commit_sha_by_thread[canon_tid] = local_sha
            self._pending_commit_sha_by_thread.pop(canon_tid, None)
        effective_sha = local_sha or self._pending_commit_sha_by_thread.pop(canon_tid, None)

        # Hot-path: O(1) incremental SQL persist + local-only data/ commit (no Gitea push).
        try:
            await self._sql_saver._persist_put_sql(
                res,
                config,
                checkpoint,
                new_versions,
                git_commit_sha=effective_sha,
            )
            if ext_snapshot is not None:
                ext_tid, ext_cp_id, ext_manifest = ext_snapshot
                await self._persist_external_manifest_sql(ext_tid, ext_cp_id, ext_manifest)
            if self.secret_versions_provider is not None:
                await self._persist_credentials_snapshot_sql()
        except Exception:
            logger.debug("Async SQL checkpoint persist failed", exc_info=True)

        if local_sha is not None:
            try:
                from seamus.persistence.db.repository import SqlPersistenceRepository
                from seamus.persistence.outbox import (
                    enqueue_session_branch_push,
                    get_outbox_worker,
                )

                await enqueue_session_branch_push(
                    SqlPersistenceRepository(),
                    agent_id=self.agent_id,
                    session_id=self.session_id,
                    session_dir=session_dir,
                    commit_sha=local_sha,
                )
                get_outbox_worker().notify()
            except Exception:
                logger.debug("Async mid-turn outbox push enqueue failed", exc_info=True)
        return res

    def _resolve_config_thread_id(self, config: RunnableConfig) -> RunnableConfig:
        configurable = config.get("configurable")
        if not isinstance(configurable, Mapping) or not configurable.get("thread_id"):
            return config
        raw_tid = str(configurable["thread_id"])
        resolved = _resolve_thread_storage_key(self, raw_tid)
        if resolved != raw_tid and resolved in self.storage:
            return {**config, "configurable": {**configurable, "thread_id": resolved}}
        return config

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        if self.inner is not None:
            return self.inner.get_tuple(config)
        t_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if t_id and not self._sql_saver.is_thread_cached(t_id):
            try:
                self._ensure_thread_loaded_sync(t_id)
            except Exception:
                logger.debug("Lazy sync SQL checkpoint load failed", exc_info=True)
        resolved_cfg = self._resolve_config_thread_id(config) if t_id else config
        res = super().get_tuple(resolved_cfg)
        if res is not None and t_id:
            self._sql_saver._touch_cached_thread(t_id)
        return res

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        if self.inner is not None:
            return await self.inner.aget_tuple(config)
        t_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if t_id and not self._sql_saver.is_thread_cached(t_id):
            try:
                await self._ensure_thread_loaded(t_id)
            except Exception:
                logger.debug("Lazy async SQL checkpoint load failed", exc_info=True)
        resolved_cfg = self._resolve_config_thread_id(config) if t_id else config
        res = super().get_tuple(resolved_cfg)
        if res is not None and t_id:
            self._sql_saver._touch_cached_thread(t_id)
        return res

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if self.inner is not None:
            return self.inner.list(config, filter=filter, before=before, limit=limit)
        if config is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id and not self._sql_saver.is_thread_cached(t_id):
                try:
                    self._ensure_thread_loaded_sync(t_id)
                except Exception:
                    logger.debug("Lazy sync SQL checkpoint list load failed", exc_info=True)
            config = self._resolve_config_thread_id(config)
        return super().list(config, filter=filter, before=before, limit=limit)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if self.inner is not None:
            async for item in self.inner.alist(config, filter=filter, before=before, limit=limit):
                yield item
            return
        if config is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id and not self._sql_saver.is_thread_cached(t_id):
                try:
                    await self._ensure_thread_loaded(t_id)
                except Exception:
                    logger.debug("Lazy async SQL checkpoint list load failed", exc_info=True)
            config = self._resolve_config_thread_id(config)
        async for item in super().alist(config, filter=filter, before=before, limit=limit):
            yield item

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        session_dir = self.workspace_manager.get_session_workspace_path(
            self.agent_id, self.session_id
        )
        with get_repo_lock(session_dir):
            if self.inner is not None:
                self.inner.put_writes(config, writes, task_id, task_path=task_path)
            else:
                super().put_writes(config, writes, task_id, task_path=task_path)
        try:
            _run_coro_sync(self._sql_saver._persist_writes_sql(config, task_id))
        except Exception:
            logger.debug("Sync SQL checkpoint writes persist failed", exc_info=True)

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        session_dir = self.workspace_manager.get_session_workspace_path(
            self.agent_id, self.session_id
        )
        if self.inner is not None:
            await self.inner.aput_writes(config, writes, task_id, task_path=task_path)
        else:
            with get_repo_lock(session_dir):
                super().put_writes(config, writes, task_id, task_path=task_path)
        try:
            await self._sql_saver._persist_writes_sql(config, task_id)
        except Exception:
            logger.debug("Async SQL checkpoint writes persist failed", exc_info=True)
