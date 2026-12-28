"""Message assembly, bubble extraction, and pagination for Seamus conversations."""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import TYPE_CHECKING, Any, Literal

from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.harness.daemon_messages import daemon_info_from_event
from seamus.server.schemas import (
    AttemptTransitionInfoSchema,
    ChatImageAttachmentSchema,
    ChatMessageResponse,
    CommentInfoSchema,
    ConversationMapItemSchema,
    DaemonMessageInfoSchema,
    HealthEventInfoSchema,
    HiddenContentSummarySchema,
    InferenceStoppedInfoSchema,
    MessagePartSchema,
    PaginatedMessagesResponse,
    RunErrorInfoSchema,
    SubagentRunSchema,
    ThreadTransitionInfoSchema,
    ToolCallRecordSchema,
)

if TYPE_CHECKING:
    from seamus.domain.entities import Attempt, Thread

EMPTY_TURN_EXEMPT_TOOLS: frozenset[str] = frozenset(
    {
        "make_questionnaire",
        "make_form",
        "make_plan",
        "make_artifact",
        "wait_for_click",
        "plan",
        "start_executing",
        "resume_discussing",
        "enter_plan_mode",
    }
)


def _normalize_event_dict(event: Any) -> dict[str, Any] | None:
    if hasattr(event, "model_dump"):
        try:
            dumped = event.model_dump(mode="json")
            return dumped if isinstance(dumped, dict) else None
        except Exception:
            dumped = event.model_dump()
            return dumped if isinstance(dumped, dict) else None
    if isinstance(event, dict):
        return event
    return None


def _normalize_event_type(ev: Mapping[str, Any]) -> str:
    raw_type = ev.get("type") or ev.get("event")
    if raw_type is not None and hasattr(raw_type, "value"):
        raw_type = raw_type.value
    if not raw_type:
        return ""
    ev_type = str(raw_type)
    if ev_type.startswith("EventType."):
        ev_type = ev_type[len("EventType.") :]
    return ev_type


_LANE_ROUTED_TYPES: frozenset[str] = frozenset(
    {
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CHUNK",
        "TEXT_MESSAGE_END",
        "REASONING_START",
        "REASONING_MESSAGE_START",
        "REASONING_MESSAGE_CONTENT",
        "REASONING_MESSAGE_CHUNK",
        "REASONING_END",
        "REASONING_MESSAGE_END",
        "TOOL_CALL_START",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_CHUNK",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        "STEP_STARTED",
        "STEP_FINISHED",
    }
)


def _snake_or_camel(ev: Mapping[str, Any], snake: str, camel: str) -> Any:
    """Read a field that is snake_case on persisted events and camelCase on the wire."""
    raw = ev.get(snake)
    return raw if raw is not None else ev.get(camel)


def _event_lane(ev: Mapping[str, Any]) -> str | None:
    """Return the attributed subagent run id carried by an event, if any."""
    raw = _snake_or_camel(ev, "subagent_run_id", "subagentRunId")
    if raw is None:
        return None
    lane = str(raw).strip()
    return lane or None


def _find_tool_record(
    messages: Sequence[ChatMessageResponse], call_id: str
) -> ToolCallRecordSchema | None:
    """Locate a tool call record in the parent transcript or one subagent nesting level."""
    if not call_id:
        for m in reversed(messages):
            if m.toolCalls:
                return m.toolCalls[-1]
        return None
    for m in reversed(messages):
        for tc in m.toolCalls or []:
            if tc.id == call_id:
                return tc
        for p in m.parts or []:
            if p.type != "tool_call" or p.toolCall is None:
                continue
            if p.toolCall.id == call_id:
                return p.toolCall
            sub = p.toolCall.subagent
            if sub is None:
                continue
            for sp in sub.parts:
                if sp.type == "tool_call" and sp.toolCall is not None and sp.toolCall.id == call_id:
                    return sp.toolCall
    return None


def _lane_append_part(run: SubagentRunSchema, part: MessagePartSchema) -> None:
    parts = list(run.parts)
    parts.append(part)
    run.parts = parts


def _apply_lane_event(
    run: SubagentRunSchema, ev_type: str, ev: Mapping[str, Any], ev_time: str
) -> None:
    """Append a subagent-scoped event to its run parts without touching parent state."""
    msg_id = str(ev.get("message_id") or ev.get("messageId") or "")

    if ev_type == "TEXT_MESSAGE_START":
        _lane_append_part(
            run,
            MessagePartSchema(
                type="text",
                id=msg_id or f"subagent-text-{len(run.parts)}",
                content="",
                isStreaming=True,
                timestamp=ev_time,
            ),
        )
        return

    if ev_type in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK"):
        delta = str(ev.get("delta") or ev.get("content") or ev.get("text") or "")
        if not delta:
            return
        parts = list(run.parts)
        if parts and parts[-1].type == "text":
            parts[-1].content = (parts[-1].content or "") + delta
            parts[-1].timestamp = ev_time
            parts[-1].isStreaming = True
        else:
            parts.append(
                MessagePartSchema(
                    type="text",
                    id=msg_id or f"subagent-text-{len(parts)}",
                    content=delta,
                    isStreaming=True,
                    timestamp=ev_time,
                )
            )
        run.parts = parts
        return

    if ev_type == "TEXT_MESSAGE_END":
        parts = list(run.parts)
        for part in reversed(parts):
            if part.type == "text":
                part.isStreaming = False
                break
        run.parts = parts
        return

    if ev_type in ("REASONING_START", "REASONING_MESSAGE_START"):
        _lane_append_part(
            run,
            MessagePartSchema(
                type="reasoning",
                id=msg_id or f"subagent-reasoning-{len(run.parts)}",
                content="",
                isStreaming=True,
                timestamp=ev_time,
            ),
        )
        return

    if ev_type in ("REASONING_MESSAGE_CONTENT", "REASONING_MESSAGE_CHUNK"):
        delta = str(ev.get("delta") or ev.get("content") or ev.get("text") or "")
        if not delta:
            return
        parts = list(run.parts)
        if parts and parts[-1].type == "reasoning":
            parts[-1].content = (parts[-1].content or "") + delta
            parts[-1].timestamp = ev_time
            parts[-1].isStreaming = True
        else:
            parts.append(
                MessagePartSchema(
                    type="reasoning",
                    id=msg_id or f"subagent-reasoning-{len(parts)}",
                    content=delta,
                    isStreaming=True,
                    timestamp=ev_time,
                )
            )
        run.parts = parts
        return

    if ev_type in ("REASONING_END", "REASONING_MESSAGE_END"):
        parts = list(run.parts)
        for part in reversed(parts):
            if part.type == "reasoning":
                part.isStreaming = False
                break
        run.parts = parts
        return

    if ev_type == "TOOL_CALL_START":
        call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or f"call-{len(run.parts)}")
        child_record = ToolCallRecordSchema(
            id=call_id,
            name=str(ev.get("tool_call_name") or ev.get("toolCallName") or "tool"),
            status="pending",
            rawArgs="",
            args={},
            timestamp=ev_time,
            groupId=call_id,
        )
        _lane_append_part(
            run,
            MessagePartSchema(
                type="tool_call", id=call_id, toolCall=child_record, timestamp=ev_time
            ),
        )
        return

    if ev_type in ("TOOL_CALL_ARGS", "TOOL_CALL_CHUNK", "TOOL_CALL_END", "TOOL_CALL_RESULT"):
        call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or "")
        record: ToolCallRecordSchema | None = None
        for part in run.parts:
            if part.type == "tool_call" and part.toolCall is not None:
                if not call_id or part.toolCall.id == call_id:
                    record = part.toolCall
                    break
        if record is None:
            return
        if ev_type in ("TOOL_CALL_ARGS", "TOOL_CALL_CHUNK"):
            delta = str(ev.get("delta") or "")
            explicit_args = ev.get("args")
            if delta:
                record.rawArgs = (record.rawArgs or "") + delta
            if isinstance(explicit_args, Mapping):
                record.args = dict(explicit_args)
            elif record.rawArgs:
                try:
                    parsed = json.loads(record.rawArgs)
                    if isinstance(parsed, dict):
                        record.args = parsed
                except Exception:
                    pass
            if record.status == "pending":
                record.status = "wip"
        elif ev_type == "TOOL_CALL_END":
            if (not record.args or not record.args.keys()) and record.rawArgs:
                try:
                    parsed = json.loads(record.rawArgs)
                    if isinstance(parsed, dict):
                        record.args = parsed
                except Exception:
                    pass
            if record.status == "pending":
                record.status = "wip"
            record.timestamp = ev_time
        else:
            record.result = ev.get("result") or ev.get("content")
            record.status = "done"
            record.timestamp = ev_time


def extract_last_run_error(events: Sequence[Any]) -> RunErrorInfoSchema | None:
    """Return diagnostics from the latest RUN_ERROR event in an event sequence."""
    for raw_ev in reversed(events):
        ev = _normalize_event_dict(raw_ev)
        if ev is None:
            continue
        if _normalize_event_type(ev) != "RUN_ERROR":
            continue
        err_msg = str(ev.get("message") or "").strip() or "Execution encountered an error."
        err_type_raw = ev.get("error_type") or ev.get("errorType")
        err_type = str(err_type_raw).strip() if err_type_raw else None
        tb_raw = ev.get("traceback")
        tb = str(tb_raw) if tb_raw else None
        return RunErrorInfoSchema(message=err_msg, errorType=err_type, traceback=tb)
    return None


