"""Native LMXML task planning toolset, tree restructuring, and auto-state machine."""

import asyncio
import contextvars
import json
import logging
import re
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.types import Command
from pydantic import BaseModel, Field, model_validator

from seamus.domain.entities import Thread, TodoItem, TodoStatus
from seamus.persistence.workspace import GitWorkspaceManager

logger = logging.getLogger(__name__)

TODO_TOOL_NAMES: frozenset[str] = frozenset(
    {"create_todo_item", "edit_todo_item", "delete_todo_item"}
)
_CREATED_TODO_ID_RE = re.compile(r"^Created todo item \(([^)]+)\)")
_IN_TODO_ASYNC_LOCK: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "_in_todo_async_lock", default=None
)

STATUS_DISPLAY_MAP: dict[str, str] = {
    TodoStatus.PENDING.value: "TODO",
    TodoStatus.WIP.value: "WIP",
    TodoStatus.DONE.value: "DONE",
    TodoStatus.ABANDONED.value: "ABANDONED",
}

STATUS_ALIASES: dict[str, str] = {
    "todo": TodoStatus.PENDING.value,
    "pending": TodoStatus.PENDING.value,
    "wip": TodoStatus.WIP.value,
    "in_progress": TodoStatus.WIP.value,
    "done": TodoStatus.DONE.value,
    "completed": TodoStatus.DONE.value,
    "abandoned": TodoStatus.ABANDONED.value,
    "skipped": TodoStatus.ABANDONED.value,
    "omitted": TodoStatus.ABANDONED.value,
}

OPEN_STATUSES: set[str] = {TodoStatus.PENDING.value, TodoStatus.WIP.value}
CLOSED_STATUSES: set[str] = {TodoStatus.DONE.value, TodoStatus.ABANDONED.value}


def normalize_status(raw_status: str) -> str:
    """Normalize a task status string case-insensitively, handling aliases."""
    cleaned = raw_status.strip().lower().replace("-", "_").replace(" ", "_")
    if cleaned in STATUS_ALIASES:
        return STATUS_ALIASES[cleaned]
    allowed = ", ".join(sorted(STATUS_DISPLAY_MAP.keys()))
    msg = f"Invalid status '{raw_status}'. Allowed values: {allowed}."
    raise ValueError(msg)


def generate_unique_id(existing_ids: set[str]) -> str:
    """Generate a collision-resistant 4-hex random identifier."""
    for _ in range(1000):
        cand = uuid4().hex[-4:]
        if cand not in existing_ids:
            return cand
    msg = "Failed to allocate a unique 4-hex todo ID after 1000 attempts."
    raise RuntimeError(msg)


class RenderedTodoLine(BaseModel):
    """Calculated path, depth, and display details for a todo item."""

    item: TodoItem
    path: str
    depth: int
    display_status: str


def compute_hierarchical_paths(items: list[TodoItem]) -> list[RenderedTodoLine]:
    """Compute 1-based advisory paths and depth for items in creation/position order."""
    if not items:
        return []

    parent_map: dict[str | None, list[TodoItem]] = {}
    for it in items:
        parent_map.setdefault(it.parent_id, []).append(it)

    for sibling_list in parent_map.values():
        sibling_list.sort(key=lambda s: (s.position, s.created_at))

    results: list[RenderedTodoLine] = []

    def _traverse(parent_id: str | None, prefix: str, depth: int) -> None:
        children = parent_map.get(parent_id, [])
        for idx, child in enumerate(children, start=1):
            curr_path = f"{prefix}{idx}."
            disp = STATUS_DISPLAY_MAP.get(child.status, child.status.upper())
            results.append(
                RenderedTodoLine(
                    item=child,
                    path=curr_path,
                    depth=depth,
                    display_status=disp,
                )
            )
            _traverse(child.id, curr_path, depth + 1)

    _traverse(None, "", 0)
    return results


def render_plan_text(items: list[TodoItem]) -> str | None:
    """Render the hierarchical todo list into indented plain text or None if empty."""
    lines_info = compute_hierarchical_paths(items)
    if not lines_info:
        return None

    rendered_lines: list[str] = []
    for info in lines_info:
        indent = "  " * info.depth
        rendered_lines.append(
            f"{indent}{info.path} ({info.item.id}) [{info.display_status}] {info.item.content}"
        )
    return "\n".join(rendered_lines)


def get_all_descendants(items: list[TodoItem], item_id: str) -> list[TodoItem]:
    """Return all descendant todo items rooted at item_id (depth-first)."""
    parent_map: dict[str, list[TodoItem]] = {}
    for it in items:
        if it.parent_id:
            parent_map.setdefault(it.parent_id, []).append(it)

    descendants: list[TodoItem] = []
    stack = [item_id]
    while stack:
        curr = stack.pop()
        children = parent_map.get(curr, [])
        for ch in children:
            descendants.append(ch)
            stack.append(ch.id)
    return descendants


