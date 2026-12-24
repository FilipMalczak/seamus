"""Read-only routes for browsing archived agents, sessions, and attempts.

Archived entities are rebuilt from SQL per request and never registered in
:class:`HarnessStore`. Nothing here mutates entity state; the single ``POST`` refreshes
the local read-only workspace clones and touches no persisted data.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, HTTPException, Query, status
from fastapi.responses import Response

from seamus.config.settings import get_system_settings_store
from seamus.domain.artifacts import ArtifactInfo
from seamus.domain.entities import Agent, Attempt, Session, Thread
from seamus.domain.resolution import EntityNotFoundError
from seamus.export.archive import (
    SessionArchiveError,
    export_session_archive_bytes,
)
from seamus.export.transcript import (
    BranchMarker,
    TranscriptContext,
    build_session_timeline,
    render_transcript,
)
from seamus.harness.archive import (
    AmbiguousArchiveIdentifier,
    ArchiveDirs,
    ArchiveIndex,
    archive_org_name,
    get_archive_workspace_cache,
    load_all_session_events,
    load_archive_index,
    load_thread_events,
    resolve_archived_agent,
    resolve_archived_attempt,
    resolve_archived_session,
    resolve_archived_thread,
    resolve_display_thread,
)
from seamus.harness.artifacts import ArtifactResolver
from seamus.harness.inspector import AgentInspectReport, InspectDirs, build_inspect_report
from seamus.harness.messages import (
    build_attempt_chat_messages,
    build_conversation_map,
    build_thread_chat_messages,
    paginate_chat_messages,
)
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.workspace import get_workspace_manager
from seamus.server.routes.sessions import (
    _format_transcript_time,
    _load_usage_inspect_info,
    _normalize_transcript_usage,
    _resolve_transcript_options,
    _to_session_detail,
    attempt_to_detail,
    attempt_to_summary,
    thread_to_response,
)
from seamus.server.schemas import (
    AgentTreeResponse,
    ArchiveSessionDetailResponse,
    ArchiveWorkspaceState,
    AttemptDetailResponse,
    AttemptSummaryResponse,
    ConversationMapResponse,
    EntityMetadataSchema,
    PaginatedMessagesResponse,
    SessionDiffResponse,
    TreeSessionResponse,
)

router = APIRouter(prefix="/archive", tags=["archive"])
logger = logging.getLogger(__name__)

_PREFIX = "/agent/{agent_identifier}/session/{session_identifier}"


async def _archive_index() -> ArchiveIndex:
    return await load_archive_index()


def _load_session(
    index: ArchiveIndex, agent_identifier: str, session_identifier: str
) -> tuple[Agent, Session]:
    agent = resolve_archived_agent(index, agent_identifier)
    session = resolve_archived_session(agent, session_identifier)
    return agent, session


def _not_found(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))


def _conflict(exc: Exception) -> HTTPException:
    return HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc))


def _workspace_state(dirs: ArchiveDirs) -> ArchiveWorkspaceState:
    return ArchiveWorkspaceState(
        available=dirs.available,
        materialized=(dirs.session_dir / ".git").exists() if dirs.available else False,
        reason=dirs.reason,
    )


async def _ensure_dirs(agent: Agent, session: Session, arch_index: ArchiveIndex) -> ArchiveDirs:
    cache = get_archive_workspace_cache()
    return await cache.ensure(agent, session, agent_archived=arch_index.is_agent_archived(agent))


def _inspect_dirs(dirs: ArchiveDirs) -> InspectDirs:
    return InspectDirs(
        data_dir=dirs.data_dir,
        artifacts_dir=dirs.artifacts_dir,
        projects_dir=dirs.projects_dir,
    )


@router.get("/tree", response_model=list[AgentTreeResponse])
async def get_archive_tree() -> list[AgentTreeResponse]:
    """Return archived agents and their archived sessions as a navigation tree."""
    index = await _archive_index()
    all_session_ids = [s.id for a in index.agents for s in a.sessions.values()]
    all_thread_ids = [
        t.id for a in index.agents for s in a.sessions.values() for t in s.resolve_attempt_threads()
    ]

    agent_costs: dict[UUID, tuple[Any, Any]] = {}
    session_costs: dict[UUID, Any] = {}
    thread_costs: dict[UUID, Any] = {}
    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        agent_costs = await repo.get_agent_cost_totals()
        session_costs = await repo.get_session_costs(all_session_ids)
        thread_costs = await repo.get_thread_costs(all_thread_ids)
    except Exception:
        logger.debug("Failed to aggregate usage costs for /archive/tree", exc_info=True)

    trees: list[AgentTreeResponse] = []
    for agent in index.agents:
        sessions: list[TreeSessionResponse] = []
        for s in sorted(agent.sessions.values(), key=lambda s: s.created_at):
            attempts = [attempt_to_summary(a) for a in s.ordered_attempts()]
            s_cost = session_costs.get(s.id)
            sessions.append(
                TreeSessionResponse(
                    id=s.id,
                    agent_id=s.agent_id,
                    name=s.name,
                    created_at=s.created_at,
                    last_touched_at=s.last_touched_at,
                    mode=s.config.mode,
                    config=None,
                    status=s.status,
                    paused=s.paused,
                    pinned=s.pinned,
                    active_plan_id=s.active_plan_id,
                    provenance=s.provenance,
                    lineage=s.lineage,
                    head_attempt_id=s.head_attempt_id,
                    attempt_count=len(attempts),
                    attempts=attempts,
                    threads=[
                        thread_to_response(
                            t,
                            session=s,
                            cost_usd=(
                                float(t_cost)
                                if (t_cost := thread_costs.get(t.id)) is not None
                                else None
                            ),
                        )
                        for t in sorted(s.resolve_attempt_threads(), key=lambda t: t.created_at)
                    ],
                    cost_usd=float(s_cost) if s_cost is not None else None,
                    archived=True,
                    metadata=EntityMetadataSchema.model_validate(s.metadata),
                )
            )
        # Archived agents only report their archived sessions; their cost totals stay live-only.
        active_cost, total_cost = agent_costs.get(agent.id, (None, None))
        trees.append(
            AgentTreeResponse(
                id=agent.id,
                name=agent.name,
                created_at=agent.created_at,
                last_touched_at=agent.last_touched_at,
                config=None,
                sessions=sessions,
                cost_usd=float(active_cost) if active_cost is not None else None,
                total_cost_usd=float(total_cost) if total_cost is not None else None,
                archived=index.is_agent_archived(agent),
                metadata=EntityMetadataSchema.model_validate(agent.metadata),
            )
        )
    return trees


@router.get(f"{_PREFIX}", response_model=ArchiveSessionDetailResponse)
async def get_archived_session(
    agent_identifier: str,
    session_identifier: str,
) -> ArchiveSessionDetailResponse:
    """Return archived session details plus read-only workspace availability."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    dirs = await _ensure_dirs(agent, session, index)
    detail = _to_session_detail(session, evaluate_runnability=False)
    return ArchiveSessionDetailResponse(
        **detail.model_dump(),
        archived=True,
        workspace=_workspace_state(dirs),
    )