def _format_timestamp(raw: Any) -> str:
    """Format any timestamp value into an ISO8601 string."""
    if isinstance(raw, (int, float)):
        # If milliseconds (common in JS/timestamps > 1e11)
        if raw > 1e11:
            raw = raw / 1000.0
        return datetime.fromtimestamp(raw, tz=UTC).isoformat()
    if isinstance(raw, str) and raw:
        return raw
    return datetime.now(UTC).isoformat()


def _extract_content_text(content: Any) -> str:
    """Extract plain text from string or structured content-block lists."""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("text"):
                parts.append(str(item.get("text")))
        return "".join(parts)
    return ""


def aggregate_events_to_chat_messages(
    events: list[Any],
    *,
    attempts_by_id: Mapping[str, Attempt] | None = None,
) -> list[ChatMessageResponse]:
    """Aggregate a chronological stream of raw AG-UI events into structured ChatMessages.

    Handles text chunks, streaming reasoning, tool calls, results, thread/attempt transitions,
    inline RUN_ERROR diagnostics, and empty-inference-stop indicators.
    """
    messages: list[ChatMessageResponse] = []
    active_tool_batch_id: str | None = None
    run_error_count = 0
    stopped_count = 0
    run_active = False
    saw_text_since_last_non_text = False
    last_non_text_kind: Literal["tool_call", "reasoning", "none"] = "none"
    last_tool_name: str | None = None
    saw_artifact_since_last_non_text = False
    had_error_in_run = False
    current_run_id: str | None = None
    health_by_signal_id: dict[str, ChatMessageResponse] = {}
    subagent_runs: dict[str, SubagentRunSchema] = {}

    def _close_open_subagent_runs(status: Literal["done", "error"], message: str) -> None:
        for run in subagent_runs.values():
            if run.status != "wip":
                continue
            if status == "error":
                run.status = "error"
                run.error = message
                parent = _find_tool_record(messages, run.parentToolCallId or "")
                if parent is not None and parent.status in ("pending", "wip"):
                    parent.status = "error"
                    if not parent.result:
                        parent.result = "Execution interrupted or errored."
            else:
                run.status = "done"

    for event in events:
        ev = _normalize_event_dict(event)
        if ev is None:
            continue

        ev_type = _normalize_event_type(ev)
        if not ev_type:
            continue

        ev_time = _format_timestamp(ev.get("timestamp") or ev.get("created_at") or ev.get("time"))

        lane_id = _event_lane(ev)
        if lane_id and ev_type in _LANE_ROUTED_TYPES:
            lane_run = subagent_runs.get(lane_id)
            if lane_run is not None:
                _apply_lane_event(lane_run, ev_type, ev, ev_time)
            # Lane events never contribute to the parent transcript or its bookkeeping.
            continue

        if ev_type == "COMMENT":
            comment_payload = ev.get("comment")
            if isinstance(comment_payload, Mapping):
                try:
                    comment_info = CommentInfoSchema.model_validate(comment_payload)
                except Exception:
                    comment_info = None
                if comment_info is not None:
                    messages.append(
                        ChatMessageResponse(
                            id=f"comment-{comment_info.id}",
                            role="system",
                            text=comment_info.text,
                            timestamp=ev_time,
                            comment=comment_info,
                        )
                    )
            continue

        if ev_type == "RUN_STARTED":
            run_active = True
            saw_text_since_last_non_text = False
            last_non_text_kind = "none"
            last_tool_name = None
            saw_artifact_since_last_non_text = False
            had_error_in_run = False
            raw_run_id = ev.get("run_id") or ev.get("runId")
            current_run_id = str(raw_run_id) if raw_run_id else None
            subagent_runs.clear()

        elif ev_type == "THREAD_TRANSITION":
            run_active = False
            to_thread_id = str(
                ev.get("to_thread_id")
                or ev.get("toThreadId")
                or ev.get("thread_id")
                or ev.get("threadId")
                or ""
            )
            if to_thread_id:
                if messages and messages[-1].inferenceStopped is not None:
                    messages.pop()
                # Add system transition marker if not already present
                if not any(
                    m.threadTransition and m.threadTransition.threadId == to_thread_id
                    for m in messages
                ):
                    mode = ev.get("mode") or "chat"
                    phase = ev.get("phase")
                    mode_label = ev.get("mode_label") or (f"{mode}/{phase}" if phase else mode)
                    messages.append(
                        ChatMessageResponse(
                            id=f"transition-{to_thread_id}",
                            role="system",
                            text="",
                            timestamp=ev_time,
                            threadTransition=ThreadTransitionInfoSchema(
                                threadId=to_thread_id,
                                threadName=ev.get("thread_name") or ev.get("name"),
                                mode=mode,
                                phase=phase,
                                modeLabel=mode_label,
                            ),
                        )
                    )

        elif ev_type == "ATTEMPT_TRANSITION":
            run_active = False
            to_attempt_id = str(
                ev.get("to_attempt_id") or ev.get("toAttemptId") or ev.get("attempt_id") or ""
            )
            if to_attempt_id:
                if not any(
                    m.attemptTransition and m.attemptTransition.toAttemptId == to_attempt_id
                    for m in messages
                ):
                    from_attempt_id = ev.get("from_attempt_id") or ev.get("fromAttemptId")
                    from_idx_raw = ev.get("from_attempt_index")
                    if from_idx_raw is None:
                        from_idx_raw = ev.get("fromAttemptIndex")
                    to_idx_raw = ev.get("to_attempt_index")
                    if to_idx_raw is None:
                        to_idx_raw = ev.get("toAttemptIndex")
                    failure_reason = ev.get("failure_reason") or ev.get("failureReason")
                    failure_error_type = ev.get("failure_error_type") or ev.get("failureErrorType")
                    if (
                        (failure_reason is None or failure_error_type is None)
                        and from_attempt_id
                        and attempts_by_id is not None
                    ):
                        src_att = attempts_by_id.get(str(from_attempt_id))
                        if src_att is not None:
                            if failure_reason is None and src_att.failure_reason:
                                failure_reason = src_att.failure_reason
                            if failure_reason is None or failure_error_type is None:
                                for src_th in sorted(
                                    src_att.threads.values(),
                                    key=lambda t: t.created_at,
                                    reverse=True,
                                ):
                                    last_err = extract_last_run_error(src_th.events)
                                    if last_err is not None:
                                        if failure_reason is None:
                                            failure_reason = last_err.message
                                        if failure_error_type is None:
                                            failure_error_type = last_err.errorType
                                        break
                    messages.append(
                        ChatMessageResponse(
                            id=f"attempt-transition-{to_attempt_id}",
                            role="system",
                            text="",
                            timestamp=ev_time,
                            attemptTransition=AttemptTransitionInfoSchema(
                                fromAttemptId=str(from_attempt_id) if from_attempt_id else None,
                                fromAttemptIndex=(
                                    int(from_idx_raw) if from_idx_raw is not None else None
                                ),
                                toAttemptId=to_attempt_id,
                                toAttemptIndex=int(to_idx_raw) if to_idx_raw is not None else 1,
                                trigger=str(ev.get("trigger") or "retry"),
                                triggerReason=ev.get("trigger_reason") or ev.get("triggerReason"),
                                fromAttemptStatus=(
                                    ev.get("from_attempt_status") or ev.get("fromAttemptStatus")
                                ),
                                failureReason=failure_reason,
                                failureErrorType=failure_error_type,
                            ),
                        )
                    )

        elif ev_type == "USER_MESSAGE":
            active_tool_batch_id = None
            msg_id = str(ev.get("id") or f"user-{len(messages)}")
            content = ev.get("content")
            text = _extract_content_text(content)
            if not text and ev.get("text"):
                text = str(ev.get("text"))

            attachment_payload = ev.get("attachments")
            attachments = (
                [ChatImageAttachmentSchema(**item) for item in attachment_payload]
                if isinstance(attachment_payload, list)
                else []
            )
            existing_message = next((m for m in messages if m.id == msg_id), None)
            if existing_message is not None:
                existing_message.attachments = attachments
                if not existing_message.text and text:
                    existing_message.text = text
            else:
                messages.append(
                    ChatMessageResponse(
                        id=msg_id,
                        role="user",
                        text=text,
                        attachments=attachments,
                        timestamp=ev_time,
                    )
                )

        elif ev_type == "RAW":
            raw_ev = ev.get("event")
            if (
                isinstance(raw_ev, dict)
                and raw_ev.get("name") == "LangGraph"
                and raw_ev.get("event") == "on_chain_start"
            ):
                raw_data = raw_ev.get("data")
                raw_input = raw_data.get("input") if isinstance(raw_data, dict) else None
                raw_msgs = raw_input.get("messages") if isinstance(raw_input, dict) else None
                if isinstance(raw_msgs, list) and raw_msgs:
                    last_in = raw_msgs[-1]
                    if isinstance(last_in, dict) and (
                        last_in.get("type") in ("human", "user") or last_in.get("role") == "user"
                    ):
                        u_id = str(last_in.get("id") or "")
                        u_text = _extract_content_text(last_in.get("content"))
                        if not u_text and last_in.get("text"):
                            u_text = str(last_in.get("text"))
                        already_present = (bool(u_id) and any(m.id == u_id for m in messages)) or (
                            bool(messages)
                            and messages[-1].role == "user"
                            and messages[-1].text == u_text
                        )
                        if u_id and u_text and not already_present:
                            active_tool_batch_id = None
                            messages.append(
                                ChatMessageResponse(
                                    id=u_id,
                                    role="user",
                                    text=u_text,
                                    timestamp=ev_time,
                                )
                            )

        elif ev_type == "STEP_STARTED":
            active_tool_batch_id = None

        elif ev_type == "SUBAGENT_STARTED":
            run_id = _event_lane(ev)
            if not run_id:
                continue
            parent_call_id = str(ev.get("parent_tool_call_id") or ev.get("parentToolCallId") or "")
            run = SubagentRunSchema(
                subagentRunId=run_id,
                name=str(ev.get("name") or "subagent"),
                description=(str(ev["description"]) if ev.get("description") is not None else None),
                parentToolCallId=parent_call_id or None,
                parentMessageId=(
                    str(ev.get("parent_message_id") or ev.get("parentMessageId") or "") or None
                ),
            )
            subagent_runs[run_id] = run
            # A parallel lane may start before its parent's TOOL_CALL_START arrives, so the
            # parent record is created here and later updated in place.
            record = _find_tool_record(messages, parent_call_id)
            if record is None:
                record = ToolCallRecordSchema(
                    id=parent_call_id or f"task-{run_id}",
                    name=str(ev.get("tool_name") or ev.get("toolName") or "task"),
                    status="pending",
                    rawArgs="",
                    args={},
                    timestamp=ev_time,
                    groupId=active_tool_batch_id or parent_call_id or run_id,
                )
                part = MessagePartSchema(
                    type="tool_call",
                    id=record.id,
                    toolCall=record,
                    timestamp=ev_time,
                )
                if messages and messages[-1].role == "assistant":
                    last = messages[-1]
                    tcs = list(last.toolCalls or [])
                    tcs.append(record)
                    last.toolCalls = tcs
                    parts = list(last.parts or [])
                    parts.append(part)
                    last.parts = parts
                    last.isReasoning = False
                else:
                    messages.append(
                        ChatMessageResponse(
                            id=f"asst-{len(messages)}",
                            role="assistant",
                            text="",
                            timestamp=ev_time,
                            toolCalls=[record],
                            parts=[part],
                        )
                    )
            record.subagent = run

        elif ev_type in ("SUBAGENT_FINISHED", "SUBAGENT_ERROR"):
            run_id = _event_lane(ev)
            finished_run = subagent_runs.get(run_id) if run_id else None
            if finished_run is not None:
                if ev_type == "SUBAGENT_ERROR":
                    finished_run.status = "error"
                    finished_run.error = (
                        str(ev.get("message") or "").strip() or "Subagent run failed."
                    )
                else:
                    finished_run.status = "done"
                    result = ev.get("result")
                    finished_run.result = str(result) if result is not None else None
                # Lane text must not keep streaming once its run has terminated.
                parts = list(finished_run.parts)
                for part in reversed(parts):
                    if part.type == "text":
                        part.isStreaming = False
                        break
                finished_run.parts = parts

        elif ev_type == "TEXT_MESSAGE_START":
            daemon_info = daemon_info_from_event(ev)
            if daemon_info is not None:
                msg_id = str(ev.get("message_id") or ev.get("messageId") or f"msg-{len(messages)}")
                if not any(m.id == msg_id for m in messages):
                    messages.append(
                        ChatMessageResponse(
                            id=msg_id,
                            role="system",
                            text="",
                            daemon=DaemonMessageInfoSchema(**daemon_info),
                            timestamp=ev_time,
                        )
                    )
                continue
            active_tool_batch_id = None
            msg_id = str(ev.get("message_id") or ev.get("messageId") or f"msg-{len(messages)}")
            ev_role = ev.get("role")
            if ev_role is not None and hasattr(ev_role, "value"):
                ev_role = ev_role.value
            role: Literal["user", "assistant"] = (
                "user" if str(ev_role).lower().endswith("user") else "assistant"
            )

            if role == "assistant" and messages and messages[-1].role == "assistant":
                last = messages[-1]
                existing_parts = list(last.parts or [])
                text_part = MessagePartSchema(
                    type="text",
                    id=msg_id,
                    content="",
                    timestamp=ev_time,
                )
                existing_parts.append(text_part)
                last.parts = existing_parts
                last.isReasoning = False
            else:
                initial_parts: list[MessagePartSchema] | None = (
                    [MessagePartSchema(type="text", id=msg_id, content="", timestamp=ev_time)]
                    if role == "assistant"
                    else None
                )
                messages.append(
                    ChatMessageResponse(
                        id=msg_id,
                        role=role,
                        text="",
                        parts=initial_parts,
                        timestamp=ev_time,
                    )
                )

        elif ev_type in ("TEXT_MESSAGE_CHUNK", "TEXT_MESSAGE_CONTENT"):
            msg_id = str(ev.get("message_id") or ev.get("messageId") or "")
            delta = str(ev.get("delta") or ev.get("content") or ev.get("text") or "")
            daemon_info = daemon_info_from_event(ev)
            if daemon_info is not None:
                if not delta:
                    continue
                daemon_target = next((m for m in messages if msg_id and m.id == msg_id), None)
                if daemon_target is None:
                    if not msg_id:
                        continue
                    daemon_target = ChatMessageResponse(
                        id=msg_id,
                        role="system",
                        text="",
                        daemon=DaemonMessageInfoSchema(**daemon_info),
                        timestamp=ev_time,
                    )
                    messages.append(daemon_target)
                daemon_target.text = (daemon_target.text or "") + delta
                continue
            active_tool_batch_id = None
            if not delta:
                continue

            target: ChatMessageResponse | None = None
            if msg_id:
                for m in messages:
                    if m.id == msg_id:
                        target = m
                        break

            if target is None and messages and messages[-1].role == "assistant":
                target = messages[-1]

            if target is not None:
                if target.role == "assistant" and delta.strip():
                    saw_text_since_last_non_text = True
                target.text = (target.text or "") + delta
                target.isReasoning = False
                parts = list(target.parts or [])
                if parts and parts[-1].type == "text":
                    parts[-1].content = (parts[-1].content or "") + delta
                    parts[-1].timestamp = ev_time
                else:
                    parts.append(
                        MessagePartSchema(
                            type="text",
                            id=msg_id or f"text-{len(parts)}",
                            content=delta,
                            timestamp=ev_time,
                        )
                    )
                target.parts = parts
            else:
                if delta.strip():
                    saw_text_since_last_non_text = True
                new_id = msg_id or f"asst-{len(messages)}"
                messages.append(
                    ChatMessageResponse(
                        id=new_id,
                        role="assistant",
                        text=delta,
                        parts=[
                            MessagePartSchema(
                                type="text", id=new_id, content=delta, timestamp=ev_time
                            )
                        ],
                        timestamp=ev_time,
                    )
                )

        elif ev_type in ("REASONING_START", "REASONING_MESSAGE_START"):
            active_tool_batch_id = None
            reasoning_id = str(
                ev.get("message_id") or ev.get("messageId") or f"reasoning-{len(messages)}"
            )
            part = MessagePartSchema(
                type="reasoning",
                id=reasoning_id,
                content="",
                isStreaming=False,
                timestamp=ev_time,
            )

            if messages and messages[-1].role == "assistant":
                last = messages[-1]
                parts = list(last.parts or [])
                parts.append(part)
                last.parts = parts
                last.isReasoning = True
            else:
                new_id = f"asst-{len(messages)}"
                messages.append(
                    ChatMessageResponse(
                        id=new_id,
                        role="assistant",
                        text="",
                        reasoning="",
                        isReasoning=True,
                        parts=[part],
                        timestamp=ev_time,
                    )
                )

        elif ev_type in ("REASONING_MESSAGE_CONTENT", "REASONING_MESSAGE_CHUNK"):
            active_tool_batch_id = None
            reasoning_id = str(ev.get("message_id") or ev.get("messageId") or "")
            delta = str(ev.get("delta") or ev.get("content") or ev.get("text") or "")
            if not delta:
                continue
            if delta.strip():
                saw_text_since_last_non_text = False
                if last_non_text_kind != "tool_call":
                    last_non_text_kind = "reasoning"

            target = messages[-1] if (messages and messages[-1].role == "assistant") else None
            if target is not None:
                target.reasoning = (target.reasoning or "") + delta
                parts = list(target.parts or [])
                if parts and parts[-1].type == "reasoning":
                    parts[-1].content = (parts[-1].content or "") + delta
                    parts[-1].timestamp = ev_time
                else:
                    parts.append(
                        MessagePartSchema(
                            type="reasoning",
                            id=reasoning_id or f"reasoning-{len(parts)}",
                            content=delta,
                            timestamp=ev_time,
                        )
                    )
                target.parts = parts
            else:
                new_id = f"asst-{len(messages)}"
                r_id = reasoning_id or f"reasoning-{new_id}"
                messages.append(
                    ChatMessageResponse(
                        id=new_id,
                        role="assistant",
                        text="",
                        reasoning=delta,
                        isReasoning=True,
                        parts=[
                            MessagePartSchema(
                                type="reasoning", id=r_id, content=delta, timestamp=ev_time
                            )
                        ],
                        timestamp=ev_time,
                    )
                )

        elif ev_type in ("REASONING_END", "REASONING_MESSAGE_END"):
            if messages and messages[-1].role == "assistant":
                messages[-1].isReasoning = False

        elif ev_type == "TOOL_CALL_START":
            call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or f"call-{len(messages)}")
            call_name = str(ev.get("tool_call_name") or ev.get("toolCallName") or "tool")
            saw_text_since_last_non_text = False
            last_non_text_kind = "tool_call"
            last_tool_name = call_name
            saw_artifact_since_last_non_text = False
            pre_created = _find_tool_record(messages, call_id)
            if pre_created is not None:
                # Pre-created by SUBAGENT_STARTED: fill in the real name, keep group/position.
                pre_created.name = call_name
                pre_created.timestamp = pre_created.timestamp or ev_time
                for p in (messages[-1].parts or []) if messages else []:
                    if p.type == "tool_call" and p.toolCall is pre_created:
                        p.timestamp = p.timestamp or ev_time
                continue
            if active_tool_batch_id is None:
                active_tool_batch_id = call_id
            tool_record = ToolCallRecordSchema(
                id=call_id,
                name=call_name,
                status="pending",
                rawArgs="",
                args={},
                timestamp=ev_time,
                groupId=active_tool_batch_id,
            )
            part = MessagePartSchema(
                type="tool_call",
                id=call_id,
                toolCall=tool_record,
                timestamp=ev_time,
            )

            if messages and messages[-1].role == "assistant":
                last = messages[-1]
                tcs = list(last.toolCalls or [])
                tcs.append(tool_record)
                last.toolCalls = tcs
                parts = list(last.parts or [])
                parts.append(part)
                last.parts = parts
                last.isReasoning = False
            else:
                asst_id = f"asst-{len(messages)}"
                messages.append(
                    ChatMessageResponse(
                        id=asst_id,
                        role="assistant",
                        text="",
                        toolCalls=[tool_record],
                        parts=[part],
                        timestamp=ev_time,
                    )
                )

        elif ev_type in ("TOOL_CALL_ARGS", "TOOL_CALL_CHUNK"):
            call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or "")
            delta = str(ev.get("delta") or "")
            explicit_args = ev.get("args")

            tc = _find_tool_record(messages, call_id)
            if tc is not None:
                if delta:
                    tc.rawArgs = (tc.rawArgs or "") + delta
                if isinstance(explicit_args, dict):
                    tc.args = explicit_args
                elif tc.rawArgs:
                    try:
                        tc.args = json.loads(tc.rawArgs)
                    except Exception:
                        pass
                tc.status = "wip" if tc.status != "done" else "done"

        elif ev_type == "TOOL_CALL_END":
            call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or "")
            tc = _find_tool_record(messages, call_id)
            if tc is not None:
                if (not tc.args or not tc.args.keys()) and tc.rawArgs:
                    try:
                        tc.args = json.loads(tc.rawArgs)
                    except Exception:
                        pass
                tc.status = "done" if tc.status == "done" else "wip"
                tc.timestamp = ev_time

        elif ev_type == "TOOL_CALL_RESULT":
            active_tool_batch_id = None
            saw_text_since_last_non_text = False
            last_non_text_kind = "tool_call"
            call_id = str(ev.get("tool_call_id") or ev.get("toolCallId") or "")
            result = ev.get("result") or ev.get("content")
            tc = _find_tool_record(messages, call_id)
            if tc is not None:
                tc.result = result
                tc.status = "done"
                tc.timestamp = ev_time

        elif ev_type == "SUBAGENT_STARTED":
            run_key = str(
                ev.get("subagent_run_id") or ev.get("subagentRunId") or f"subagent-{len(messages)}"
            )
            parent_call_raw = ev.get("parent_tool_call_id") or ev.get("parentToolCallId")
            started_parent_call_id: str | None = str(parent_call_raw) if parent_call_raw else None
            parent_message_raw = ev.get("parent_message_id") or ev.get("parentMessageId")
            parent_message_id: str | None = str(parent_message_raw) if parent_message_raw else None
            started_run = SubagentRunSchema(
                subagentRunId=run_key,
                name=str(ev.get("name") or "subagent"),
                description=(
                    str(ev.get("description")) if ev.get("description") is not None else None
                ),
                parentToolCallId=started_parent_call_id,
                parentMessageId=parent_message_id,
                status="wip",
            )
            subagent_runs[run_key] = started_run
            parent_record = _find_tool_record(messages, started_parent_call_id or "")
            if parent_record is None and started_parent_call_id:
                # Parallel lanes may surface SUBAGENT_STARTED before its parent TOOL_CALL_START;
                # pre-create the record and let the real TOOL_CALL_START update it in place.
                parent_record = ToolCallRecordSchema(
                    id=started_parent_call_id,
                    name="task",
                    status="pending",
                    rawArgs="",
                    args={},
                    timestamp=ev_time,
                    groupId=active_tool_batch_id or parent_call_id,
                )
                if not (messages and messages[-1].role == "assistant"):
                    messages.append(
                        ChatMessageResponse(
                            id=f"asst-{len(messages)}",
                            role="assistant",
                            text="",
                            timestamp=ev_time,
                        )
                    )
                last = messages[-1]
                tcs = list(last.toolCalls or [])
                tcs.append(parent_record)
                last.toolCalls = tcs
                parts = list(last.parts or [])
                parts.append(
                    MessagePartSchema(
                        type="tool_call",
                        id=started_parent_call_id,
                        toolCall=parent_record,
                        timestamp=ev_time,
                    )
                )
                last.parts = parts
            if parent_record is not None:
                parent_record.subagent = started_run

        elif ev_type in ("SUBAGENT_FINISHED", "SUBAGENT_ERROR"):
            terminal_key = str(ev.get("subagent_run_id") or ev.get("subagentRunId") or "")
            terminal_run = subagent_runs.get(terminal_key)
            if terminal_run is not None:
                if ev_type == "SUBAGENT_FINISHED":
                    terminal_run.status = "done"
                    finished = ev.get("result")
                    terminal_run.result = str(finished) if finished is not None else None
                else:
                    terminal_run.status = "error"
                    terminal_run.error = (
                        str(ev.get("message") or "").strip() or "Subagent run encountered an error."
                    )
                for part in terminal_run.parts:
                    if part.type == "text":
                        part.isStreaming = False

        elif ev_type in ("ARTIFACT_CREATED", "ARTIFACT_UPDATED"):
            saw_artifact_since_last_non_text = True
            art_id = str(ev.get("artifact_id") or ev.get("artifactId") or ev.get("name") or "")
            target_asst: ChatMessageResponse | None = None
            for m in reversed(messages):
                if m.role == "assistant":
                    target_asst = m
                    break
                if m.role == "user" or m.threadTransition or m.attemptTransition:
                    break
            if art_id and target_asst is not None:
                art_dict = {"uuid": art_id, "name": art_id, "kind": ev.get("kind") or "artifacts"}
                art_part = MessagePartSchema(
                    type="artifact",
                    id=f"artifact-{art_id}",
                    artifact=art_dict,
                    timestamp=ev_time,
                )
                parts = list(target_asst.parts or [])
                if not any(p.id == f"artifact-{art_id}" for p in parts):
                    parts.append(art_part)
                    target_asst.parts = parts

        elif ev_type == "RUN_ERROR":
            active_tool_batch_id = None
            had_error_in_run = True
            run_active = False
            if messages and messages[-1].role == "assistant":
                last = messages[-1]
                last.isReasoning = False
                if last.toolCalls:
                    for tc in last.toolCalls:
                        if tc.status in ("pending", "wip"):
                            tc.status = "error"
                            if not tc.result:
                                tc.result = "Execution interrupted or errored."
                if last.parts:
                    for p in last.parts:
                        if p.type == "reasoning" and p.isStreaming:
                            p.isStreaming = False
                        elif (
                            p.type == "tool_call"
                            and p.toolCall
                            and p.toolCall.status
                            in (
                                "pending",
                                "wip",
                            )
                        ):
                            p.toolCall.status = "error"
                            if not p.toolCall.result:
                                p.toolCall.result = "Execution interrupted or errored."
            err_msg = str(ev.get("message") or "").strip() or "Execution encountered an error."
            _close_open_subagent_runs("error", err_msg)
            err_type_raw = ev.get("error_type") or ev.get("errorType")
            err_type = str(err_type_raw).strip() if err_type_raw else None
            err_tb_raw = ev.get("traceback")
            err_tb = str(err_tb_raw) if err_tb_raw else None
            err_id = str(ev.get("id") or f"run-error-{run_error_count}")
            run_error_count += 1
            messages.append(
                ChatMessageResponse(
                    id=err_id,
                    role="system",
                    text="",
                    timestamp=ev_time,
                    runError=RunErrorInfoSchema(
                        message=err_msg,
                        errorType=err_type,
                        traceback=err_tb,
                    ),
                )
            )

        elif ev_type == "RUN_FINISHED":
            _close_open_subagent_runs("done", "")
            if (
                run_active
                and not had_error_in_run
                and not saw_text_since_last_non_text
                and not saw_artifact_since_last_non_text
                and (last_tool_name not in EMPTY_TURN_EXEMPT_TOOLS)
            ):
                stop_id = (
                    f"inference-stopped-{current_run_id}"
                    if current_run_id
                    else f"inference-stopped-{stopped_count}"
                )
                stopped_count += 1
                messages.append(
                    ChatMessageResponse(
                        id=stop_id,
                        role="system",
                        text="",
                        timestamp=ev_time,
                        inferenceStopped=InferenceStoppedInfoSchema(
                            reason="empty_response",
                            lastPartKind=last_non_text_kind,
                            runId=current_run_id,
                        ),
                    )
                )
            run_active = False

        elif ev_type == "HEALTH_SIGNAL":
            signal_id = str(
                ev.get("signal_id") or ev.get("signalId") or ev.get("id") or f"sig-{len(messages)}"
            )
            ev_id = str(ev.get("id") or f"health-{signal_id}")
            raw_sev = str(ev.get("severity") or "warning").lower()
            sev: Literal["info", "warning", "critical"] = (
                "critical"
                if raw_sev == "critical"
                else ("info" if raw_sev == "info" else "warning")
            )
            raw_score = ev.get("score")
            raw_evidence = ev.get("evidence")
            health_info = HealthEventInfoSchema(
                eventId=ev_id,
                signalId=signal_id,
                family=str(ev.get("family") or "model_loop"),
                signalKind=str(ev.get("kind") or "unknown"),
                severity=sev,
                signalSummary=str(ev.get("summary") or "Session health signal triggered."),
                evidence=dict(raw_evidence) if isinstance(raw_evidence, Mapping) else {},
                score=int(raw_score) if isinstance(raw_score, (int, float)) else None,
                mode=str(ev.get("mode")) if ev.get("mode") is not None else None,
            )
            msg = ChatMessageResponse(
                id=ev_id,
                role="system",
                text="",
                timestamp=ev_time,
                healthEvent=health_info,
            )
            health_by_signal_id[signal_id] = msg
            messages.append(msg)

        elif ev_type == "HEALTH_INTERVENTION":
            signal_id = str(ev.get("signal_id") or ev.get("signalId") or "")
            interv_id = str(ev.get("intervention_id") or ev.get("id") or f"int-{len(messages)}")
            responder = str(ev.get("responder")) if ev.get("responder") is not None else None
            int_status = str(ev.get("status")) if ev.get("status") is not None else None
            fix_summary = str(ev.get("summary")) if ev.get("summary") is not None else None
            raw_details = ev.get("details")
            fix_details = dict(raw_details) if isinstance(raw_details, Mapping) else {}
            raw_score = ev.get("score")
            score_val = int(raw_score) if isinstance(raw_score, (int, float)) else None
            mode_val = str(ev.get("mode")) if ev.get("mode") is not None else None

            existing = health_by_signal_id.get(signal_id) if signal_id else None
            if existing is not None and existing.healthEvent is not None:
                merged_details = {**existing.healthEvent.fixDetails, **fix_details}
                existing.healthEvent = existing.healthEvent.model_copy(
                    update={
                        "responder": responder or existing.healthEvent.responder,
                        "interventionStatus": int_status or existing.healthEvent.interventionStatus,
                        "fixSummary": fix_summary or existing.healthEvent.fixSummary,
                        "fixDetails": merged_details,
                        "score": score_val if score_val is not None else existing.healthEvent.score,
                        "mode": mode_val or existing.healthEvent.mode,
                    }
                )
                existing.timestamp = ev_time
            else:
                ev_id = str(ev.get("id") or f"health-int-{interv_id}")
                msg = ChatMessageResponse(
                    id=ev_id,
                    role="system",
                    text="",
                    timestamp=ev_time,
                    healthEvent=HealthEventInfoSchema(
                        eventId=ev_id,
                        signalId=signal_id or interv_id,
                        family="infra_transient",
                        signalKind="intervention",
                        severity="info",
                        signalSummary=fix_summary or "Health intervention recorded.",
                        responder=responder,
                        interventionStatus=int_status,
                        fixSummary=fix_summary,
                        fixDetails=fix_details,
                        score=score_val,
                        mode=mode_val,
                    ),
                )
                if signal_id:
                    health_by_signal_id[signal_id] = msg
                messages.append(msg)

    return messages