def move_item(
    items: list[TodoItem],
    item_id: str,
    new_parent: str | None,
    new_position: int | None,
) -> tuple[bool, str]:
    """Atomically reparent and/or reorder a todo item in place.

    Returns (True, "OK") or (False, error_message).
    """
    item = next((it for it in items if it.id == item_id), None)
    if not item:
        return False, f"Todo item '{item_id}' not found."

    old_parent = item.parent_id

    # Resolve target parent
    if new_parent is None:
        target_parent = old_parent
    elif new_parent.strip().lower() in ("", "root", "none", "null"):
        target_parent = None
    else:
        clean_parent = new_parent.strip()
        p_obj = next((it for it in items if it.id == clean_parent), None)
        if not p_obj:
            return False, f"Destination parent item '{clean_parent}' not found."
        target_parent = p_obj.id

    if target_parent == item_id:
        return False, "An item cannot become its own parent."

    descendant_ids = {d.id for d in get_all_descendants(items, item_id)}
    if target_parent in descendant_ids:
        return (
            False,
            f"Cannot move item '{item_id}' under descendant '{target_parent}' (cycle detected).",
        )

    # Destination siblings (excluding item)
    dest_siblings = [s for s in items if s.parent_id == target_parent and s.id != item_id]
    dest_siblings.sort(key=lambda s: (s.position, s.created_at))
    max_position = len(dest_siblings) + 1

    if new_position is not None:
        if new_position < 1 or new_position > max_position:
            return (
                False,
                f"Invalid new_position {new_position}. Must be between 1 and {max_position}.",
            )
        target_pos = new_position
    elif target_parent != old_parent:
        target_pos = max_position
    else:
        target_pos = item.position

    # Perform atomic re-indexing
    if target_parent != old_parent:
        # Re-index old siblings
        old_siblings = [s for s in items if s.parent_id == old_parent and s.id != item_id]
        old_siblings.sort(key=lambda s: (s.position, s.created_at))
        for idx, s in enumerate(old_siblings, start=1):
            s.position = idx

    item.parent_id = target_parent
    dest_siblings.insert(target_pos - 1, item)
    for idx, s in enumerate(dest_siblings, start=1):
        s.position = idx

    return True, "OK"


def propagate_state_changes(
    items: list[TodoItem],
    changed_id: str,
    old_status: str,
    new_status: str,
) -> None:
    """Apply Seamus's 3 deterministic auto-state rules depth-first."""
    if old_status == new_status:
        return

    items_by_id = {it.id: it for it in items}
    target_item = items_by_id.get(changed_id)
    if not target_item:
        return

    # Rule 1: Parent becomes CLOSED -> WIP children become same status, PENDING become ABANDONED
    if new_status in CLOSED_STATUSES and old_status not in CLOSED_STATUSES:

        def _cascade_closed(parent_id: str, closed_status: str) -> None:
            children = [it for it in items if it.parent_id == parent_id]
            for ch in children:
                if ch.status == TodoStatus.WIP.value:
                    ch.status = closed_status
                    _cascade_closed(ch.id, closed_status)
                elif ch.status == TodoStatus.PENDING.value:
                    ch.status = TodoStatus.ABANDONED.value
                    _cascade_closed(ch.id, TodoStatus.ABANDONED.value)

        _cascade_closed(target_item.id, new_status)

    # Rule 3: Child reopened from CLOSED to OPEN under DONE parent -> parent becomes WIP
    if old_status in CLOSED_STATUSES and new_status in OPEN_STATUSES:
        curr_parent_id: str | None = target_item.parent_id
        while curr_parent_id:
            parent = items_by_id.get(curr_parent_id)
            if not parent:
                break
            if parent.status == TodoStatus.DONE.value:
                parent.status = TodoStatus.WIP.value
                curr_parent_id = parent.parent_id
            else:
                break


def apply_child_added_rule(items: list[TodoItem], new_item: TodoItem) -> None:
    """Rule 2: Parent is DONE and child is added OPEN -> parent becomes WIP."""
    if new_item.status not in OPEN_STATUSES or not new_item.parent_id:
        return

    items_by_id = {it.id: it for it in items}
    curr_parent_id: str | None = new_item.parent_id
    while curr_parent_id:
        parent = items_by_id.get(curr_parent_id)
        if not parent:
            break
        if parent.status == TodoStatus.DONE.value:
            parent.status = TodoStatus.WIP.value
            curr_parent_id = parent.parent_id
        else:
            break


