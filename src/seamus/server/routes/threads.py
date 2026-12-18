"""Routes for thread lifecycle, redirection, event streaming, and status inspection."""

import asyncio
from uuid import UUID

from fastapi import APIRouter, HTTPException, Request, status
from fastapi.responses import RedirectResponse, StreamingResponse

from seamus.config.settings import get_system_settings_store
from seamus.domain.entities import AgentStatus
from seamus.domain.resolution import EntityNotFoundError, resolve_session, resolve_thread
from seamus.harness.comments import resolve_anchor_seq
from seamus.harness.messages import (
    build_thread_chat_messages,
    extract_last_run_error,
    paginate_chat_messages,
)
from seamus.harness.runner import get_runner_registry
from seamus.harness.store import SlugConflictError, get_harness_store
from seamus.server.schemas import (
    EntityMetadataSchema,
    EntityMetadataUpdateRequest,
    PaginatedMessagesResponse,
    ThreadCommentCreateRequest,
    ThreadCommentSchema,
    ThreadCommentUpdateRequest,
    ThreadCreateRequest,
    ThreadResponse,
    ThreadStatusResponse,
    ThreadUpdateRequest,
)

router = APIRouter(
    prefix="/agent/{agent_identifier}/session/{session_identifier}/thread",
    tags=["threads"],
)


@router.post("", response_model=ThreadResponse, status_code=status.HTTP_201_CREATED)
async def create_thread(
    agent_identifier: str,
    session_identifier: str,
    payload: ThreadCreateRequest,
) -> ThreadResponse:
    """Create a new thread, closing all prior threads in the session."""
    store = get_harness_store()
    try:
        thread = store.create_thread(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            name=payload.name,
            retained_skills=payload.retained_skills,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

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
        metadata=EntityMetadataSchema.model_validate(thread.metadata),
    )


