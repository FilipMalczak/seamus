"""Render a session's merged timeline as PR-pasteable Markdown.

The renderer is deliberately free of FastAPI, SQL and session loading: the route
hydrates the data and passes plain schemas in, which keeps both halves testable in
isolation. ``build_session_timeline`` is the only part that understands the domain
model, and it never mutates it.

The merge is required because each Attempt's render already re-emits the events it
inherited from its parent (zero-copy prefix slicing). Concatenating Attempts would
duplicate the whole shared conversation, so the child timeline is spliced into its
parent at the fork anchor and the superseded tail becomes a ``Rewound`` block.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal

from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.harness.messages import (
    build_attempt_chat_messages,
    compute_hidden_before_map,
    extract_typed_bubbles,
)
from seamus.server.schemas import (
    ChatMessageResponse,
    HiddenContentSummarySchema,
    MessagePartSchema,
)

BubbleKind = Literal[
    "user",
    "text",
    "reasoning",
    "tool_call",
    "artifact",
    "thread_transition",
    "attempt_transition",
    "error",
    "inference_stopped",
    "health",
    "daemon",
    "comment",
]


@dataclass(frozen=True)
class TimelineBubble:
    """One renderable bubble in the merged timeline."""

    bubble_id: str
    kind: BubbleKind
    message: ChatMessageResponse
    part: MessagePartSchema | None = None
    hidden_before: HiddenContentSummarySchema | None = None


@dataclass(frozen=True)
class Rewound:
    """Bubbles an Attempt fork discarded, kept for provenance instead of deleted."""

    items: list[TimelineItem]
    to_attempt_index: int
    trigger: str
    trigger_reason: str | None = None


TimelineItem = TimelineBubble | Rewound


@dataclass(frozen=True)
class TranscriptOptions:
    """Switches controlling which elements appear in the exported Markdown."""

    include_header: bool = True
    include_synthetic: bool = True
    include_supervisory: bool = True
    include_artifacts: bool = True
    include_health: bool = False
    include_errors: bool = True
    include_inference_stopped: bool = True
    include_daemons: bool = True
    include_comments: bool = True
    include_reasoning: bool = False
    include_tool_calls: bool = False
    include_timestamps: bool = False
    include_hidden_summaries: bool = True
    include_rewound: bool = True
    max_message_chars: int = 1000


@dataclass(frozen=True)
class BranchMarker:
    """A session-branch indicator anchored to an inherited bubble id."""

    anchor_bubble_id: str
    parent_session_name: str | None
    position: Literal["before", "after"] = "after"


@dataclass(frozen=True)
class TranscriptContext:
    """Pre-formatted session metadata; the renderer never resolves anything itself."""

    agent_name: str | None
    session_name: str | None
    session_id: str
    attempt_index: int
    attempt_count: int
    attempt_status: str
    thread_count: int
    model_name: str | None
    provider_format: str | None
    created_at: str
    last_touched_at: str
    usage: dict[str, Any] | None = None
    artifact_titles: dict[str, str] = field(default_factory=dict)
    branches: tuple[BranchMarker, ...] = ()


PRESETS: dict[str, TranscriptOptions] = {
    "pr": TranscriptOptions(
        include_header=False,
        include_artifacts=False,
        include_hidden_summaries=False,
        include_rewound=False,
        include_daemons=False,
        max_message_chars=1000,
    ),
    "showcase": TranscriptOptions(),
    "audit": TranscriptOptions(
        include_health=True,
        include_reasoning=True,
        include_tool_calls=True,
        include_timestamps=True,
        max_message_chars=0,
    ),
    "minimal": TranscriptOptions(
        include_header=False,
        include_artifacts=False,
        include_hidden_summaries=False,
        include_rewound=False,
        include_daemons=False,
        include_comments=False,
        max_message_chars=0,
    ),
}

DEFAULT_PRESET = "pr"


# --------------------------------------------------------------------------------------
# Timeline construction
# --------------------------------------------------------------------------------------


def _typed_kind(kind: str, message: ChatMessageResponse) -> BubbleKind:
    if kind == "transition":
        return "thread_transition" if message.threadTransition is not None else "attempt_transition"
    return kind  # type: ignore[return-value]


def _part_for_bubble(bubble_id: str, message: ChatMessageResponse) -> MessagePartSchema | None:
    for part in message.parts or []:
        if part.id == bubble_id:
            return part
    # Legacy messages without ``parts`` are addressed by synthetic ids
    # (``<msg>-text`` / ``<msg>-reasoning``); their bodies live on the message.
    return None


def _attempt_items(
    attempt: Any,
    session: Any,
    ids: Mapping[str, Any],
    options: TranscriptOptions,
) -> list[TimelineItem]:
    messages = build_attempt_chat_messages(attempt, attempts_by_id=dict(ids), session=session)
    hidden_map: dict[str, HiddenContentSummarySchema] = {}
    if options.include_hidden_summaries:
        hidden_map, _trailing = compute_hidden_before_map(
            messages,
            include_reasoning=options.include_reasoning,
            include_tool_calls=options.include_tool_calls,
        )
    items: list[TimelineItem] = []
    for bubble_id, msg_index, raw_kind in extract_typed_bubbles(messages):
        message = messages[msg_index]
        kind = _typed_kind(raw_kind, message)
        items.append(
            TimelineBubble(
                bubble_id=bubble_id,
                kind=kind,
                message=message,
                part=_part_for_bubble(bubble_id, message),
                hidden_before=hidden_map.get(bubble_id),
            )
        )
    return items


def _head_attempt(session: Any, ids: Mapping[str, Any]) -> Any | None:
    head = getattr(session, "head_attempt", None)
    if head is not None and str(getattr(head, "id", "")) in ids:
        return head
    head_id = getattr(session, "head_attempt_id", None)
    if head_id is not None and str(head_id) in ids:
        return ids[str(head_id)]
    if not ids:
        return None
    return max(ids.values(), key=lambda a: (int(getattr(a, "index", 1)), str(a.id)))


def build_session_timeline(
    session: Any,
    *,
    attempts_by_id: Mapping[str, Any] | None = None,
    options: TranscriptOptions | None = None,
) -> list[TimelineItem]:
    """Merge the head Attempt's ancestor chain into one ordered, de-duplicated timeline."""
    opts = options or TranscriptOptions()
    raw_map: Mapping[str, Any] = attempts_by_id or getattr(session, "attempts", {}) or {}
    ids: dict[str, Any] = {str(key): value for key, value in raw_map.items()}
    memo: dict[str, list[TimelineItem]] = {}

    def merge(attempt: Any, visited: frozenset[str]) -> list[TimelineItem]:
        key = str(attempt.id)
        if key in memo:
            return memo[key]
        items = _attempt_items(attempt, session, ids, opts)
        parent_id = getattr(attempt, "parent_attempt_id", None)
        parent = ids.get(str(parent_id)) if parent_id is not None else None
        if parent is None or str(parent_id) in visited:
            memo[key] = items
            return items

        parent_items = merge(parent, visited | {key})
        marker: TimelineBubble | None = None
        marker_index: int | None = None
        for index, item in enumerate(items):
            if not isinstance(item, TimelineBubble) or item.kind != "attempt_transition":
                continue
            transition = item.message.attemptTransition
            if transition is not None and transition.toAttemptId == key:
                marker = item
                marker_index = index
                break
        if marker is None or marker_index is None:
            memo[key] = items
            return items

        shared_ids = [
            item.bubble_id for item in items[:marker_index] if isinstance(item, TimelineBubble)
        ]
        anchor: int | None = None
        if shared_ids:
            target = shared_ids[-1]
            for index, item in enumerate(parent_items):
                if isinstance(item, TimelineBubble) and item.bubble_id == target:
                    anchor = index
        if anchor is None:
            merged = parent_items + items[marker_index:]
            memo[key] = merged
            return merged

        dropped = parent_items[anchor + 1 :]
        merged = list(parent_items[: anchor + 1])
        if dropped:
            transition = marker.message.attemptTransition
            merged.append(
                Rewound(
                    items=dropped,
                    to_attempt_index=int(getattr(attempt, "index", 1)),
                    trigger=str(getattr(transition, "trigger", "") or "fork"),
                    trigger_reason=(
                        getattr(transition, "triggerReason", None)
                        or getattr(transition, "failureReason", None)
                    ),
                )
            )
        merged.extend(items[marker_index:])
        memo[key] = merged
        return merged

    head = _head_attempt(session, ids)
    if head is None:
        return []
    return merge(head, frozenset())