def _apply_create_todo(
    items: list[TodoItem],
    *,
    content: str,
    status: str = "pending",
    parent_id: str | None = None,
    item_id: str | None = None,
    created_at: datetime | None = None,
) -> tuple[TodoItem | None, str]:
    """Validate and apply a todo item creation against ``items`` in place."""
    clean_content = content.strip()
    if not clean_content:
        return None, "Error: content cannot be empty."

    try:
        norm_status = normalize_status(status)
    except ValueError as err:
        return None, f"Error: {err}"

    if norm_status == TodoStatus.ABANDONED.value:
        return None, (
            "Error: Cannot create a todo item with status 'abandoned'. "
            "Only pending, wip, or done are allowed on creation."
        )

    clean_parent = parent_id.strip() if parent_id and parent_id.strip() else None

    if clean_parent:
        parent_item = next((it for it in items if it.id == clean_parent), None)
        if not parent_item:
            return None, f"Error: Parent todo item '{clean_parent}' not found."

    existing_ids = {t.id for t in items}
    new_id = item_id or generate_unique_id(existing_ids)

    siblings = [t for t in items if t.parent_id == clean_parent]
    position = max((t.position for t in siblings), default=0) + 1

    new_item = TodoItem(
        id=new_id,
        content=clean_content,
        status=norm_status,
        parent_id=clean_parent,
        position=position,
        created_at=created_at or datetime.now(UTC),
    )
    items.append(new_item)

    apply_child_added_rule(items, new_item)
    display_status = STATUS_DISPLAY_MAP.get(norm_status, norm_status.upper())
    return new_item, f"Created todo item ({new_id}) [{display_status}]: {clean_content}"


def _apply_edit_todo(
    items: list[TodoItem],
    *,
    id: str,
    new_content: str | None = None,
    new_status: str | None = None,
    new_parent: str | None = None,
    new_position: int | None = None,
) -> tuple[bool, str]:
    """Validate and apply a todo item edit/move against ``items`` in place."""
    has_content = new_content is not None
    has_status = new_status is not None
    has_parent = new_parent is not None
    has_position = new_position is not None

    if not (has_content or has_status or has_parent or has_position):
        return False, (
            "Error: At least one of new_content, new_status, new_parent, "
            "or new_position must be provided."
        )

    clean_content: str | None = None
    if has_content:
        clean_content = str(new_content).strip()
        if not clean_content:
            return False, "Error: new_content cannot be empty."

    norm_status: str | None = None
    if has_status:
        try:
            norm_status = normalize_status(str(new_status))
        except ValueError as err:
            return False, f"Error: {err}"

    clean_id = id.strip()
    item = next((it for it in items if it.id == clean_id), None)
    if not item:
        return False, f"Error: Todo item '{clean_id}' not found."

    if norm_status == TodoStatus.ABANDONED.value and item.status == TodoStatus.DONE.value:
        return (
            False,
            f"Error: Cannot transition todo item '{clean_id}' from [DONE] to [ABANDONED].",
        )

    if has_parent or has_position:
        ok, err_msg = move_item(items, clean_id, new_parent, new_position)
        if not ok:
            return False, f"Error: {err_msg}"

    old_status = item.status
    if clean_content is not None:
        item.content = clean_content

    if norm_status is not None:
        item.status = norm_status
        propagate_state_changes(items, clean_id, old_status, norm_status)

    return True, f"Updated todo item ({clean_id})."


def _apply_delete_todo(items: list[TodoItem], *, id: str) -> tuple[bool, str]:
    """Validate and apply a todo item subtree deletion against ``items`` in place."""
    clean_id = id.strip()
    target = next((it for it in items if it.id == clean_id), None)
    if not target:
        return False, f"Error: Todo item '{clean_id}' not found."

    descendants = get_all_descendants(items, clean_id)
    ids_to_remove = {clean_id, *(d.id for d in descendants)}

    old_parent = target.parent_id
    items[:] = [it for it in items if it.id not in ids_to_remove]

    surviving_siblings = [it for it in items if it.parent_id == old_parent]
    surviving_siblings.sort(key=lambda s: (s.position, s.created_at))
    for idx, s in enumerate(surviving_siblings, start=1):
        s.position = idx

    subtask_count = len(descendants)
    if subtask_count > 0:
        return True, f"Deleted todo item ({clean_id}) and {subtask_count} subtasks."
    return True, f"Deleted todo item ({clean_id})."


@dataclass
class _RecordedTodoOp:
    """A completed, non-error todo mutation extracted from AG-UI thread events."""

    result_index: int
    tool_name: str
    args: dict[str, Any]
    created_id: str | None
    timestamp: Any


