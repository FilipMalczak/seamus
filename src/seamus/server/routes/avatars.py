"""Locally served deterministic agent avatars."""

from uuid import UUID

from fastapi import APIRouter
from fastapi.responses import Response

from seamus.domain.avatars import render_agent_avatar

router = APIRouter(tags=["avatars"])


@router.get("/agent/{agent_id}/avatar.svg", response_class=Response)
def get_agent_avatar(agent_id: UUID) -> Response:
    """Return the stable SVG assigned to an agent UUID."""
    return Response(content=render_agent_avatar(agent_id), media_type="image/svg+xml")
