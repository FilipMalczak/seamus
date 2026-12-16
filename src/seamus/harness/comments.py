"""Helpers for resolving comment anchors against resolved thread event streams."""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any
from uuid import UUID

from seamus.domain.entities import ThreadComment, comment_sort_key

SORT_ORDER_STEP = 1024


def _event_dict(ev: Any) -> dict[str, Any]:
    if hasattr(ev, "model_dump"):
        try:
            dumped = ev.model_dump(mode="json")
        except Exception:
            dumped = ev.model_dump()
        return dumped if isinstance(dumped, dict) else {}
    return ev if isinstance(ev, dict) else {}


def _event_ids(ev: Any) -> set[str]:
    data = _event_dict(ev)
    ids: set[str] = set()
    for key in (
        "id",
        "message_id",
        "messageId",
        "tool_call_id",
        "toolCallId",
        "parent_message_id",
        "parentMessageId",
    ):
        val = data.get(key)
        if val:
            ids.add(str(val))
    return ids


def find_bubble_event_span(
    events: Sequence[Any],
    bubble_id: str,
) -> tuple[int, int] | None:
    """Locate the inclusive ``(start_idx, end_idx)`` event span for a rendered bubble id."""
    if not bubble_id:
        return None
    from seamus.harness.messages import extract_branchable_bubbles

    candidates = [bubble_id]
    for suffix in ("-text", "-reasoning"):
        if bubble_id.endswith(suffix) and len(bubble_id) > len(suffix):
            candidates.append(bubble_id[: -len(suffix)])

    for bubble in extract_branchable_bubbles(list(events)):
        if bubble.rep_id in candidates or bubble.associated_ids.intersection(candidates):
            return (bubble.start_idx, bubble.end_idx)

    # Fallback for bubbles whose rendered id is derived directly from event ids
    # or synthetic prefixes (e.g. daemon-<id>, artifact-<id>, task-<run_id>).
    expanded: list[str] = []
    for candidate in candidates:
        expanded.append(candidate)
        for prefix in ("daemon-", "artifact-", "task-"):
            if candidate.startswith(prefix) and len(candidate) > len(prefix):
                expanded.append(candidate[len(prefix) :])

    for candidate in expanded:
        matched: list[int] = []
        for idx, ev in enumerate(events):
            data = _event_dict(ev)
            ids = _event_ids(ev)
            if data.get("subagent_run_id"):
                ids.add(str(data["subagent_run_id"]))
            if data.get("subagentRunId"):
                ids.add(str(data["subagentRunId"]))
            if candidate in ids:
                matched.append(idx)
        if matched:
            return (matched[0], matched[-1])
    return None


def resolve_anchor_seq(
    events: Sequence[Any],
    *,
    anchor_seq: int | None = None,
    after_bubble_id: str | None = None,
    before_bubble_id: str | None = None,
    after_comment_id: UUID | str | None = None,
    before_comment_id: UUID | str | None = None,
    comments: Sequence[ThreadComment] | None = None,
) -> int | None:
    """Resolve an explicit, bubble-relative, or comment-relative anchor to a boundary count.

    ``anchor_seq`` counts resolved events preceding the comment (0 = before the first
    event, ``len(events)`` = after the last). Returns ``None`` when a supplied bubble or
    comment id cannot be matched.
    """
    if after_bubble_id:
        span = find_bubble_event_span(events, after_bubble_id)
        if span is None:
            return None
        return span[1] + 1
    if before_bubble_id:
        span = find_bubble_event_span(events, before_bubble_id)
        if span is None:
            return None
        return span[0]
    if after_comment_id is not None:
        target = find_comment(comments or (), after_comment_id)
        if target is None:
            return None
        return max(0, min(target.anchor_seq, len(events)))
    if before_comment_id is not None:
        target = find_comment(comments or (), before_comment_id)
        if target is None:
            return None
        return max(0, min(target.anchor_seq, len(events)))
    if anchor_seq is not None:
        if anchor_seq < 0 or anchor_seq > len(events):
            return None
        return anchor_seq
    return 0


def comments_for_owning_thread_chain(
    resolved_comments: Sequence[ThreadComment],
    thread_id: UUID,
) -> list[ThreadComment]:
    """Filter comments owned directly by ``thread_id`` from a resolved comment list."""
    return [c for c in resolved_comments if c.thread_id == thread_id]


def find_comment(
    comments: Sequence[ThreadComment],
    comment_id: UUID | str,
) -> ThreadComment | None:
    target = str(comment_id)
    for comment in comments:
        if str(comment.id) == target:
            return comment
    return None


def compute_insertion_neighbors(
    siblings: Sequence[ThreadComment],
    *,
    after_comment_id: UUID | str | None = None,
    before_comment_id: UUID | str | None = None,
) -> tuple[ThreadComment | None, ThreadComment | None]:
    """Return ``(previous, next)`` siblings for an insertion at a given anchor."""
    ordered = sorted(siblings, key=comment_sort_key)
    if after_comment_id is not None:
        target = find_comment(ordered, after_comment_id)
        if target is None:
            return (None, None)
        idx = ordered.index(target)
        nxt = ordered[idx + 1] if idx + 1 < len(ordered) else None
        return (target, nxt)
    if before_comment_id is not None:
        target = find_comment(ordered, before_comment_id)
        if target is None:
            return (None, None)
        idx = ordered.index(target)
        prev = ordered[idx - 1] if idx > 0 else None
        return (prev, target)
    if ordered:
        return (ordered[-1], None)
    return (None, None)


def midpoint_sort_order(previous: ThreadComment | None, nxt: ThreadComment | None) -> int:
    """Pick a sort_order strictly between neighbors, or a boundary value."""
    if previous is None and nxt is None:
        return SORT_ORDER_STEP
    if previous is None:
        assert nxt is not None
        return nxt.sort_order // 2 if nxt.sort_order > 1 else nxt.sort_order - SORT_ORDER_STEP
    if nxt is None:
        return previous.sort_order + SORT_ORDER_STEP
    return (previous.sort_order + nxt.sort_order) // 2


def needs_renumber(
    previous: ThreadComment | None,
    nxt: ThreadComment | None,
) -> bool:
    if previous is None or nxt is None:
        return False
    return midpoint_sort_order(previous, nxt) in (previous.sort_order, nxt.sort_order)


__all__ = [
    "SORT_ORDER_STEP",
    "compute_insertion_neighbors",
    "comments_for_owning_thread_chain",
    "find_bubble_event_span",
    "find_comment",
    "midpoint_sort_order",
    "needs_renumber",
    "resolve_anchor_seq",
]