def _ev_attr(ev: Any, *names: str) -> Any:
    """Read an attribute or mapping key from an event object or dict."""
    for name in names:
        if isinstance(ev, Mapping):
            if name in ev and ev[name] is not None:
                return ev[name]
        else:
            val = getattr(ev, name, None)
            if val is not None:
                return val
    return None


def _norm_ev_type(ev: Any) -> str:
    """Return an uppercase AG-UI event type name string."""
    raw_t = _ev_attr(ev, "type", "event")
    if hasattr(raw_t, "value"):
        raw_t = raw_t.value
    name = str(raw_t or "").upper()
    if name.startswith("EVENTTYPE."):
        name = name[len("EVENTTYPE.") :]
    return name


def _parse_event_timestamp(raw_ts: Any) -> datetime | None:
    """Parse an event timestamp (epoch ms or ISO-8601 string) into UTC datetime."""
    if raw_ts is None:
        return None
    if isinstance(raw_ts, datetime):
        return raw_ts if raw_ts.tzinfo else raw_ts.replace(tzinfo=UTC)
    if isinstance(raw_ts, int | float):
        try:
            seconds = float(raw_ts) / 1000.0 if abs(float(raw_ts)) > 1e11 else float(raw_ts)
            return datetime.fromtimestamp(seconds, tz=UTC)
        except (OSError, OverflowError, ValueError):
            return None
    if isinstance(raw_ts, str):
        try:
            dt = datetime.fromisoformat(raw_ts.strip())
            return dt if dt.tzinfo else dt.replace(tzinfo=UTC)
        except ValueError:
            return None
    return None


def _extract_todo_ops(events: Sequence[Any]) -> list[_RecordedTodoOp]:
    """Extract successful todo tool operations ordered by TOOL_CALL_RESULT event index."""
    calls: dict[str, dict[str, Any]] = {}
    ops: list[_RecordedTodoOp] = []

    for idx, ev in enumerate(events):
        ev_type = _norm_ev_type(ev)
        if not ev_type:
            continue

        if ev_type == "TOOL_CALL_START":
            tc_id = str(_ev_attr(ev, "tool_call_id", "toolCallId") or "")
            tc_name = str(_ev_attr(ev, "tool_call_name", "toolCallName") or "")
            if tc_id and tc_name in TODO_TOOL_NAMES:
                raw_explicit_args = _ev_attr(ev, "args")
                calls[tc_id] = {
                    "name": tc_name,
                    "raw_args": "",
                    "args": dict(raw_explicit_args)
                    if isinstance(raw_explicit_args, Mapping)
                    else {},
                }
        elif ev_type in ("TOOL_CALL_ARGS", "TOOL_CALL_CHUNK"):
            tc_id = str(_ev_attr(ev, "tool_call_id", "toolCallId") or "")
            if tc_id and tc_id not in calls and ev_type == "TOOL_CALL_CHUNK":
                tc_name = str(_ev_attr(ev, "tool_call_name", "toolCallName") or "")
                if tc_name in TODO_TOOL_NAMES:
                    calls[tc_id] = {"name": tc_name, "raw_args": "", "args": {}}
            if tc_id and tc_id in calls:
                explicit_args = _ev_attr(ev, "args")
                if isinstance(explicit_args, Mapping) and explicit_args:
                    calls[tc_id]["args"] = dict(explicit_args)
                delta = _ev_attr(ev, "delta")
                if delta:
                    calls[tc_id]["raw_args"] += str(delta)
        elif ev_type == "TOOL_CALL_END":
            tc_id = str(_ev_attr(ev, "tool_call_id", "toolCallId") or "")
            if tc_id and tc_id in calls:
                meta = calls[tc_id]
                if not meta["args"] and meta["raw_args"]:
                    try:
                        parsed = json.loads(meta["raw_args"])
                        if isinstance(parsed, dict):
                            meta["args"] = parsed
                    except Exception:
                        pass
        elif ev_type == "TOOL_CALL_RESULT":
            tc_id = str(_ev_attr(ev, "tool_call_id", "toolCallId") or "")
            if not tc_id or tc_id not in calls:
                continue
            meta = calls.pop(tc_id)
            if not meta["args"] and meta["raw_args"]:
                try:
                    parsed = json.loads(meta["raw_args"])
                    if isinstance(parsed, dict):
                        meta["args"] = parsed
                except Exception:
                    pass

            status_val = _ev_attr(ev, "status")
            is_err_flag = _ev_attr(ev, "is_error", "isError")
            raw_content = _ev_attr(ev, "content", "result")
            result_text = str(raw_content) if raw_content is not None else ""
            if (
                str(status_val or "").lower() == "error"
                or is_err_flag is True
                or result_text.lstrip().startswith("Error:")
            ):
                continue

            created_id: str | None = None
            if meta["name"] == "create_todo_item":
                match = _CREATED_TODO_ID_RE.match(result_text.strip())
                if match:
                    created_id = match.group(1)

            ops.append(
                _RecordedTodoOp(
                    result_index=idx,
                    tool_name=meta["name"],
                    args=dict(meta["args"]),
                    created_id=created_id,
                    timestamp=_ev_attr(ev, "timestamp"),
                )
            )

    return ops


