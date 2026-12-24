"""Domain entities for agents, sessions, threads, and execution lifecycle."""

import re
import time
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any, Literal
from uuid import UUID, uuid4, uuid5

import coolname
from pydantic import BaseModel, Field, field_validator, model_validator

from seamus.config.models import AgentConfig
from seamus.domain.modes import ModeName, PlanPhase, normalize_mode_and_phase

SLUG_PATTERN = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")

JsonPrimitive = str | int | float | bool | None


def _validate_metadata_labels(values: Any) -> list[str]:
    if values is None:
        return []
    if not isinstance(values, (list, tuple)):
        msg = "Metadata labels must be a list of slug strings."
        raise ValueError(msg)
    normalized: list[str] = []
    seen: set[str] = set()
    for raw in values:
        if not isinstance(raw, str):
            msg = "Metadata labels must be strings."
            raise ValueError(msg)
        slug = validate_slug(raw)
        if slug is None or slug in seen:
            continue
        seen.add(slug)
        normalized.append(slug)
    return normalized


def _validate_metadata_properties(values: Any) -> dict[str, JsonPrimitive]:
    if values is None:
        return {}
    if not isinstance(values, dict):
        msg = "Metadata properties must be a mapping of string keys to JSON primitives."
        raise ValueError(msg)
    normalized: dict[str, JsonPrimitive] = {}
    for key, val in values.items():
        if not isinstance(key, str):
            msg = "Metadata property keys must be strings."
            raise ValueError(msg)
        if val is None or isinstance(val, (bool, str, int, float)):
            if isinstance(val, float) and (val != val or val in (float("inf"), float("-inf"))):
                msg = "Metadata property values must be finite."
                raise ValueError(msg)
            normalized[key] = val
            continue
        msg = (
            "Metadata property values must be JSON primitives "
            "(string, number, boolean, or null); collections are not supported."
        )
        raise ValueError(msg)
    return normalized


class EntityMetadata(BaseModel):
    """User-only metadata attached to an Agent, Session, or Thread.

    Never exposed to the model; persisted only in SQL. ``labels`` are validated slugs and
    ``properties`` is a flat mapping restricted to JSON primitive values.
    """

    notes: str = ""
    labels: list[str] = Field(default_factory=list)
    properties: dict[str, JsonPrimitive] = Field(default_factory=dict)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("labels", mode="before")
    @classmethod
    def _normalize_labels(cls, values: Any) -> list[str]:
        return _validate_metadata_labels(values)

    @field_validator("properties", mode="before")
    @classmethod
    def _normalize_properties(cls, values: Any) -> dict[str, JsonPrimitive]:
        return _validate_metadata_properties(values)

    @field_validator("notes", mode="before")
    @classmethod
    def _normalize_notes(cls, values: Any) -> str:
        if values is None:
            return ""
        return str(values)

    @property
    def is_empty(self) -> bool:
        """True when no user-visible metadata content is present."""
        return not self.notes.strip() and not self.labels and not self.properties


class ThreadComment(BaseModel):
    """User comment anchored to a position in a thread's resolved event stream."""

    id: UUID = Field(default_factory=uuid4)
    thread_id: UUID
    text: str
    anchor_seq: int = Field(default=0, ge=0)
    sort_order: int = 0
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    updated_at: datetime = Field(default_factory=lambda: datetime.now(UTC))

    @field_validator("text", mode="before")
    @classmethod
    def _normalize_text(cls, value: Any) -> str:
        trimmed = str(value or "").strip()
        if not trimmed:
            msg = "Comment text cannot be empty."
            raise ValueError(msg)
        return trimmed


def comment_sort_key(comment: ThreadComment) -> tuple[int, int, datetime, str]:
    """Deterministic ordering key for comments in a resolved thread stream."""
    return (comment.anchor_seq, comment.sort_order, comment.created_at, str(comment.id))


def validate_slug(name: str | None) -> str | None:
    """Validate that an optional name follows the lowercase slug format."""
    if name is None:
        return None
    trimmed = name.strip()
    if not trimmed:
        return None
    if not SLUG_PATTERN.match(trimmed):
        msg = (
            f"Invalid slug name '{name}'. Names must match '^[a-z0-9]+(?:-[a-z0-9]+)*$' "
            "(lowercase alphanumeric characters separated by single hyphens)."
        )
        raise ValueError(msg)
    return trimmed