@router.get("", status_code=status.HTTP_307_TEMPORARY_REDIRECT)
async def redirect_to_open_thread(
    agent_identifier: str,
    session_identifier: str,
) -> RedirectResponse:
    """Redirect to the active open thread for this session."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    open_thread = session.get_open_thread()
    target_ident = open_thread.name if open_thread.name else str(open_thread.id)
    url = (
        f"/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/thread/{target_ident}"
    )
    return RedirectResponse(url=url, status_code=status.HTTP_307_TEMPORARY_REDIRECT)


@router.get("/{thread_identifier}")
async def stream_thread(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    request: Request,
    follow: bool = True,
    replay: bool = True,
) -> StreamingResponse:
    """Stream thread messages over SSE (past events followed by live broadcasts)."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await store.ensure_thread_events_loaded(session, thread.id)

    registry = get_runner_registry()
    runner = registry.get_runner(session, agent=agent)
    accept_header = request.headers.get("accept")

    return StreamingResponse(
        runner.stream_thread_events(
            thread=thread,
            accept_header=accept_header,
            follow=follow,
            replay=replay,
        ),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


@router.get("/{thread_identifier}/messages", response_model=PaginatedMessagesResponse)
async def get_thread_messages(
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
    """Retrieve paginated messages strictly scoped to a single thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await store.ensure_thread_events_loaded(session, thread.id)
    if limit is None:
        sys_settings = get_system_settings_store().get_settings()
        limit = sys_settings.api_batch_size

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


@router.get("/{thread_identifier}/status", response_model=ThreadStatusResponse)
async def get_thread_status(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
) -> ThreadStatusResponse:
    """Get the current execution status of a thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    await store.ensure_thread_events_loaded(session, thread.id)
    last_error = (
        extract_last_run_error(session.resolve_thread_events(thread.id))
        if thread.status == AgentStatus.ERROR
        else None
    )
    return ThreadStatusResponse(status=thread.status, last_error=last_error)


@router.post("/{thread_identifier}", response_model=ThreadResponse)
async def update_thread(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    payload: ThreadUpdateRequest,
) -> ThreadResponse:
    """Update a thread's name with the full updated object."""
    store = get_harness_store()
    try:
        thread = store.update_thread(
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            thread_identifier=thread_identifier,
            name=payload.name,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except SlugConflictError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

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
        metadata=EntityMetadataSchema.model_validate(thread.metadata),
    )


@router.post("/{thread_identifier}/accept", response_model=ThreadResponse)
async def accept_thread(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
) -> ThreadResponse:
    """Accept the active thread, merge its Sync PR, and spawn a new thread with a new Sync PR."""
    store = get_harness_store()
    try:
        new_thread = await asyncio.to_thread(
            store.accept_thread,
            agent_identifier=agent_identifier,
            session_identifier=session_identifier,
            thread_identifier=thread_identifier,
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    return ThreadResponse(
        id=new_thread.id,
        name=new_thread.name,
        created_at=new_thread.created_at,
        last_touched_at=new_thread.last_touched_at,
        is_open=new_thread.is_open,
        status=new_thread.status,
        mode=new_thread.mode,
        phase=new_thread.phase,
        mode_label=new_thread.mode_label,
        metadata=EntityMetadataSchema.model_validate(new_thread.metadata),
    )


@router.patch("/{thread_identifier}/metadata", response_model=ThreadResponse)
async def update_thread_metadata(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    payload: EntityMetadataUpdateRequest,
) -> ThreadResponse:
    """Apply a partial user-metadata patch to a thread."""
    store = get_harness_store()
    try:
        thread = await store.update_thread_metadata_async(
            agent_identifier,
            session_identifier,
            thread_identifier,
            notes=payload.notes,
            labels=payload.labels,
            properties=payload.properties,
            fields_set=set(payload.model_fields_set),
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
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
        metadata=EntityMetadataSchema.model_validate(thread.metadata),
    )


@router.get("/{thread_identifier}/comments", response_model=list[ThreadCommentSchema])
async def list_thread_comments(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
) -> list[ThreadCommentSchema]:
    """List all comments resolved for a thread (including surviving ancestor comments)."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    comments = await store.list_thread_comments(session, thread, resolved=True)
    return [ThreadCommentSchema.model_validate(c) for c in comments]


@router.post(
    "/{thread_identifier}/comments",
    response_model=ThreadCommentSchema,
    status_code=status.HTTP_201_CREATED,
)
async def create_thread_comment(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    payload: ThreadCommentCreateRequest,
) -> ThreadCommentSchema:
    """Create a comment anchored within a thread's resolved event stream."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
        await store.ensure_thread_events_loaded(session, thread.id)
        events = session.resolve_thread_events(thread.id)
        resolved_comments = session.resolve_thread_comments(thread.id)
        anchor = resolve_anchor_seq(
            events,
            anchor_seq=payload.anchor_seq,
            after_bubble_id=payload.after_bubble_id,
            before_bubble_id=payload.before_bubble_id,
            after_comment_id=payload.after_comment_id,
            before_comment_id=payload.before_comment_id,
            comments=resolved_comments,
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
    "/{thread_identifier}/comments/{comment_id}",
    response_model=ThreadCommentSchema,
)
async def update_thread_comment(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    comment_id: UUID,
    payload: ThreadCommentUpdateRequest,
) -> ThreadCommentSchema:
    """Update a comment's text or anchor."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
        await store.ensure_thread_events_loaded(session, thread.id)
        anchor: int | None = None
        if (
            payload.anchor_seq is not None
            or payload.after_bubble_id
            or payload.before_bubble_id
            or payload.after_comment_id
            or payload.before_comment_id
        ):
            events = session.resolve_thread_events(thread.id)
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
        comment = await store.update_thread_comment(
            session, thread, comment_id, text=payload.text, anchor_seq=anchor
        )
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    return ThreadCommentSchema.model_validate(comment)


@router.delete(
    "/{thread_identifier}/comments/{comment_id}",
    status_code=status.HTTP_204_NO_CONTENT,
)
async def delete_thread_comment(
    agent_identifier: str,
    session_identifier: str,
    thread_identifier: str,
    comment_id: UUID,
) -> None:
    """Delete a comment from a thread."""
    store = get_harness_store()
    try:
        agent = store.resolve_agent(agent_identifier)
        session = resolve_session(agent, session_identifier)
        thread = resolve_thread(session, thread_identifier)
        await store.delete_thread_comment(session, thread, comment_id)
    except EntityNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