def reconstruct_todos_at_slice(
    target_thread: Thread,
    resolved_events: Sequence[Any],
    slice_index: int,
) -> list[TodoItem]:
    """Reconstruct deep-copied thread todos valid at ``slice_index``.

    When ``slice_index`` is at or beyond the end of ``resolved_events``, or when no
    successful todo tool calls occurred at or after ``slice_index``, returns deep copies
    of ``target_thread.todos``. Otherwise, replays successful todo mutations strictly
    before ``slice_index`` to undo mutations that happened after the fork/rewind point.
    """
    clamped = max(0, min(slice_index, len(resolved_events)))
    if clamped >= len(resolved_events):
        return [t.model_copy(deep=True) for t in target_thread.todos]

    ops = _extract_todo_ops(resolved_events)
    if not any(op.result_index >= clamped for op in ops):
        return [t.model_copy(deep=True) for t in target_thread.todos]

    existing_by_id = {t.id: t for t in target_thread.todos}
    replayed: list[TodoItem] = []

    for op in ops:
        if op.result_index >= clamped:
            break
        if op.tool_name == "create_todo_item":
            args = _normalize_alias_fields(
                op.args, _CREATE_TODO_ALIASES, str_id_fields=("parent_id",)
            )
            content = args.get("content")
            if not isinstance(content, str):
                continue
            raw_status = args.get("status")
            status = str(raw_status) if raw_status is not None else "pending"
            raw_parent = args.get("parent_id")
            parent_id = str(raw_parent) if raw_parent is not None else None
            existing = existing_by_id.get(op.created_id) if op.created_id else None
            created_at = (
                existing.created_at
                if existing is not None
                else _parse_event_timestamp(op.timestamp)
            )
            _apply_create_todo(
                replayed,
                content=content,
                status=status,
                parent_id=parent_id,
                item_id=op.created_id,
                created_at=created_at,
            )
        elif op.tool_name == "edit_todo_item":
            args = _normalize_alias_fields(
                op.args, _EDIT_TODO_ALIASES, str_id_fields=("id", "new_parent")
            )
            raw_id = args.get("id")
            if raw_id is None:
                continue
            raw_pos = args.get("new_position")
            pos_val: int | None = None
            if raw_pos is not None:
                try:
                    pos_val = int(raw_pos)
                except (TypeError, ValueError):
                    pos_val = None
            raw_new_content = args.get("new_content")
            raw_new_status = args.get("new_status")
            raw_new_parent = args.get("new_parent")
            _apply_edit_todo(
                replayed,
                id=str(raw_id),
                new_content=str(raw_new_content) if raw_new_content is not None else None,
                new_status=str(raw_new_status) if raw_new_status is not None else None,
                new_parent=str(raw_new_parent) if raw_new_parent is not None else None,
                new_position=pos_val,
            )
        elif op.tool_name == "delete_todo_item":
            args = _normalize_alias_fields(op.args, _DELETE_TODO_ALIASES, str_id_fields=("id",))
            raw_id = args.get("id")
            if raw_id is not None:
                _apply_delete_todo(replayed, id=str(raw_id))

    return replayed


@dataclass
class _TodoBatchGate:
    """Coordinates execution of parallel todo tool calls in AIMessage.tool_calls order."""

    arrived: dict[str, asyncio.Event]
    done: dict[str, asyncio.Event]
    finished: set[str]


_CREATE_TODO_ALIASES: dict[str, tuple[str, ...]] = {
    "content": ("text", "title", "task", "description", "new_content"),
    "status": ("state", "new_status"),
    "parent_id": ("parent", "new_parent", "new_parent_id"),
}

_EDIT_TODO_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("todo_id", "item_id"),
    "new_content": ("content", "text", "title", "task", "description"),
    "new_status": ("status", "state"),
    "new_parent": ("parent_id", "parent", "new_parent_id"),
    "new_position": ("position", "pos", "index"),
}

_DELETE_TODO_ALIASES: dict[str, tuple[str, ...]] = {
    "id": ("todo_id", "item_id"),
}


