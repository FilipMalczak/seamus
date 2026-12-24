"""Routes for session lifecycle and user input dispatch."""

import asyncio
import logging
from collections.abc import Mapping
from dataclasses import replace
from datetime import UTC, datetime
from typing import Annotated, Any
from uuid import UUID

from fastapi import APIRouter, Body, HTTPException, Query, Request, status
from fastapi.responses import Response, StreamingResponse

from seamus.config.models import InferenceFormat, SteerableEmptyQueueStrategy
from seamus.config.settings import get_system_settings_store
from seamus.credentials import CredentialResolutionError, RunnabilityStatus, get_credential_resolver
from seamus.domain.entities import Attempt, AttemptTrigger
from seamus.domain.resolution import (
    EntityNotFoundError,
    resolve_attempt,
    resolve_session,
    resolve_thread,
)
from seamus.export.archive import (
    SessionArchiveError,
    export_session_archive_bytes,
)
from seamus.export.transcript import (
    DEFAULT_PRESET,
    PRESETS,
    BranchMarker,
    TranscriptContext,
    TranscriptOptions,
    build_session_timeline,
    render_transcript,
)
from seamus.harness.artifacts import ArtifactResolver
from seamus.harness.budget import BudgetEvaluator
from seamus.harness.comments import resolve_anchor_seq
from seamus.harness.health import HealthSnapshot, SessionHealthSupervisor
from seamus.harness.inspector import (
    AgentInspectReport,
    BudgetInspectInfo,
    SteerableInspectInfo,
    UsageInspectInfo,
    build_agent_inspect_report,
    build_usage_inspect_info,
)
from seamus.harness.messages import (
    build_attempt_chat_messages,
    build_conversation_map,
    paginate_chat_messages,
)
from seamus.harness.runner import SessionBusyError, get_runner_registry
from seamus.harness.steerable import get_steerable_registry
from seamus.harness.store import SlugConflictError, get_harness_store
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.workspace import get_workspace_manager
from seamus.server.schemas import (
    AttemptDetailResponse,
    AttemptSummaryResponse,
    BranchSessionRequest,
    BudgetExtendRequest,
    ConversationMapResponse,
    CreateMountedRepoPrRequest,
    CreateMountedRepoPrResponse,
    EntityMetadataSchema,
    EntityMetadataUpdateRequest,
    GeneratePrDescriptionRequest,
    GeneratePrDescriptionResponse,
    InspectorToolToggleRequest,
    MountedRepoBranchInfo,
    MountedRepoCommitInfo,
    MountedRepoDiffInfo,
    MountedRepoGitDetails,
    MountedRepoPullRequestInfo,
    MountedRepoUncommittedFile,
    PaginatedMessagesResponse,
    RetryAttemptRequest,
    SessionCreateRequest,
    SessionDetailResponse,
    SessionDiffResponse,
    SessionGitDetailsResponse,
    SessionHealthUpdateRequest,
    SessionModeSwitchRequest,
    SessionMoveRequest,
    SessionPauseRequest,
    SessionPinRequest,
    SessionReseedRequest,
    SessionUpdateRequest,
    SteerableResponseRequest,
    SteerableStrategyRequest,
    TerminalCompleteRequest,
    TerminalCompleteResponse,
    TerminalInfoResponse,
    TerminalStreamRequest,
    ThreadCommentCreateRequest,
    ThreadCommentSchema,
    ThreadCommentUpdateRequest,
    ThreadResponse,
    UserInputRequest,
)

router = APIRouter(prefix="/agent/{agent_identifier}/session", tags=["sessions"])
logger = logging.getLogger(__name__)


def thread_to_response(
    thread: Any,
    session: Any | None = None,
    cost_usd: float | None = None,
) -> ThreadResponse:
    """Serialize a Thread domain entity to ThreadResponse."""
    attempt_count = 1
    if session is not None:
        counts = session.thread_attempt_counts()
        attempt_count = counts.get(session.resolve_thread_root_id(thread.id), 1)
    return ThreadResponse(
        id=thread.id,
        name=thread.name,
        created_at=thread.created_at,
        last_touched_at=thread.last_touched_at,
        is_open=thread.is_open,
        status=thread.status,
        mode=thread.mode,
        phase=thread.phase,
        mode_label=thread.mode_label,
        attempt_count=attempt_count,
        cost_usd=cost_usd,
        metadata=EntityMetadataSchema.model_validate(thread.metadata),
    )


def attempt_to_summary(attempt: Attempt) -> AttemptSummaryResponse:
    """Serialize an Attempt domain entity to AttemptSummaryResponse."""
    return AttemptSummaryResponse(
        id=attempt.id,
        session_id=attempt.session_id,
        index=attempt.index,
        parent_attempt_id=attempt.parent_attempt_id,
        created_at=attempt.created_at,
        last_touched_at=attempt.last_touched_at,
        status=attempt.status,
        trigger=attempt.trigger,
        trigger_reason=attempt.trigger_reason,
        failure_reason=attempt.failure_reason,
        provenance=attempt.provenance,
        tip_commit=attempt.tip_commit,
        thread_count=len(attempt.threads),
        exchange_count=attempt.total_exchange_count,
    )


def attempt_to_detail(attempt: Attempt) -> AttemptDetailResponse:
    """Serialize an Attempt domain entity to AttemptDetailResponse."""
    summary = attempt_to_summary(attempt)
    threads = [
        thread_to_response(t) for t in sorted(attempt.threads.values(), key=lambda t: t.created_at)
    ]
    return AttemptDetailResponse(
        **summary.model_dump(),
        config=attempt.config,
        active_plan_id=attempt.active_plan_id,
        threads=threads,
    )


def _to_session_detail(session: Any, *, evaluate_runnability: bool = True) -> SessionDetailResponse:
    threads = [
        thread_to_response(t, session=session)
        for t in sorted(session.resolve_attempt_threads(), key=lambda t: t.created_at)
    ]
    attempts = [attempt_to_summary(a) for a in session.ordered_attempts()]
    runnability = (
        get_credential_resolver().evaluate_config_runnability_sync(session.config)
        if evaluate_runnability
        else RunnabilityStatus()
    )
    return SessionDetailResponse(
        id=session.id,
        agent_id=session.agent_id,
        name=session.name,
        created_at=session.created_at,
        last_touched_at=session.last_touched_at,
        config=session.config,
        status=session.status,
        paused=session.paused,
        position=session.position,
        active_plan_id=session.active_plan_id,
        provenance=session.provenance,
        lineage=session.lineage,
        head_attempt_id=session.head_attempt_id,
        attempt_count=len(attempts),
        attempts=attempts,
        threads=threads,
        runnability=runnability,
        metadata=EntityMetadataSchema.model_validate(session.metadata),
        pinned=session.pinned,
    )