# --------------------------------------------------------------------------------------
# Rendering helpers
# --------------------------------------------------------------------------------------


def _format_timestamp(raw: str | None) -> str | None:
    if not raw:
        return None
    text = raw.strip()
    if not text:
        return None
    candidate = text[:-1] + "+00:00" if text.endswith("Z") else text
    try:
        parsed = datetime.fromisoformat(candidate)
    except ValueError:
        return text
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC).strftime("%Y-%m-%d %H:%M:%S UTC")


def _format_cost(value: float | None) -> str:
    if value is None:
        return "—"
    if value == 0:
        return "$0.00"
    if 0 < value < 0.0001:
        return "< $0.0001"
    return f"${value:.4f}"


def _format_provenance(sources: Sequence[str] | None) -> str:
    unique = {source for source in (sources or []) if source in ("provider", "estimated")}
    if not unique:
        return "unavailable"
    if len(unique) > 1:
        return "mixed"
    return "provider" if "provider" in unique else "estimated"


def _truncate(body: str, max_chars: int) -> str:
    """Keep ``max_chars`` of content as ``head + tail`` around an elision marker.

    Both ends are kept because the informative part of a long message is often
    its conclusion, not its opening. The head takes ``max_chars // 2`` and the
    tail takes the remainder, so an odd budget rounds up at the tail.
    """
    if max_chars <= 0 or len(body) <= max_chars:
        return body
    elided = len(body) - max_chars
    head_chars = max_chars // 2
    tail_chars = max_chars - head_chars
    plural = "" if elided == 1 else "s"
    parts = [
        body[:head_chars].rstrip(),
        f"_[… elided {elided} character{plural}]_",
        body[len(body) - tail_chars :].lstrip(),
    ]
    return "\n\n".join(part for part in parts if part)


