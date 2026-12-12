"""Reusable DeepAgents supervision middleware and core supervision abstractions."""

from __future__ import annotations

import asyncio
import contextvars
import functools
import inspect
import threading
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import Enum
from types import MappingProxyType
from typing import Annotated, Any, NotRequired, Protocol, cast
from uuid import uuid4

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import AgentState, PrivateStateAttr, hook_config
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.config import get_config
from langgraph.runtime import Runtime

from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR

SUPERVISION_DIRECTIVE_KWARG = "supervision_directive"


def format_supervisory_directive(directive: str) -> str:
    """Ensure a supervision directive is prefixed with ``SUPERVISORY_MESSAGE_INDICATOR``."""
    if directive.startswith(SUPERVISORY_MESSAGE_INDICATOR):
        return directive
    return f"{SUPERVISORY_MESSAGE_INDICATOR}\n{directive}"


@dataclass(frozen=True, slots=True)
class SupervisionResult:
    """The outcome of a supervision."""

    directive: str | None = None
    record: Any = None


@dataclass(frozen=True, slots=True)
class SupervisionContext:
    """Information available to a supervisor."""

    messages: tuple[BaseMessage, ...]
    previous_results: tuple[SupervisionResult, ...]
    inference_count: int
    metadata: Mapping[str, Any] = field(default_factory=dict)


class Supervisor(Protocol):
    """Evaluates agent execution and optionally intervenes."""

    def __call__(
        self,
        context: SupervisionContext,
        /,
    ) -> SupervisionResult | Awaitable[SupervisionResult]: ...


class ScheduleDefer(Enum):
    """Out-of-band scheduler results that defer scheduling instead of counting down."""

    NEXT_USER_MESSAGE = "next_user_message"


@dataclass(frozen=True, slots=True)
class ScheduleContext:
    """Information available to a scheduler."""

    inference_count: int
    previous_results: tuple[SupervisionResult, ...]
    metadata: Mapping[str, Any] = field(default_factory=dict)


class Scheduler(Protocol):
    """Determines when the next supervision should occur.

    Return values:
        - ``0``: supervise immediately. Returning ``0`` consecutively without an
          intervening main-agent inference is invalid and raises ``ValueError``.
        - Positive ``int`` ``N``: supervise after ``N`` more completed main-agent
          inferences.
        - ``None``: disable further scheduled supervision.
        - ``ScheduleDefer.NEXT_USER_MESSAGE``: suspend scheduling until the next
          non-directive user message re-arms the supervisor.

    Negative integers and non-integer values (including ``bool``) are invalid.
    """

    def __call__(
        self,
        context: ScheduleContext,
        /,
    ) -> int | None | ScheduleDefer | Awaitable[int | None | ScheduleDefer]: ...


class SupervisionState(AgentState[Any]):
    """LangGraph state schema extending AgentState with private supervision channels."""

    supervision_results: NotRequired[Annotated[list[dict[str, Any]], PrivateStateAttr]]
    supervision_last_message_id: NotRequired[Annotated[str | None, PrivateStateAttr]]
    supervision_message_cursor: NotRequired[Annotated[int, PrivateStateAttr]]
    supervision_schedules: NotRequired[Annotated[dict[str, dict[str, Any]], PrivateStateAttr]]


