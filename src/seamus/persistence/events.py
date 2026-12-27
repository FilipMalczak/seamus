"""AG-UI event filtering, stripping, streaming coalescing, and compaction helpers."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from seamus.domain.tool_events import EARLY_TOOL_RESULT_EVENT, TOOL_OUTPUT_CHUNK_EVENT

NON_PERSISTED_EVENT_TYPES: frozenset[str] = frozenset(
    {
        "RAW",
        "STATE_SNAPSHOT",
        "STATE_DELTA",
        "MESSAGES_SNAPSHOT",
        "USAGE_UPDATED",
        "HEALTH_UPDATED",
        "BUDGET_UPDATED",
    }
)

COALESCABLE_DELTA_TYPES: frozenset[str] = frozenset(
    {
        "TEXT_MESSAGE_CONTENT",
        "TEXT_MESSAGE_CHUNK",
        "REASONING_MESSAGE_CONTENT",
        "REASONING_MESSAGE_CHUNK",
        "TOOL_CALL_ARGS",
        "TOOL_CALL_CHUNK",
    }
)

STRUCTURAL_FLUSH_TYPES: frozenset[str] = frozenset(
    {
        "RUN_STARTED",
        "RUN_FINISHED",
        "RUN_ERROR",
        "TEXT_MESSAGE_START",
        "TEXT_MESSAGE_END",
        "REASONING_START",
        "REASONING_MESSAGE_START",
        "REASONING_MESSAGE_END",
        "REASONING_END",
        "TOOL_CALL_START",
        "TOOL_CALL_END",
        "TOOL_CALL_RESULT",
        "STEP_STARTED",
        "STEP_FINISHED",
        "SUBAGENT_STARTED",
        "SUBAGENT_FINISHED",
        "SUBAGENT_ERROR",
        "ARTIFACT_CREATED",
        "ARTIFACT_UPDATED",
        "ARTIFACT_CLICKED",
        "ARTIFACT_CLOSED",
        "THREAD_TRANSITION",
        "ATTEMPT_TRANSITION",
        "HEALTH_SIGNAL",
        "HEALTH_INTERVENTION",
        "BUDGET_THRESHOLD",
        "BUDGET_EXHAUSTED",
        "BUDGET_EXTENDED",
        "BUDGET_RESET",
        "BUDGET_DISABLED",
    }
)

_CANONICAL_COALESCE_KIND: dict[str, str] = {
    "TEXT_MESSAGE_CONTENT": "text",
    "TEXT_MESSAGE_CHUNK": "text",
    "REASONING_MESSAGE_CONTENT": "reasoning",
    "REASONING_MESSAGE_CHUNK": "reasoning",
    "TOOL_CALL_ARGS": "tool_args",
    "TOOL_CALL_CHUNK": "tool_args",
}

_CANONICAL_EVENT_TYPE: dict[str, str] = {
    "TEXT_MESSAGE_CONTENT": "TEXT_MESSAGE_CONTENT",
    "TEXT_MESSAGE_CHUNK": "TEXT_MESSAGE_CONTENT",
    "REASONING_MESSAGE_CONTENT": "REASONING_MESSAGE_CONTENT",
    "REASONING_MESSAGE_CHUNK": "REASONING_MESSAGE_CONTENT",
    "TOOL_CALL_ARGS": "TOOL_CALL_ARGS",
    "TOOL_CALL_CHUNK": "TOOL_CALL_ARGS",
}


def normalize_event_type_name(event: Any) -> str:
    """Return canonical uppercase AG-UI event type name without ``EventType.`` prefix."""
    raw_type = getattr(event, "type", None)
    if raw_type is None and isinstance(event, Mapping):
        raw_type = event.get("type") or event.get("event")
    if raw_type is not None and hasattr(raw_type, "value"):
        raw_type = raw_type.value
    name = str(raw_type or "").strip().upper()
    if name.startswith("EVENTTYPE."):
        name = name[len("EVENTTYPE.") :]
    return name


def is_persisted_event(event: Any) -> bool:
    """Return True if an AG-UI event should be appended to thread history and SQL."""
    ev_type = normalize_event_type_name(event)
    if not ev_type:
        return False
    if ev_type == "CUSTOM":
        name = getattr(event, "name", None)
        if name is None and isinstance(event, Mapping):
            name = event.get("name")
        if name in {EARLY_TOOL_RESULT_EVENT, TOOL_OUTPUT_CHUNK_EVENT}:
            return False
    return ev_type not in NON_PERSISTED_EVENT_TYPES


def _strip_raw_keys(obj: Any) -> Any:
    """Strip ``raw_event`` and ``rawEvent`` keys recursively from dicts/lists."""
    if isinstance(obj, Mapping):
        return {k: _strip_raw_keys(v) for k, v in obj.items() if k not in ("raw_event", "rawEvent")}
    if isinstance(obj, list):
        return [_strip_raw_keys(item) for item in obj]
    return obj


def serialize_event_for_storage(event: Any) -> tuple[str, dict[str, Any]]:
    """Serialize an AG-UI event to ``(event_type, cleaned_payload_dict)``."""
    ev_type = normalize_event_type_name(event) or "UNKNOWN"
    if hasattr(event, "model_dump"):
        raw = event.model_dump(mode="json")
        payload = _strip_raw_keys(raw) if isinstance(raw, Mapping) else {"raw": str(raw)}
    elif isinstance(event, Mapping):
        payload = _strip_raw_keys(dict(event))
    else:
        payload = {"raw": str(event)}
    if "type" not in payload or str(payload.get("type") or "").startswith("EventType."):
        payload["type"] = ev_type
    return ev_type, payload


def subagent_run_id_of(event: Any) -> str:
    """Return the attributed subagent run id of an event, or an empty string."""
    for attr in ("subagent_run_id", "subagentRunId"):
        val = getattr(event, attr, None)
        if val is None and isinstance(event, Mapping):
            val = event.get(attr)
        if val:
            return str(val)
    return ""


def _event_target_id(event: Any, kind: str) -> str:
    """Return the correlation identifier for coalescable delta events."""
    lane = subagent_run_id_of(event)
    prefix = f"{lane}:" if lane else ""
    if kind == "tool_args":
        for attr in ("tool_call_id", "toolCallId"):
            val = getattr(event, attr, None)
            if val is None and isinstance(event, Mapping):
                val = event.get(attr)
            if val:
                return prefix + str(val)
        return ""
    for attr in ("message_id", "messageId"):
        val = getattr(event, attr, None)
        if val is None and isinstance(event, Mapping):
            val = event.get(attr)
        if val:
            return prefix + str(val)
    return ""


def _event_delta_text(event: Any) -> str:
    """Extract the incremental string delta from a content or args event."""
    for attr in ("delta", "content", "text"):
        val = getattr(event, attr, None)
        if val is None and isinstance(event, Mapping):
            val = event.get(attr)
        if val is not None:
            return str(val)
    return ""


def _event_timestamp(event: Any) -> Any:
    val = getattr(event, "timestamp", None)
    if val is None and isinstance(event, Mapping):
        val = event.get("timestamp")
    return val


def can_coalesce_events(prev: Any, curr: Any) -> bool:
    """Return True if ``curr`` can merge into ``prev`` without losing boundaries."""
    prev_type = normalize_event_type_name(prev)
    curr_type = normalize_event_type_name(curr)
    prev_kind = _CANONICAL_COALESCE_KIND.get(prev_type)
    curr_kind = _CANONICAL_COALESCE_KIND.get(curr_type)
    if prev_kind is None or prev_kind != curr_kind:
        return False

    prev_id = _event_target_id(prev, prev_kind)
    curr_id = _event_target_id(curr, curr_kind)
    if prev_id and curr_id:
        return prev_id == curr_id
    return prev_id == curr_id


def coalesce_event_into(prev: Any, curr: Any) -> Any:
    """Merge ``curr`` delta into ``prev`` and return the updated event representation."""
    curr_delta = _event_delta_text(curr)
    curr_ts = _event_timestamp(curr)

    if isinstance(prev, dict):
        merged = dict(prev)
        prev_type = normalize_event_type_name(merged)
        canonical_type = _CANONICAL_EVENT_TYPE.get(prev_type, prev_type)
        merged["type"] = canonical_type
        merged["delta"] = _event_delta_text(merged) + curr_delta
        for extra_k in ("content", "text"):
            if extra_k in merged and extra_k != "delta":
                merged.pop(extra_k, None)
        merged.pop("raw_event", None)
        merged.pop("rawEvent", None)
        if curr_ts is not None:
            merged["timestamp"] = curr_ts
        return merged

    if hasattr(prev, "model_copy") and hasattr(prev, "delta"):
        prev_delta = str(getattr(prev, "delta", "") or "")
        updates: dict[str, Any] = {"delta": prev_delta + curr_delta}
        if curr_ts is not None and hasattr(prev, "timestamp"):
            updates["timestamp"] = curr_ts
        if hasattr(prev, "raw_event"):
            updates["raw_event"] = None
        return prev.model_copy(update=updates)

    # Fallback: normalize to cleaned dict
    _, prev_dict = serialize_event_for_storage(prev)
    prev_type = normalize_event_type_name(prev_dict)
    prev_dict["type"] = _CANONICAL_EVENT_TYPE.get(prev_type, prev_type)
    prev_dict["delta"] = _event_delta_text(prev_dict) + curr_delta
    if curr_ts is not None:
        prev_dict["timestamp"] = curr_ts
    return prev_dict


def _extract_plain_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping) and item.get("text"):
                parts.append(str(item["text"]))
        return "".join(parts)
    return ""


def _extract_legacy_raw_user_messages(
    rows: Sequence[tuple[int, str, dict[str, Any], str | None, str | None]],
) -> dict[int, list[dict[str, Any]]]:
    """Promote legacy RAW ``on_chain_start`` user messages lacking canonical user events."""
    seen_user_ids: set[str] = set()
    seen_user_texts: set[str] = set()
    active_user_buf: list[str] = []
    in_user = False

    for _seq, ev_type, payload, _sha, _cp in rows:
        t = ev_type.upper()
        if t.startswith("EVENTTYPE."):
            t = t[len("EVENTTYPE.") :]
        role = str(payload.get("role") or "").lower()
        if t == "USER_MESSAGE":
            uid = str(payload.get("id") or "")
            if uid:
                seen_user_ids.add(uid)
            txt = _extract_plain_text(payload.get("content")) or str(payload.get("text") or "")
            if txt.strip():
                seen_user_texts.add(txt.strip())
        elif t == "TEXT_MESSAGE_START" and role == "user":
            uid = str(payload.get("message_id") or payload.get("messageId") or "")
            if uid:
                seen_user_ids.add(uid)
            in_user = True
            active_user_buf = []
        elif t in ("TEXT_MESSAGE_CONTENT", "TEXT_MESSAGE_CHUNK") and in_user:
            active_user_buf.append(_event_delta_text(payload))
        elif t == "TEXT_MESSAGE_END" and in_user:
            txt = "".join(active_user_buf).strip()
            if txt:
                seen_user_texts.add(txt)
            in_user = False
            active_user_buf = []

    promotions: dict[int, list[dict[str, Any]]] = {}
    for idx, (_seq, ev_type, payload, _sha, _cp) in enumerate(rows):
        t = ev_type.upper()
        if t != "RAW":
            continue
        raw_ev = payload.get("event")
        if not (
            isinstance(raw_ev, Mapping)
            and raw_ev.get("name") == "LangGraph"
            and raw_ev.get("event") == "on_chain_start"
        ):
            continue
        raw_data = raw_ev.get("data")
        raw_input = raw_data.get("input") if isinstance(raw_data, Mapping) else None
        raw_msgs = raw_input.get("messages") if isinstance(raw_input, Mapping) else None
        if not isinstance(raw_msgs, list) or not raw_msgs:
            continue
        last_in = raw_msgs[-1]
        if not isinstance(last_in, Mapping):
            continue
        if not (last_in.get("type") in ("human", "user") or last_in.get("role") == "user"):
            continue
        u_id = str(last_in.get("id") or "")
        u_text = _extract_plain_text(last_in.get("content")) or str(last_in.get("text") or "")
        if not u_id or not u_text.strip():
            continue
        if u_id in seen_user_ids or u_text.strip() in seen_user_texts:
            continue
        seen_user_ids.add(u_id)
        seen_user_texts.add(u_text.strip())
        ts = payload.get("timestamp")
        start_ev: dict[str, Any] = {
            "type": "TEXT_MESSAGE_START",
            "message_id": u_id,
            "role": "user",
        }
        content_ev: dict[str, Any] = {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": u_id,
            "delta": u_text,
        }
        end_ev: dict[str, Any] = {
            "type": "TEXT_MESSAGE_END",
            "message_id": u_id,
        }
        if ts is not None:
            start_ev["timestamp"] = ts
            content_ev["timestamp"] = ts
            end_ev["timestamp"] = ts
        promotions[idx] = [start_ev, content_ev, end_ev]
    return promotions


def compact_event_list(
    rows: Sequence[tuple[int, str, dict[str, Any], str | None, str | None]],
) -> list[tuple[int, str, dict[str, Any], str | None, str | None]]:
    """Compact stored ``(seq, event_type, payload, git_commit_sha, checkpoint_id)`` rows.

    1. Promotes legacy ``RAW`` ``on_chain_start`` human messages lacking canonical user events.
    2. Drops ``RAW``, ``STATE_SNAPSHOT``, ``STATE_DELTA``, and ``MESSAGES_SNAPSHOT`` rows.
    3. Strips ``raw_event`` / ``rawEvent`` keys recursively.
    4. Coalesces consecutive streaming delta rows while preserving the latest non-null
       ``git_commit_sha`` and ``checkpoint_id``.
    5. Re-sequences ``seq`` starting at ``0``.
    """
    promotions = _extract_legacy_raw_user_messages(rows)
    expanded: list[tuple[str, dict[str, Any], str | None, str | None]] = []

    for idx, (_seq, raw_type, payload, sha, cp_id) in enumerate(rows):
        if idx in promotions:
            for promoted in promotions[idx]:
                expanded.append((str(promoted["type"]), promoted, sha, cp_id))
            continue

        ev_type = str(raw_type or payload.get("type") or "").upper()
        if ev_type.startswith("EVENTTYPE."):
            ev_type = ev_type[len("EVENTTYPE.") :]
        if not ev_type or ev_type in NON_PERSISTED_EVENT_TYPES:
            continue

        cleaned = _strip_raw_keys(dict(payload))
        if "type" not in cleaned or str(cleaned.get("type") or "").startswith("EventType."):
            cleaned["type"] = ev_type
        expanded.append((ev_type, cleaned, sha, cp_id))

    compacted: list[tuple[int, str, dict[str, Any], str | None, str | None]] = []
    for ev_type, payload, sha, cp_id in expanded:
        if compacted:
            prev_seq, _prev_type, prev_payload, prev_sha, prev_cp = compacted[-1]
            if can_coalesce_events(prev_payload, payload):
                merged_payload = coalesce_event_into(prev_payload, payload)
                merged_type = normalize_event_type_name(merged_payload) or ev_type
                compacted[-1] = (
                    prev_seq,
                    merged_type,
                    merged_payload,
                    sha or prev_sha,
                    cp_id or prev_cp,
                )
                continue

        compacted.append((len(compacted), ev_type, payload, sha, cp_id))

    return compacted