def _quote(text: str) -> str:
    return "\n".join(f"> {line}" if line else ">" for line in text.split("\n"))


def _role_block(heading: str, body: str, max_chars: int, suffix: str = "") -> str:
    """Render one speaker block under a level-1 heading.

    A continued assistant run passes ``heading=""``: the text belongs to the
    ``# Assistant`` block that opened the run, so repeating the header would
    break the reader's sense of one reply.
    """
    text = _truncate(body, max_chars).strip("\n")
    if not heading:
        return text.rstrip()
    return f"# {heading}{suffix}\n\n{text}".rstrip()


def _strip_indicator(text: str, indicator: str) -> str:
    if text.startswith(indicator):
        return text[len(indicator) :].strip()
    if text[: len(indicator)].upper() == indicator.upper():
        return text[len(indicator) :].strip()
    return text.strip()


def _hidden_label(summary: HiddenContentSummarySchema | None) -> str | None:
    if summary is None:
        return None
    segments: list[str] = []
    if summary.reasoningCount > 0:
        plural = "" if summary.reasoningCount == 1 else "s"
        segments.append(f"{summary.reasoningCount} reasoning section{plural}")
    if summary.toolCallCount > 0:
        plural = "" if summary.toolCallCount == 1 else "s"
        segments.append(f"{summary.toolCallCount} tool call{plural}")
    return ", ".join(segments) if segments else None