@router.post("", response_model=SessionDetailResponse, status_code=status.HTTP_201_CREATED)
async def create_session(
    agent_identifier: str,
    payload: SessionCreateRequest,
) -> SessionDetailResponse:
    """Create a new session under an agent with an initial open thread."""
    store = get_harness_store()
    try:
        session = await asyncio.to_thread(
            store.create_session,
            agent_identifier=agent_identifier,
            config=payload.config,
            name=payload.name,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.get("/{session_identifier}", response_model=SessionDetailResponse)
async def get_session(
    agent_identifier: str,
    session_identifier: str,
) -> SessionDetailResponse:
    """Get session details and list its threads."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.get("/{session_identifier}/stream")
async def stream_session(
    agent_identifier: str,
    session_identifier: str,
    request: Request,
    follow: bool = True,
    replay: bool = True,
    attempt_id: str | None = None,
) -> StreamingResponse:
    """Stream session messages over SSE (head attempt by default, or specific attempt_id)."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        if attempt_id is not None:
            resolve_attempt(session, attempt_id)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    runnability = await get_credential_resolver().evaluate_config_runnability_async(
        session.config, force=True
    )
    if not runnability.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=runnability.reason or "Session cannot run: credential check failed.",
        )

    registry = get_runner_registry()
    try:
        runner = registry.get_runner(session, agent=agent)
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    accept_header = request.headers.get("accept")
    target_attempt = (
        resolve_attempt(session, attempt_id) if attempt_id is not None else session.head_attempt
    )
    for th in session.resolve_attempt_threads(target_attempt):
        await store.ensure_thread_events_loaded(session, th.id)

    return StreamingResponse(
        runner.stream_session_events(
            session=session,
            accept_header=accept_header,
            follow=follow,
            replay=replay,
            attempt_id=attempt_id,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{session_identifier}/attempts", response_model=list[AttemptSummaryResponse])
async def list_session_attempts(
    agent_identifier: str,
    session_identifier: str,
) -> list[AttemptSummaryResponse]:
    """List ordered execution Attempts for a session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return [attempt_to_summary(att) for att in session.ordered_attempts()]


@router.post(
    "/{session_identifier}/attempts/retry",
    response_model=AttemptDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def retry_session_attempt(
    agent_identifier: str,
    session_identifier: str,
    payload: RetryAttemptRequest,
) -> AttemptDetailResponse:
    """Manually fork a retry Attempt inside an existing session (D4)."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    for th in list(session.all_threads().values()):
        await store.ensure_thread_events_loaded(session, th.id)

    try:
        attempt = await store.fork_attempt_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            trigger=AttemptTrigger.RETRY,
            trigger_reason=payload.reason,
            target_id=payload.target_id,
            position=payload.position,
            item_type=payload.item_type,
            parent_attempt_id=payload.parent_attempt_id,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return attempt_to_detail(attempt)


@router.get(
    "/{session_identifier}/attempts/{attempt_identifier}",
    response_model=AttemptDetailResponse,
)
async def get_session_attempt(
    agent_identifier: str,
    session_identifier: str,
    attempt_identifier: str,
) -> AttemptDetailResponse:
    """Retrieve details for a specific execution Attempt within a session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        attempt = resolve_attempt(session, attempt_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return attempt_to_detail(attempt)


@router.get("/{session_identifier}/messages", response_model=PaginatedMessagesResponse)
async def get_session_messages(
    agent_identifier: str,
    session_identifier: str,
    limit: int | None = None,
    before_id: str | None = None,
    after_id: str | None = None,
    around_id: str | None = None,
    tail: bool = False,
    include_reasoning: bool = True,
    include_tool_calls: bool = True,
    include_health: bool = True,
    attempt_id: str | None = None,
    focus_only: bool = False,
) -> PaginatedMessagesResponse:
    """Retrieve paginated session messages (for head attempt by default, or specific attempt_id)."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        target_attempt = (
            resolve_attempt(session, attempt_id) if attempt_id is not None else session.head_attempt
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if limit is None:
        sys_settings = get_system_settings_store().get_settings()
        limit = sys_settings.api_batch_size

    for th in session.resolve_attempt_threads(target_attempt):
        await store.ensure_thread_events_loaded(session, th.id)

    attempts_by_id = {str(a.id): a for a in session.attempts.values()}
    chat_messages = build_attempt_chat_messages(
        target_attempt, attempts_by_id=attempts_by_id, session=session
    )
    page = paginate_chat_messages(
        chat_messages,
        limit=limit,
        before_id=before_id,
        after_id=after_id,
        around_id=around_id,
        tail=tail,
        include_reasoning=include_reasoning,
        include_tool_calls=include_tool_calls,
        include_health=include_health,
        focus_only=focus_only,
    )
    page.attempt_id = target_attempt.id
    page.attempt_index = target_attempt.index
    return page


@router.get("/{session_identifier}/conversation-map", response_model=ConversationMapResponse)
async def get_session_conversation_map(
    agent_identifier: str,
    session_identifier: str,
    attempt_id: str | None = None,
) -> ConversationMapResponse:
    """Retrieve the session-wide editorial conversation map for focused session view."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        target_attempt = (
            resolve_attempt(session, attempt_id) if attempt_id is not None else session.head_attempt
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    for th in session.resolve_attempt_threads(target_attempt):
        await store.ensure_thread_events_loaded(session, th.id)

    attempts_by_id = {str(a.id): a for a in session.attempts.values()}
    chat_messages = build_attempt_chat_messages(
        target_attempt, attempts_by_id=attempts_by_id, session=session
    )
    return ConversationMapResponse(
        items=build_conversation_map(chat_messages),
        attempt_id=target_attempt.id,
        attempt_index=target_attempt.index,
    )


@router.get(
    "/{session_identifier}/export",
    responses={200: {"content": {"application/gzip": {}}}},
)
async def export_session_archive(
    agent_identifier: str,
    session_identifier: str,
) -> Response:
    """Export the full session into a single portable ``.tar.gz`` archive."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    sql_repo = SqlPersistenceRepository()
    for att in session.ordered_attempts():
        for th in att.threads.values():
            await store.ensure_thread_events_loaded(session, th.id)

    try:
        archive_bytes, filename = await export_session_archive_bytes(
            agent=agent,
            session=session,
            sql_repo=sql_repo,
            archived=False,
        )
    except SessionArchiveError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return Response(
        content=archive_bytes,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    "/{session_identifier}/transcript",
    responses={200: {"content": {"text/markdown": {}}}},
)
async def get_session_transcript(
    agent_identifier: str,
    session_identifier: str,
    preset: str | None = None,
    include_header: bool | None = None,
    include_synthetic: bool | None = None,
    include_supervisory: bool | None = None,
    include_artifacts: bool | None = None,
    include_health: bool | None = None,
    include_errors: bool | None = None,
    include_inference_stopped: bool | None = None,
    include_daemons: bool | None = None,
    include_comments: bool | None = None,
    include_reasoning: bool | None = None,
    include_tool_calls: bool | None = None,
    include_timestamps: bool | None = None,
    include_hidden_summaries: bool | None = None,
    include_rewound: bool | None = None,
    max_message_chars: int | None = None,
) -> Response:
    """Render the whole session's merged timeline as PR-pasteable Markdown."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    options = _resolve_transcript_options(
        preset=preset,
        overrides={
            "include_header": include_header,
            "include_synthetic": include_synthetic,
            "include_supervisory": include_supervisory,
            "include_artifacts": include_artifacts,
            "include_health": include_health,
            "include_errors": include_errors,
            "include_inference_stopped": include_inference_stopped,
            "include_daemons": include_daemons,
            "include_comments": include_comments,
            "include_reasoning": include_reasoning,
            "include_tool_calls": include_tool_calls,
            "include_timestamps": include_timestamps,
            "include_hidden_summaries": include_hidden_summaries,
            "include_rewound": include_rewound,
            "max_message_chars": max_message_chars,
        },
    )
    if options is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST, detail=f"Unknown transcript preset: {preset}"
        )

    # The merged timeline walks Attempt ancestors, so every thread needs its events.
    for thread in session.all_threads().values():
        await store.ensure_thread_events_loaded(session, thread.id)

    attempts_by_id = {str(a.id): a for a in session.attempts.values()}
    timeline = build_session_timeline(session, attempts_by_id=attempts_by_id, options=options)

    ctx = TranscriptContext(
        agent_name=agent.name,
        session_name=session.name,
        session_id=str(session.id),
        attempt_index=session.head_attempt.index,
        attempt_count=len(session.attempts),
        attempt_status=session.head_attempt.status.value,
        thread_count=len(session.all_threads()),
        model_name=session.config.model_name,
        provider_format=session.config.inference.format.value,
        created_at=_format_transcript_time(session.created_at),
        last_touched_at=_format_transcript_time(session.last_touched_at),
        usage=_normalize_transcript_usage(
            await _load_usage_inspect_info(
                agent_id=agent.id,
                session_id=session.id,
                attempt_id=session.head_attempt_id,
                thread_id=None,
            )
        ),
        artifact_titles=_artifact_title_map(agent.id, session.id),
        branches=tuple(
            BranchMarker(
                anchor_bubble_id=prov.parent_message_id,
                parent_session_name=prov.parent_session_name,
                position=prov.branch_position,
            )
            for prov in (session.lineage or ([session.provenance] if session.provenance else []))
        ),
    )
    return Response(
        content=render_transcript(timeline, options, ctx),
        media_type="text/markdown; charset=utf-8",
    )


def _resolve_transcript_options(
    *,
    preset: str | None,
    overrides: Mapping[str, bool | int | None],
) -> TranscriptOptions | None:
    """Combine a named preset with explicitly supplied flags; ``None`` means "unset"."""
    name = preset or DEFAULT_PRESET
    base = PRESETS.get(name)
    if base is None:
        return None
    changes: dict[str, Any] = {key: value for key, value in overrides.items() if value is not None}
    return replace(base, **changes) if changes else base


def _format_transcript_time(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%d %H:%M UTC")


def _normalize_transcript_usage(info: UsageInspectInfo | None) -> dict[str, Any] | None:
    """Flatten the session totals the header needs into a plain dict."""
    if info is None:
        return None
    totals = info.session_excluding_daemons
    return {
        "input_tokens": totals.input_tokens,
        "output_tokens": totals.output_tokens,
        "cached_input_tokens": totals.cached_input_tokens,
        "reasoning_tokens": totals.reasoning_tokens,
        "cost_usd": totals.cost_usd,
        "cost_sources": list(totals.cost_sources),
    }


def _artifact_title_map(agent_id: UUID, session_id: UUID) -> dict[str, str]:
    """Best-effort uuid -> display title map; artifacts are optional for an export."""
    try:
        resolver = ArtifactResolver(
            get_workspace_manager().get_session_artifacts_dir(agent_id, session_id)
        )
        return {
            artifact.uuid: artifact.title or artifact.manifest.name
            for artifact in resolver.list_artifacts()
        }
    except Exception:
        logger.debug("Failed to resolve artifact titles for session %s", session_id, exc_info=True)
        return {}


@router.post("/{session_identifier}", response_model=SessionDetailResponse)
async def update_session(
    agent_identifier: str,
    session_identifier: str,
    payload: SessionUpdateRequest,
) -> SessionDetailResponse:
    """Update session name and configuration with full updated object."""
    store = get_harness_store()
    try:
        session = await store.update_session_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            config=payload.config,
            name=payload.name,
        )
        if session.config.is_complete():
            try:
                get_runner_registry().reload_session_runner(session)
            except Exception:
                logger.exception("Failed to reload runner for session %s on update", session.id)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (SlugConflictError, SessionBusyError) as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.patch("/{session_identifier}/metadata", response_model=SessionDetailResponse)
async def update_session_metadata(
    agent_identifier: str,
    session_identifier: str,
    payload: EntityMetadataUpdateRequest,
) -> SessionDetailResponse:
    """Apply a partial user-metadata patch to a session."""
    store = get_harness_store()
    try:
        session = await store.update_session_metadata_async(
            agent_identifier,
            session_identifier,
            notes=payload.notes,
            labels=payload.labels,
            properties=payload.properties,
            fields_set=set(payload.model_fields_set),
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return _to_session_detail(session)


def _find_owning_thread(session: Any, comment_id: UUID, thread_id: str | None = None) -> Any:
    """Locate the thread that owns ``comment_id`` in the live store."""
    candidates = (
        [resolve_thread(session, thread_id)] if thread_id else session.all_threads().values()
    )
    for thread in candidates:
        if any(comment.id == comment_id for comment in thread.comments):
            return thread
    return None


@router.get("/{session_identifier}/comments", response_model=list[ThreadCommentSchema])
async def list_session_comments(
    agent_identifier: str,
    session_identifier: str,
    attempt_id: str | None = None,
) -> list[ThreadCommentSchema]:
    """List comments resolved across an attempt's visible thread timeline."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        attempt = resolve_attempt(session, attempt_id) if attempt_id else session.head_attempt
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    seen: set[UUID] = set()
    resolved: list[ThreadCommentSchema] = []
    for thread in session.resolve_attempt_threads(attempt):
        await store.ensure_thread_events_loaded(session, thread.id)
        for comment in session.resolve_thread_comments(thread.id):
            if comment.id in seen:
                continue
            seen.add(comment.id)
            resolved.append(ThreadCommentSchema.model_validate(comment))
    return resolved


async def _resolve_session_comment_target(
    store: Any,
    session: Any,
    *,
    attempt_id: str | None,
    thread_id: str | None,
    after_bubble_id: str | None,
    before_bubble_id: str | None,
    after_comment_id: str | None = None,
    before_comment_id: str | None = None,
) -> tuple[Any, list[Any]]:
    """Resolve which owning thread a session-merged comment anchors into and its events."""
    attempt = resolve_attempt(session, attempt_id) if attempt_id else session.head_attempt
    threads = session.resolve_attempt_threads(attempt)
    if thread_id:
        candidates = [resolve_thread(session, thread_id)]
    else:
        candidates = threads
    if not candidates:
        msg = "Session has no threads to anchor a comment."
        raise EntityNotFoundError(msg)

    target_comment_id = after_comment_id or before_comment_id
    if target_comment_id and not after_bubble_id and not before_bubble_id:
        for thread in candidates:
            await store.ensure_thread_events_loaded(session, thread.id)
            resolved_comments = session.resolve_thread_comments(thread.id)
            if any(str(c.id) == str(target_comment_id) for c in resolved_comments):
                return thread, session.resolve_thread_events(thread.id)
        msg = "Could not resolve comment anchor."
        raise ValueError(msg)

    if after_bubble_id or before_bubble_id:
        for thread in candidates:
            await store.ensure_thread_events_loaded(session, thread.id)
            events = session.resolve_thread_events(thread.id)
            anchor = resolve_anchor_seq(
                events, after_bubble_id=after_bubble_id, before_bubble_id=before_bubble_id
            )
            if anchor is not None:
                return thread, events
        msg = "Could not resolve comment anchor."
        raise ValueError(msg)

    # A merged view with no bubble/comment anchor targets the last visible thread.
    thread = candidates[-1]
    await store.ensure_thread_events_loaded(session, thread.id)
    return thread, session.resolve_thread_events(thread.id)


@router.post(
    "/{session_identifier}/comments",
    response_model=ThreadCommentSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_session_comment(
    agent_identifier: str,
    session_identifier: str,
    payload: ThreadCommentCreateRequest,
) -> ThreadCommentSchema:
    """Create a comment from the merged session view, resolving its owning thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread, events = await _resolve_session_comment_target(
            store,
            session,
            attempt_id=payload.attempt_id,
            thread_id=str(payload.thread_id) if payload.thread_id else None,
            after_bubble_id=payload.after_bubble_id,
            before_bubble_id=payload.before_bubble_id,
            after_comment_id=payload.after_comment_id,
            before_comment_id=payload.before_comment_id,
        )
        anchor = resolve_anchor_seq(
            events,
            anchor_seq=payload.anchor_seq,
            after_bubble_id=payload.after_bubble_id,
            before_bubble_id=payload.before_bubble_id,
            after_comment_id=payload.after_comment_id,
            before_comment_id=payload.before_comment_id,
            comments=session.resolve_thread_comments(thread.id),
        )
        if anchor is None:
            msg = "Could not resolve comment anchor."
            raise ValueError(msg)
        comment = await store.create_thread_comment(
            session,
            thread,
            text=payload.text,
            anchor_seq=anchor,
            after_comment_id=(UUID(payload.after_comment_id) if payload.after_comment_id else None),
            before_comment_id=(
                UUID(payload.before_comment_id) if payload.before_comment_id else None
            ),
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ThreadCommentSchema.model_validate(comment)


@router.patch(
    "/{session_identifier}/comments/{comment_id}",
    response_model=ThreadCommentSchema,
)
async def update_session_comment(
    agent_identifier: str,
    session_identifier: str,
    comment_id: UUID,
    payload: ThreadCommentUpdateRequest,
) -> ThreadCommentSchema:
    """Update a comment addressed from the merged session view."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = _find_owning_thread(
            session, comment_id, str(payload.thread_id) if payload.thread_id else None
        )
        if thread is None:
            msg = f"Comment '{comment_id}' not found in session '{session.id}'."
            raise EntityNotFoundError(msg)
        await store.ensure_thread_events_loaded(session, thread.id)
        anchor: int | None = None
        if (
            payload.anchor_seq is not None
            or payload.after_bubble_id
            or payload.before_bubble_id
            or payload.after_comment_id
            or payload.before_comment_id
        ):
            anchor = resolve_anchor_seq(
                session.resolve_thread_events(thread.id),
                anchor_seq=payload.anchor_seq,
                after_bubble_id=payload.after_bubble_id,
                before_bubble_id=payload.before_bubble_id,
                after_comment_id=payload.after_comment_id,
                before_comment_id=payload.before_comment_id,
                comments=session.resolve_thread_comments(thread.id),
            )
            if anchor is None:
                msg = "Could not resolve comment anchor."
                raise ValueError(msg)
        comment = await store.update_thread_comment(
            session, thread, comment_id, text=payload.text, anchor_seq=anchor
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ThreadCommentSchema.model_validate(comment)


@router.delete(
    "/{session_identifier}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_session_comment(
    agent_identifier: str,
    session_identifier: str,
    comment_id: UUID,
    thread_id: str | None = None,
) -> None:
    """Delete a comment addressed from the merged session view."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = _find_owning_thread(session, comment_id, thread_id)
        if thread is None:
            msg = f"Comment '{comment_id}' not found in session '{session.id}'."
            raise EntityNotFoundError(msg)
        await store.delete_thread_comment(session, thread, comment_id)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{session_identifier}/kill", response_model=SessionDetailResponse)
async def kill_session(
    agent_identifier: str,
    session_identifier: str,
) -> SessionDetailResponse:
    """Manually terminate a session, preventing future turns and closing Sync PR."""
    store = get_harness_store()
    try:
        session = await store.kill_session_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.post("/{session_identifier}/move", response_model=SessionDetailResponse)
async def move_session(
    agent_identifier: str,
    session_identifier: str,
    payload: SessionMoveRequest,
) -> SessionDetailResponse:
    """Move a session, with its workspace and Git history, to another agent."""
    store = get_harness_store()
    try:
        session = await store.move_session_async(
            source_agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            target_agent_id=payload.target_agent_id,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.post("/{session_identifier}/pause", response_model=SessionDetailResponse)
async def pause_session(
    agent_identifier: str,
    session_identifier: str,
    payload: Annotated[SessionPauseRequest | None, Body()] = None,
) -> SessionDetailResponse:
    """Toggle or set pause state for an active session."""
    store = get_harness_store()
    try:
        session = await store.set_session_paused_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            paused=payload.paused if payload is not None else None,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SessionBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.post("/{session_identifier}/pin", response_model=SessionDetailResponse)
async def pin_session(
    agent_identifier: str,
    session_identifier: str,
    payload: Annotated[SessionPinRequest, Body()],
) -> SessionDetailResponse:
    """Set the pinned flag for a session; archived sessions are not resolvable (404)."""
    store = get_harness_store()
    try:
        session = await store.set_session_pinned_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            pinned=payload.pinned,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.post("/{session_identifier}/budget/extend", response_model=BudgetInspectInfo)
async def extend_session_budget(
    agent_identifier: str,
    session_identifier: str,
    payload: BudgetExtendRequest,
) -> BudgetInspectInfo:
    """Raise a budget rule's limit and disarm its latch for this session."""
    return await _mutate_session_budget(
        agent_identifier,
        session_identifier,
        event_type="BUDGET_EXTENDED",
        payload=payload.model_dump(mode="json"),
        apply=lambda runner: runner._budget.extend(
            payload.rule_id,
            usd_limit=payload.usd_limit,
            token_limit=payload.token_limit,
        ),
    )


@router.post("/{session_identifier}/budget/reset", response_model=BudgetInspectInfo)
async def reset_session_budget(
    agent_identifier: str,
    session_identifier: str,
) -> BudgetInspectInfo:
    """Zero the session's budget meters, re-arming every threshold."""
    return await _mutate_session_budget(
        agent_identifier,
        session_identifier,
        event_type="BUDGET_RESET",
        payload=None,
        apply=lambda runner: runner._budget.reset(),
    )


@router.post("/{session_identifier}/budget/disable", response_model=BudgetInspectInfo)
async def disable_session_budget(
    agent_identifier: str,
    session_identifier: str,
) -> BudgetInspectInfo:
    """Disarm budget enforcement for this session without discarding accumulated spend."""
    return await _mutate_session_budget(
        agent_identifier,
        session_identifier,
        event_type="BUDGET_DISABLED",
        payload=None,
        apply=lambda runner: runner._budget.disable(),
    )


async def _mutate_session_budget(
    agent_identifier: str,
    session_identifier: str,
    *,
    event_type: str,
    payload: dict[str, Any] | None,
    apply: Any,
) -> BudgetInspectInfo:
    """Apply a budget mutation to the live runner and record it on the open thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    runner = get_runner_registry().peek_runner(str(session.id))
    if runner is None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Session is not running; budget changes require a live runner.",
        )

    apply(runner)
    event: dict[str, Any] = {"type": event_type}
    if payload:
        event.update(payload)
    if event_type == "BUDGET_RESET":
        event.update(runner._budget.allowance_offset_payload())
    open_th = session.get_open_thread() if (session.is_active or session.threads) else None
    if open_th is not None:
        open_th.append_event(event)
        await runner._flush_unpersisted_events_to_sql(open_th)
    await runner._broadcast_budget_updated(open_th)
    return BudgetInspectInfo.model_validate(runner._budget.snapshot().model_dump(mode="json"))


@router.patch("/{session_identifier}/health", response_model=HealthSnapshot)
async def update_session_health(
    agent_identifier: str,
    session_identifier: str,
    payload: SessionHealthUpdateRequest,
) -> HealthSnapshot:
    """Update session health mode/config or clear runtime overrides without forking an Attempt."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    updated_health = (
        payload.health.model_copy(deep=True)
        if payload.health is not None
        else session.config.health.model_copy(deep=True)
    )
    if payload.mode is not None:
        updated_health.mode = payload.mode

    new_cfg = session.config.model_copy(deep=True)
    new_cfg.health = updated_health

    try:
        session = await store.update_session_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            config=new_cfg,
            name=session.name,
        )
    except (EntityNotFoundError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    runner = get_runner_registry().peek_runner(str(session.id))
    if runner is not None:
        runner.session.config.health = updated_health.model_copy(deep=True)
        runner.health_supervisor.update_config(
            updated_health,
            resample_k=session.config.inference.resample_k,
        )
        if payload.lift_tool_ban:
            runner.health_supervisor.lift_tool_ban(payload.lift_tool_ban)
        if payload.clear_guidance:
            runner.health_supervisor.clear_guidance()
        runner._sync_llm_health_params()
        await runner._broadcast_health_updated()
        return runner.health_supervisor.get_snapshot(is_session_paused=session.paused)

    open_th = session.get_open_thread() if (session.is_active or session.threads) else None
    if open_th is not None and not open_th.events_loaded:
        await store.ensure_thread_events_loaded(session, open_th.id)
    reseed_count = len(
        {
            att.config.inference.resample_k
            for att in session.ordered_attempts()
            if getattr(att.config.inference, "resample_k", 0) > 0
        }
    )
    sup = SessionHealthSupervisor(
        session_id=session.id,
        config=session.config.health,
        resample_k=session.config.inference.resample_k,
        reseed_forks_this_session=reseed_count,
    )
    if open_th is not None:
        sup.rehydrate_from_events(
            session.resolve_thread_events(open_th.id),
            prior_reseed_count=reseed_count,
        )
    return sup.get_snapshot(is_session_paused=session.paused)


@router.post("/{session_identifier}/health/reseed", response_model=AttemptDetailResponse)
async def reseed_session(
    agent_identifier: str,
    session_identifier: str,
    payload: Annotated[SessionReseedRequest | None, Body()] = None,
) -> AttemptDetailResponse:
    """Manually trigger a clean-point recovery Attempt fork with incremented resample_k."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    if session.status.value == "KILLED" or getattr(session, "archived", False):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot reseed {session.status.value} session '{session.id}'.",
        )

    runner = get_runner_registry().peek_runner(str(session.id))
    if runner is not None and runner._active_task is not None and not runner._active_task.done():
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Session '{session.id}' is currently executing a turn.",
        )

    if session.paused:
        session = await store.set_session_paused_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            paused=False,
        )

    open_th = session.get_open_thread()
    if not open_th.events_loaded:
        await store.ensure_thread_events_loaded(session, open_th.id)

    parent_att_id: str | None = str(session.head_attempt_id)
    target_id: str | None = None
    item_type: str | None = None
    if runner is not None:
        resolved = runner._resolve_clean_reseed_target(open_th)
        if resolved is not None:
            parent_att_id, target_id, item_type = resolved

    next_k = session.config.inference.resample_k + 1
    reseed_cfg = session.config.model_copy(deep=True)
    reseed_cfg.inference.resample_k = next_k
    reason = (
        payload.reason.strip()
        if payload is not None and payload.reason and payload.reason.strip()
        else f"Operator-triggered clean-point reseed (k={next_k})"
    )

    try:
        attempt = await store.fork_attempt_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            trigger=AttemptTrigger.RECOVERY,
            trigger_reason=reason,
            target_id=target_id,
            position="after",
            item_type=item_type,
            parent_attempt_id=parent_att_id,
            new_config=reseed_cfg,
            allow_active_runner=False,
        )
    except SessionBusyError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    runner_after = get_runner_registry().peek_runner(str(session.id))
    if runner_after is not None:
        await runner_after._broadcast_health_updated()

    return attempt_to_detail(attempt)


@router.post("/{session_identifier}/archive", status_code=status.HTTP_204_NO_CONTENT)
async def archive_session(
    agent_identifier: str,
    session_identifier: str,
) -> None:
    """Archive a session, enqueueing Gitea and disk archive in the WAL outbox."""
    store = get_harness_store()
    try:
        await store.archive_session_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/{session_identifier}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_session(
    agent_identifier: str,
    session_identifier: str,
) -> None:
    """Hard delete a session, enqueueing Gitea and disk cleanup in the WAL outbox."""
    store = get_harness_store()
    try:
        await store.delete_session_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.post("/{session_identifier}/mode", response_model=SessionDetailResponse)
async def switch_session_mode(
    agent_identifier: str,
    session_identifier: str,
    payload: SessionModeSwitchRequest,
) -> SessionDetailResponse:
    """Switch the session's operational mode and spawn a new thread in that mode."""
    store = get_harness_store()
    try:
        session = await store.switch_session_mode_async(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            mode=payload.mode,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_session_detail(session)


@router.post(
    "/{session_identifier}/branch",
    response_model=SessionDetailResponse,
    status_code=status.HTTP_201_CREATED,
)
async def branch_session(
    agent_identifier: str,
    session_identifier: str,
    payload: BranchSessionRequest,
) -> SessionDetailResponse:
    """Branch off a completed assistant message to create a new parallel session."""
    store = get_harness_store()
    try:
        target_id = payload.get_target_id()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        agent = store.resolve_agent(agent_identifier)
        parent_session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.backfill import persist_entities_to_sql
    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.outbox import OutboxOpType, get_outbox_worker

    for th in list(parent_session.all_threads().values()):
        await store.ensure_thread_events_loaded(parent_session, th.id)

    try:
        await get_outbox_worker().flush_session(parent_session.id)
    except Exception:
        logger.debug("Outbox flush before branch_session failed", exc_info=True)

    try:
        new_session = store.branch_session(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            target_id=target_id,
            position=payload.position,
            item_type=payload.item_type,
            name=payload.name,
            retry_inference=payload.retry_inference,
            attempt_id=payload.attempt_id,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    await persist_entities_to_sql(agent, new_session, list(new_session.all_threads().values()))
    if getattr(new_session, "_needs_sync_pr_outbox", False):
        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.enqueue_outbox_job(
                conn,
                repo_key=f"session:{new_session.id}",
                session_id=new_session.id,
                op_type=OutboxOpType.OPEN_SYNC_PR,
                idempotency_key=f"open-sync-pr:{new_session.id}",
                payload_json={
                    "agent_id": str(agent.id),
                    "session_id": str(new_session.id),
                },
            )
        get_outbox_worker().notify()

    return _to_session_detail(new_session)


@router.post(
    "/{session_identifier}/input",
    status_code=status.HTTP_202_ACCEPTED,
)
async def post_user_input(
    agent_identifier: str,
    session_identifier: str,
    payload: UserInputRequest,
) -> dict[str, str]:
    """Post user message input to the session's active thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    try:
        text = payload.get_text()
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    runnability = await get_credential_resolver().evaluate_config_runnability_async(
        session.config, force=True
    )
    if not runnability.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=runnability.reason or "Session cannot run: credential check failed.",
        )

    registry = get_runner_registry()
    try:
        runner = registry.get_runner(session, agent=agent)
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    try:
        user_msg_id = await runner.dispatch_user_input(text, message_id=payload.message_id)
    except SessionBusyError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    open_thread = session.get_open_thread()
    return {
        "status": "accepted",
        "thread_id": str(open_thread.id),
        "session_id": str(session.id),
        "message_id": user_msg_id,
    }


async def _load_usage_inspect_info(
    agent_id: UUID,
    session_id: UUID,
    attempt_id: UUID | None,
    thread_id: UUID | None,
) -> UsageInspectInfo | None:
    """Query SQL usage totals for inspector, degrading to None if unavailable."""
    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        raw = await repo.get_usage_report(
            agent_id=agent_id,
            session_id=session_id,
            attempt_id=attempt_id,
            thread_id=thread_id,
        )
        return build_usage_inspect_info(raw)
    except Exception:
        logger.debug("Failed to load usage inspect info for session %s", session_id, exc_info=True)
        return None


async def _load_budget_inspect_info(
    session: Any,
) -> BudgetInspectInfo | None:
    """Return budget state from the live runner, else from config plus persisted events."""
    runner = get_runner_registry().peek_runner(str(session.id))
    if runner is not None:
        try:
            return BudgetInspectInfo.model_validate(
                runner._budget.snapshot().model_dump(mode="json")
            )
        except Exception:
            logger.debug("Failed to read live budget snapshot for %s", session.id, exc_info=True)

    config = session.config.budget
    if not config.rules:
        return None
    open_th = session.get_open_thread() if (session.is_active or session.threads) else None
    events = session.resolve_thread_events(open_th.id) if open_th is not None else []
    try:
        evaluator = BudgetEvaluator(
            config,
            session_id=session.id,
            mode_of_thread=lambda tid: (
                str(session.all_threads()[tid].mode)
                if tid in session.all_threads() and session.all_threads()[tid].mode is not None
                else None
            ),
        )
        evaluator.rehydrate_from_events(events)
        return BudgetInspectInfo.model_validate(evaluator.snapshot().model_dump(mode="json"))
    except Exception:
        logger.debug("Failed to derive budget state for %s", session.id, exc_info=True)
        return None


@router.get(
    "/{session_identifier}/inspect",
    response_model=AgentInspectReport,
)
async def inspect_session_agent(
    agent_identifier: str,
    session_identifier: str,
    thread_id: str | None = Query(None, description="Optional thread identifier to inspect"),
) -> AgentInspectReport:
    """Return an agent inspection report reflecting state as of the latest inference run."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        target_th = (
            resolve_thread(session, thread_id)
            if thread_id is not None
            else session.get_open_thread()
        )
        await store.ensure_thread_events_loaded(session, target_th.id)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    usage_info = await _load_usage_inspect_info(
        agent_id=agent.id,
        session_id=session.id,
        attempt_id=session.head_attempt_id,
        thread_id=target_th.id,
    )
    budget_info = await _load_budget_inspect_info(session)
    try:
        return build_agent_inspect_report(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            thread_identifier=thread_id,
            usage=usage_info,
            budget=budget_info,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Failed to build agent inspect report")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate inspect report: {exc}",
        ) from exc


@router.patch(
    "/{session_identifier}/inspector/tools",
    response_model=AgentInspectReport,
)
async def toggle_session_inspector_tool(
    agent_identifier: str,
    session_identifier: str,
    payload: InspectorToolToggleRequest,
    thread_id: str | None = Query(None, description="Optional thread identifier to inspect"),
) -> AgentInspectReport:
    """Enable or disable a specific tool on the session configuration."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    disabled = list(session.config.disabled_tools)
    if payload.enabled:
        disabled = [name for name in disabled if name != payload.tool_name]
    elif payload.tool_name not in disabled:
        disabled.append(payload.tool_name)

    updated_config = session.config.model_copy(update={"disabled_tools": disabled}, deep=True)
    await asyncio.to_thread(
        store.update_session,
        agent_identifier=agent_identifier,
        session_identifier=session_identifier,
        config=updated_config,
        name=None,
    )
    target_th = (
        resolve_thread(session, thread_id) if thread_id is not None else session.get_open_thread()
    )
    usage_info = await _load_usage_inspect_info(
        agent_id=agent.id,
        session_id=session.id,
        attempt_id=session.head_attempt_id,
        thread_id=target_th.id,
    )
    return build_agent_inspect_report(
        agent_identifier=agent_identifier,
        session_identifier=session_identifier,
        thread_identifier=thread_id,
        usage=usage_info,
    )


def _resolve_steerable_instance(session_identifier: str, instance_id: str) -> Any:
    """Return the steerable instance or raise a 404 HTTP error."""
    registry = get_steerable_registry()
    instance = registry.get(instance_id)
    if instance is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Steerable instance '{instance_id}' was not found.",
        )
    return instance


def _steerable_to_inspect(instance: Any) -> SteerableInspectInfo:
    """Convert a steerable instance into its inspector representation."""
    return SteerableInspectInfo(
        instance_id=instance.instance_id,
        role=instance.role,
        strategy=instance.strategy.value,
        default_response=instance.default_response,
        wait_timeout=instance.wait_timeout,
        pending_count=instance.pending_count,
        known_tools=list(instance.known_tools),
        responses=list(instance.responses),
    )


def _ensure_steerable_runner_initialized(agent: Any, session: Any) -> None:
    """Ensure the SessionAgentRunner is constructed so hydrated steerable instances exist."""
    if session.config.inference.format == InferenceFormat.STEERABLE:
        try:
            get_runner_registry().get_runner(session, agent=agent)
        except Exception:
            logger.debug("Lazy steerable runner initialization skipped", exc_info=True)


@router.get("/{session_identifier}/steerable", response_model=list[SteerableInspectInfo])
async def list_steerable_models(
    agent_identifier: str,
    session_identifier: str,
) -> list[SteerableInspectInfo]:
    """List the steerable model instances registered for the session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    _ensure_steerable_runner_initialized(agent, session)
    return [
        _steerable_to_inspect(instance)
        for instance in get_steerable_registry().list_for_session(session.id)
    ]


@router.post(
    "/{session_identifier}/steerable/{instance_id}/responses",
    response_model=SteerableInspectInfo,
)
async def append_steerable_response(
    agent_identifier: str,
    session_identifier: str,
    instance_id: str,
    payload: SteerableResponseRequest,
) -> SteerableInspectInfo:
    """Append scripted responses to a steerable model's queue."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    _ensure_steerable_runner_initialized(agent, session)
    instance = _resolve_steerable_instance(session_identifier, instance_id)
    for response in payload.responses:
        instance.push(response)
    return _steerable_to_inspect(instance)


@router.put(
    "/{session_identifier}/steerable/{instance_id}/responses",
    response_model=SteerableInspectInfo,
)
async def replace_steerable_responses(
    agent_identifier: str,
    session_identifier: str,
    instance_id: str,
    payload: SteerableResponseRequest,
) -> SteerableInspectInfo:
    """Replace the whole scripted response queue of a steerable model.

    An empty ``responses`` list clears the queue. The API exposes no DELETE
    routes (INV-007), so clearing is expressed as a replacement.
    """
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    _ensure_steerable_runner_initialized(agent, session)
    instance = _resolve_steerable_instance(session_identifier, instance_id)
    instance.replace(payload.responses)
    return _steerable_to_inspect(instance)


@router.patch(
    "/{session_identifier}/steerable/{instance_id}/strategy",
    response_model=SteerableInspectInfo,
)
async def update_steerable_strategy(
    agent_identifier: str,
    session_identifier: str,
    instance_id: str,
    payload: SteerableStrategyRequest,
) -> SteerableInspectInfo:
    """Update the empty-queue strategy of a steerable model."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    _ensure_steerable_runner_initialized(agent, session)
    instance = _resolve_steerable_instance(session_identifier, instance_id)
    instance.strategy = SteerableEmptyQueueStrategy(payload.strategy)
    if payload.default_response is not None:
        instance.default_response = payload.default_response
    if payload.wait_timeout is not None:
        instance.wait_timeout = payload.wait_timeout
    return _steerable_to_inspect(instance)


@router.get(
    "/{session_identifier}/diff",
    response_model=SessionDiffResponse,
)
async def get_session_diff(
    agent_identifier: str,
    session_identifier: str,
) -> SessionDiffResponse:
    """Return the active Sync PR diff for the session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    ws_mgr = get_workspace_manager()
    from seamus.persistence.db.repository import SqlPersistenceRepository

    sql_repo = SqlPersistenceRepository()
    base_sha, head_sha, diff_text = await asyncio.to_thread(
        ws_mgr.get_local_sync_diff, session, agent
    )
    active_pr: dict[str, Any] | None = None
    sync_state = await sql_repo.get_sync_state(f"session:{session.id}")
    if sync_state and sync_state.get("sync_pr_number") is not None:
        active_pr = {"number": sync_state["sync_pr_number"]}
    if not diff_text and not head_sha:
        active_pr, diff_text = await asyncio.to_thread(ws_mgr.get_sync_pr_diff, session, agent)
    else:
        if active_pr is None and ws_mgr.settings.enabled:
            active_pr = await asyncio.to_thread(ws_mgr.get_active_sync_pr, session, agent)
            if active_pr and active_pr.get("number") is not None:
                session_dir = ws_mgr.get_session_workspace_path(agent.id, session.id)
                async with sql_repo.db.transaction() as conn:
                    await sql_repo.upsert_sync_state(
                        conn,
                        repo_key=f"session:{session.id}",
                        repo_path=str(session_dir),
                        sync_pr_number=int(active_pr["number"]),
                    )
        if base_sha and head_sha:
            cached = await sql_repo.get_cached_diff(session.id, base_sha, head_sha)
            if cached is not None:
                diff_text = cached
            else:
                await sql_repo.put_cached_diff(session.id, base_sha, head_sha, diff_text)

    mounted_repos: list[MountedRepoDiffInfo] = []
    if session.config.repositories:
        from seamus.persistence.external_repo import (
            calculate_mount_paths,
            get_external_repo_manager,
        )

        ext_mgr = get_external_repo_manager()
        mount_paths = calculate_mount_paths(session.config.repositories)
        changes_list = await asyncio.gather(
            *(
                asyncio.to_thread(
                    ext_mgr.get_working_copy_changes,
                    session.agent_id,
                    session.id,
                    repo_cfg,
                    mount_paths.get(repo_cfg.id, "repo"),
                )
                for repo_cfg in session.config.repositories
            )
        )
        repo_by_id = {r.id: r for r in session.config.repositories}
        for changes in changes_list:
            if changes is not None:
                matched_repo = repo_by_id.get(changes["attachment_id"])
                mounted_repos.append(
                    MountedRepoDiffInfo(
                        attachment_id=changes["attachment_id"],
                        mount_name=changes["mount_name"],
                        mount_path=changes["mount_path"],
                        url=changes["url"],
                        configured_branch=changes["configured_branch"],
                        current_branch=changes["current_branch"],
                        branch_changed=changes["branch_changed"],
                        base_commit=changes["base_commit"],
                        head_commit=changes["head_commit"],
                        commits=[MountedRepoCommitInfo(**c) for c in changes["commits"]],
                        local_branches=[
                            MountedRepoBranchInfo(**b) for b in changes.get("local_branches", [])
                        ],
                        uncommitted_files=[
                            MountedRepoUncommittedFile(**u)
                            for u in changes.get("uncommitted_files", [])
                        ],
                        diff=changes["diff"],
                        has_uncommitted_changes=changes["has_uncommitted_changes"],
                        gitea_repo_url=changes.get("gitea_repo_url"),
                        gitea_semantic_branch_url=changes.get("gitea_semantic_branch_url"),
                        gitea_checkpoint_branch_url=changes.get("gitea_checkpoint_branch_url"),
                        gitea_compare_url=changes.get("gitea_compare_url"),
                        has_credential=bool(matched_repo and matched_repo.credential),
                    )
                )

    pr_number: int | None = None
    pr_url: str | None = None
    session_branch_url: str | None = None
    compare_url: str | None = None
    persist_settings = ws_mgr.settings
    org_name = ws_mgr.get_agent_org_name(agent.id)
    session_repo_name = ws_mgr.get_session_repo_name(session.id)
    base_repo_name = ws_mgr.get_agent_repo_name(agent.id)
    if persist_settings.enabled and persist_settings.gitea_external_url:
        gitea_base = persist_settings.gitea_external_url.rstrip("/")
        session_branch_url = f"{gitea_base}/{org_name}/{session_repo_name}/src/branch/main"
        target_head = f"{org_name}/{session_repo_name}:main"
        compare_url = f"{gitea_base}/{org_name}/{base_repo_name}/compare/main...{target_head}"

    if active_pr is not None:
        raw_number = active_pr.get("number")
        if raw_number is not None:
            pr_number = int(raw_number)
        if (
            pr_number is not None
            and persist_settings.enabled
            and persist_settings.gitea_external_url
        ):
            gitea_base = persist_settings.gitea_external_url.rstrip("/")
            pr_url = f"{gitea_base}/{org_name}/{base_repo_name}/pulls/{pr_number}"

    return SessionDiffResponse(
        agent_id=session.agent_id,
        session_id=session.id,
        pr_number=pr_number,
        pr_url=pr_url,
        session_branch_url=session_branch_url,
        compare_url=compare_url,
        diff=diff_text,
        mounted_repos=mounted_repos,
    )


@router.post("/{session_identifier}/terminal/stream")
async def stream_terminal_command(
    agent_identifier: str,
    session_identifier: str,
    payload: TerminalStreamRequest,
) -> StreamingResponse:
    """Stream shell command execution inside the session's sandbox container via SSE."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    runnability = await get_credential_resolver().evaluate_config_runnability_async(
        session.config, force=True
    )
    if not runnability.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=runnability.reason or "Session cannot run: credential check failed.",
        )

    registry = get_runner_registry()
    try:
        runner = registry.get_runner(session, agent=agent)
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return StreamingResponse(
        runner.stream_terminal_command(
            command=payload.command,
            working_directory=payload.working_directory,
            timeout=payload.timeout,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{session_identifier}/terminal/info", response_model=TerminalInfoResponse)
async def get_terminal_info(
    agent_identifier: str,
    session_identifier: str,
) -> TerminalInfoResponse:
    """Return status and working directory information for the session sandbox terminal."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    runnability = await get_credential_resolver().evaluate_config_runnability_async(
        session.config, force=True
    )
    if not runnability.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=runnability.reason or "Session cannot run: credential check failed.",
        )

    registry = get_runner_registry()
    try:
        runner = registry.get_runner(session, agent=agent)
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    backend = runner.get_sandbox_backend()
    from seamus.config.settings import get_system_settings_store

    sys_settings = get_system_settings_store().get_settings()

    return TerminalInfoResponse(
        agent_id=session.agent_id,
        session_id=session.id,
        operational_dir=backend.settings.workdir,
        status=session.status,
        terminal_session_timeout_seconds=sys_settings.terminal_session_timeout_seconds,
    )


@router.post("/{session_identifier}/terminal/complete", response_model=TerminalCompleteResponse)
async def complete_terminal_input(
    agent_identifier: str,
    session_identifier: str,
    payload: TerminalCompleteRequest,
) -> TerminalCompleteResponse:
    """Return shell completion candidates for an interactive terminal input prefix."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    runnability = await get_credential_resolver().evaluate_config_runnability_async(
        session.config, force=True
    )
    if not runnability.ok:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=runnability.reason or "Session cannot run: credential check failed.",
        )

    registry = get_runner_registry()
    try:
        runner = registry.get_runner(session, agent=agent)
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except (RuntimeError, ValueError) as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    result = await asyncio.to_thread(
        runner.complete_terminal_input,
        prefix=payload.prefix,
        working_directory=payload.working_directory,
    )
    return TerminalCompleteResponse(**result)


@router.get("/{session_identifier}/repositories/{repo_id}/branches")
async def list_mounted_repo_branches(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
) -> dict[str, Any]:
    """List local (in-sandbox) branches for a mounted external repository."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()
    branches = await asyncio.to_thread(
        ext_mgr.list_local_branches, session.agent_id, session.id, mount_name
    )
    return {
        "repo_id": repo_id,
        "mount_name": mount_name,
        "branches": branches,
        "has_credential": bool(repo_cfg.credential),
    }


@router.post("/{session_identifier}/repositories/{repo_id}/push")
async def push_mounted_repo_upstream(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Push selected local branches (or --all / --tags) from Gitea to external upstream."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )
    if not repo_cfg.credential:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="No Git credential configured on this repository.",
        )

    branches = [str(b) for b in (payload.get("branches") or [])]
    push_all = bool(payload.get("all", False))
    push_tags = bool(payload.get("tags", False))
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.push_to_upstream,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
            branches=branches,
            push_all=push_all,
            push_tags=push_tags,
        )
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Upstream Git push failed: {exc}",
        ) from exc

    return {"status": "pushed", "repo_id": repo_id, "output": output}


@router.post("/{session_identifier}/repositories/{repo_id}/fetch")
async def fetch_mounted_repo_upstream(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
) -> dict[str, Any]:
    """Refresh upstream-tracking refs (`seamus_upstream/*`) for a mounted repository."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.fetch_upstream,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
        )
    except CredentialResolutionError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=exc.message) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Upstream Git fetch failed: {exc}",
        ) from exc

    return {"status": "fetched", "repo_id": repo_id, "output": output}