class AgentStatus(StrEnum):
    """Execution status of an agent within a thread."""

    AWAITING_USER = "AWAITING_USER"
    AWAITING_LLM = "AWAITING_LLM"
    EXECUTING_TOOL = "EXECUTING_TOOL"
    ERROR = "ERROR"


class SessionStatus(StrEnum):
    """Operational lifecycle status of a session."""

    ACTIVE = "ACTIVE"
    KILLED = "KILLED"
    FAILED = "FAILED"


class AttemptStatus(StrEnum):
    """Execution epoch lifecycle status of an Attempt within a Session."""

    ACTIVE = "ACTIVE"
    RETRYING = "RETRYING"
    FAILED = "FAILED"
    SUPERSEDED = "SUPERSEDED"
    COMPLETED = "COMPLETED"
    ABANDONED = "ABANDONED"


class AttemptTrigger(StrEnum):
    """Reason an execution Attempt was created."""

    INITIAL = "initial"
    RETRY = "retry"
    RECONFIGURE = "reconfigure"
    RECOVERY = "recovery"


SEAMUS_LEGACY_ATTEMPT_NS = UUID("8b7f6e2a-4c19-4f83-a2e1-9d0c5b6a7e10")


def deterministic_legacy_attempt_id(session_id: UUID) -> UUID:
    """Return a deterministic, namespace-disjoint UUID for a legacy session's Attempt #1."""
    return uuid5(SEAMUS_LEGACY_ATTEMPT_NS, str(session_id))


class TodoStatus(StrEnum):
    """Task status within a thread's hierarchical plan."""

    PENDING = "pending"
    WIP = "wip"
    DONE = "done"
    ABANDONED = "abandoned"


class TodoItem(BaseModel):
    """A task planning item within a thread's hierarchical todo list."""

    id: str
    content: str
    status: str = TodoStatus.PENDING.value
    parent_id: str | None = None
    position: int = 1
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


class SessionBranchProvenance(BaseModel):
    """Lineage provenance recording where a session branched from."""

    parent_session_id: UUID
    parent_message_id: str
    parent_session_name: str | None = None
    parent_agent_id: UUID | None = None
    parent_attempt_id: UUID | None = None
    branched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    branch_position: Literal["before", "after"] = "after"
    item_type: str | None = None
    commit_sha: str | None = None


class AttemptProvenance(BaseModel):
    """Exact fork point within an ancestor attempt of the same session."""

    parent_attempt_id: UUID
    parent_thread_id: UUID
    parent_target_id: str
    parent_slice_index: int
    position: Literal["before", "after"] = "after"
    item_type: str | None = None
    commit_sha: str | None = None