def _extract_typed_bubbles(
    messages: list[ChatMessageResponse],
) -> list[tuple[str, int, str]]:
    """Extract ordered (bubble_id, message_index, bubble_kind) tuples for visual UI bubbles."""
    bubbles: list[tuple[str, int, str]] = []
    for m_idx, msg in enumerate(messages):
        if msg.comment:
            bubbles.append((msg.id, m_idx, "comment"))
            continue
        if msg.threadTransition or msg.attemptTransition:
            bubbles.append((msg.id, m_idx, "transition"))
            continue
        if msg.runError:
            bubbles.append((msg.id, m_idx, "error"))
            continue
        if msg.inferenceStopped:
            bubbles.append((msg.id, m_idx, "inference_stopped"))
            continue
        if msg.healthEvent:
            bubbles.append((msg.id, m_idx, "health"))
            continue
        if msg.daemon:
            bubbles.append((msg.id, m_idx, "daemon"))
            continue
        if msg.role == "user":
            bubbles.append((msg.id, m_idx, "user"))
            continue
        if msg.role == "assistant":
            if msg.parts and len(msg.parts) > 0:
                for part in msg.parts:
                    if part.type == "tool_call":
                        bubbles.append((part.id, m_idx, "tool_call"))
                    elif part.type == "artifact":
                        bubbles.append((part.id, m_idx, "artifact"))
                    elif part.type == "reasoning" and part.content and part.content.strip():
                        bubbles.append((part.id, m_idx, "reasoning"))
                    elif part.type == "text" and part.content and part.content.strip():
                        bubbles.append((part.id, m_idx, "text"))
            else:
                if msg.reasoning and msg.reasoning.strip():
                    bubbles.append((f"{msg.id}-reasoning", m_idx, "reasoning"))
                if msg.toolCalls:
                    for tc in msg.toolCalls:
                        bubbles.append((tc.id, m_idx, "tool_call"))
                if msg.text and msg.text.strip():
                    bubbles.append((f"{msg.id}-text", m_idx, "text"))
    return bubbles