@dataclass(slots=True)
class _ScheduleEntry:
    initialized: bool = False
    countdown: int | None = None
    inference_count: int = 0
    last_schedule_was_zero: bool = False
    awaiting_user_message: bool = False
    last_message_id: str | None = None
    message_cursor: int = 0

    def to_dict(self) -> dict[str, Any]:
        return {
            "initialized": self.initialized,
            "countdown": self.countdown,
            "inference_count": self.inference_count,
            "last_schedule_was_zero": self.last_schedule_was_zero,
            "awaiting_user_message": self.awaiting_user_message,
            "last_message_id": self.last_message_id,
            "message_cursor": self.message_cursor,
        }

    @classmethod
    def from_dict(
        cls,
        raw: Mapping[str, Any] | None,
        *,
        legacy_last_message_id: str | None = None,
        legacy_cursor: int = 0,
    ) -> _ScheduleEntry:
        if not isinstance(raw, Mapping):
            return cls()
        raw_countdown = raw.get("countdown")
        countdown = int(raw_countdown) if raw_countdown is not None else None
        initialized = bool(raw.get("initialized", False))
        # Entries persisted before cursors moved per-entry have no cursor keys;
        # fall back to the thread-level window they were created against.
        has_cursor = "last_message_id" in raw or "message_cursor" in raw
        if has_cursor:
            last_message_id = raw.get("last_message_id")
            message_cursor = int(raw.get("message_cursor", 0))
        elif initialized:
            last_message_id = legacy_last_message_id
            message_cursor = legacy_cursor
        else:
            last_message_id = None
            message_cursor = 0
        return cls(
            initialized=initialized,
            countdown=countdown,
            inference_count=int(raw.get("inference_count", 0)),
            last_schedule_was_zero=bool(raw.get("last_schedule_was_zero", False)),
            awaiting_user_message=bool(raw.get("awaiting_user_message", False)),
            last_message_id=last_message_id,
            message_cursor=message_cursor,
        )


def _is_coroutine_callable(fn: Any) -> bool:
    """Return True if ``fn`` is an async function or callable object with async ``__call__``."""
    target = fn
    while isinstance(target, functools.partial):
        target = target.func
    if inspect.iscoroutinefunction(target):
        return True
    if not inspect.isfunction(target) and not inspect.ismethod(target) and callable(target):
        return inspect.iscoroutinefunction(type(target).__call__)
    return False


async def _run_in_oneshot_thread[T](fn: Callable[..., T], *args: Any) -> T:
    """Execute a synchronous callable in a one-shot daemon thread preserving contextvars."""
    loop = asyncio.get_running_loop()
    future: asyncio.Future[T] = loop.create_future()
    ctx = contextvars.copy_context()

    def _target() -> None:
        try:
            result = ctx.run(fn, *args)
        except BaseException as exc:
            if not future.done():
                loop.call_soon_threadsafe(future.set_exception, exc)
        else:
            if not future.done():
                loop.call_soon_threadsafe(future.set_result, result)

    thread = threading.Thread(target=_target, daemon=True)
    thread.start()
    return await future


async def _consume_awaitable[T](awaitable: Awaitable[T]) -> T:
    return await awaitable