def _normalize_alias_fields(
    data: Any,
    alias_map: Mapping[str, tuple[str, ...]],
    *,
    str_id_fields: tuple[str, ...] = (),
) -> Any:
    """Copy a mapping and populate missing/None canonical keys from alias keys."""
    if not isinstance(data, Mapping):
        return data
    d = dict(data)
    for canonical, aliases in alias_map.items():
        if canonical not in d or d[canonical] is None:
            for alt in aliases:
                if alt in d and d[alt] is not None:
                    d[canonical] = d[alt]
                    break
    for field in str_id_fields:
        if field in d and isinstance(d[field], int) and not isinstance(d[field], bool):
            d[field] = str(d[field])
    return d


class CreateTodoItemInput(BaseModel):
    """Input arguments for create_todo_item."""

    content: str = Field(description="Description of the task to create.")
    status: str = Field(default="pending", description="Initial status: pending, wip, or done.")
    parent_id: str | None = Field(default=None, description="Optional 4-hex parent item ID.")

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        normalized = _normalize_alias_fields(
            data, _CREATE_TODO_ALIASES, str_id_fields=("parent_id",)
        )
        if isinstance(normalized, dict) and normalized.get("status") is None:
            normalized.pop("status", None)
        return normalized


class EditTodoItemInput(BaseModel):
    """Input arguments for edit_todo_item."""

    id: str = Field(description="4-hex ID of the todo item to edit or move.")
    new_content: str | None = Field(default=None, description="Updated task description.")
    new_status: str | None = Field(
        default=None, description="Updated status: pending, wip, done, or abandoned."
    )
    new_parent: str | None = Field(
        default=None, description="Optional new parent ID, or 'root' to promote to top-level."
    )
    new_position: int | None = Field(
        default=None, description="Optional 1-based insertion position in destination sibling list."
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        return _normalize_alias_fields(
            data, _EDIT_TODO_ALIASES, str_id_fields=("id", "new_parent")
        )


class DeleteTodoItemInput(BaseModel):
    """Input arguments for delete_todo_item."""

    id: str = Field(description="4-hex ID of the todo item to delete.")

    @model_validator(mode="before")
    @classmethod
    def _normalize_aliases(cls, data: Any) -> Any:
        return _normalize_alias_fields(data, _DELETE_TODO_ALIASES, str_id_fields=("id",))


class SeamusTodoMiddleware(AgentMiddleware[Any, Any, Any]):
    """Native task planning middleware providing atomic create, edit, and delete tools."""

    def __init__(
        self,
        get_thread: Callable[[], Thread | None],
        workspace_manager: GitWorkspaceManager,
        agent_id: UUID,
        session_id: UUID,
        on_todos_changed: Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.get_thread = get_thread
        self.workspace_manager = workspace_manager
        self.agent_id = agent_id
        self.session_id = session_id
        self.on_todos_changed = on_todos_changed
        self._sync_lock = threading.RLock()
        self._lock_token = uuid4().hex
        self._async_lock: asyncio.Lock | None = None
        self._async_lock_loop: asyncio.AbstractEventLoop | None = None
        self._active_batches: dict[tuple[str, ...], _TodoBatchGate] = {}

        self.tools: list[BaseTool] = [
            StructuredTool.from_function(
                name="create_todo_item",
                description=(
                    "Create a new task item in your active plan. Specify content, optional "
                    "status (pending, wip, done), and optional parent_id for subtasks."
                ),
                func=self.handle_create_todo_item,
                coroutine=self.ahandle_create_todo_item,
                args_schema=CreateTodoItemInput,
            ),
            StructuredTool.from_function(
                name="edit_todo_item",
                description=(
                    "Update or move an existing task item by its 4-hex id (provide at least one "
                    "of new_content, new_status, new_parent, new_position). Auto-state rules: "
                    "closing a parent (done/abandoned) closes WIP children and abandons pending "
                    "children; adding/reopening open children under a done parent reverts "
                    "ancestors to wip; done items cannot become abandoned."
                ),
                func=self.handle_edit_todo_item,
                coroutine=self.ahandle_edit_todo_item,
                args_schema=EditTodoItemInput,
            ),
            StructuredTool.from_function(
                name="delete_todo_item",
                description="Delete a task item and all of its subtasks by its 4-hex id.",
                func=self.handle_delete_todo_item,
                coroutine=self.ahandle_delete_todo_item,
                args_schema=DeleteTodoItemInput,
            ),
        ]

    def _get_async_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        if self._async_lock is None or self._async_lock_loop is not loop:
            self._async_lock = asyncio.Lock()
            self._async_lock_loop = loop
            self._active_batches.clear()
        return self._async_lock

    @staticmethod
    def _extract_pending_todo_batch(
        request: ToolCallRequest,
    ) -> tuple[tuple[str, ...], int, str] | None:
        raw_tc = getattr(request, "tool_call", None)
        if not isinstance(raw_tc, Mapping):
            return None
        call_id = str(raw_tc.get("id") or "")
        if not call_id:
            return None

        state = getattr(request, "state", None)
        messages: Any = (
            state.get("messages")
            if isinstance(state, Mapping)
            else getattr(state, "messages", None)
        )
        if not isinstance(messages, Sequence) or isinstance(messages, str | bytes):
            return None

        completed_ids: set[str] = set()
        target_tool_calls: Sequence[Any] | None = None
        for msg in reversed(messages):
            tc_id = (
                msg.get("tool_call_id")
                if isinstance(msg, Mapping)
                else getattr(msg, "tool_call_id", None)
            )
            if tc_id:
                completed_ids.add(str(tc_id))
                continue

            tcs = (
                msg.get("tool_calls")
                if isinstance(msg, Mapping)
                else getattr(msg, "tool_calls", None)
            )
            if isinstance(tcs, Sequence) and not isinstance(tcs, str | bytes) and tcs:
                if any(
                    isinstance(tc, Mapping) and str(tc.get("id") or "") == call_id for tc in tcs
                ):
                    target_tool_calls = tcs
                    break

        if target_tool_calls is None:
            return None

        pending_todo_ids = [
            str(tc["id"])
            for tc in target_tool_calls
            if isinstance(tc, Mapping)
            and str(tc.get("name") or "") in TODO_TOOL_NAMES
            and tc.get("id")
            and str(tc["id"]) not in completed_ids
        ]
        if (
            len(pending_todo_ids) <= 1
            or call_id not in pending_todo_ids
            or len(set(pending_todo_ids)) != len(pending_todo_ids)
        ):
            return None

        batch_key = tuple(pending_todo_ids)
        return batch_key, pending_todo_ids.index(call_id), call_id

    @staticmethod
    def _extract_tool_name(request: ToolCallRequest) -> str:
        raw_tc = getattr(request, "tool_call", None)
        if isinstance(raw_tc, Mapping):
            name = raw_tc.get("name")
            if name:
                return str(name)
        tool = getattr(request, "tool", None)
        return str(getattr(tool, "name", "") or "")

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        """Serialize synchronous todo tool calls to preserve deterministic ordering."""
        if self._extract_tool_name(request) in TODO_TOOL_NAMES:
            with self._sync_lock:
                return handler(request)
        return handler(request)

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        """Serialize async todo tool calls in AIMessage.tool_calls order."""
        if self._extract_tool_name(request) not in TODO_TOOL_NAMES:
            return await handler(request)

        lock = self._get_async_lock()
        batch_info = self._extract_pending_todo_batch(request)
        if batch_info is None:
            async with lock:
                token = _IN_TODO_ASYNC_LOCK.set(self._lock_token)
                try:
                    return await handler(request)
                finally:
                    _IN_TODO_ASYNC_LOCK.reset(token)

        batch_key, idx, call_id = batch_info
        gate = self._active_batches.get(batch_key)
        if gate is None:
            if len(self._active_batches) >= 32:
                self._active_batches.pop(next(iter(self._active_batches)))
            gate = _TodoBatchGate(
                arrived={cid: asyncio.Event() for cid in batch_key},
                done={cid: asyncio.Event() for cid in batch_key},
                finished=set(),
            )
            self._active_batches[batch_key] = gate

        gate.arrived[call_id].set()
        try:
            if idx > 0:
                prev_id = batch_key[idx - 1]
                try:
                    await asyncio.wait_for(gate.arrived[prev_id].wait(), timeout=5.0)
                    await gate.done[prev_id].wait()
                except TimeoutError:
                    logger.debug(
                        "Timed out waiting for preceding todo tool call %s before %s",
                        prev_id,
                        call_id,
                    )

            async with lock:
                token = _IN_TODO_ASYNC_LOCK.set(self._lock_token)
                try:
                    return await handler(request)
                finally:
                    _IN_TODO_ASYNC_LOCK.reset(token)
        finally:
            gate.done[call_id].set()
            gate.finished.add(call_id)
            if len(gate.finished) >= len(batch_key):
                self._active_batches.pop(batch_key, None)

    def _get_active_thread(self) -> Thread:
        thread = self.get_thread()
        if thread is None:
            raise RuntimeError("No active thread available for task planning operation.")
        return thread

    async def _apersist_and_notify(self, thread: Thread) -> None:
        raw_todos = [t.model_dump(mode="json") for t in thread.todos]
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            repo = SqlPersistenceRepository()
            async with repo.db.transaction() as conn:
                await repo.update_thread_todos(conn, thread_id=thread.id, todos_json=raw_todos)
        except Exception:
            logger.debug("SQL todo persistence failed for thread %s", thread.id, exc_info=True)
        if self.on_todos_changed:
            self.on_todos_changed()

    def _persist_and_notify(self, thread: Thread) -> None:
        raw_todos = [t.model_dump(mode="json") for t in thread.todos]
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.sql_checkpointer import _run_coro_sync

            async def _persist() -> None:
                repo = SqlPersistenceRepository()
                async with repo.db.transaction() as conn:
                    await repo.update_thread_todos(conn, thread_id=thread.id, todos_json=raw_todos)

            _run_coro_sync(_persist())
        except Exception:
            logger.debug("SQL todo persistence failed for thread %s", thread.id, exc_info=True)
        if self.on_todos_changed:
            self.on_todos_changed()

    def handle_create_todo_item(
        self,
        content: str,
        status: str = "pending",
        parent_id: str | None = None,
    ) -> str:
        """Create a new task planning item."""
        with self._sync_lock:
            thread = self._get_active_thread()
            new_item, msg = _apply_create_todo(
                thread.todos,
                content=content,
                status=status,
                parent_id=parent_id,
            )
            if new_item is not None:
                self._persist_and_notify(thread)
            return msg

    async def ahandle_create_todo_item(
        self,
        content: str,
        status: str = "pending",
        parent_id: str | None = None,
    ) -> str:
        """Create a new task planning item asynchronously with serialized persistence."""
        already_locked = _IN_TODO_ASYNC_LOCK.get() == self._lock_token
        if already_locked:
            with self._sync_lock:
                thread = self._get_active_thread()
                new_item, msg = _apply_create_todo(
                    thread.todos,
                    content=content,
                    status=status,
                    parent_id=parent_id,
                )
            if new_item is not None:
                await self._apersist_and_notify(thread)
            return msg

        async with self._get_async_lock():
            with self._sync_lock:
                thread = self._get_active_thread()
                new_item, msg = _apply_create_todo(
                    thread.todos,
                    content=content,
                    status=status,
                    parent_id=parent_id,
                )
            if new_item is not None:
                await self._apersist_and_notify(thread)
            return msg

    def handle_edit_todo_item(
        self,
        id: str,
        new_content: str | None = None,
        new_status: str | None = None,
        new_parent: str | None = None,
        new_position: int | None = None,
    ) -> str:
        """Update or move an existing task item."""
        with self._sync_lock:
            thread = self._get_active_thread()
            ok, msg = _apply_edit_todo(
                thread.todos,
                id=id,
                new_content=new_content,
                new_status=new_status,
                new_parent=new_parent,
                new_position=new_position,
            )
            if ok:
                self._persist_and_notify(thread)
            return msg

    async def ahandle_edit_todo_item(
        self,
        id: str,
        new_content: str | None = None,
        new_status: str | None = None,
        new_parent: str | None = None,
        new_position: int | None = None,
    ) -> str:
        """Update or move an existing task item asynchronously with serialized persistence."""
        already_locked = _IN_TODO_ASYNC_LOCK.get() == self._lock_token
        if already_locked:
            with self._sync_lock:
                thread = self._get_active_thread()
                ok, msg = _apply_edit_todo(
                    thread.todos,
                    id=id,
                    new_content=new_content,
                    new_status=new_status,
                    new_parent=new_parent,
                    new_position=new_position,
                )
            if ok:
                await self._apersist_and_notify(thread)
            return msg

        async with self._get_async_lock():
            with self._sync_lock:
                thread = self._get_active_thread()
                ok, msg = _apply_edit_todo(
                    thread.todos,
                    id=id,
                    new_content=new_content,
                    new_status=new_status,
                    new_parent=new_parent,
                    new_position=new_position,
                )
            if ok:
                await self._apersist_and_notify(thread)
            return msg

    def handle_delete_todo_item(self, id: str) -> str:
        """Delete an item and all its subtasks."""
        with self._sync_lock:
            thread = self._get_active_thread()
            ok, msg = _apply_delete_todo(thread.todos, id=id)
            if ok:
                self._persist_and_notify(thread)
            return msg

    async def ahandle_delete_todo_item(self, id: str) -> str:
        """Delete an item and all its subtasks asynchronously with serialized persistence."""
        already_locked = _IN_TODO_ASYNC_LOCK.get() == self._lock_token
        if already_locked:
            with self._sync_lock:
                thread = self._get_active_thread()
                ok, msg = _apply_delete_todo(thread.todos, id=id)
            if ok:
                await self._apersist_and_notify(thread)
            return msg

        async with self._get_async_lock():
            with self._sync_lock:
                thread = self._get_active_thread()
                ok, msg = _apply_delete_todo(thread.todos, id=id)
            if ok:
                await self._apersist_and_notify(thread)
            return msg