def _is_bubble_included(
    kind: str,
    *,
    include_reasoning: bool,
    include_tool_calls: bool,
    include_health: bool = True,
    include_daemons: bool = True,
) -> bool:
    if kind == "reasoning" and not include_reasoning:
        return False
    if kind == "tool_call" and not include_tool_calls:
        return False
    if kind == "health" and not include_health:
        return False
    if kind == "daemon" and not include_daemons:
        return False
    return True


def _compute_hidden_before_map(
    messages: list[ChatMessageResponse],
    *,
    include_reasoning: bool,
    include_tool_calls: bool,
) -> tuple[dict[str, HiddenContentSummarySchema], HiddenContentSummarySchema]:
    """Compute per-gap hidden-content summaries keyed by closing text-bubble id.

    A gap is the stretch of hidden items between two *visible text anchors* —
    user messages, assistant text parts, legacy assistant text, or boundary
    bubbles (transitions, run errors, inference-stopped, synthetic messages),
    which reset the gap. Counts fold across message boundaries so a separator
    between any two consecutive visible text bubbles reports exactly what is
    hidden between them.
    """
    hidden_before: dict[str, HiddenContentSummarySchema] = {}
    pending_reasoning = 0
    pending_tools = 0
    pending_pixels: list[Literal["reasoning", "tool"]] = []

    def flush(target: str) -> None:
        nonlocal pending_reasoning, pending_tools, pending_pixels
        hidden_before[target] = HiddenContentSummarySchema(
            reasoningCount=pending_reasoning,
            toolCallCount=pending_tools,
            pixelKinds=list(pending_pixels),
        )
        pending_reasoning = 0
        pending_tools = 0
        pending_pixels = []

    for msg in messages:
        if msg.comment is not None:
            pending_reasoning = 0
            pending_tools = 0
            pending_pixels = []
            continue
        if msg.threadTransition or msg.attemptTransition or msg.runError or msg.inferenceStopped:
            pending_reasoning = 0
            pending_tools = 0
            pending_pixels = []
            continue
        if msg.text.startswith(SYNTHETIC_MESSAGE_INDICATOR) or msg.text.startswith(
            SUPERVISORY_MESSAGE_INDICATOR
        ):
            pending_reasoning = 0
            pending_tools = 0
            pending_pixels = []
            continue
        if msg.daemon is not None:
            # A daemon answer is its own visible content boundary, exactly like a
            # synthetic or supervisory card.
            pending_reasoning = 0
            pending_tools = 0
            pending_pixels = []
            continue
        if msg.role == "user":
            flush(msg.id)
            continue
        if msg.role != "assistant":
            continue

        if msg.parts:
            for part in msg.parts:
                if part.type == "text" and part.content and part.content.strip():
                    flush(part.id)
                    continue
                if not include_reasoning and part.type == "reasoning":
                    if part.content and part.content.strip():
                        pending_reasoning += 1
                        pending_pixels.append("reasoning")
                elif not include_tool_calls and part.type == "tool_call":
                    pending_tools += 1
                    pending_pixels.append("tool")
        else:
            if msg.reasoning and msg.reasoning.strip() and not include_reasoning:
                pending_reasoning += 1
                pending_pixels.append("reasoning")
            if msg.toolCalls and not include_tool_calls:
                pending_tools += len(msg.toolCalls)
                pending_pixels.extend("tool" for _ in msg.toolCalls)
            if msg.text and msg.text.strip():
                flush(f"{msg.id}-text")

    trailing = HiddenContentSummarySchema(
        reasoningCount=pending_reasoning,
        toolCallCount=pending_tools,
        pixelKinds=list(pending_pixels),
    )
    return hidden_before, trailing


