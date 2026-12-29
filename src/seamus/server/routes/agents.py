"""Routes for agent lifecycle operations."""

import asyncio
import logging
from decimal import Decimal
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, File, HTTPException, UploadFile, status

from seamus.config.template import get_config_template_store
from seamus.domain.entities import Agent
from seamus.domain.resolution import EntityNotFoundError
from seamus.export.archive import SessionArchiveError, import_session_archive
from seamus.harness.store import SlugConflictError, get_harness_store
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.server.routes.sessions import attempt_to_summary, thread_to_response
from seamus.server.schemas import (
    AgentCreateRequest,
    AgentDetailResponse,
    AgentOrderRequest,
    AgentSummaryResponse,
    AgentTreeResponse,
    AgentUpdateRequest,
    EntityMetadataSchema,
    EntityMetadataUpdateRequest,
    SessionImportResponse,
    SessionOrderRequest,
    SessionSummaryResponse,
    TreeSessionResponse,
)

router = APIRouter(tags=["agents"])
logger = logging.getLogger(__name__)


def _to_agent_detail(agent: Agent) -> AgentDetailResponse:
    sessions = []
    for s in agent.ordered_sessions():
        attempts = [attempt_to_summary(a) for a in s.ordered_attempts()]
        sessions.append(
            SessionSummaryResponse(
                id=s.id,
                agent_id=s.agent_id,
                name=s.name,
                created_at=s.created_at,
                last_touched_at=s.last_touched_at,
                config=s.config,
                status=s.status,
                paused=s.paused,
                pinned=s.pinned,
                position=s.position,
                active_plan_id=s.active_plan_id,
                provenance=s.provenance,
                lineage=s.lineage,
                head_attempt_id=s.head_attempt_id,
                attempt_count=len(attempts),
                attempts=attempts,
                metadata=EntityMetadataSchema.model_validate(s.metadata),
            )
        )
    return AgentDetailResponse(
        id=agent.id,
        name=agent.name,
        created_at=agent.created_at,
        last_touched_at=agent.last_touched_at,
        config=agent.config,
        sessions=sessions,
        metadata=EntityMetadataSchema.model_validate(agent.metadata),
    )


@router.get("/tree", response_model=list[AgentTreeResponse])
async def get_agents_tree() -> list[AgentTreeResponse]:
    """Return the complete Agent -> Session -> Thread navigation tree in a single request."""
    store = get_harness_store()
    agents = store.list_agents()
    all_session_ids = [s.id for a in agents for s in a.sessions.values()]
    thread_roots: dict[UUID, dict[UUID, UUID]] = {}
    for agent in agents:
        for session in agent.sessions.values():
            visible = session.resolve_attempt_threads()
            visible_roots = {session.resolve_thread_root_id(thread.id) for thread in visible}
            roots_for_session = {
                thread_id: session.resolve_thread_root_id(thread_id)
                for thread_id in session.all_threads()
                if session.resolve_thread_root_id(thread_id) in visible_roots
            }
            thread_roots[session.id] = roots_for_session
    all_thread_ids = list({thread_id for roots in thread_roots.values() for thread_id in roots})

    agent_costs: dict[UUID, tuple[Decimal | None, Decimal | None]] = {}
    session_costs: dict[UUID, Decimal | None] = {}
    thread_costs: dict[UUID, Decimal | None] = {}
    root_costs: dict[UUID, dict[UUID, Decimal]] = {}
    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        agent_costs = await repo.get_agent_cost_totals()
        session_costs = await repo.get_session_costs(all_session_ids)
        thread_costs = await repo.get_thread_costs(all_thread_ids)
    except Exception:
        logger.debug("Failed to aggregate usage costs for /tree", exc_info=True)

    for session_id, roots_by_thread in thread_roots.items():
        for thread_id, root_id in roots_by_thread.items():
            cost = thread_costs.get(thread_id)
            if cost is not None:
                session_root_costs = root_costs.setdefault(session_id, {})
                session_root_costs[root_id] = session_root_costs.get(root_id, Decimal(0)) + cost

    trees: list[AgentTreeResponse] = []
    for agent in agents:
        tree_sessions: list[TreeSessionResponse] = []
        for s in agent.ordered_sessions():
            attempts = [attempt_to_summary(a) for a in s.ordered_attempts()]
            s_cost = session_costs.get(s.id)
            tree_sessions.append(
                TreeSessionResponse(
                    id=s.id,
                    agent_id=s.agent_id,
                    name=s.name,
                    created_at=s.created_at,
                    last_touched_at=s.last_touched_at,
                    mode=s.config.mode,
                    config=None,
                    model_name=s.config.model_name,
                    inference_provider=s.config.inference.provider,
                    status=s.status,
                    paused=s.paused,
                    pinned=s.pinned,
                    position=s.position,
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
                                if (
                                    t_cost := root_costs.get(s.id, {}).get(
                                        s.resolve_thread_root_id(t.id)
                                    )
                                )
                                is not None
                                else None
                            ),
                        )
                        for t in sorted(s.resolve_attempt_threads(), key=lambda t: t.created_at)
                    ],
                    cost_usd=float(s_cost) if s_cost is not None else None,
                    metadata=EntityMetadataSchema.model_validate(s.metadata),
                )
            )
        active_cost, total_cost = agent_costs.get(agent.id, (None, None))
        trees.append(
            AgentTreeResponse(
                id=agent.id,
                name=agent.name,
                created_at=agent.created_at,
                last_touched_at=agent.last_touched_at,
                config=None,
                sessions=tree_sessions,
                cost_usd=float(active_cost) if active_cost is not None else None,
                total_cost_usd=float(total_cost) if total_cost is not None else None,
                metadata=EntityMetadataSchema.model_validate(agent.metadata),
            )
        )
    return trees