def _await_in_sync[T](awaitable: Awaitable[T]) -> T:
    """Resolve an awaitable from synchronous code using ``asyncio.run``."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(_consume_awaitable(awaitable))

    # A loop is already running in this thread; run the coroutine on a one-shot thread.
    result_box: list[T] = []
    error_box: list[BaseException] = []

    def _runner() -> None:
        try:
            result_box.append(asyncio.run(_consume_awaitable(awaitable)))
        except BaseException as exc:
            error_box.append(exc)

    thread = threading.Thread(target=_runner, daemon=True)
    thread.start()
    thread.join()
    if error_box:
        raise error_box[0]
    return result_box[0]


def _invoke_sync[T](fn: Callable[[Any], T | Awaitable[T]], arg: Any) -> T:
    res = fn(arg)
    if inspect.isawaitable(res):
        return cast(T, _await_in_sync(res))
    return res


async def _invoke_async[T](fn: Callable[[Any], T | Awaitable[T]], arg: Any) -> T:
    if _is_coroutine_callable(fn):
        res = fn(arg)
        assert inspect.isawaitable(res)
        return cast(T, await res)
    res = await _run_in_oneshot_thread(fn, arg)
    if inspect.isawaitable(res):
        return cast(T, await res)
    return res


def _validate_schedule_value(value: Any, *, previous_was_zero: bool) -> int | None | ScheduleDefer:
    """Validate a scheduler return value and guard against consecutive ``0`` returns."""
    if value is None or value is ScheduleDefer.NEXT_USER_MESSAGE:
        return value
    if isinstance(value, bool) or not isinstance(value, int):
        msg = (
            "Scheduler must return a non-negative int, None, or "
            f"ScheduleDefer.NEXT_USER_MESSAGE, got {type(value).__name__}."
        )
        raise TypeError(msg)
    if value < 0:
        msg = f"Scheduler must return a non-negative int or None, got {value}."
        raise ValueError(msg)
    if value == 0 and previous_was_zero:
        msg = (
            "Scheduler returned 0 consecutively without an intervening main-agent inference. "
            "Repeated immediate supervision indicates a scheduler bug."
        )
        raise ValueError(msg)
    return value


def _validate_supervision_result(value: Any) -> SupervisionResult:
    if not isinstance(value, SupervisionResult):
        msg = f"Supervisor must return a SupervisionResult, got {type(value).__name__}."
        raise TypeError(msg)
    if value.directive is not None and not isinstance(value.directive, str):
        msg = (
            "SupervisionResult.directive must be a str or None, "
            f"got {type(value.directive).__name__}."
        )
        raise TypeError(msg)
    return value


def _deserialize_results(
    raw_results: Sequence[Mapping[str, Any]] | None,
) -> list[SupervisionResult]:
    if not raw_results:
        return []
    return [
        SupervisionResult(
            directive=entry.get("directive"),
            record=entry.get("record"),
        )
        for entry in raw_results
    ]


def _serialize_results(results: Sequence[SupervisionResult]) -> list[dict[str, Any]]:
    return [{"directive": r.directive, "record": r.record} for r in results]


def _is_supervision_directive(message: BaseMessage) -> bool:
    extra = getattr(message, "additional_kwargs", None)
    if isinstance(extra, Mapping) and bool(extra.get(SUPERVISION_DIRECTIVE_KWARG)):
        return True
    if isinstance(message, HumanMessage):
        content = getattr(message, "content", None)
        if isinstance(content, str) and content.startswith(SUPERVISORY_MESSAGE_INDICATOR):
            return True
    return False


def _extract_incremental_messages(
    messages: Sequence[BaseMessage],
    *,
    last_message_id: str | None,
    cursor: int,
) -> tuple[BaseMessage, ...]:
    """Return non-directive messages accumulated since the previous supervision."""
    start = 0
    if last_message_id is not None:
        for idx in range(len(messages) - 1, -1, -1):
            if getattr(messages[idx], "id", None) == last_message_id:
                start = idx + 1
                break
    elif 0 <= cursor <= len(messages):
        start = cursor
    return tuple(m for m in messages[start:] if not _is_supervision_directive(m))


def _has_new_user_message(
    messages: Sequence[BaseMessage],
    *,
    last_message_id: str | None,
    cursor: int,
) -> bool:
    """Return True if the incremental window contains a non-directive user message."""
    window = _extract_incremental_messages(
        messages,
        last_message_id=last_message_id,
        cursor=cursor,
    )
    return any(isinstance(m, HumanMessage) for m in window)


def has_pending_tool_calls(messages: Sequence[BaseMessage]) -> bool:
    """Return True if the latest AIMessage has tool calls without corresponding ToolMessages."""
    last_ai: AIMessage | None = None
    tool_messages: list[ToolMessage] = []
    for idx in range(len(messages) - 1, -1, -1):
        msg = messages[idx]
        if isinstance(msg, AIMessage):
            last_ai = msg
            tool_messages = [m for m in messages[idx + 1 :] if isinstance(m, ToolMessage)]
            break
    if last_ai is None or not last_ai.tool_calls:
        return False
    answered_ids = {m.tool_call_id for m in tool_messages}
    return any(tc.get("id") not in answered_ids for tc in last_ai.tool_calls)


_has_pending_tool_calls = has_pending_tool_calls


def _build_runtime_metadata(
    base_metadata: Mapping[str, Any],
    runtime: Runtime[Any] | None,
) -> Mapping[str, Any]:
    merged: dict[str, Any] = dict(base_metadata)
    thread_id: Any = None
    if runtime is not None and runtime.execution_info is not None:
        thread_id = getattr(runtime.execution_info, "thread_id", None)
    if thread_id is None:
        try:
            cfg = get_config()
            configurable = cfg.get("configurable") if isinstance(cfg, Mapping) else None
            if isinstance(configurable, Mapping):
                thread_id = configurable.get("thread_id")
        except RuntimeError:
            thread_id = None
    if thread_id is not None and "thread_id" not in merged:
        merged["thread_id"] = thread_id
    return MappingProxyType(merged)


class SupervisionMiddleware(AgentMiddleware[SupervisionState, Any, Any]):
    """DeepAgents middleware providing periodic, Thread-scoped agent supervision.

    Owns scheduling countdowns and supervisor execution inside the agent graph so
    supervised agents remain ordinary DeepAgents from the caller's perspective.
    """

    state_schema = SupervisionState

    def __init__(
        self,
        *,
        supervisor: Supervisor,
        scheduler: Scheduler,
        metadata: Mapping[str, Any] | None = None,
        name: str | None = None,
        directive_formatter: Callable[[str], str] | None = None,
    ) -> None:
        if not callable(supervisor):
            msg = "supervisor must be a callable implementing the Supervisor protocol."
            raise TypeError(msg)
        if not callable(scheduler):
            msg = (
                "scheduler must be a callable implementing the Scheduler protocol "
                "(integer shorthands are not supported)."
            )
            raise TypeError(msg)
        super().__init__()
        self._supervisor = supervisor
        self._scheduler = scheduler
        self._metadata: dict[str, Any] = dict(metadata) if metadata is not None else {}
        self._name = name or self.__class__.__name__
        self._directive_formatter = directive_formatter

    @property
    def name(self) -> str:
        return self._name

    def _load_state(
        self,
        state: SupervisionState,
    ) -> tuple[
        list[BaseMessage],
        list[SupervisionResult],
        str | None,
        int,
        dict[str, dict[str, Any]],
        _ScheduleEntry,
    ]:
        messages: list[BaseMessage] = list(state.get("messages", []))
        results = _deserialize_results(state.get("supervision_results"))
        last_msg_id = state.get("supervision_last_message_id")
        cursor = int(state.get("supervision_message_cursor", 0))
        schedules_raw = state.get("supervision_schedules")
        schedules: dict[str, dict[str, Any]] = (
            {str(k): dict(v) for k, v in schedules_raw.items()}
            if isinstance(schedules_raw, Mapping)
            else {}
        )
        entry = _ScheduleEntry.from_dict(
            schedules.get(self.name),
            legacy_last_message_id=last_msg_id,
            legacy_cursor=cursor,
        )
        return messages, results, entry.last_message_id, entry.message_cursor, schedules, entry

    def _build_update(
        self,
        *,
        results: list[SupervisionResult],
        last_msg_id: str | None,
        cursor: int,
        schedules: dict[str, dict[str, Any]],
        entry: _ScheduleEntry,
        injected_messages: list[BaseMessage],
        jump_to_model: bool = False,
    ) -> dict[str, Any]:
        entry.last_message_id = last_msg_id
        entry.message_cursor = cursor
        schedules[self.name] = entry.to_dict()
        update: dict[str, Any] = {
            "supervision_results": _serialize_results(results),
            "supervision_last_message_id": last_msg_id,
            "supervision_message_cursor": cursor,
            "supervision_schedules": schedules,
        }
        if injected_messages:
            update["messages"] = injected_messages
        if jump_to_model:
            update["jump_to"] = "model"
        return update

    def _run_due_supervisions_sync(
        self,
        *,
        working_messages: list[BaseMessage],
        results: list[SupervisionResult],
        last_msg_id: str | None,
        cursor: int,
        entry: _ScheduleEntry,
        metadata: Mapping[str, Any],
    ) -> tuple[str | None, int, list[BaseMessage]]:
        injected: list[BaseMessage] = []
        while entry.countdown == 0:
            window = _extract_incremental_messages(
                working_messages,
                last_message_id=last_msg_id,
                cursor=cursor,
            )
            sup_ctx = SupervisionContext(
                messages=window,
                previous_results=tuple(results),
                inference_count=entry.inference_count,
                metadata=metadata,
            )
            sup_result = _validate_supervision_result(_invoke_sync(self._supervisor, sup_ctx))
            results.append(sup_result)

            if sup_result.directive is not None:
                directive_content = (
                    self._directive_formatter(sup_result.directive)
                    if self._directive_formatter is not None
                    else sup_result.directive
                )
                directive_msg = HumanMessage(
                    content=directive_content,
                    id=str(uuid4()),
                    additional_kwargs={SUPERVISION_DIRECTIVE_KWARG: True},
                )
                injected.append(directive_msg)
                working_messages.append(directive_msg)
                last_msg_id = directive_msg.id
                cursor = len(working_messages)
            elif working_messages:
                last_msg_id = getattr(working_messages[-1], "id", None)
                cursor = len(working_messages)
            else:
                cursor = 0

            sched_ctx = ScheduleContext(
                inference_count=entry.inference_count,
                previous_results=tuple(results),
                metadata=metadata,
            )
            next_countdown = _validate_schedule_value(
                _invoke_sync(self._scheduler, sched_ctx),
                previous_was_zero=entry.last_schedule_was_zero,
            )
            if next_countdown is ScheduleDefer.NEXT_USER_MESSAGE:
                entry.countdown = None
                entry.awaiting_user_message = True
                entry.last_schedule_was_zero = False
                break
            entry.countdown = next_countdown
            entry.last_schedule_was_zero = next_countdown == 0

        return last_msg_id, cursor, injected

    async def _run_due_supervisions_async(
        self,
        *,
        working_messages: list[BaseMessage],
        results: list[SupervisionResult],
        last_msg_id: str | None,
        cursor: int,
        entry: _ScheduleEntry,
        metadata: Mapping[str, Any],
    ) -> tuple[str | None, int, list[BaseMessage]]:
        injected: list[BaseMessage] = []
        while entry.countdown == 0:
            window = _extract_incremental_messages(
                working_messages,
                last_message_id=last_msg_id,
                cursor=cursor,
            )
            sup_ctx = SupervisionContext(
                messages=window,
                previous_results=tuple(results),
                inference_count=entry.inference_count,
                metadata=metadata,
            )
            sup_result = _validate_supervision_result(
                await _invoke_async(self._supervisor, sup_ctx)
            )
            results.append(sup_result)

            if sup_result.directive is not None:
                directive_content = (
                    self._directive_formatter(sup_result.directive)
                    if self._directive_formatter is not None
                    else sup_result.directive
                )
                directive_msg = HumanMessage(
                    content=directive_content,
                    id=str(uuid4()),
                    additional_kwargs={SUPERVISION_DIRECTIVE_KWARG: True},
                )
                injected.append(directive_msg)
                working_messages.append(directive_msg)
                last_msg_id = directive_msg.id
                cursor = len(working_messages)
            elif working_messages:
                last_msg_id = getattr(working_messages[-1], "id", None)
                cursor = len(working_messages)
            else:
                cursor = 0

            sched_ctx = ScheduleContext(
                inference_count=entry.inference_count,
                previous_results=tuple(results),
                metadata=metadata,
            )
            next_countdown = _validate_schedule_value(
                await _invoke_async(self._scheduler, sched_ctx),
                previous_was_zero=entry.last_schedule_was_zero,
            )
            if next_countdown is ScheduleDefer.NEXT_USER_MESSAGE:
                entry.countdown = None
                entry.awaiting_user_message = True
                entry.last_schedule_was_zero = False
                break
            entry.countdown = next_countdown
            entry.last_schedule_was_zero = next_countdown == 0

        return last_msg_id, cursor, injected

    def before_model(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        metadata = _build_runtime_metadata(self._metadata, runtime)
        changed = False
        was_initialized = entry.initialized

        if not entry.initialized:
            sched_ctx = ScheduleContext(
                inference_count=entry.inference_count,
                previous_results=tuple(results),
                metadata=metadata,
            )
            initial_countdown = _validate_schedule_value(
                _invoke_sync(self._scheduler, sched_ctx),
                previous_was_zero=False,
            )
            entry.initialized = True
            entry.awaiting_user_message = initial_countdown is ScheduleDefer.NEXT_USER_MESSAGE
            entry.countdown = (
                None if initial_countdown is ScheduleDefer.NEXT_USER_MESSAGE else initial_countdown
            )
            entry.last_schedule_was_zero = initial_countdown == 0
            if entry.awaiting_user_message and messages:
                # Anchor the deferral at the current transcript; otherwise the whole
                # history would look like a fresh user message on the next step.
                entry.last_message_id = getattr(messages[-1], "id", None)
                entry.message_cursor = len(messages)
            last_msg_id = entry.last_message_id
            cursor = entry.message_cursor
            changed = True

        if (
            was_initialized
            and entry.awaiting_user_message
            and _has_new_user_message(messages, last_message_id=last_msg_id, cursor=cursor)
        ):
            # Re-arming means a new user message arrived, which invalidates whatever the
            # scheduler previously decided (it cannot see the transcript). Polling it here
            # would replay a stale "wait for the next user message" forever, so supervise
            # immediately; the scheduler is polled again from the due-supervision loop.
            entry.awaiting_user_message = False
            entry.countdown = 0
            entry.last_schedule_was_zero = False
            changed = True

        injected: list[BaseMessage] = []
        if entry.countdown == 0 and not _has_pending_tool_calls(messages):
            last_msg_id, cursor, injected = self._run_due_supervisions_sync(
                working_messages=messages,
                results=results,
                last_msg_id=last_msg_id,
                cursor=cursor,
                entry=entry,
                metadata=metadata,
            )
            changed = True

        if not changed:
            return None
        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
        )

    async def abefore_model(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        metadata = _build_runtime_metadata(self._metadata, runtime)
        changed = False
        was_initialized = entry.initialized

        if not entry.initialized:
            sched_ctx = ScheduleContext(
                inference_count=entry.inference_count,
                previous_results=tuple(results),
                metadata=metadata,
            )
            initial_countdown = _validate_schedule_value(
                await _invoke_async(self._scheduler, sched_ctx),
                previous_was_zero=False,
            )
            entry.initialized = True
            entry.awaiting_user_message = initial_countdown is ScheduleDefer.NEXT_USER_MESSAGE
            entry.countdown = (
                None if initial_countdown is ScheduleDefer.NEXT_USER_MESSAGE else initial_countdown
            )
            entry.last_schedule_was_zero = initial_countdown == 0
            if entry.awaiting_user_message and messages:
                # Anchor the deferral at the current transcript; otherwise the whole
                # history would look like a fresh user message on the next step.
                entry.last_message_id = getattr(messages[-1], "id", None)
                entry.message_cursor = len(messages)
            last_msg_id = entry.last_message_id
            cursor = entry.message_cursor
            changed = True

        if (
            was_initialized
            and entry.awaiting_user_message
            and _has_new_user_message(messages, last_message_id=last_msg_id, cursor=cursor)
        ):
            # Re-arming means a new user message arrived, which invalidates whatever the
            # scheduler previously decided (it cannot see the transcript). Polling it here
            # would replay a stale "wait for the next user message" forever, so supervise
            # immediately; the scheduler is polled again from the due-supervision loop.
            entry.awaiting_user_message = False
            entry.countdown = 0
            entry.last_schedule_was_zero = False
            changed = True

        injected: list[BaseMessage] = []
        if entry.countdown == 0 and not _has_pending_tool_calls(messages):
            last_msg_id, cursor, injected = await self._run_due_supervisions_async(
                working_messages=messages,
                results=results,
                last_msg_id=last_msg_id,
                cursor=cursor,
                entry=entry,
                metadata=metadata,
            )
            changed = True

        if not changed:
            return None
        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
        )

    @hook_config(can_jump_to=["model"])
    def after_model(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        metadata = _build_runtime_metadata(self._metadata, runtime)

        entry.inference_count += 1
        entry.last_schedule_was_zero = False
        if entry.countdown is not None and entry.countdown > 0:
            entry.countdown -= 1

        injected: list[BaseMessage] = []
        if entry.countdown == 0 and not _has_pending_tool_calls(messages):
            last_msg_id, cursor, injected = self._run_due_supervisions_sync(
                working_messages=messages,
                results=results,
                last_msg_id=last_msg_id,
                cursor=cursor,
                entry=entry,
                metadata=metadata,
            )

        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
            jump_to_model=bool(injected),
        )

    @hook_config(can_jump_to=["model"])
    async def aafter_model(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        metadata = _build_runtime_metadata(self._metadata, runtime)

        entry.inference_count += 1
        entry.last_schedule_was_zero = False
        if entry.countdown is not None and entry.countdown > 0:
            entry.countdown -= 1

        injected: list[BaseMessage] = []
        if entry.countdown == 0 and not _has_pending_tool_calls(messages):
            last_msg_id, cursor, injected = await self._run_due_supervisions_async(
                working_messages=messages,
                results=results,
                last_msg_id=last_msg_id,
                cursor=cursor,
                entry=entry,
                metadata=metadata,
            )

        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
            jump_to_model=bool(injected),
        )

    @hook_config(can_jump_to=["model"])
    def after_agent(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        if entry.countdown != 0 or _has_pending_tool_calls(messages):
            return None

        metadata = _build_runtime_metadata(self._metadata, runtime)
        last_msg_id, cursor, injected = self._run_due_supervisions_sync(
            working_messages=messages,
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            entry=entry,
            metadata=metadata,
        )
        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
            jump_to_model=bool(injected),
        )

    @hook_config(can_jump_to=["model"])
    async def aafter_agent(
        self,
        state: SupervisionState,
        runtime: Runtime[Any],
    ) -> dict[str, Any] | None:
        messages, results, last_msg_id, cursor, schedules, entry = self._load_state(state)
        if entry.countdown != 0 or _has_pending_tool_calls(messages):
            return None

        metadata = _build_runtime_metadata(self._metadata, runtime)
        last_msg_id, cursor, injected = await self._run_due_supervisions_async(
            working_messages=messages,
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            entry=entry,
            metadata=metadata,
        )
        return self._build_update(
            results=results,
            last_msg_id=last_msg_id,
            cursor=cursor,
            schedules=schedules,
            entry=entry,
            injected_messages=injected,
            jump_to_model=bool(injected),
        )


__all__ = [
    "SUPERVISION_DIRECTIVE_KWARG",
    "SUPERVISORY_MESSAGE_INDICATOR",
    "ScheduleContext",
    "ScheduleDefer",
    "Scheduler",
    "SupervisionContext",
    "SupervisionMiddleware",
    "SupervisionResult",
    "SupervisionState",
    "Supervisor",
    "format_supervisory_directive",
    "has_pending_tool_calls",
]