class Thread(BaseModel):
    """A sub-conversation execution thread within a session."""

    id: UUID = Field(default_factory=uuid4)
    custom_name: str | None = None
    daemon_name: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_touched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    is_open: bool = True
    status: AgentStatus = AgentStatus.AWAITING_USER
    mode: str = ModeName.PLAN.value
    phase: str | None = PlanPhase.DISCUSS.value
    exchange_count: int = 0
    active_skills: list[str] = Field(default_factory=list)
    todos: list[TodoItem] = Field(default_factory=list)
    events: list[Any] = Field(default_factory=list)
    parent_thread_id: UUID | None = None
    parent_event_cutoff: int | None = None
    base_commit_sha: str | None = None
    persisted_event_count: int = 0
    events_loaded: bool = True
    comments: list[ThreadComment] = Field(default_factory=list)
    comments_loaded: bool = True
    pending_wait: dict[str, Any] | None = None
    metadata: EntityMetadata = Field(default_factory=EntityMetadata)

    def __init__(self, *args: Any, name: str | None = None, **kwargs: Any) -> None:
        if name is not None and "custom_name" not in kwargs:
            kwargs["custom_name"] = name
        super().__init__(*args, **kwargs)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_name(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "custom_name" not in data and "name" in data:
                data["custom_name"] = data["name"]
        return data

    @property
    def name(self) -> str | None:
        """Effective thread slug, prioritizing user-defined slug over daemon slug."""
        return self.custom_name or self.daemon_name or None

    @name.setter
    def name(self, val: str | None) -> None:
        self.custom_name = validate_slug(val)

    @property
    def mode_label(self) -> str:
        """Return display label '<mode>' or '<mode>/<phase>'."""
        if self.phase:
            return f"{self.mode}/{self.phase}"
        return self.mode

    @field_validator("custom_name", "daemon_name", mode="before")
    @classmethod
    def _validate_slug_fields(cls, v: str | None) -> str | None:
        return validate_slug(v)

    def touch(self) -> None:
        """Update last_touched_at timestamp to current UTC time."""
        self.last_touched_at = datetime.now(UTC)

    def append_event(self, event: Any, *, coalesce: bool = False) -> tuple[int, bool]:
        """Append an event to the thread's history, stamping emission timestamp if absent.

        When ``coalesce=True``, consecutive streaming delta events of the same kind and
        target ID merge into the trailing event in place. Returns ``(index, coalesced)``.
        """
        now_ms = int(time.time() * 1000)
        if isinstance(event, dict):
            if event.get("timestamp") is None:
                event["timestamp"] = now_ms
        elif hasattr(event, "timestamp") and getattr(event, "timestamp", None) is None:
            event.timestamp = now_ms

        if coalesce and self.events:
            from seamus.persistence.events import can_coalesce_events, coalesce_event_into

            if can_coalesce_events(self.events[-1], event):
                self.events[-1] = coalesce_event_into(self.events[-1], event)
                self.touch()
                return len(self.events) - 1, True

        self.events.append(event)
        self.persisted_event_count = max(self.persisted_event_count, len(self.events))
        self.events_loaded = True
        self.touch()
        return len(self.events) - 1, False

    @property
    def is_empty(self) -> bool:
        """Check if the thread has no recorded events or inherited prefix."""
        return (
            len(self.events) == 0
            and self.persisted_event_count == 0
            and self.parent_thread_id is None
        )


class Attempt(BaseModel):
    """An ordered execution epoch / revision chain node inside a Session."""

    id: UUID = Field(default_factory=uuid4)
    session_id: UUID
    index: int = 1
    parent_attempt_id: UUID | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_touched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: AttemptStatus = AttemptStatus.ACTIVE
    trigger: AttemptTrigger = AttemptTrigger.INITIAL
    trigger_reason: str | None = None
    failure_reason: str | None = None
    config: AgentConfig
    active_plan_id: str | None = None
    secret_versions: dict[str, int] = Field(default_factory=dict)
    provenance: AttemptProvenance | None = None
    tip_commit: str | None = None
    threads: dict[UUID, Thread] = Field(default_factory=dict)

    def touch(self) -> None:
        """Update last_touched_at timestamp to current UTC time."""
        self.last_touched_at = datetime.now(UTC)

    @property
    def total_exchange_count(self) -> int:
        """Return the sum of counted messages across all threads in this attempt."""
        return sum(thread.exchange_count for thread in self.threads.values())

    @property
    def is_empty(self) -> bool:
        """Return True when every thread in this attempt has zero recorded events."""
        return all(thread.is_empty for thread in self.threads.values())

    def create_thread(
        self,
        name: str | None = None,
        mode: str | None = None,
        phase: str | None = None,
        reuse_empty: bool = True,
        retained_skills: list[str] | None = None,
    ) -> Thread:
        """Create a new open thread in this attempt, closing previous threads in the attempt."""
        inherited_mode = mode
        if inherited_mode is None and self.threads:
            last_thread = list(self.threads.values())[-1]
            inherited_mode = last_thread.mode
        elif inherited_mode is None:
            inherited_mode = getattr(self.config, "mode", None)

        resolved_mode, resolved_phase = normalize_mode_and_phase(inherited_mode, phase)

        if reuse_empty:
            for thread in reversed(list(self.threads.values())):
                if thread.is_open:
                    if thread.is_empty:
                        if name is not None:
                            thread.name = name
                        thread.mode = resolved_mode
                        thread.phase = resolved_phase
                        if retained_skills:
                            for s in retained_skills:
                                if s not in thread.active_skills:
                                    thread.active_skills.append(s)
                        thread.touch()
                        self.touch()
                        return thread
                    break

        for thread in self.threads.values():
            thread.is_open = False

        new_thread = Thread(
            custom_name=name,
            is_open=True,
            status=AgentStatus.AWAITING_USER,
            mode=resolved_mode,
            phase=resolved_phase,
            active_skills=list(retained_skills) if retained_skills else [],
        )
        self.threads[new_thread.id] = new_thread
        self.touch()
        return new_thread

    def get_open_thread(self, *, allow_create: bool = True) -> Thread | None:
        """Return the open thread in this attempt, or the latest thread if closed."""
        for thread in reversed(list(self.threads.values())):
            if thread.is_open:
                return thread
        if not allow_create and self.threads:
            return list(self.threads.values())[-1]
        if allow_create:
            return self.create_thread()
        return None


def resolve_thread_root_id_from_map(
    threads_by_id: dict[UUID, Thread],
    thread_id: UUID,
    attempts_by_id: dict[UUID, Attempt] | None = None,
) -> UUID:
    """Resolve the phase root of ``thread_id`` by walking ``Thread.parent_thread_id`` links.

    When ``attempts_by_id`` is provided, a pre-0088 materialized fork head (copied threads with
    no ``parent_thread_id``) remaps to its provenance parent thread, following chains recursively.
    """
    current = thread_id
    visited: set[UUID] = set()
    while True:
        if current in visited:
            return current
        visited.add(current)
        thread = threads_by_id.get(current)
        if thread is None:
            return current
        if thread.parent_thread_id is not None:
            current = thread.parent_thread_id
            continue
        if attempts_by_id is None:
            return current
        owner = next((a for a in attempts_by_id.values() if current in a.threads), None)
        if owner is None or owner.provenance is None:
            return current
        own_first = next(iter(owner.threads), None)
        if own_first != current:
            return current
        parent_tid = owner.provenance.parent_thread_id
        if parent_tid is None or parent_tid not in threads_by_id or parent_tid in visited:
            return current
        current = parent_tid


def resolve_attempt_threads_from_map(
    attempts_by_id: dict[UUID, Attempt],
    attempt: Attempt,
) -> list[Thread]:
    """Resolve the visible thread timeline for ``attempt`` across its ancestor chain.

    Each forked attempt contributes its own threads after cutting the accumulated ancestor
    timeline at the fork point, so ancestor phase threads strictly preceding a rewind stay
    visible while the superseded tail is hidden. Fork points are located by plain parent-walk
    root (provenance remap excluded) so depth-1 path compression in zero-copy forks still
    matches. Unresolvable forks fall back to keeping the parent timeline intact.
    """
    if attempt.id not in attempts_by_id:
        return sorted(attempt.threads.values(), key=lambda t: t.created_at)

    chain: list[Attempt] = []
    visited: set[UUID] = set()
    curr: Attempt | None = attempt
    while curr is not None and curr.id not in visited:
        visited.add(curr.id)
        chain.append(curr)
        parent_id = curr.parent_attempt_id
        curr = attempts_by_id.get(parent_id) if parent_id is not None else None
    chain.reverse()

    threads_by_id: dict[UUID, Thread] = {}
    for att in chain:
        for tid, thread in att.threads.items():
            threads_by_id[tid] = thread

    timeline: list[Thread] = []
    for att in chain:
        own = sorted(att.threads.values(), key=lambda t: t.created_at)
        if att.provenance is None and att.parent_attempt_id is None:
            timeline = own
            continue
        fork_tid = att.provenance.parent_thread_id if att.provenance is not None else None
        if fork_tid is None and own:
            fork_tid = own[0].parent_thread_id
        matched = False
        if fork_tid is not None:
            fork_root = resolve_thread_root_id_from_map(
                threads_by_id, fork_tid, attempts_by_id=None
            )
            for idx, thread in enumerate(timeline):
                thread_root = resolve_thread_root_id_from_map(
                    threads_by_id, thread.id, attempts_by_id=None
                )
                if thread_root == fork_root:
                    timeline = [*timeline[:idx], *own]
                    matched = True
                    break
        if not matched:
            timeline = [*timeline, *own]
    return timeline


class Session(BaseModel):
    """A user-intent conversation context with an agent, comprising an ordered chain of Attempts."""

    id: UUID = Field(default_factory=uuid4)
    agent_id: UUID
    custom_name: str | None = None
    daemon_name: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_touched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    status: SessionStatus = Field(default=SessionStatus.ACTIVE)
    paused: bool = False
    pinned: bool = False
    position: int = 0
    provenance: SessionBranchProvenance | None = None
    lineage: list[SessionBranchProvenance] = Field(default_factory=list)
    past_ids: list[UUID] = Field(default_factory=list)
    attempts: dict[UUID, Attempt] = Field(default_factory=dict)
    head_attempt_id: UUID | None = None
    metadata: EntityMetadata = Field(default_factory=EntityMetadata)

    def __init__(self, *args: Any, name: str | None = None, **kwargs: Any) -> None:
        if name is not None and "custom_name" not in kwargs:
            kwargs["custom_name"] = name
        super().__init__(*args, **kwargs)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_name_and_attempt(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data

        data = dict(data)
        if "custom_name" not in data and "name" in data:
            data["custom_name"] = data["name"]

        session_id_raw = data.get("id")
        if session_id_raw is None:
            session_id = uuid4()
            data["id"] = session_id
        elif isinstance(session_id_raw, UUID):
            session_id = session_id_raw
        else:
            session_id = UUID(str(session_id_raw))

        attempts_val = data.get("attempts")
        legacy_config = data.pop("config", None)
        legacy_active_plan_id = data.pop("active_plan_id", None)
        legacy_secret_versions = data.pop("secret_versions", None)
        legacy_threads = data.pop("threads", None)
        use_deterministic = bool(data.pop("use_legacy_attempt_id", False))

        if not attempts_val:
            if legacy_config is None:
                # Let Pydantic fail normally if neither attempts nor config was given
                return data
            raw_status = data.get("status", SessionStatus.ACTIVE)
            status_str = raw_status.value if hasattr(raw_status, "value") else str(raw_status)
            if status_str == SessionStatus.KILLED.value:
                attempt_status = AttemptStatus.ABANDONED
            elif status_str == SessionStatus.FAILED.value:
                attempt_status = AttemptStatus.FAILED
            else:
                attempt_status = AttemptStatus.ACTIVE

            attempt_id = (
                deterministic_legacy_attempt_id(session_id) if use_deterministic else uuid4()
            )
            created_at = data.get("created_at") or datetime.now(UTC)
            touched_at = data.get("last_touched_at") or created_at
            initial_attempt = Attempt(
                id=attempt_id,
                session_id=session_id,
                index=1,
                parent_attempt_id=None,
                created_at=created_at,
                last_touched_at=touched_at,
                status=attempt_status,
                trigger=AttemptTrigger.INITIAL,
                config=legacy_config,
                active_plan_id=legacy_active_plan_id,
                secret_versions=dict(legacy_secret_versions or {}),
                threads=dict(legacy_threads or {}),
            )
            data["attempts"] = {attempt_id: initial_attempt}
            data["head_attempt_id"] = attempt_id

        return data

    @model_validator(mode="after")
    def _ensure_head_attempt(self) -> "Session":
        if not self.attempts:
            msg = f"Session '{self.id}' must contain at least one Attempt."
            raise ValueError(msg)
        if self.head_attempt_id is None or self.head_attempt_id not in self.attempts:
            ordered = self.ordered_attempts()
            self.head_attempt_id = ordered[-1].id
        return self

    @property
    def head_attempt(self) -> Attempt:
        """Return the active/most-recent head Attempt of this session."""
        if self.head_attempt_id is not None and self.head_attempt_id in self.attempts:
            return self.attempts[self.head_attempt_id]
        ordered = self.ordered_attempts()
        self.head_attempt_id = ordered[-1].id
        return ordered[-1]

    def ordered_attempts(self) -> list[Attempt]:
        """Return all attempts ordered chronologically by index then creation time."""
        return sorted(self.attempts.values(), key=lambda a: (a.index, a.created_at))

    def all_threads(self) -> dict[UUID, Thread]:
        """Return all threads across every Attempt in this session."""
        combined: dict[UUID, Thread] = {}
        for attempt in self.ordered_attempts():
            for tid, thread in attempt.threads.items():
                combined[tid] = thread
        return combined

    def resolve_thread_events(self, thread_id: UUID) -> list[Any]:
        """Resolve full event list for ``thread_id``, honoring zero-copy parent prefix slicing."""
        all_t = self.all_threads()
        target = all_t.get(thread_id)
        if target is None:
            return []
        if target.parent_thread_id is None:
            return list(target.events)

        chain: list[tuple[Thread, int | None]] = []
        visited: set[UUID] = set()
        curr: Thread | None = target
        while curr is not None and curr.id not in visited:
            visited.add(curr.id)
            chain.append((curr, curr.parent_event_cutoff))
            if curr.parent_thread_id is None:
                break
            curr = all_t.get(curr.parent_thread_id)

        chain.reverse()
        resolved: list[Any] = []
        for idx, (th, _cutoff) in enumerate(chain):
            if idx == 0:
                resolved = list(th.events)
            else:
                cut = th.parent_event_cutoff
                prefix = resolved[:cut] if cut is not None else resolved
                resolved = [*prefix, *th.events]
        return resolved

    def resolve_thread_comments(self, thread_id: UUID) -> list[ThreadComment]:
        """Resolve comments along ``thread_id``'s parent chain with cutoff filtering.

        Each comment's ``anchor_seq`` indexes the resolved event stream of the thread that
        owns it; ancestor comments beyond a child's ``parent_event_cutoff`` are dropped.
        """
        all_t = self.all_threads()
        target = all_t.get(thread_id)
        if target is None:
            return []

        chain: list[tuple[Thread, int | None]] = []
        visited: set[UUID] = set()
        curr: Thread | None = target
        while curr is not None and curr.id not in visited:
            visited.add(curr.id)
            chain.append((curr, curr.parent_event_cutoff))
            if curr.parent_thread_id is None:
                break
            curr = all_t.get(curr.parent_thread_id)

        chain.reverse()
        resolved_len = 0
        collected: list[ThreadComment] = []
        for idx, (th, _cutoff) in enumerate(chain):
            if idx == 0:
                resolved_len = len(th.events)
            else:
                cut = th.parent_event_cutoff
                prefix_len = resolved_len if cut is None else min(resolved_len, cut)
                # Ancestor comments only apply within the surviving prefix.
                collected = [c for c in collected if c.anchor_seq <= prefix_len]
                resolved_len = prefix_len + len(th.events)
            if not th.comments_loaded:
                continue
            for comment in th.comments:
                collected.append(comment)
        collected.sort(key=comment_sort_key)
        return collected

    def resolve_thread_event_count(self, thread_id: UUID) -> int:
        """Return total resolved event count for ``thread_id`` without copying events."""
        all_t = self.all_threads()
        target = all_t.get(thread_id)
        if target is None:
            return 0
        own = (
            len(target.events)
            if target.events_loaded
            else max(len(target.events), target.persisted_event_count)
        )
        if target.parent_thread_id is None or target.parent_event_cutoff is None:
            return own
        return int(target.parent_event_cutoff) + own

    def resolve_attempt_threads(self, attempt: Attempt | None = None) -> list[Thread]:
        """Resolve the visible thread timeline for an attempt (head attempt by default)."""
        return resolve_attempt_threads_from_map(self.attempts, attempt or self.head_attempt)

    def resolve_thread_root_id(self, thread_id: UUID) -> UUID:
        """Resolve the phase root of ``thread_id``, remapping pre-0088 fork heads via provenance."""
        return resolve_thread_root_id_from_map(self.all_threads(), thread_id, self.attempts)

    def thread_attempt_counts(self) -> dict[UUID, int]:
        """Count, per phase root thread, how many attempts own a thread mapping to it."""
        counts: dict[UUID, int] = {}
        all_t = self.all_threads()
        for att in self.ordered_attempts():
            roots: set[UUID] = set()
            for tid in att.threads:
                roots.add(resolve_thread_root_id_from_map(all_t, tid, self.attempts))
            for root in roots:
                counts[root] = counts.get(root, 0) + 1
        return counts

    @property
    def config(self) -> AgentConfig:
        """Compat delegator: return the head attempt's AgentConfig."""
        return self.head_attempt.config

    @config.setter
    def config(self, value: AgentConfig) -> None:
        self.head_attempt.config = value

    @property
    def active_plan_id(self) -> str | None:
        """Compat delegator: return the head attempt's active_plan_id."""
        return self.head_attempt.active_plan_id

    @active_plan_id.setter
    def active_plan_id(self, value: str | None) -> None:
        self.head_attempt.active_plan_id = value

    @property
    def secret_versions(self) -> dict[str, int]:
        """Compat delegator: return the head attempt's secret_versions map."""
        return self.head_attempt.secret_versions

    @secret_versions.setter
    def secret_versions(self, value: dict[str, int]) -> None:
        self.head_attempt.secret_versions = value

    @property
    def threads(self) -> dict[UUID, Thread]:
        """Compat delegator: return the head attempt's threads."""
        return self.head_attempt.threads

    @property
    def name(self) -> str | None:
        """Effective session slug, prioritizing user-defined slug over daemon slug."""
        return self.custom_name or self.daemon_name or None

    @name.setter
    def name(self, val: str | None) -> None:
        self.custom_name = validate_slug(val)

    @field_validator("custom_name", "daemon_name", mode="before")
    @classmethod
    def _validate_slug_fields(cls, v: str | None) -> str | None:
        return validate_slug(v)

    @property
    def total_exchange_count(self) -> int:
        """Return counted exchanges across the resolved timeline (no retry double-counts)."""
        return sum(t.exchange_count for t in self.resolve_attempt_threads())

    @property
    def is_active(self) -> bool:
        """Check if the session is active (not KILLED or FAILED)."""
        return self.status == SessionStatus.ACTIVE

    def sync_status(self) -> SessionStatus:
        """Reconcile derived SessionStatus from explicit kill and head AttemptStatus."""
        if (
            self.status == SessionStatus.KILLED
            or self.head_attempt.status == AttemptStatus.ABANDONED
        ):
            self.status = SessionStatus.KILLED
            self.paused = False
        elif self.head_attempt.status == AttemptStatus.FAILED:
            self.status = SessionStatus.FAILED
            self.paused = False
        else:
            self.status = SessionStatus.ACTIVE
        return self.status

    def touch(self) -> None:
        """Update last_touched_at timestamp to current UTC time."""
        self.last_touched_at = datetime.now(UTC)

    def kill(self) -> None:
        """Permanently terminate the session by manual user action."""
        self.status = SessionStatus.KILLED
        self.paused = False
        if self.head_attempt.status in (AttemptStatus.ACTIVE, AttemptStatus.RETRYING):
            self.head_attempt.status = AttemptStatus.ABANDONED
            self.head_attempt.touch()
        for attempt in self.attempts.values():
            for thread in attempt.threads.values():
                thread.is_open = False
        self.touch()

    def mark_retrying(self, reason: str | None = None) -> None:
        """Mark the head attempt RETRYING while keeping the session ACTIVE during evaluation."""
        if self.status == SessionStatus.KILLED:
            return
        head = self.head_attempt
        head.status = AttemptStatus.RETRYING
        if reason is not None:
            head.failure_reason = reason
        for thread in self.all_threads().values():
            if thread.is_open:
                thread.status = AgentStatus.ERROR
        head.touch()
        self.status = SessionStatus.ACTIVE
        self.touch()

    def fail(self, reason: str | None = None) -> None:
        """Permanently terminate the session and head attempt due to an unrecoverable failure."""
        self.status = SessionStatus.FAILED
        self.paused = False
        head = self.head_attempt
        head.status = AttemptStatus.FAILED
        if reason is not None:
            head.failure_reason = reason
        head.touch()
        for attempt in self.attempts.values():
            for thread in attempt.threads.values():
                if thread.is_open:
                    thread.status = AgentStatus.ERROR
                thread.is_open = False
        self.touch()

    def create_thread(
        self,
        name: str | None = None,
        mode: str | None = None,
        phase: str | None = None,
        reuse_empty: bool = True,
        retained_skills: list[str] | None = None,
    ) -> Thread:
        """Create a new open thread on the head attempt, preserving INV-005 across the session."""
        if not self.is_active:
            msg = f"Cannot create thread in session '{self.id}' with status '{self.status.value}'."
            raise ValueError(msg)

        head = self.head_attempt
        thread = head.create_thread(
            name=name,
            mode=mode,
            phase=phase,
            reuse_empty=reuse_empty,
            retained_skills=retained_skills,
        )
        # Ensure INV-005 holds across all attempts in the session
        for attempt in self.attempts.values():
            for t in attempt.threads.values():
                if t.id != thread.id:
                    t.is_open = False
        self.touch()
        return thread

    def get_open_thread(self) -> Thread:
        """Return the currently open thread in the head attempt, or latest thread if closed."""
        head = self.head_attempt
        for thread in reversed(list(head.threads.values())):
            if thread.is_open:
                return thread
        if not self.is_active:
            if head.threads:
                return list(head.threads.values())[-1]
            all_t = self.all_threads()
            if all_t:
                return list(all_t.values())[-1]
        # Invariant fallback: if no threads exist or all are closed on active session, open one
        return self.create_thread()


class Agent(BaseModel):
    """An agent entity holding a complete configuration and managing sessions."""

    id: UUID = Field(default_factory=uuid4)
    custom_name: str | None = None
    generated_name: str | None = Field(default_factory=coolname.generate_slug)
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    last_touched_at: datetime = Field(default_factory=lambda: datetime.now(UTC))
    position: int = 0
    config: AgentConfig
    sessions: dict[UUID, Session] = Field(default_factory=dict)
    metadata: EntityMetadata = Field(default_factory=EntityMetadata)

    def __init__(self, *args: Any, name: str | None = None, **kwargs: Any) -> None:
        if name is not None and "custom_name" not in kwargs:
            kwargs["custom_name"] = name
        super().__init__(*args, **kwargs)

    @model_validator(mode="before")
    @classmethod
    def _migrate_name_field(cls, data: Any) -> Any:
        if isinstance(data, dict):
            if "custom_name" not in data and "name" in data:
                data["custom_name"] = data["name"]
        return data

    @property
    def name(self) -> str | None:
        """Present slug: custom_name takes precedence over generated_name."""
        return self.custom_name or self.generated_name or None

    @name.setter
    def name(self, val: str | None) -> None:
        self.custom_name = validate_slug(val)

    @field_validator("custom_name", "generated_name", mode="before")
    @classmethod
    def _validate_name_slugs(cls, v: str | None) -> str | None:
        return validate_slug(v)

    def touch(self) -> None:
        """Update last_touched_at timestamp to current UTC time."""
        self.last_touched_at = datetime.now(UTC)

    def ordered_sessions(self) -> list[Session]:
        """Return this agent's sessions in manual display order."""
        return sorted(self.sessions.values(), key=lambda s: (s.position, s.created_at, str(s.id)))

    def next_session_position(self) -> int:
        """Return the position that appends a new session after all existing ones."""
        return max((s.position for s in self.sessions.values()), default=-1) + 1

    def create_session(
        self,
        config: AgentConfig | None = None,
        name: str | None = None,
        provenance: SessionBranchProvenance | None = None,
        lineage: list[SessionBranchProvenance] | None = None,
    ) -> Session:
        """Create and register a new session under this agent with an initial open thread."""
        session_config = (
            self.config.copy_with_overrides(config)
            if config is not None
            else self.config.model_copy(deep=True)
        )
        resolved_lineage = lineage if lineage is not None else ([provenance] if provenance else [])
        session = Session(
            agent_id=self.id,
            custom_name=name,
            config=session_config,
            provenance=provenance,
            lineage=resolved_lineage,
            position=self.next_session_position(),
        )
        # Ensure session starts with an initial open thread
        session.create_thread()
        self.sessions[session.id] = session
        self.touch()
        return session