def extract_bubbles_from_messages(
    messages: list[ChatMessageResponse],
    *,
    include_reasoning: bool = True,
    include_tool_calls: bool = True,
    include_health: bool = True,
    include_daemons: bool = True,
) -> list[tuple[str, int]]:
    """Extract ordered (bubble_id, message_index) tuples representing visual UI bubbles.

    Matches frontend bubble semantics:
    - Thread transitions: 1 boundary bubble
    - User message: 1 bubble
    - Assistant message: 1 bubble per reasoning block, tool call, artifact, or text part.
    """
    return [
        (b_id, m_idx)
        for b_id, m_idx, kind in _extract_typed_bubbles(messages)
        if _is_bubble_included(
            kind,
            include_reasoning=include_reasoning,
            include_tool_calls=include_tool_calls,
            include_health=include_health,
            include_daemons=include_daemons,
        )
    ]


def extract_typed_bubbles(
    messages: list[ChatMessageResponse],
) -> list[tuple[str, int, str]]:
    """Public wrapper over the ordered (bubble_id, message_index, bubble_kind) extraction."""
    return _extract_typed_bubbles(messages)


def compute_hidden_before_map(
    messages: list[ChatMessageResponse],
    *,
    include_reasoning: bool,
    include_tool_calls: bool,
) -> tuple[dict[str, HiddenContentSummarySchema], HiddenContentSummarySchema]:
    """Public wrapper over per-gap hidden-content accounting (UI ``buildHiddenLabel`` semantics)."""
    return _compute_hidden_before_map(
        messages, include_reasoning=include_reasoning, include_tool_calls=include_tool_calls
    )


