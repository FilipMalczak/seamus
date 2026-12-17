import random
from uuid import UUID, uuid4

from fastapi.testclient import TestClient

from seamus.domain.avatars import render_agent_avatar
from seamus.server.app import create_app


def test_agent_avatar_is_deterministic_and_varies_by_uuid() -> None:
    agent_id = UUID("11111111-1111-4111-8111-111111111111")
    global_state = random.getstate()
    first = render_agent_avatar(agent_id)

    assert first == render_agent_avatar(agent_id)
    assert first.startswith(b"<svg")
    assert render_agent_avatar(UUID("22222222-2222-4222-8222-222222222222")) != first
    assert random.getstate() == global_state


def test_agent_avatar_route_returns_svg() -> None:
    agent_id = uuid4()
    response = TestClient(create_app()).get(f"/api/v-alpha/agent/{agent_id}/avatar.svg")

    assert response.status_code == 200
    assert response.headers["content-type"] == "image/svg+xml"
    assert response.content == render_agent_avatar(agent_id)


def test_agent_avatar_route_rejects_malformed_uuid() -> None:
    response = TestClient(create_app()).get("/api/v-alpha/agent/not-a-uuid/avatar.svg")
    assert response.status_code == 422