@router.get("/agents", response_model=list[AgentSummaryResponse])
@router.get("/agent", response_model=list[AgentSummaryResponse])
async def list_agents() -> list[AgentSummaryResponse]:
    """List all registered agents."""
    store = get_harness_store()
    return [
        AgentSummaryResponse(
            id=a.id,
            name=a.name,
            created_at=a.created_at,
            last_touched_at=a.last_touched_at,
            config=a.config,
            metadata=EntityMetadataSchema.model_validate(a.metadata),
        )
        for a in store.list_agents()
    ]


@router.post(
    "/agents",
    response_model=AgentSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
@router.post(
    "/agent",
    response_model=AgentSummaryResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_agent(payload: AgentCreateRequest) -> AgentSummaryResponse:
    """Create a new agent by deriving from the template and applying overrides."""
    template_store = get_config_template_store()
    agent_config = template_store.derive_agent_config(payload.config)

    store = get_harness_store()
    try:
        agent = await asyncio.to_thread(store.create_agent, config=agent_config, name=payload.name)
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return AgentSummaryResponse(
        id=agent.id,
        name=agent.name,
        created_at=agent.created_at,
        last_touched_at=agent.last_touched_at,
        config=agent.config,
        metadata=EntityMetadataSchema.model_validate(agent.metadata),
    )


@router.get("/agent/{agent_identifier}", response_model=AgentDetailResponse)
async def get_agent(agent_identifier: str) -> AgentDetailResponse:
    """Get detailed agent representation including all sessions."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return _to_agent_detail(agent)


@router.post("/agent/{agent_identifier}", response_model=AgentDetailResponse)
async def update_agent(
    agent_identifier: str,
    payload: AgentUpdateRequest,
) -> AgentDetailResponse:
    """Update agent name and configuration with full updated object."""
    store = get_harness_store()
    try:
        agent = await store.update_agent_async(
            identifier=agent_identifier,
            config=payload.config,
            name=payload.name,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_agent_detail(agent)


@router.post("/agents/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_agents(payload: AgentOrderRequest) -> None:
    """Persist the manual display order of the active agents."""
    store = get_harness_store()
    try:
        await store.reorder_agents_async(payload.agent_ids)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/agent/{agent_identifier}/sessions/order", status_code=status.HTTP_204_NO_CONTENT)
async def reorder_sessions(agent_identifier: str, payload: SessionOrderRequest) -> None:
    """Persist the manual display order of an agent's non-archived sessions."""
    store = get_harness_store()
    try:
        await store.reorder_sessions_async(agent_identifier, payload.session_ids)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc


@router.post("/agent/{agent_identifier}/sessions/import", response_model=SessionImportResponse)
async def import_session(
    agent_identifier: str,
    file: Annotated[UploadFile, File(...)],
) -> SessionImportResponse:
    """Import a session archive (``.tar.gz``) under the specified landing agent."""
    store = get_harness_store()
    try:
        target_agent = store.resolve_agent(agent_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    archive_bytes = await file.read()
    if not archive_bytes:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded session archive is empty.",
        )

    sql_repo = SqlPersistenceRepository()
    try:
        result = await import_session_archive(
            archive_bytes=archive_bytes,
            target_agent=target_agent,
            sql_repo=sql_repo,
        )
    except SessionArchiveError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    target_agent.sessions[result.session.id] = result.session
    sess = result.session
    return SessionImportResponse(
        session=SessionSummaryResponse(
            id=sess.id,
            agent_id=sess.agent_id,
            name=sess.custom_name or sess.daemon_name,
            created_at=sess.created_at,
            last_touched_at=sess.last_touched_at,
            config=sess.config,
            status=sess.status,
            paused=sess.paused,
            position=sess.position,
            head_attempt_id=sess.head_attempt_id,
            attempt_count=len(sess.attempts),
            metadata=EntityMetadataSchema.model_validate(sess.metadata.model_dump()),
            pinned=sess.pinned,
        ),
        uuid_remapped=result.uuid_remapped,
        past_ids=list(sess.past_ids),
        credentials_created=result.credentials_created,
        credentials_reused=result.credentials_reused,
        warnings=result.warnings,
    )


@router.patch("/agent/{agent_identifier}/metadata", response_model=AgentDetailResponse)
async def update_agent_metadata(
    agent_identifier: str,
    payload: EntityMetadataUpdateRequest,
) -> AgentDetailResponse:
    """Apply a partial user-metadata patch to an agent."""
    store = get_harness_store()
    try:
        agent = await store.update_agent_metadata_async(
            agent_identifier,
            notes=payload.notes,
            labels=payload.labels,
            properties=payload.properties,
            fields_set=set(payload.model_fields_set),
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return _to_agent_detail(agent)


@router.post("/agent/{agent_identifier}/archive", status_code=status.HTTP_204_NO_CONTENT)
async def archive_agent(agent_identifier: str) -> None:
    """Archive an agent, enqueueing Gitea and disk archive in the WAL outbox."""
    store = get_harness_store()
    try:
        await store.archive_agent_async(agent_identifier=agent_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc


@router.delete("/agent/{agent_identifier}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_agent(agent_identifier: str) -> None:
    """Permanently delete an agent, enqueueing Gitea and disk cleanup in the WAL outbox."""
    store = get_harness_store()
    try:
        await store.delete_agent_async(agent_identifier=agent_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