def paginate_chat_messages(
    messages: list[ChatMessageResponse],
    limit: int = 50,
    before_id: str | None = None,
    after_id: str | None = None,
    around_id: str | None = None,
    tail: bool = False,
    include_reasoning: bool = True,
    include_tool_calls: bool = True,
    include_health: bool = True,
    include_daemons: bool = True,
    focus_only: bool = False,
) -> PaginatedMessagesResponse:
    """Slice chat messages based on bubble count, visibility filters, and cursor boundaries."""
    typed_bubbles = _extract_typed_bubbles(messages)
    if focus_only:
        hidden_prefixes = (SYNTHETIC_MESSAGE_INDICATOR, SUPERVISORY_MESSAGE_INDICATOR)
        focus_bubbles: list[tuple[str, int, str]] = []
        for bubble_id, message_index, kind in typed_bubbles:
            message = messages[message_index]
            if kind == "transition" and message.threadTransition is not None:
                focus_bubbles.append((bubble_id, message_index, kind))
                continue
            message_text = message.text or ""
            if (
                kind not in {"user", "text", "artifact"}
                or message.role not in {"user", "assistant"}
                or message_text.startswith(hidden_prefixes)
                or (
                    message.role == "assistant"
                    and message.parts
                    and any(
                        part.type == "text" and (part.content or "").startswith(hidden_prefixes)
                        for part in message.parts
                    )
                )
            ):
                continue
            if kind == "user" and not message_text.strip():
                continue
            if kind == "text":
                content = next(
                    (
                        part.content or ""
                        for part in (message.parts or [])
                        if part.id == bubble_id and part.type == "text"
                    ),
                    message.text or "",
                )
                if not content.strip():
                    continue
            focus_bubbles.append((bubble_id, message_index, kind))
        typed_bubbles = focus_bubbles
    filtered_bubbles: list[tuple[str, int]] = []
    prefix_included_count: list[int] = []
    included_so_far = 0
    for b_id, m_idx, kind in typed_bubbles:
        prefix_included_count.append(included_so_far)
        if _is_bubble_included(
            kind,
            include_reasoning=include_reasoning,
            include_tool_calls=include_tool_calls,
            include_health=include_health,
            include_daemons=include_daemons,
        ):
            filtered_bubbles.append((b_id, m_idx))
            included_so_far += 1

    total_bubbles = len(filtered_bubbles)

    if total_bubbles == 0:
        return PaginatedMessagesResponse(
            messages=[],
            total_bubbles=0,
            has_more_before=False,
            has_more_after=False,
            oldest_bubble_id=None,
            newest_bubble_id=None,
            trailingHidden=HiddenContentSummarySchema(
                reasoningCount=0, toolCallCount=0, pixelKinds=[]
            ),
        )

    start_idx = 0
    end_idx = total_bubbles

    if before_id:
        full_idx = next(
            (i for i, (b_id, _, _) in enumerate(typed_bubbles) if b_id == before_id),
            None,
        )
        if full_idx is not None:
            end_idx = prefix_included_count[full_idx]
            start_idx = max(0, end_idx - limit)
        else:
            # Cursor not found: return from the beginning so historical messages are reachable
            start_idx = 0
            end_idx = min(total_bubbles, limit)
    elif after_id:
        full_idx = next(
            (i for i, (b_id, _, _) in enumerate(typed_bubbles) if b_id == after_id),
            None,
        )
        if full_idx is not None:
            cur_included = _is_bubble_included(
                typed_bubbles[full_idx][2],
                include_reasoning=include_reasoning,
                include_tool_calls=include_tool_calls,
                include_health=include_health,
                include_daemons=include_daemons,
            )
            start_idx = prefix_included_count[full_idx] + (1 if cur_included else 0)
            end_idx = min(total_bubbles, start_idx + limit)
        else:
            start_idx = max(0, total_bubbles - limit)
            end_idx = total_bubbles
    elif around_id:
        full_idx = next(
            (i for i, (b_id, _, _) in enumerate(typed_bubbles) if b_id == around_id),
            None,
        )
        if full_idx is not None:
            center_idx = min(total_bubbles - 1, prefix_included_count[full_idx])
            half = limit // 2
            start_idx = max(0, center_idx - half)
            end_idx = min(total_bubbles, start_idx + limit)
            start_idx = max(0, end_idx - limit)
        else:
            start_idx = max(0, total_bubbles - limit)
            end_idx = total_bubbles
    elif tail or before_id is None:
        # Default: tail N bubbles
        start_idx = max(0, total_bubbles - limit)
        end_idx = total_bubbles

    sliced_bubbles = filtered_bubbles[start_idx:end_idx]
    if not sliced_bubbles:
        return PaginatedMessagesResponse(
            messages=[],
            total_bubbles=total_bubbles,
            has_more_before=start_idx > 0,
            has_more_after=end_idx < total_bubbles,
            oldest_bubble_id=None,
            newest_bubble_id=None,
            trailingHidden=HiddenContentSummarySchema(
                reasoningCount=0, toolCallCount=0, pixelKinds=[]
            ),
        )

    # Determine unique message indices covering the sliced bubbles in order
    msg_indices = sorted({m_idx for _, m_idx in sliced_bubbles})
    sliced_bubble_keys = {b_id for b_id, _ in sliced_bubbles}
    result_messages: list[ChatMessageResponse] = []

    hidden_before, trailing_hidden = _compute_hidden_before_map(
        messages,
        include_reasoning=include_reasoning,
        include_tool_calls=include_tool_calls,
    )
    if include_reasoning and include_tool_calls:
        # Nothing can be hidden: no gap summaries are meaningful.
        hidden_before = {}
        trailing: HiddenContentSummarySchema | None = None
    else:
        trailing = trailing_hidden

    for m_idx in msg_indices:
        msg = messages[m_idx]
        if (
            msg.threadTransition
            or msg.attemptTransition
            or msg.runError
            or msg.inferenceStopped
            or msg.healthEvent
        ):
            if msg.id in sliced_bubble_keys:
                result_messages.append(msg)
            continue

        if msg.daemon is not None or msg.comment is not None:
            if msg.id in sliced_bubble_keys:
                result_messages.append(
                    msg.model_copy(update={"hiddenBefore": hidden_before or None})
                )
            continue

        if msg.role == "user":
            if msg.id in sliced_bubble_keys:
                result_messages.append(
                    msg.model_copy(update={"hiddenBefore": hidden_before or None})
                )
            continue

        # Assistant or system message with parts
        if msg.parts:
            visible_parts = [p for p in msg.parts if p.id in sliced_bubble_keys]
            if visible_parts:
                visible_calls: list[ToolCallRecordSchema] | None = None
                if msg.toolCalls and include_tool_calls:
                    visible_call_ids = {
                        p.toolCall.id for p in visible_parts if p.type == "tool_call" and p.toolCall
                    }
                    visible_calls = [
                        tc
                        for tc in msg.toolCalls
                        if tc.id in visible_call_ids or tc.id in sliced_bubble_keys
                    ]
                visible_text = "".join(
                    p.content for p in visible_parts if p.type == "text" and p.content
                )
                visible_reasoning_parts = [
                    p.content for p in visible_parts if p.type == "reasoning" and p.content
                ]
                visible_reasoning = (
                    "".join(visible_reasoning_parts) if visible_reasoning_parts else None
                )
                msg_copy = msg.model_copy(
                    update={
                        "parts": visible_parts,
                        "toolCalls": visible_calls,
                        "text": visible_text,
                        "reasoning": visible_reasoning,
                        "isReasoning": bool(msg.isReasoning and include_reasoning),
                        "hiddenBefore": hidden_before or None,
                    }
                )
                result_messages.append(msg_copy)
        else:
            has_reasoning = f"{msg.id}-reasoning" in sliced_bubble_keys
            has_text = f"{msg.id}-text" in sliced_bubble_keys
            visible_calls = (
                [tc for tc in msg.toolCalls if tc.id in sliced_bubble_keys]
                if msg.toolCalls and include_tool_calls
                else None
            )
            if visible_calls == []:
                visible_calls = None
            if has_reasoning or has_text or visible_calls or msg.id in sliced_bubble_keys:
                result_messages.append(
                    msg.model_copy(
                        update={
                            "reasoning": msg.reasoning if has_reasoning else None,
                            "isReasoning": bool(msg.isReasoning and has_reasoning),
                            "toolCalls": visible_calls,
                            "text": msg.text if has_text or msg.id in sliced_bubble_keys else "",
                            "hiddenBefore": hidden_before or None,
                        }
                    )
                )

    if end_idx < total_bubbles:
        trailing = HiddenContentSummarySchema(reasoningCount=0, toolCallCount=0, pixelKinds=[])

    return PaginatedMessagesResponse(
        messages=result_messages,
        total_bubbles=total_bubbles,
        has_more_before=start_idx > 0,
        has_more_after=end_idx < total_bubbles,
        oldest_bubble_id=sliced_bubbles[0][0],
        newest_bubble_id=sliced_bubbles[-1][0],
        trailingHidden=trailing,
    )