@router.post("/{session_identifier}/repositories/{repo_id}/commit")
async def commit_mounted_repo_all(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Stage and commit all uncommitted changes in the sandbox working copy."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    message = str(payload.get("message") or "")
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.commit_all,
            session.agent_id,
            session.id,
            mount_name,
            message,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Commit failed: {exc}",
        ) from exc

    return {"status": "committed", "repo_id": repo_id, "output": output}


@router.get(
    "/{session_identifier}/git-details",
    response_model=SessionGitDetailsResponse,
)
async def get_session_git_details(
    agent_identifier: str,
    session_identifier: str,
) -> SessionGitDetailsResponse:
    """Return remote topology, sandbox/Gitea branches, and ahead/behind counts."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    repositories: list[MountedRepoGitDetails] = []
    if session.config.repositories:
        from seamus.persistence.external_repo import (
            calculate_mount_paths,
            get_external_repo_manager,
        )

        ext_mgr = get_external_repo_manager()
        mount_paths = calculate_mount_paths(session.config.repositories)
        details_list = await asyncio.gather(
            *(
                asyncio.to_thread(
                    ext_mgr.get_git_details,
                    session.agent_id,
                    session.id,
                    repo_cfg,
                    mount_paths.get(repo_cfg.id, "repo"),
                )
                for repo_cfg in session.config.repositories
            )
        )
        session_prs: dict[str, dict[str, Any]] = {}
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            session_prs = await SqlPersistenceRepository().list_session_mounted_repo_prs(session.id)
        except Exception:
            session_prs = {}
        for item in details_list:
            if item is not None:
                repo_id = item["attachment_id"]
                pr_rec = session_prs.get(repo_id)
                if pr_rec is not None and pr_rec.get("state") == "open":
                    repo_cfg = next(
                        (r for r in session.config.repositories if r.id == repo_id), None
                    )
                    if repo_cfg is not None:
                        pr_rec = await _reconcile_open_pr_record(
                            ext_mgr,
                            session,
                            repo_cfg,
                            item["mount_name"],
                            pr_rec,
                        )
                    if pr_rec.get("state") == "open":
                        item["open_pr"] = MountedRepoPullRequestInfo(**pr_rec)
                repositories.append(MountedRepoGitDetails(**item))

    return SessionGitDetailsResponse(
        agent_id=agent.id,
        session_id=session.id,
        repositories=repositories,
    )


@router.post("/{session_identifier}/repositories/{repo_id}/gitea/push")
async def push_mounted_repo_to_gitea(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Push selected sandbox branches (or --all / --tags) to the Gitea session fork."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    branches = [str(b) for b in (payload.get("branches") or [])]
    push_all = bool(payload.get("all", False))
    push_tags = bool(payload.get("tags", False))
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.push_to_gitea,
            session.agent_id,
            session.id,
            mount_name,
            branches=branches,
            push_all=push_all,
            push_tags=push_tags,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gitea push failed: {exc}",
        ) from exc

    return {"status": "pushed", "repo_id": repo_id, "output": output}


@router.post("/{session_identifier}/repositories/{repo_id}/gitea/pull")
async def pull_mounted_repo_from_gitea(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Fetch from the Gitea session fork and update the target branch in the sandbox."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    raw_branch = payload.get("branch")
    branch = str(raw_branch) if raw_branch is not None else None
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.pull_from_gitea,
            session.agent_id,
            session.id,
            mount_name,
            branch=branch,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Gitea pull failed: {exc}",
        ) from exc

    return {"status": "pulled", "repo_id": repo_id, "output": output}


@router.post("/{session_identifier}/repositories/{repo_id}/matrix/sync")
async def sync_mounted_repo_matrix_edge(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: dict[str, Any],
) -> dict[str, Any]:
    """Execute a directional push or pull for one branch on an adjacent repository edge."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    edge = str(payload.get("edge") or "")
    direction = str(payload.get("direction") or "")
    branch = str(payload.get("branch") or "")
    force = bool(payload.get("force", False))
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        output = await asyncio.to_thread(
            ext_mgr.sync_matrix_edge,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
            edge=edge,
            direction=direction,
            branch=branch,
            force=force,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Matrix sync failed: {exc}",
        ) from exc

    return {
        "status": "synced",
        "repo_id": repo_id,
        "edge": edge,
        "direction": direction,
        "branch": branch,
        "output": output,
    }