def _attempt_line(message: ChatMessageResponse) -> str | None:
    transition = message.attemptTransition
    if transition is None:
        return None
    from_index = transition.fromAttemptIndex
    to_index = transition.toAttemptIndex
    reason = transition.failureReason or transition.triggerReason
    if reason and len(reason) > 120:
        reason = f"{reason[:117]}..."
    is_failed = transition.fromAttemptStatus == "FAILED" or bool(transition.failureReason)

    if is_failed:
        follow_up = {
            "recovery": f"Auto-recovered as Attempt #{to_index}",
            "retry": f"Retried as Attempt #{to_index}",
            "reconfigure": f"Reconfigured → Attempt #{to_index}",
        }.get(transition.trigger, f"Attempt #{to_index} ({transition.trigger})")
        segments = [f"**Attempt #{from_index if from_index is not None else '?'} failed here**"]
        segments.append(follow_up)
        if transition.failureErrorType:
            segments.append(f"`{transition.failureErrorType}`")
        if reason:
            segments.append(reason)
    elif transition.trigger in ("recovery", "retry"):
        segments = [
            f"**Attempt #{from_index if from_index is not None else '?'} forked here "
            f"→ Attempt #{to_index}**"
        ]
        if reason:
            segments.append(reason)
    elif transition.trigger == "reconfigure":
        segments = [f"**Reconfigured → Attempt #{to_index}**"]
        if reason:
            segments.append(reason)
    else:
        segments = [f"**Attempt #{to_index} ({transition.trigger})**"]
        if reason:
            segments.append(reason)
    return f"--- {' · '.join(segments)} ---"


def _thread_line(message: ChatMessageResponse) -> str | None:
    transition = message.threadTransition
    if transition is None:
        return None
    name = transition.threadName or transition.threadId[:8]
    label = transition.modeLabel or transition.mode
    if label:
        return f"--- **Thread:** `{name}` · {label} ---"
    return f"--- **Thread:** `{name}` ---"