def _comment_to_event(comment: Any) -> dict[str, Any]:
    if hasattr(comment, "model_dump"):
        payload = comment.model_dump(mode="json")
    elif isinstance(comment, Mapping):
        payload = dict(comment)
    else:
        payload = {
            "id": str(getattr(comment, "id", "")),
            "thread_id": str(getattr(comment, "thread_id", "")),
            "text": str(getattr(comment, "text", "")),
            "anchor_seq": int(getattr(comment, "anchor_seq", 0)),
            "sort_order": int(getattr(comment, "sort_order", 0)),
            "created_at": getattr(comment, "created_at", None),
            "updated_at": getattr(comment, "updated_at", None),
        }
        for key in ("created_at", "updated_at"):
            val = payload.get(key)
            if val is not None and hasattr(val, "isoformat"):
                payload[key] = val.isoformat()
    return {
        "type": "COMMENT",
        "timestamp": payload.get("created_at"),
        "comment": payload,
    }


def splice_comments_into_events(
    events: Sequence[Any],
    comments: Sequence[Any] | None,
) -> list[Any]:
    """Return resolved events with synthetic COMMENT events inserted at their anchors.

    ``anchor_seq`` counts resolved events preceding the comment (0 = before the first
    event, N = after the last). Comments sharing an anchor keep their given order.
    """
    if not comments:
        return list(events)

    def _field(comment: Any, key: str, default: Any = None) -> Any:
        if isinstance(comment, Mapping):
            return comment.get(key, default)
        return getattr(comment, key, default)

    ordered = sorted(
        comments,
        key=lambda c: (
            int(_field(c, "anchor_seq", 0) or 0),
            int(_field(c, "sort_order", 0) or 0),
            str(_field(c, "created_at", "") or ""),
            str(_field(c, "id", "") or ""),
        ),
    )
    by_anchor: dict[int, list[Any]] = {}
    total = len(events)
    for comment in ordered:
        anchor = max(0, min(int(_field(comment, "anchor_seq", 0) or 0), total))
        by_anchor.setdefault(anchor, []).append(comment)
    spliced: list[Any] = []
    for idx in range(total + 1):
        for comment in by_anchor.get(idx, []):
            spliced.append(_comment_to_event(comment))
        if idx < total:
            spliced.append(events[idx])
    return spliced


def build_thread_chat_messages(
    thread: Thread,
    events: Sequence[Any] | None = None,
    *,
    comments: Sequence[Any] | None = None,
    attempts_by_id: Mapping[str, Attempt] | None = None,
) -> list[ChatMessageResponse]:
    """Aggregate a thread's resolved events with its anchored comments spliced in."""
    base_events = list(events) if events is not None else list(thread.events)
    thread_comments = (
        list(comments)
        if comments is not None
        else (list(thread.comments) if getattr(thread, "comments_loaded", True) else [])
    )
    spliced = splice_comments_into_events(base_events, thread_comments)
    return aggregate_events_to_chat_messages(spliced, attempts_by_id=attempts_by_id)


_THREAD_MSG_CACHE: dict[str, tuple[tuple[Any, ...], list[ChatMessageResponse]]] = {}


def _resolve_thread_events_for_attempt(
    thread: Thread,
    *,
    attempts_by_id: Mapping[str, Attempt] | None = None,
    session: Any | None = None,
) -> list[Any]:
    """Resolve zero-copy parent prefix slices for ``thread`` via session or attempts map."""
    if session is not None and hasattr(session, "resolve_thread_events"):
        return list(session.resolve_thread_events(thread.id))
    if thread.parent_thread_id is None or not attempts_by_id:
        return list(thread.events)

    all_t: dict[Any, Thread] = {}
    for att in attempts_by_id.values():
        for tid, th in att.threads.items():
            all_t[tid] = th

    chain: list[Thread] = []
    visited: set[Any] = set()
    curr: Thread | None = thread
    while curr is not None and curr.id not in visited:
        visited.add(curr.id)
        chain.append(curr)
        curr = all_t.get(curr.parent_thread_id) if curr.parent_thread_id is not None else None
    chain.reverse()

    resolved: list[Any] = []
    for idx, th in enumerate(chain):
        if idx == 0:
            resolved = list(th.events)
        else:
            cut = th.parent_event_cutoff
            prefix = resolved[:cut] if cut is not None else resolved
            resolved = [*prefix, *th.events]
    return resolved


def build_attempt_chat_messages(
    attempt: Attempt,
    *,
    attempts_by_id: Mapping[str, Attempt] | None = None,
    session: Any | None = None,
) -> list[ChatMessageResponse]:
    """Assemble all chronological chat messages across an Attempt's threads."""
    if session is not None and hasattr(session, "resolve_attempt_threads"):
        sorted_threads = session.resolve_attempt_threads(attempt)
    else:
        sorted_threads = sorted(attempt.threads.values(), key=lambda t: t.created_at)
    all_events: list[Any] = []
    for idx, thread in enumerate(sorted_threads):
        all_events.append(
            {
                "type": "THREAD_TRANSITION",
                "thread_id": str(thread.id),
                "thread_name": thread.name,
                "mode": thread.mode,
                "phase": thread.phase,
                "mode_label": thread.mode_label,
                "is_first": idx == 0,
                "created_at": thread.created_at.isoformat(),
            }
        )
        thread_events = _resolve_thread_events_for_attempt(
            thread, attempts_by_id=attempts_by_id, session=session
        )
        thread_comments: list[Any] = []
        if session is not None and hasattr(session, "resolve_thread_comments"):
            thread_comments = list(session.resolve_thread_comments(thread.id))
        elif getattr(thread, "comments_loaded", True):
            thread_comments = list(getattr(thread, "comments", []))
        all_events.extend(splice_comments_into_events(thread_events, thread_comments))
    return aggregate_events_to_chat_messages(all_events, attempts_by_id=attempts_by_id)


def get_cached_thread_messages(
    thread_id: str,
    events: list[Any],
    *,
    comments: Sequence[Any] | None = None,
) -> list[ChatMessageResponse]:
    """Return aggregated ChatMessageResponse list for a thread, cached by event/comment state."""
    ev_len = len(events)
    comment_sig = tuple(
        (
            str(getattr(c, "id", "")),
            int(getattr(c, "anchor_seq", 0)),
            int(getattr(c, "sort_order", 0)),
            str(getattr(c, "text", "")),
        )
        for c in (comments or [])
    )
    cache_key = (ev_len, comment_sig)
    cached = _THREAD_MSG_CACHE.get(thread_id)
    if cached is not None and cached[0] == cache_key:
        return list(cached[1])
    aggregated = aggregate_events_to_chat_messages(splice_comments_into_events(events, comments))
    if len(_THREAD_MSG_CACHE) > 2000:
        _THREAD_MSG_CACHE.clear()
    _THREAD_MSG_CACHE[thread_id] = (cache_key, aggregated)
    return list(aggregated)


@dataclass
class BranchableBubble:
    """Span of raw AG-UI events corresponding to a single UI conversation bubble."""

    item_type: Literal["user_message", "system_event", "bot_thinking", "bot_message", "tool_call"]
    rep_id: str
    start_idx: int
    end_idx: int
    associated_ids: set[str] = field(default_factory=set)
    tool_result_indices: list[int] = field(default_factory=list)
    user_text: str = ""


def _extract_event_text(ev: dict[str, Any]) -> str:
    """Extract plain text from USER_MESSAGE / TEXT_MESSAGE_* event payloads."""
    for key in ("delta", "text"):
        val = ev.get(key)
        if isinstance(val, str) and val:
            return val
    content = ev.get("content")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, dict) and item.get("text"):
                parts.append(str(item["text"]))
            elif hasattr(item, "text") and item.text:
                parts.append(str(item.text))
        return "".join(parts)
    return ""