def _resolve_mounted_repo_branches(
    ext_mgr: Any,
    agent_id: UUID,
    session_id: UUID,
    repo_cfg: Any,
    mount_name: str,
    from_branch: str | None,
    to_branch: str | None,
) -> tuple[str, str]:
    """Resolve ``(from_branch, to_branch)`` defaulting to current and initial branches."""
    resolved_to = (to_branch or "").strip() or repo_cfg.branch
    resolved_from = (from_branch or "").strip()
    if not resolved_from:
        working_copy = ext_mgr.get_working_copy_path(agent_id, session_id, mount_name)
        res = ext_mgr._run_git(working_copy, ["symbolic-ref", "--short", "HEAD"], check=False)
        resolved_from = res.stdout.strip() if res.returncode == 0 else ""
        if not resolved_from:
            raise ValueError("Could not determine current branch for mounted repository.")
    return resolved_from, resolved_to


async def _reconcile_open_pr_record(
    ext_mgr: Any,
    session: Any,
    repo_cfg: Any,
    mount_name: str,
    pr_rec: dict[str, Any],
) -> dict[str, Any]:
    """Reconcile an open PR record with external forge and Gitea twin, persisting changes."""
    reconciled = await asyncio.to_thread(
        ext_mgr.reconcile_forge_pr,
        session.agent_id,
        session.id,
        repo_cfg,
        mount_name,
        pr_rec,
    )
    updated = dict(pr_rec)
    new_state = reconciled["state"]
    new_gitea_num = reconciled.get("gitea_pr_number")
    new_gitea_url = reconciled.get("gitea_pr_url")

    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        if new_state != pr_rec.get("state"):
            await sql_repo.update_mounted_repo_pr_state(session.id, repo_cfg.id, new_state)
            updated["state"] = new_state
        if new_gitea_num != pr_rec.get("gitea_pr_number") or new_gitea_url != pr_rec.get(
            "gitea_pr_url"
        ):
            await sql_repo.update_mounted_repo_pr_gitea(
                session.id,
                repo_cfg.id,
                gitea_pr_number=new_gitea_num,
                gitea_pr_url=new_gitea_url,
            )
            updated["gitea_pr_number"] = new_gitea_num
            updated["gitea_pr_url"] = new_gitea_url
    except Exception:
        logger.debug("Best-effort DB update during PR reconcile failed", exc_info=True)
    return updated