@router.get(f"{_PREFIX}/attempts", response_model=list[AttemptSummaryResponse])
async def list_archived_attempts(
    agent_identifier: str,
    session_identifier: str,
) -> list[AttemptSummaryResponse]:
    """List the attempts of an archived session."""
    index = await _archive_index()
    try:
        _, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc
    return [attempt_to_summary(a) for a in session.ordered_attempts()]


@router.get(f"{_PREFIX}/attempts/{{attempt_identifier}}", response_model=AttemptDetailResponse)
async def get_archived_attempt(
    agent_identifier: str,
    session_identifier: str,
    attempt_identifier: str,
) -> AttemptDetailResponse:
    """Return a single archived attempt with its threads."""
    index = await _archive_index()
    try:
        _, session = _load_session(index, agent_identifier, session_identifier)
        attempt = resolve_archived_attempt(session, attempt_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc
    return attempt_to_detail(attempt)


@router.get(f"{_PREFIX}/messages", response_model=PaginatedMessagesResponse)
async def get_archived_session_messages(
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
    """Retrieve paginated messages for an archived session (head attempt by default)."""
    index = await _archive_index()
    try:
        _, session = _load_session(index, agent_identifier, session_identifier)
        target_attempt: Attempt = (
            resolve_archived_attempt(session, attempt_id)
            if attempt_id is not None
            else session.head_attempt
        )
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    if limit is None:
        limit = get_system_settings_store().get_settings().api_batch_size

    for thread in session.resolve_attempt_threads(target_attempt):
        await load_thread_events(session, thread.id)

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


@router.get(f"{_PREFIX}/conversation-map", response_model=ConversationMapResponse)
async def get_archived_session_conversation_map(
    agent_identifier: str,
    session_identifier: str,
    attempt_id: str | None = None,
) -> ConversationMapResponse:
    """Retrieve the session-wide editorial conversation map for an archived session."""
    index = await _archive_index()
    try:
        _, session = _load_session(index, agent_identifier, session_identifier)
        target_attempt: Attempt = (
            resolve_archived_attempt(session, attempt_id)
            if attempt_id is not None
            else session.head_attempt
        )
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    for thread in session.resolve_attempt_threads(target_attempt):
        await load_thread_events(session, thread.id)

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
    f"{_PREFIX}/thread/{{thread_identifier}}/messages", response_model=PaginatedMessagesResponse
)
async def get_archived_thread_messages(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    limit: int | None = None,
    before_id: str | None = None,
    after_id: str | None = None,
    around_id: str | None = None,
    tail: bool = False,
    include_reasoning: bool = True,
    include_tool_calls: bool = True,
    include_health: bool = True,
    focus_only: bool = False,
) -> PaginatedMessagesResponse:
    """Retrieve paginated messages strictly scoped to one archived thread."""
    index = await _archive_index()
    try:
        _, session = _load_session(index, agent_identifier, session_identifier)
        thread: Thread = resolve_archived_thread(session, thread_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    await load_thread_events(session, thread.id)
    if limit is None:
        limit = get_system_settings_store().get_settings().api_batch_size

    attempts_by_id = {str(a.id): a for a in session.attempts.values()}
    chat_messages = build_thread_chat_messages(
        thread,
        session.resolve_thread_events(thread.id),
        comments=session.resolve_thread_comments(thread.id),
        attempts_by_id=attempts_by_id,
    )
    return paginate_chat_messages(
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


@router.get(
    f"{_PREFIX}/export",
    responses={200: {"content": {"application/gzip": {}}}},
)
async def export_archived_session_archive(
    agent_identifier: str,
    session_identifier: str,
) -> Response:
    """Export an archived session into a single portable ``.tar.gz`` archive."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    sql_repo = SqlPersistenceRepository()
    cache = get_archive_workspace_cache()
    dirs = await cache.ensure(agent, session, agent_archived=index.is_agent_archived(agent))
    session_dir_override = dirs.session_dir if dirs.available else None

    try:
        archive_bytes, filename = await export_session_archive_bytes(
            agent=agent,
            session=session,
            sql_repo=sql_repo,
            session_dir_override=session_dir_override,
            archived=True,
        )
    except SessionArchiveError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return Response(
        content=archive_bytes,
        media_type="application/gzip",
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get(
    f"{_PREFIX}/transcript",
    responses={200: {"content": {"text/markdown": {}}}},
)
async def get_archived_transcript(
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
    """Render an archived session's merged timeline as Markdown."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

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

    await load_all_session_events(session)
    attempts_by_id = {str(a.id): a for a in session.attempts.values()}
    timeline = build_session_timeline(session, attempts_by_id=attempts_by_id, options=options)

    dirs = await _ensure_dirs(agent, session, index)
    artifact_titles = _archive_artifact_title_map(dirs.artifacts_dir) if dirs.available else {}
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
        artifact_titles=artifact_titles,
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


def _archive_artifact_title_map(artifacts_dir: Any) -> dict[str, str]:
    """Best-effort uuid -> display title map from restored archived artifacts."""
    try:
        return {
            artifact.uuid: artifact.title or artifact.manifest.name
            for artifact in ArtifactResolver(artifacts_dir).list_artifacts()
        }
    except Exception:
        return {}


@router.get(f"{_PREFIX}/inspect", response_model=AgentInspectReport)
async def inspect_archived_session(
    agent_identifier: str,
    session_identifier: str,
    thread_id: str | None = Query(None, description="Optional thread identifier to inspect"),
) -> AgentInspectReport:
    """Build a read-only inspection report for an archived session."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
        target_thread = resolve_display_thread(session, thread_id)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    if target_thread is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND, detail="Session has no threads to inspect."
        )
    await load_thread_events(session, target_thread.id)

    usage_info = await _load_usage_inspect_info(
        agent_id=agent.id,
        session_id=session.id,
        attempt_id=session.head_attempt_id,
        thread_id=target_thread.id,
    )
    dirs = await _ensure_dirs(agent, session, index)
    ws_mgr = get_workspace_manager()
    git_meta = await asyncio.to_thread(ws_mgr.get_git_info_at, dirs.session_dir)
    try:
        return build_inspect_report(
            agent=agent,
            session=session,
            thread=target_thread,
            usage=usage_info,
            read_only=True,
            dirs=_inspect_dirs(dirs),
            git_meta=git_meta,
            gitea_org=archive_org_name(agent, archived=index.is_agent_archived(agent)),
        )
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc
    except Exception as exc:
        logger.exception("Failed to build archived inspect report")
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail=f"Failed to generate inspect report: {exc}",
        ) from exc


@router.get(f"{_PREFIX}/artifact", response_model=list[ArtifactInfo])
async def list_archived_artifacts(
    agent_identifier: str,
    session_identifier: str,
) -> list[ArtifactInfo]:
    """List artifacts restored from the archived session clone, if any."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    dirs = await _ensure_dirs(agent, session, index)
    if not dirs.available:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=dirs.reason or "Archived workspace files are unavailable.",
        )
    return ArtifactResolver(dirs.artifacts_dir).list_artifacts()


@router.get(f"{_PREFIX}/artifact/{{kind}}/{{name}}", response_model=ArtifactInfo)
async def get_archived_artifact(
    agent_identifier: str,
    session_identifier: str,
    kind: str,
    name: str,
) -> ArtifactInfo:
    """Load one artifact from the archived session clone."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    dirs = await _ensure_dirs(agent, session, index)
    if not dirs.available:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=dirs.reason or "Archived workspace files are unavailable.",
        )
    if not (dirs.artifacts_dir / kind / name).is_dir():
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Artifact '{kind}/{name}' was not found.",
        )
    try:
        return ArtifactResolver(dirs.artifacts_dir).load_artifact(kind, name)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.get(f"{_PREFIX}/diff", response_model=SessionDiffResponse)
async def get_archived_session_diff(
    agent_identifier: str,
    session_identifier: str,
) -> SessionDiffResponse:
    """Best-effort data/artifacts diff between the archived session and its agent baseline."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    dirs = await _ensure_dirs(agent, session, index)
    ws_mgr = get_workspace_manager()
    settings = ws_mgr.settings
    org_name = archive_org_name(agent, archived=index.is_agent_archived(agent))
    session_repo_name = ws_mgr.get_session_repo_name(session.id)
    base_repo_name = ws_mgr.get_agent_repo_name(session.agent_id)

    session_branch_url: str | None = None
    compare_url: str | None = None
    if settings.enabled and settings.gitea_external_url:
        gitea_base = settings.gitea_external_url.rstrip("/")
        session_branch_url = f"{gitea_base}/{org_name}/{session_repo_name}/src/branch/main"
        compare_url = (
            f"{gitea_base}/{org_name}/{base_repo_name}/compare/"
            f"main...{org_name}/{session_repo_name}:main"
        )

    if not dirs.available:
        return SessionDiffResponse(
            agent_id=session.agent_id,
            session_id=session.id,
            pr_number=None,
            pr_url=None,
            session_branch_url=session_branch_url,
            compare_url=compare_url,
            diff="",
            mounted_repos=[],
            available=False,
            note=dirs.reason or "Archived workspace files are unavailable.",
        )

    base_sha, head_sha, diff_text = await asyncio.to_thread(
        ws_mgr.get_diff_between, dirs.session_dir, dirs.agent_dir
    )
    note: str | None = None
    if not diff_text:
        note = "No committed changes in data/ or artifacts/ relative to the agent baseline."
    elif not base_sha:
        note = "The archived agent baseline was unavailable; the diff is relative to HEAD only."

    return SessionDiffResponse(
        agent_id=session.agent_id,
        session_id=session.id,
        pr_number=None,
        pr_url=None,
        session_branch_url=session_branch_url,
        compare_url=compare_url,
        diff=diff_text,
        mounted_repos=[],
        available=True,
        note=note,
    )


@router.post(f"{_PREFIX}/refresh", response_model=ArchiveWorkspaceState)
async def refresh_archived_workspace(
    agent_identifier: str,
    session_identifier: str,
) -> ArchiveWorkspaceState:
    """Refresh (fetch) the local read-only clones of an archived session and its agent."""
    index = await _archive_index()
    try:
        agent, session = _load_session(index, agent_identifier, session_identifier)
    except AmbiguousArchiveIdentifier as exc:
        raise _conflict(exc) from exc
    except EntityNotFoundError as exc:
        raise _not_found(exc) from exc

    cache = get_archive_workspace_cache()
    dirs = await cache.refresh(agent, session, agent_archived=index.is_agent_archived(agent))
    return _workspace_state(dirs)


__all__ = ["router"]