class _Renderer:
    """Stateful Markdown emitter: only the assistant-label run state is retained."""

    def __init__(self, options: TranscriptOptions, context: TranscriptContext | None) -> None:
        self.options = options
        self.context = context
        self._previous: str | None = None

    # -- generic blocks -----------------------------------------------------------------

    def _timestamp_suffix(self, message: ChatMessageResponse) -> str:
        if not self.options.include_timestamps:
            return ""
        stamp = _format_timestamp(message.timestamp)
        return f" · {stamp}" if stamp else ""

    def _branch_markers(self, bubble_id: str, position: Literal["before", "after"]) -> list[str]:
        if self.context is None:
            return []
        blocks: list[str] = []
        for marker in self.context.branches:
            if marker.anchor_bubble_id != bubble_id or marker.position != position:
                continue
            name = marker.parent_session_name or "an earlier session"
            blocks.append(f"↳ *Branched off from session “{name}” here*")
        return blocks

    def _rewound(self, item: Rewound) -> str:
        summary = f"⤺ Rewound {len(item.items)} messages before Attempt #{item.to_attempt_index}"
        if item.trigger:
            summary += f" ({item.trigger})"
        if not self.options.include_rewound:
            return f"_{summary}._"
        body = self._render_items(item.items)
        if body:
            return (
                f"<details>\n<summary>{summary}</summary>\n\n"
                f"> *Discarded by the fork — kept here for provenance.*\n\n"
                f"{body}\n\n</details>"
            )
        return (
            f"<details>\n<summary>{summary}</summary>\n\n"
            f"> *Discarded by the fork — kept here for provenance.*\n\n</details>"
        )

    def _bubble(self, item: TimelineBubble) -> list[str]:
        blocks: list[str] = []
        hidden = _hidden_label(item.hidden_before)
        if hidden:
            blocks.append(f"_{hidden}_")
        blocks.extend(self._branch_markers(item.bubble_id, "before"))

        kind = item.kind
        message = item.message
        if kind == "user":
            blocks.extend(self._user(message))
        elif kind == "text":
            blocks.extend(self._assistant(message, item.part))
        elif kind == "reasoning":
            blocks.extend(self._reasoning(message, item.part))
        elif kind == "tool_call":
            blocks.extend(self._tool_call(item))
        elif kind == "artifact":
            blocks.extend(self._artifact(item.part))
        elif kind == "thread_transition":
            line = _thread_line(message)
            if line:
                blocks.append(line)
        elif kind == "attempt_transition":
            line = _attempt_line(message)
            if line:
                blocks.append(line)
        elif kind == "error" and self.options.include_errors:
            blocks.extend(self._run_error(message))
        elif kind == "inference_stopped" and self.options.include_inference_stopped:
            blocks.extend(self._inference_stopped(message))
        elif kind == "health" and self.options.include_health:
            blocks.extend(self._health(message))
        elif kind == "daemon" and self.options.include_daemons:
            blocks.extend(self._daemon(message))
        elif kind == "comment" and self.options.include_comments:
            blocks.extend(self._comment(message))

        blocks.extend(self._branch_markers(item.bubble_id, "after"))
        return blocks

    # -- element renderers --------------------------------------------------------------

    def _user(self, message: ChatMessageResponse) -> list[str]:
        text = message.text or ""
        is_synthetic = (
            text.startswith(SYNTHETIC_MESSAGE_INDICATOR)
            or text[: len(SYNTHETIC_MESSAGE_INDICATOR)].upper()
            == SYNTHETIC_MESSAGE_INDICATOR.upper()
        )
        is_supervisory = (
            text.startswith(SUPERVISORY_MESSAGE_INDICATOR)
            or text[: len(SUPERVISORY_MESSAGE_INDICATOR)].upper()
            == SUPERVISORY_MESSAGE_INDICATOR.upper()
        )
        self._previous = "user"
        if is_synthetic:
            if not self.options.include_synthetic:
                return []
            return [
                _role_block(
                    "Synthetic event",
                    _strip_indicator(text, SYNTHETIC_MESSAGE_INDICATOR),
                    self.options.max_message_chars,
                    self._timestamp_suffix(message),
                )
            ]
        if is_supervisory:
            if not self.options.include_supervisory:
                return []
            return [
                _role_block(
                    "Supervisor",
                    _strip_indicator(text, SUPERVISORY_MESSAGE_INDICATOR),
                    self.options.max_message_chars,
                    self._timestamp_suffix(message),
                )
            ]
        body = _truncate(text, self.options.max_message_chars)
        return [_role_block("User", body, 0, self._timestamp_suffix(message))]

    def _assistant(self, message: ChatMessageResponse, part: MessagePartSchema | None) -> list[str]:
        body = part.content if part is not None and part.content is not None else message.text
        body = _truncate(body or "", self.options.max_message_chars)
        heading = "" if self._previous == "assistant_text" else "Assistant"
        self._previous = "assistant_text"
        return [_role_block(heading, body, 0, self._timestamp_suffix(message))]

    def _reasoning(self, message: ChatMessageResponse, part: MessagePartSchema | None) -> list[str]:
        if not self.options.include_reasoning:
            return []
        body = part.content if part is not None and part.content is not None else message.reasoning
        body = _truncate((body or "").strip(), self.options.max_message_chars)
        self._previous = "reasoning"
        return [f"> **Reasoning**{self._timestamp_suffix(message)}\n>\n{_quote(body)}"]

    def _tool_call(self, item: TimelineBubble) -> list[str]:
        if not self.options.include_tool_calls:
            return []
        part = item.part
        record = part.toolCall if part is not None and part.toolCall is not None else None
        if record is None:
            for candidate in item.message.toolCalls or []:
                if part is None or candidate.id == part.id:
                    record = candidate
                    break
        if record is None:
            return []
        self._previous = "tool"
        return [f"- Tool: `{record.name}` ({record.status}){self._timestamp_suffix(item.message)}"]

    def _artifact(self, part: MessagePartSchema | None) -> list[str]:
        if not self.options.include_artifacts or part is None or not part.artifact:
            return []
        meta = part.artifact
        uuid = str(meta.get("uuid") or "")
        kind = str(meta.get("kind") or meta.get("family") or "artifact")
        title = None
        if self.context is not None:
            title = self.context.artifact_titles.get(uuid)
        title = title or str(meta.get("name") or uuid or "artifact")
        self._previous = "artifact"
        return [f"- Artifact: {kind} “{title}”"]

    def _run_error(self, message: ChatMessageResponse) -> list[str]:
        error = message.runError
        if error is None:
            return []
        self._previous = "error"
        if error.errorType:
            return [f"> **Run error** ({error.errorType}) — {error.message}"]
        return [f"> **Run error** — {error.message}"]

    def _inference_stopped(self, message: ChatMessageResponse) -> list[str]:
        stopped = message.inferenceStopped
        if stopped is None:
            return []
        self._previous = "inference_stopped"
        reason = stopped.reason.replace("_", " ")
        return [f"_Inference stopped: {reason} (last part: {stopped.lastPartKind})._"]

    def _health(self, message: ChatMessageResponse) -> list[str]:
        health = message.healthEvent
        if health is None:
            return []
        self._previous = "health"
        block = f"> **Health** {health.severity} · {health.signalKind} — {health.signalSummary}"
        if health.fixSummary:
            block += f"\n> Fix: {health.fixSummary}"
            if health.interventionStatus:
                block += f" ({health.interventionStatus})"
        return [block]

    def _daemon(self, message: ChatMessageResponse) -> list[str]:
        info = message.daemon
        if info is None:
            return []
        self._previous = "daemon"
        return [
            _role_block(
                f"{info.label} daemon",
                message.text or "",
                self.options.max_message_chars,
                self._timestamp_suffix(message),
            )
        ]

    def _comment(self, message: ChatMessageResponse) -> list[str]:
        comment = message.comment
        if comment is None:
            return []
        self._previous = "comment"
        body = _truncate(comment.text or message.text or "", self.options.max_message_chars)
        return [f"> **Comment**{self._timestamp_suffix(message)}\n>\n{_quote(body)}"]

    # -- traversal ----------------------------------------------------------------------

    def _render_items(self, items: Sequence[TimelineItem]) -> str:
        blocks: list[str] = []
        for item in items:
            if isinstance(item, Rewound):
                blocks.append(self._rewound(item))
                self._previous = None
                continue
            blocks.extend(self._bubble(item))
        return "\n\n".join(block for block in blocks if block)

    def render(self, timeline: Sequence[TimelineItem]) -> str:
        sections: list[str] = []
        if self.options.include_header and self.context is not None:
            sections.append(_render_header(self.context))
        body = self._render_items(timeline)
        if body:
            sections.append(body)
        text = "\n\n".join(section for section in sections if section)
        return f"{text}\n" if text else ""