@router.post(
    "/{session_identifier}/repositories/{repo_id}/pr/generate-description",
    response_model=GeneratePrDescriptionResponse,
)
async def generate_mounted_repo_pr_description(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: GeneratePrDescriptionRequest | None = None,
) -> GeneratePrDescriptionResponse:
    """Invoke the ``pr_description`` daemon to draft a PR title and description."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    from seamus.harness.daemons.pr_description import generate_pr_title_and_description
    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]
    ext_mgr = get_external_repo_manager()

    try:
        from_branch, to_branch = await asyncio.to_thread(
            _resolve_mounted_repo_branches,
            ext_mgr,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
            payload.from_branch if payload else None,
            payload.to_branch if payload else None,
        )
        diff_text = await asyncio.to_thread(
            ext_mgr.get_branch_diff,
            session.agent_id,
            session.id,
            mount_name,
            from_branch=from_branch,
            to_branch=to_branch,
        )
        runner = get_runner_registry().get_runner(session, agent=agent)
        title, description = await generate_pr_title_and_description(
            session=session,
            diff_text=diff_text,
            from_branch=from_branch,
            to_branch=to_branch,
            repo_name=mount_name,
            runner=runner,
        )
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except Exception as exc:
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"PR description generation failed: {exc}",
        ) from exc

    return GeneratePrDescriptionResponse(
        title=title,
        description=description,
        from_branch=from_branch,
        to_branch=to_branch,
    )


@router.get(
    "/{session_identifier}/repositories/{repo_id}/pr",
    response_model=MountedRepoPullRequestInfo | None,
)
async def get_mounted_repo_pr(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    refresh: bool = False,
) -> MountedRepoPullRequestInfo | None:
    """Return the tracked PR (if any) for a mounted repository in this session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    from seamus.persistence.db.repository import SqlPersistenceRepository

    sql_repo = SqlPersistenceRepository()
    record = await sql_repo.get_mounted_repo_pr(session.id, repo_id)
    if record is None:
        return None

    if refresh and record.get("state") == "open":
        from seamus.persistence.external_repo import (
            calculate_mount_paths,
            get_external_repo_manager,
        )

        ext_mgr = get_external_repo_manager()
        mounts = calculate_mount_paths(session.config.repositories)
        record = await _reconcile_open_pr_record(
            ext_mgr, session, repo_cfg, mounts[repo_id], record
        )
        if record.get("state") != "open":
            return None

    return MountedRepoPullRequestInfo(**record)