def extract_branchable_bubbles(
    events: list[Any],
    *,
    synthetic_indicator: str = "",
) -> list[BranchableBubble]:
    """Extract ordered UI-aligned bubble spans from raw AG-UI events.

    Adjacent chunks of the same bubble kind (e.g. multi-chunk reasoning, multi-chunk
    assistant text, or grouped consecutive tool calls) are merged into one span even
    when interleaved with non-bubble metadata events such as STEP_STARTED/STEP_FINISHED.
    """
    bubbles: list[BranchableBubble] = []
    curr: BranchableBubble | None = None
    user_count = 0
    reasoning_count = 0
    bot_text_count = 0

    def _flush() -> None:
        nonlocal curr
        if curr is not None:
            bubbles.append(curr)
            curr = None

    for idx, raw_ev in enumerate(events):
        if hasattr(raw_ev, "model_dump"):
            try:
                ev = raw_ev.model_dump(mode="json")
            except Exception:
                ev = raw_ev.model_dump()
        elif isinstance(raw_ev, dict):
            ev = raw_ev
        else:
            continue

        raw_type = ev.get("type") or ev.get("event")
        if hasattr(raw_type, "value"):
            raw_type = raw_type.value
        if not raw_type:
            continue
        ev_type = str(raw_type).upper()
        if ev_type.startswith("EVENTTYPE."):
            ev_type = ev_type[len("EVENTTYPE.") :]

        ev_role = ev.get("role")
        if hasattr(ev_role, "value"):
            ev_role = ev_role.value
        role = str(ev_role or "").lower()

        if ev_type in ("RUN_FINISHED", "THREAD_TRANSITION", "ATTEMPT_TRANSITION"):
            _flush()
            continue

        if (_snake_or_camel(ev, "subagent_run_id", "subagentRunId") or "").strip():
            # Subagent lane events never start or extend a parent branchable bubble.
            continue

        if daemon_info_from_event(ev) is not None:
            # A daemon answer is not a user or agent bubble: branching/retrying at it
            # has no meaning, so it can neither start nor extend a branchable span.
            _flush()
            continue

        if ev_type in (
            "RUN_STARTED",
            "STEP_STARTED",
            "STEP_FINISHED",
            "RAW",
            "CUSTOM",
            "RUN_ERROR",
            "HEALTH_SIGNAL",
            "HEALTH_INTERVENTION",
            "BUDGET_THRESHOLD",
            "BUDGET_EXHAUSTED",
            "BUDGET_EXTENDED",
            "BUDGET_RESET",
            "BUDGET_DISABLED",
        ):
            if curr is not None and curr.item_type in ("user_message", "system_event"):
                _flush()
            continue

        # 1. User / synthetic system messages
        is_user_start = ev_type in ("USER_MESSAGE", "USER_INPUT") or (
            ev_type == "TEXT_MESSAGE_START" and role == "user"
        )
        if is_user_start:
            _flush()
            mid = str(
                ev.get("message_id") or ev.get("messageId") or ev.get("id") or f"user-{user_count}"
            )
            text = _extract_event_text(ev)
            is_synth = bool(
                (synthetic_indicator and synthetic_indicator in text)
                or SUPERVISORY_MESSAGE_INDICATOR in text
            )
            assoc = {mid, f"user-{user_count}", f"user-msg-{user_count}"}
            if ev.get("id"):
                assoc.add(str(ev["id"]))
            curr = BranchableBubble(
                item_type="system_event" if is_synth else "user_message",
                rep_id=mid,
                start_idx=idx,
                end_idx=idx,
                associated_ids=assoc,
                user_text=text,
            )
            user_count += 1
            if ev_type in ("USER_MESSAGE", "USER_INPUT"):
                # USER_MESSAGE is a single self-contained event unless followed by user chunks
                pass
            continue

        if curr is not None and curr.item_type in ("user_message", "system_event"):
            curr_mid = str(ev.get("message_id") or ev.get("messageId") or "")
            if ev_type in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK", "TEXT_MESSAGE_END") and (
                curr_mid == curr.rep_id or role == "user"
            ):
                curr.end_idx = idx
                delta = _extract_event_text(ev)
                if delta:
                    curr.user_text += delta
                    if (
                        synthetic_indicator and synthetic_indicator in curr.user_text
                    ) or SUPERVISORY_MESSAGE_INDICATOR in curr.user_text:
                        curr.item_type = "system_event"
                if ev_type == "TEXT_MESSAGE_END":
                    _flush()
                continue
            _flush()

        # 2. Tool calls (grouped consecutively within the same assistant turn)
        if ev_type.startswith("TOOL_CALL"):
            tcid = str(
                ev.get("tool_call_id") or ev.get("toolCallId") or ev.get("id") or f"call-{idx}"
            )
            if curr is not None and curr.item_type == "tool_call":
                curr.end_idx = idx
                curr.associated_ids.update({tcid, f"call-{tcid}", f"group-{tcid}"})
            else:
                _flush()
                curr = BranchableBubble(
                    item_type="tool_call",
                    rep_id=tcid,
                    start_idx=idx,
                    end_idx=idx,
                    associated_ids={tcid, f"call-{tcid}", f"group-{tcid}"},
                )
            if ev_type == "TOOL_CALL_RESULT":
                curr.tool_result_indices.append(idx)
            continue

        # 3. Reasoning / thinking blocks
        if "REASONING" in ev_type:
            rid = str(
                ev.get("message_id")
                or ev.get("messageId")
                or ev.get("id")
                or f"reasoning-{reasoning_count}"
            )
            if curr is not None and curr.item_type == "bot_thinking":
                curr.end_idx = idx
                curr.associated_ids.update({rid, f"{rid}-reasoning"})
            else:
                _flush()
                curr = BranchableBubble(
                    item_type="bot_thinking",
                    rep_id=rid,
                    start_idx=idx,
                    end_idx=idx,
                    associated_ids={
                        rid,
                        f"reasoning-{reasoning_count}",
                        f"{rid}-reasoning",
                    },
                )
                reasoning_count += 1
            continue

        # 4. Assistant text messages
        if "TEXT_MESSAGE" in ev_type and role != "user":
            mid = str(
                ev.get("message_id")
                or ev.get("messageId")
                or ev.get("id")
                or f"asst-text-{bot_text_count}"
            )
            if curr is not None and curr.item_type == "bot_message":
                curr.end_idx = idx
                curr.associated_ids.update({mid, f"text-{mid}"})
            else:
                _flush()
                curr = BranchableBubble(
                    item_type="bot_message",
                    rep_id=mid,
                    start_idx=idx,
                    end_idx=idx,
                    associated_ids={
                        mid,
                        f"asst-text-{bot_text_count}",
                        f"text-{mid}",
                    },
                )
                bot_text_count += 1
            continue

    _flush()
    return bubbles


def _truncate_map_label(text: str, max_chars: int = 80) -> str:
    """Collapse whitespace and truncate a message preview for the conversation map."""
    collapsed = " ".join(text.split())
    if len(collapsed) <= max_chars:
        return collapsed
    return f"{collapsed[: max_chars - 1].rstrip()}…"


def build_conversation_map(
    messages: list[ChatMessageResponse],
    *,
    preview_max_chars: int = 80,
) -> list[ConversationMapItemSchema]:
    """Build a lightweight session-wide editorial map from assembled session messages.

    Keeps normal user/assistant text messages, thread-transition boundaries, and
    positional comments while omitting reasoning, tool calls, supervisory/synthetic
    cards, daemons, budgeting/health events, and empty turns.
    """
    hidden_prefixes = (SYNTHETIC_MESSAGE_INDICATOR, SUPERVISORY_MESSAGE_INDICATOR)
    items: list[ConversationMapItemSchema] = []

    for msg in messages:
        if msg.threadTransition is not None:
            tr = msg.threadTransition
            label = (tr.modeLabel or "").strip() or (tr.mode or "").strip() or "Thread switched"
            items.append(
                ConversationMapItemSchema(
                    id=msg.id,
                    kind="thread_transition",
                    label=_truncate_map_label(label, preview_max_chars),
                    timestamp=msg.timestamp,
                    target_bubble_id=msg.id,
                    thread_id=tr.threadId,
                    thread_name=tr.threadName,
                    mode_label=tr.modeLabel,
                )
            )
            continue

        if msg.comment is not None:
            items.append(
                ConversationMapItemSchema(
                    id=msg.id,
                    kind="comment",
                    label=_truncate_map_label(msg.comment.text or "Comment", preview_max_chars),
                    timestamp=msg.timestamp,
                )
            )
            continue

        if (
            msg.role not in {"user", "assistant"}
            or msg.daemon is not None
            or msg.runError is not None
            or msg.inferenceStopped is not None
            or msg.healthEvent is not None
            or msg.attemptTransition is not None
        ):
            continue

        raw_text = msg.text or ""
        if raw_text.startswith(hidden_prefixes):
            continue

        if msg.role == "user":
            if raw_text.strip():
                items.append(
                    ConversationMapItemSchema(
                        id=msg.id,
                        kind="message",
                        role="user",
                        label=_truncate_map_label(raw_text, preview_max_chars),
                        timestamp=msg.timestamp,
                        target_bubble_id=msg.id,
                    )
                )
            continue

        # Assistant message: preserve normal text parts (excluding hidden prefixes).
        if msg.parts:
            if any(
                part.type == "text" and (part.content or "").startswith(hidden_prefixes)
                for part in msg.parts
            ):
                continue
            for part in msg.parts:
                if part.type == "text" and part.content and part.content.strip():
                    items.append(
                        ConversationMapItemSchema(
                            id=part.id,
                            kind="message",
                            role="assistant",
                            label=_truncate_map_label(part.content, preview_max_chars),
                            timestamp=msg.timestamp,
                            target_bubble_id=part.id,
                        )
                    )
        elif raw_text.strip():
            bubble_id = f"{msg.id}-text"
            items.append(
                ConversationMapItemSchema(
                    id=bubble_id,
                    kind="message",
                    role="assistant",
                    label=_truncate_map_label(raw_text, preview_max_chars),
                    timestamp=msg.timestamp,
                    target_bubble_id=bubble_id,
                )
            )

    # Resolve target_bubble_id for non-message markers so clicking them can navigate
    # to the nearest visible focus-mode bubble.
    prev_target: str | None = None
    prev_targets: list[str | None] = []
    for item in items:
        prev_targets.append(prev_target)
        if item.kind == "message" and item.target_bubble_id:
            prev_target = item.target_bubble_id

    next_target: str | None = None
    for idx in range(len(items) - 1, -1, -1):
        item = items[idx]
        if item.kind == "message" and item.target_bubble_id:
            next_target = item.target_bubble_id
        elif item.kind == "comment":
            item.target_bubble_id = prev_targets[idx] or next_target

    return items