def _render_header(context: TranscriptContext) -> str:
    name = context.session_name or context.session_id
    lines = [f"### Session: {name} · Attempt #{context.attempt_index}/{context.attempt_count}"]
    facts: list[str] = []
    if context.model_name:
        model = f"**Model:** `{context.model_name}`"
        if context.provider_format:
            model += f" via `{context.provider_format}`"
        facts.append(model)
    usage = context.usage
    if usage:
        cached = int(usage.get("cached_input_tokens") or 0)
        reasoning = int(usage.get("reasoning_tokens") or 0)
        bits = (
            f"{int(usage.get('input_tokens') or 0):,} in / "
            f"{int(usage.get('output_tokens') or 0):,} out"
        )
        if cached or reasoning:
            bits += f" (cached {cached:,}, reasoning {reasoning:,})"
        facts.append(f"**Tokens:** {bits}")
        cost_raw = usage.get("cost_usd")
        cost = _format_cost(float(cost_raw) if cost_raw is not None else None)
        facts.append(f"**Cost:** {cost} ({_format_provenance(usage.get('cost_sources'))})")
    if facts:
        lines.append(" · ".join(facts))
    lines.append(
        f"**Threads:** {context.thread_count} · **Status:** {context.attempt_status} · "
        f"**Started:** {context.created_at} · **Last activity:** {context.last_touched_at}"
    )
    lines.append("---")
    return "\n".join(lines)


def render_transcript(
    timeline: Sequence[TimelineItem],
    options: TranscriptOptions,
    context: TranscriptContext | None = None,
) -> str:
    """Render the merged timeline as Markdown ending in exactly one newline."""
    return _Renderer(options, context).render(timeline)