@router.post(
    "/{session_identifier}/repositories/{repo_id}/pr",
    response_model=CreateMountedRepoPrResponse,
)
async def create_mounted_repo_pr(
    agent_identifier: str,
    session_identifier: str,
    repo_id: str,
    payload: CreateMountedRepoPrRequest,
) -> CreateMountedRepoPrResponse:
    """Create a Pull Request on the external forge and in the Gitea session fork."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    repo_cfg = next((r for r in session.config.repositories if r.id == repo_id), None)
    if repo_cfg is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Mounted repository '{repo_id}' not found on session.",
        )

    from seamus.forges import ForgeAPIError
    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager

    sql_repo = SqlPersistenceRepository()
    ext_mgr = get_external_repo_manager()
    mounts = calculate_mount_paths(session.config.repositories)
    mount_name = mounts[repo_id]

    existing = await sql_repo.get_mounted_repo_pr(session.id, repo_id)
    if existing is not None and existing.get("state") == "open":
        reconciled = await _reconcile_open_pr_record(
            ext_mgr, session, repo_cfg, mount_name, existing
        )
        if reconciled.get("state") == "open":
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail=(
                    f"An open Pull Request (#{existing['number']}) already exists for "
                    "this mounted repository in this session."
                ),
            )

    effective_body = payload.body
    if payload.add_session_details:
        from seamus.harness.usage import format_session_pr_usage_summary

        usage_rows = await sql_repo.get_session_usage_rows(session.id)
        thread_stages = {
            str(t.id): (f"{t.mode}/{t.phase}" if t.phase else t.mode)
            for t in session.resolve_attempt_threads()
        }
        prefix = format_session_pr_usage_summary(usage_rows, thread_stages=thread_stages)
        trimmed_body = payload.body.strip()
        effective_body = f"{prefix}\n\n---\n\n{trimmed_body}" if trimmed_body else prefix

    try:
        from_branch, to_branch = await asyncio.to_thread(
            _resolve_mounted_repo_branches,
            ext_mgr,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
            payload.from_branch,
            payload.to_branch,
        )
        result = await asyncio.to_thread(
            ext_mgr.create_forge_pull_request,
            session.agent_id,
            session.id,
            repo_cfg,
            mount_name,
            from_branch=from_branch,
            to_branch=to_branch,
            title=payload.title,
            body=effective_body,
            draft=payload.draft,
        )
    except ValueError as exc:
        logger.warning("PR creation validation error for %s/%s: %s", session.id, repo_id, exc)
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    except ForgeAPIError as exc:
        logger.warning(
            "Forge API error creating PR for %s/%s (status=%s): %s",
            session.id,
            repo_id,
            exc.status_code,
            exc,
        )
        status_code = exc.status_code if exc.status_code in (400, 401, 403, 404, 422) else 502
        raise HTTPException(status_code=status_code, detail=str(exc)) from exc
    except Exception as exc:
        logger.exception("Unexpected error creating PR for %s/%s", session.id, repo_id)
        raise HTTPException(
            status_code=status.HTTP_502_BAD_GATEWAY,
            detail=f"Pull Request creation failed: {exc}",
        ) from exc

    saved = await sql_repo.upsert_mounted_repo_pr(
        session_id=session.id,
        repo_id=repo_id,
        forge_id=result["forge_id"],
        pr_number=result["number"],
        pr_url=result["url"],
        title=result["title"],
        body=result["body"],
        head_branch=result["head_branch"],
        base_branch=result["base_branch"],
        state=result["state"],
        gitea_pr_number=result.get("gitea_pr_number"),
        gitea_pr_url=result.get("gitea_pr_url"),
    )
    return CreateMountedRepoPrResponse(
        pr=MountedRepoPullRequestInfo(**saved),
        gitea_pr_error=result.get("gitea_pr_error"),
    )
