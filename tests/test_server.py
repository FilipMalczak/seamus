"""Integration tests for FastAPI endpoints under /api/v-alpha/."""

from pathlib import Path
from unittest.mock import patch
from uuid import UUID, uuid4

import httpx
import pytest
from fastapi.testclient import TestClient

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.credentials import (
    ApiTokenCredential,
    CredentialsFile,
    CredentialStore,
    LiteralLeaf,
    reset_credential_resolver,
    reset_credential_store,
)
from seamus.domain.entities import (
    AgentStatus,
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    Thread,
)
from seamus.harness.runner import (
    SessionAgentRunner,
    get_runner_registry,
    reset_runner_registry,
)
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app
from tests.test_runner import FakeAgent


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    """Ensure clean isolation between tests."""
    cred_store = CredentialStore(initial_file=CredentialsFile())
    cred_store.upsert(
        ApiTokenCredential(id="test-api-key", token=LiteralLeaf(literal="test-api-key"))
    )
    cred_store.upsert(
        ApiTokenCredential(id="updated-agent-key", token=LiteralLeaf(literal="updated-agent-key"))
    )
    reset_credential_store(cred_store)
    reset_credential_resolver()

    template = AgentConfig(
        inference=InferenceConfig(
            provider=InferenceFormat.OPENROUTER,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name="openai/gpt-oss-120b",
    )
    reset_config_template_store(ConfigTemplateStore(initial_template=template))
    reset_system_settings_store(SystemSettingsStore(initial_settings=SystemSettings()))
    reset_harness_store(HarnessStore())
    reset_runner_registry()


@pytest.fixture
def client() -> TestClient:
    app = create_app()
    return TestClient(app)


def test_health_check(client: TestClient) -> None:
    res = client.get("/health")
    assert res.status_code == 200
    assert res.json() == {"status": "ok", "service": "seamus"}


def test_system_info_endpoint(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """Verify that /api/v-alpha/system/info returns system info with Logfire metadata."""
    monkeypatch.setenv("LOGFIRE_ORG", "test-org")
    monkeypatch.setenv("LOGFIRE_BASE_URL", "https://logfire-custom.pydantic.dev")
    res = client.get("/api/v-alpha/system/info")
    assert res.status_code == 200
    data = res.json()
    assert "logfire" in data
    assert "enabled" in data["logfire"]
    assert "service_name" in data["logfire"]
    assert "url" in data["logfire"]
    if data["logfire"]["enabled"]:
        assert (
            data["logfire"]["url"]
            == f"https://logfire-custom.pydantic.dev/test-org/{data['logfire']['service_name']}"
        )
    else:
        assert data["logfire"]["url"] is None

    assert "gitea" in data
    assert "enabled" in data["gitea"]
    assert "url" in data["gitea"]
    assert "owner" in data["gitea"]


def test_ui_root_serving(tmp_path: Path) -> None:
    """Verify that root / serves the built React UI when dist exists, or returns 404 when absent."""
    # 1. When dist does not exist
    empty_dist = tmp_path / "empty_dist"
    app_without_ui = create_app(dist_dir=empty_dist)
    client_without_ui = TestClient(app_without_ui)
    res_absent = client_without_ui.get("/")
    assert res_absent.status_code == 404

    # 2. When dist exists
    dist_dir = tmp_path / "mock_dist"
    assets_dir = dist_dir / "assets"
    assets_dir.mkdir(parents=True)
    index_file = dist_dir / "index.html"
    index_file.write_text(
        "<!DOCTYPE html><html><head><title>Seamus Agent Harness</title></head>"
        '<body><div id="root"></div></body></html>'
    )

    app_with_ui = create_app(dist_dir=dist_dir)
    client_with_ui = TestClient(app_with_ui)
    res_present = client_with_ui.get("/")
    assert res_present.status_code == 200
    assert "Seamus Agent Harness" in res_present.text
    assert '<div id="root">' in res_present.text


def test_no_delete_invariant_on_routes() -> None:
    """Enforce INV-007: DELETE is restricted to Agent/Session lifecycle and thread comments."""
    app = create_app()
    # The OpenAPI schema is the authoritative route table: it includes routes
    # mounted through nested routers, which a scan of `app.routes` alone misses.
    paths = app.openapi().get("paths", {})
    allowed_delete_paths = {
        "/api/v-alpha/agent/{agent_identifier}",
        "/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}",
        # User-authored annotations are not conversation state: removing one cannot
        # rewrite events, checkpoints, or prompts (REQ-080 / INV-094).
        "/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/thread/{thread_identifier}/comments/{comment_id}",
        "/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/comments/{comment_id}",
    }
    for path, operations in paths.items():
        if "delete" in operations:
            assert path in allowed_delete_paths, f"Forbidden DELETE method found on route: {path}"


def test_config_template_endpoints(client: TestClient) -> None:
    # 1. GET template
    res = client.get("/api/v-alpha/config-template")
    assert res.status_code == 200
    data = res.json()
    assert data["config"]["model_name"] == "openai/gpt-oss-120b"
    assert data["is_complete"] is True

    # 2. POST template with full object and clearing credential to null
    update_payload = {
        "inference": {
            "provider": "openrouter",
            "base_url": "https://custom-openrouter.org/v1",
            "credential": None,
        },
        "model_name": "custom/model",
    }
    res_post = client.post("/api/v-alpha/config-template", json=update_payload)
    assert res_post.status_code == 200
    updated_data = res_post.json()
    assert updated_data["config"]["inference"]["base_url"] == "https://custom-openrouter.org/v1"
    assert updated_data["config"]["inference"]["credential"] is None
    assert updated_data["config"]["model_name"] == "custom/model"
    assert updated_data["is_complete"] is False


def test_settings_endpoints(client: TestClient) -> None:
    # 1. GET settings defaults
    res = client.get("/api/v-alpha/settings")
    assert res.status_code == 200
    data = res.json()
    assert "settings" in data
    assert data["settings"]["skill_directories"] == ["~/.seamus/skills", "~/.skills"]

    # 2. POST settings update
    payload = {"skill_directories": ["/opt/system-skills", "/home/test/.skills"]}
    res_post = client.post("/api/v-alpha/settings", json=payload)
    assert res_post.status_code == 200
    updated_data = res_post.json()
    assert updated_data["settings"]["skill_directories"] == [
        "/opt/system-skills",
        "/home/test/.skills",
    ]

    # 3. GET reflects update
    res_get2 = client.get("/api/v-alpha/settings")
    assert res_get2.status_code == 200
    assert res_get2.json()["settings"]["skill_directories"] == [
        "/opt/system-skills",
        "/home/test/.skills",
    ]


def test_agent_lifecycle_endpoints(client: TestClient) -> None:
    # 1. List agents initially empty
    res = client.get("/api/v-alpha/agents")
    assert res.status_code == 200
    assert res.json() == []

    # 2. Create agent (inherits template with test-api-key)
    create_res = client.post("/api/v-alpha/agents", json={"name": "agent-one"})
    assert create_res.status_code == 201
    agent_data = create_res.json()
    assert agent_data["name"] == "agent-one"
    agent_id = agent_data["id"]

    # 3. Conflict on duplicate slug returns 409
    res_conflict = client.post("/api/v-alpha/agents", json={"name": "agent-one"})
    assert res_conflict.status_code == 409

    # 4. GET on agent lists sessions (contains default initial session with no name)
    detail_res = client.get(f"/api/v-alpha/agent/{agent_id}")
    assert detail_res.status_code == 200
    detail = detail_res.json()
    assert detail["name"] == "agent-one"
    assert len(detail["sessions"]) == 1
    assert detail["sessions"][0]["name"] is None

    # Can also resolve by slug
    slug_detail = client.get("/api/v-alpha/agent/agent-one")
    assert slug_detail.status_code == 200
    assert slug_detail.json()["id"] == agent_id

    # 5. POST on agent updates with full object
    update_payload = {
        "name": "agent-one-renamed",
        "config": {
            "inference": {
                "format": "openai",
                "base_url": "https://openrouter.ai/api/v1",
                "credential": "updated-agent-key",
            },
            "model_name": "openai/gpt-4o",
        },
    }
    update_res = client.post("/api/v-alpha/agent/agent-one", json=update_payload)
    assert update_res.status_code == 200
    assert update_res.json()["name"] == "agent-one-renamed"
    assert update_res.json()["config"]["model_name"] == "openai/gpt-4o"


def test_session_and_thread_endpoints(client: TestClient) -> None:
    # Create agent
    agent = client.post("/api/v-alpha/agents", json={"name": "my-agent"}).json()
    agent_id = agent["id"]

    # 1. Create session (automatically creates initial open thread)
    session_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session",
        json={"name": "session-one"},
    )
    assert session_res.status_code == 201
    session_data = session_res.json()
    assert len(session_data["threads"]) == 1
    initial_thread = session_data["threads"][0]
    assert initial_thread["is_open"] is True

    # 2. GET on session lists threads
    get_session_res = client.get("/api/v-alpha/agent/my-agent/session/session-one")
    assert get_session_res.status_code == 200
    assert len(get_session_res.json()["threads"]) == 1

    # 3. GET on thread without <T> redirects (307) to open thread
    redirect_res = client.get(
        "/api/v-alpha/agent/my-agent/session/session-one/thread",
        follow_redirects=False,
    )
    assert redirect_res.status_code == 307
    expected_location = (
        f"/api/v-alpha/agent/my-agent/session/session-one/thread/{initial_thread['id']}"
    )
    assert redirect_res.headers["location"] == expected_location

    # 4. Check thread status
    status_res = client.get(
        f"/api/v-alpha/agent/my-agent/session/session-one/thread/{initial_thread['id']}/status"
    )
    assert status_res.status_code == 200
    assert status_res.json()["status"] == "AWAITING_USER"

    # 5. Create new thread closes the first thread
    new_thread_res = client.post(
        "/api/v-alpha/agent/my-agent/session/session-one/thread",
        json={"name": "thread-two"},
    )
    assert new_thread_res.status_code == 201
    assert new_thread_res.json()["name"] == "thread-two"

    # Redirect now points to thread-two
    redirect_res2 = client.get(
        "/api/v-alpha/agent/my-agent/session/session-one/thread",
        follow_redirects=False,
    )
    assert redirect_res2.status_code == 307
    assert redirect_res2.headers["location"].endswith("thread-two")


def test_accept_thread_endpoint(client: TestClient) -> None:
    # 1. Setup agent and session
    agent_res = client.post("/api/v-alpha/agents", json={"name": "accept-agent"})
    agent_id = agent_res.json()["id"]

    session_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session",
        json={"name": "accept-session"},
    )
    session_data = session_res.json()
    t1 = session_data["threads"][0]
    assert t1["is_open"] is True

    # 2. Accept thread T1
    accept_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_data['id']}/thread/{t1['id']}/accept"
    )
    assert accept_res.status_code == 200
    t2 = accept_res.json()
    assert t2["id"] != t1["id"]
    assert t2["is_open"] is True

    # 3. Verify session threads list shows T1 closed and T2 open
    get_session_res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_data['id']}")
    threads = get_session_res.json()["threads"]
    assert len(threads) == 2
    t1_check = next(t for t in threads if t["id"] == t1["id"])
    t2_check = next(t for t in threads if t["id"] == t2["id"])
    assert t1_check["is_open"] is False
    assert t2_check["is_open"] is True

    # 4. Attempting to accept already closed thread returns 400
    closed_accept_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_data['id']}/thread/{t1['id']}/accept"
    )
    assert closed_accept_res.status_code == 400
    assert "already closed" in closed_accept_res.json()["detail"]

    # 5. Non-existent thread returns 404
    non_existent_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_data['id']}/thread/unknown-thread/accept"
    )
    assert non_existent_res.status_code == 404


@pytest.mark.asyncio
async def test_user_input_and_streaming() -> None:
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Set up agent and session
        agent_res = await client.post("/api/v-alpha/agents", json={"name": "chat-agent"})
        agent = agent_res.json()
        await client.post(
            f"/api/v-alpha/agent/{agent['id']}/session",
            json={"name": "chat-session"},
        )

        store = get_harness_store()
        agent_entity = store.resolve_agent("chat-agent")
        from seamus.domain.resolution import resolve_session

        session_entity = resolve_session(agent_entity, "chat-session")

        # Inject fake runner with a small delay
        fake_agent = FakeAgent(delay=0.04)
        runner = SessionAgentRunner(session=session_entity, agent=fake_agent)
        get_runner_registry().set_runner(str(session_entity.id), runner)

        # 1. Post input
        res_input = await client.post(
            "/api/v-alpha/agent/chat-agent/session/chat-session/input",
            json={"message": "Tell me a joke"},
        )
        assert res_input.status_code == 202
        assert res_input.json()["status"] == "accepted"

        # 2. While agent is executing, posting another input returns 409 Conflict
        busy_res = await client.post(
            "/api/v-alpha/agent/chat-agent/session/chat-session/input",
            json={"message": "Wait, another question!"},
        )
        assert busy_res.status_code == 409
        assert "not in AWAITING_USER state" in busy_res.json()["detail"]

        # 3. Wait for active task to finish
        if runner._active_task is not None:
            await runner._active_task

        open_thread = session_entity.get_open_thread()
        assert open_thread.status == AgentStatus.AWAITING_USER

        # 4. Stream past events over SSE from the open thread (follow=False for replay)
        prefix = "/api/v-alpha/agent/chat-agent/session/chat-session/thread"
        stream_url = f"{prefix}/{open_thread.id}?follow=false"
        stream_res = await client.get(stream_url)
        assert stream_res.status_code == 200
        content = stream_res.text
        assert "Tell me a joke" in content
        assert "RUN_STARTED" in content
        assert "TOOL_CALL_START" in content
        assert "RUN_FINISHED" in content


@pytest.mark.asyncio
async def test_thread_switching_replays_user_messages() -> None:
    """Verify that switching between threads preserves and replays user messages."""
    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Create agent
        agent_res = await client.post("/api/v-alpha/agents", json={"name": "multi-thread-agent"})
        agent_id = agent_res.json()["id"]

        # Default session is automatically created; get its ID
        agent_detail = (await client.get(f"/api/v-alpha/agent/{agent_id}")).json()
        session_id = agent_detail["sessions"][0]["id"]

        # Thread 1 is the default open thread
        session_detail = (
            await client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}")
        ).json()
        t1_id = session_detail["threads"][0]["id"]

        # Inject fake runner
        store = get_harness_store()
        agent_entity = store.resolve_agent(agent_id)
        from seamus.domain.resolution import resolve_session

        session_entity = resolve_session(agent_entity, session_id)
        fake_agent = FakeAgent(delay=0.01)
        runner = SessionAgentRunner(session=session_entity, agent=fake_agent)
        get_runner_registry().set_runner(session_id, runner)

        # 1. Post to Thread 1 with a specific message_id
        res1 = await client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
            json={"message": "First message in T1", "message_id": "user-msg-t1"},
        )
        assert res1.status_code == 202
        if runner._active_task is not None:
            await runner._active_task

        # 2. Create Thread 2 in the same session
        t2_res = await client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/thread",
            json={"name": "thread-two"},
        )
        assert t2_res.status_code == 201
        t2_id = t2_res.json()["id"]

        # Post to Thread 2
        res2 = await client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
            json={"message": "Second message in T2", "message_id": "user-msg-t2"},
        )
        assert res2.status_code == 202
        if runner._active_task is not None:
            await runner._active_task

        # 3. Stream Thread 1 (closed now)
        t1_stream = await client.get(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/thread/{t1_id}?follow=false"
        )
        assert t1_stream.status_code == 200
        assert "First message in T1" in t1_stream.text
        assert "user-msg-t1" in t1_stream.text
        assert "Second message in T2" not in t1_stream.text

        # 4. Stream Thread 2 (open)
        t2_stream = await client.get(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/thread/{t2_id}?follow=false"
        )
        assert t2_stream.status_code == 200
        assert "Second message in T2" in t2_stream.text
        assert "user-msg-t2" in t2_stream.text
        assert "First message in T1" not in t2_stream.text

        # 5. Switch back to Thread 1
        t1_stream_back = await client.get(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/thread/{t1_id}?follow=false"
        )
        assert t1_stream_back.status_code == 200
        assert "First message in T1" in t1_stream_back.text
        assert "user-msg-t1" in t1_stream_back.text


def test_session_diff_endpoint(client: TestClient) -> None:
    # 1. Create agent and session
    agent_res = client.post("/api/v-alpha/agents", json={"name": "diff-agent"})
    assert agent_res.status_code == 201
    agent_id = agent_res.json()["id"]

    session_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session", json={"name": "diff-session"}
    )
    assert session_res.status_code == 201
    session_id = session_res.json()["id"]

    # 2. Query diff with mocked WorkspaceManager
    mock_pr = {"id": 1, "number": 7, "head": {"ref": f"session/{session_id}"}}
    mock_diff = "diff --git a/a.txt b/a.txt\n+hello"

    with (
        patch(
            "seamus.persistence.workspace.GitWorkspaceManager.get_local_sync_diff",
            return_value=("", "", ""),
        ),
        patch(
            "seamus.persistence.workspace.GitWorkspaceManager.get_sync_pr_diff",
            return_value=(mock_pr, mock_diff),
        ),
    ):
        diff_res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/diff")
        assert diff_res.status_code == 200
        data = diff_res.json()
        assert data["agent_id"] == agent_id
        assert data["session_id"] == session_id
        assert data["pr_number"] == 7
        assert data["diff"] == mock_diff
        if data["pr_url"] is not None:
            assert "pulls/7" in data["pr_url"]

    # 3. Non-existent session returns 404
    missing_res = client.get(f"/api/v-alpha/agent/{agent_id}/session/unknown-session/diff")
    assert missing_res.status_code == 404


def test_session_diff_includes_mounted_repos(client: TestClient, tmp_path: Path) -> None:
    """Verify GET /diff includes mounted repository changes, commits, and branch changes."""
    import subprocess
    from uuid import UUID

    from seamus.config.models import ExternalRepositoryConfig
    from seamus.persistence.config import PersistenceSettings
    from seamus.persistence.external_repo import ExternalRepositoryManager

    ext_mgr = ExternalRepositoryManager(
        workspace_root=tmp_path / "ext_ws",
        settings=PersistenceSettings(workspace_dir=tmp_path / "ext_ws", enabled=False),
    )
    agent_res = client.post(
        "/api/v-alpha/agent",
        json={
            "name": "mounted-diff-agent",
            "config": {
                "repositories": [
                    {
                        "id": "repo-1",
                        "url": "https://github.com/example/mounted-proj.git",
                        "branch": "main",
                    }
                ]
            },
        },
    )
    assert agent_res.status_code == 201
    agent_id = agent_res.json()["id"]

    session_res = client.post(
        f"/api/v-alpha/agent/{agent_id}/session",
        json={"name": "mounted-diff-session"},
    )
    assert session_res.status_code == 201
    session_id = session_res.json()["id"]

    repo_cfg = ExternalRepositoryConfig(
        id="repo-1",
        url="https://github.com/example/mounted-proj.git",
        branch="main",
    )
    repo_dir = ext_mgr.provision_session_working_copy(
        agent_id=UUID(agent_id),
        session_id=UUID(session_id),
        repo_config=repo_cfg,
        mount_name="mounted-proj",
    )
    subprocess.run(["git", "checkout", "-b", "fix/bug"], cwd=repo_dir, check=True)
    (repo_dir / "README.md").write_text("# Updated\n", encoding="utf-8")
    subprocess.run(["git", "add", "README.md"], cwd=repo_dir, check=True)
    subprocess.run(["git", "commit", "-m", "Update README"], cwd=repo_dir, check=True)

    with (
        patch(
            "seamus.persistence.workspace.GitWorkspaceManager.get_sync_pr_diff",
            return_value=(None, ""),
        ),
        patch(
            "seamus.persistence.external_repo.get_external_repo_manager",
            return_value=ext_mgr,
        ),
    ):
        diff_res = client.get(f"/api/v-alpha/agent/{agent_id}/session/{session_id}/diff")
        assert diff_res.status_code == 200
        data = diff_res.json()
        assert len(data["mounted_repos"]) == 1
        mounted = data["mounted_repos"][0]
        assert mounted["mount_name"] == "mounted-proj"
        assert mounted["configured_branch"] == "main"
        assert mounted["current_branch"] == "fix/bug"
        assert mounted["branch_changed"] is True
        assert len(mounted["commits"]) == 1
        assert mounted["commits"][0]["message"] == "Update README"
        assert "Updated" in mounted["diff"]


def test_session_and_template_todo_implementation_config(client: TestClient) -> None:
    """Verify todo_implementation and skills_implementation config across template and session."""
    # 1. Template validation
    tmpl_res = client.get("/api/v-alpha/config-template")
    assert tmpl_res.status_code == 200
    tmpl_data = tmpl_res.json()["config"]
    assert tmpl_data["todo_implementation"] == "seamus"
    assert tmpl_data["skills_implementation"] == "seamus"

    # Invalid template value -> 422
    tmpl_data["todo_implementation"] = "invalid_choice"
    bad_tmpl_res = client.post("/api/v-alpha/config-template", json=tmpl_data)
    assert bad_tmpl_res.status_code == 422

    # Valid template value -> 200
    tmpl_data["todo_implementation"] = "none"
    tmpl_data["skills_implementation"] = "none"
    ok_tmpl_res = client.post("/api/v-alpha/config-template", json=tmpl_data)
    assert ok_tmpl_res.status_code == 200
    assert ok_tmpl_res.json()["config"]["todo_implementation"] == "none"
    assert ok_tmpl_res.json()["config"]["skills_implementation"] == "none"

    # Reset template back to none for session inheritance check below
    tmpl_data["todo_implementation"] = "none"
    tmpl_data["skills_implementation"] = "none"
    client.post("/api/v-alpha/config-template", json=tmpl_data)

    # 2. Session update and validation
    agent = client.post("/api/v-alpha/agents", json={"name": "todo-agent"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "todo-session"}
    ).json()

    assert session["config"]["todo_implementation"] == "none"
    assert session["config"]["skills_implementation"] == "none"

    # Invalid session todo_implementation -> 422
    bad_session_update = {
        "name": "todo-session",
        "config": {
            **session["config"],
            "todo_implementation": "invalid_value",
        },
    }
    bad_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}",
        json=bad_session_update,
    )
    assert bad_res.status_code == 422

    # Invalid session skills_implementation -> 422
    bad_skills_update = {
        "name": "todo-session",
        "config": {
            **session["config"],
            "skills_implementation": "invalid_value",
        },
    }
    bad_skills_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}",
        json=bad_skills_update,
    )
    assert bad_skills_res.status_code == 422

    # Valid session update -> 200
    good_session_update = {
        "name": "todo-session",
        "config": {
            **session["config"],
            "todo_implementation": "deepagents",
            "skills_implementation": "deepagents",
        },
    }
    good_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}",
        json=good_session_update,
    )
    assert good_res.status_code == 200
    assert good_res.json()["config"]["todo_implementation"] == "deepagents"
    assert good_res.json()["config"]["skills_implementation"] == "deepagents"


def test_session_and_template_artifacts_implementation_config(client: TestClient) -> None:
    """Verify artifacts_implementation config across template and session."""
    # 1. Template validation
    tmpl_res = client.get("/api/v-alpha/config-template")
    assert tmpl_res.status_code == 200
    tmpl_data = tmpl_res.json()["config"]
    assert tmpl_data["artifacts_implementation"] == "seamus"

    # Invalid template value -> 422
    tmpl_data["artifacts_implementation"] = "invalid_choice"
    bad_tmpl_res = client.post("/api/v-alpha/config-template", json=tmpl_data)
    assert bad_tmpl_res.status_code == 422

    # Valid template value -> 200
    tmpl_data["artifacts_implementation"] = "none"
    ok_tmpl_res = client.post("/api/v-alpha/config-template", json=tmpl_data)
    assert ok_tmpl_res.status_code == 200
    assert ok_tmpl_res.json()["config"]["artifacts_implementation"] == "none"

    # 2. Session update and validation
    agent = client.post("/api/v-alpha/agents", json={"name": "art-agent"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "art-session"}
    ).json()

    assert session["config"]["artifacts_implementation"] == "none"

    # Invalid session artifacts_implementation -> 422
    bad_session_update = {
        "name": "art-session",
        "config": {
            **session["config"],
            "artifacts_implementation": "invalid_value",
        },
    }
    bad_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}",
        json=bad_session_update,
    )
    assert bad_res.status_code == 422

    # Valid session update -> 200
    good_session_update = {
        "name": "art-session",
        "config": {
            **session["config"],
            "artifacts_implementation": "seamus",
        },
    }
    good_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}",
        json=good_session_update,
    )
    assert good_res.status_code == 200
    assert good_res.json()["config"]["artifacts_implementation"] == "seamus"


def test_archive_and_delete_session_routes(client: TestClient) -> None:
    agent = client.post("/api/v-alpha/agents", json={"name": "test-agent-for-routes"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "test-sess-for-routes"}
    ).json()

    # Archive session -> 204
    arch_res = client.post(f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}/archive")
    assert arch_res.status_code == 204

    # Subsequent get session -> 404
    get_res = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session['id']}")
    assert get_res.status_code == 404

    # Create another session to test delete
    session2 = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "test-sess2-for-routes"}
    ).json()
    del_res = client.delete(f"/api/v-alpha/agent/{agent['id']}/session/{session2['id']}")
    assert del_res.status_code == 204

    get_res2 = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session2['id']}")
    assert get_res2.status_code == 404


def test_archive_and_delete_agent_routes(client: TestClient) -> None:
    agent = client.post("/api/v-alpha/agents", json={"name": "test-agent-for-agent-routes"}).json()

    # Archive agent -> 204
    arch_res = client.post(f"/api/v-alpha/agent/{agent['id']}/archive")
    assert arch_res.status_code == 204

    # Subsequent get agent -> 404
    get_res = client.get(f"/api/v-alpha/agent/{agent['id']}")
    assert get_res.status_code == 404

    # Create another agent to test delete
    agent2 = client.post("/api/v-alpha/agents", json={"name": "test-agent2-for-del"}).json()
    del_res = client.delete(f"/api/v-alpha/agent/{agent2['id']}")
    assert del_res.status_code == 204

    get_res2 = client.get(f"/api/v-alpha/agent/{agent2['id']}")
    assert get_res2.status_code == 404


def test_agents_tree_endpoint(client: TestClient) -> None:
    """GET /tree returns full Agent -> Session -> Thread hierarchy in one call."""
    agent = client.post("/api/v-alpha/agents", json={"name": "tree-agent"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "tree-session"}
    ).json()

    res = client.get("/api/v-alpha/tree")
    assert res.status_code == 200
    tree = res.json()
    node = next((a for a in tree if a["id"] == agent["id"]), None)
    assert node is not None
    assert node["name"] == "tree-agent"
    sess_ids = {s["id"] for s in node["sessions"]}
    assert session["id"] in sess_ids
    sess_node = next(s for s in node["sessions"] if s["id"] == session["id"])
    assert len(sess_node["threads"]) >= 1
    assert sess_node["head_attempt_id"] == session["head_attempt_id"]
    assert sess_node["attempt_count"] == 1
    assert sess_node["config"] is None
    assert sess_node["inference_provider"] == "openrouter"
    assert sess_node["model_name"] == "openai/gpt-oss-120b"


@pytest.mark.asyncio
async def test_attempt_rest_endpoints_messages_stream_and_branch(client: TestClient) -> None:
    """Verify GET /attempts, GET /attempts/{id}, POST /attempts/retry, ?attempt_id=, and 409."""
    import asyncio

    from seamus.harness.runner import get_runner_registry
    from seamus.harness.store import get_harness_store

    agent = client.post("/api/v-alpha/agents", json={"name": "att-api-agent"}).json()
    session_data = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "att-api-sess"}
    ).json()
    assert session_data["attempt_count"] == 1
    assert session_data["head_attempt_id"] is not None
    att1_id = session_data["head_attempt_id"]

    # Populate Attempt #1 with events
    from uuid import UUID

    store = get_harness_store()
    agent_obj = store.resolve_agent(agent["id"])
    sess_obj = agent_obj.sessions[UUID(session_data["id"])]
    t1 = sess_obj.get_open_thread()
    t1.append_event({"type": "USER_MESSAGE", "id": "u-att-1", "content": "Attempt 1 prompt"})
    t1.append_event({"type": "TEXT_MESSAGE_START", "message_id": "a-att-1", "role": "assistant"})
    t1.append_event({"type": "TEXT_MESSAGE_CONTENT", "message_id": "a-att-1", "delta": "Reply 1"})
    t1.append_event({"type": "TEXT_MESSAGE_END", "message_id": "a-att-1"})

    # 1. Busy guard returns 409 Conflict
    runner = get_runner_registry().get_runner(sess_obj, agent=agent_obj)
    busy_task = asyncio.create_task(asyncio.sleep(10))
    runner._active_task = busy_task
    busy_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/attempts/retry",
        json={"target_id": "u-att-1", "position": "after", "reason": "Should block"},
    )
    assert busy_res.status_code == 409
    busy_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await busy_task

    # 2. Fork Attempt #2 via POST /attempts/retry -> 201 Created
    retry_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/attempts/retry",
        json={"target_id": "a-att-1", "position": "after", "reason": "Manual retry"},
    )
    assert retry_res.status_code == 201
    att2 = retry_res.json()
    assert att2["index"] == 2
    assert att2["trigger"] == "retry"
    assert att2["trigger_reason"] == "Manual retry"
    assert att2["parent_attempt_id"] == att1_id

    # 3. GET /attempts lists both #1 (SUPERSEDED) and #2 (ACTIVE)
    list_res = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/attempts")
    assert list_res.status_code == 200
    att_list = list_res.json()
    assert [a["index"] for a in att_list] == [1, 2]
    assert att_list[0]["status"] == "SUPERSEDED"
    assert att_list[1]["status"] == "ACTIVE"

    # 4. GET /attempts/{attempt_id} returns AttemptDetailResponse
    detail_res = client.get(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/attempts/{att1_id}"
    )
    assert detail_res.status_code == 200
    assert detail_res.json()["id"] == att1_id
    assert len(detail_res.json()["threads"]) == 1

    # 5. GET /messages default returns head attempt (#2) with attemptTransition marker
    msg_head = client.get(f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/messages")
    assert msg_head.status_code == 200
    head_body = msg_head.json()
    assert head_body["attempt_id"] == att2["id"]
    assert head_body["attempt_index"] == 2
    assert any(m.get("attemptTransition") is not None for m in head_body["messages"])

    # 6. GET /messages?attempt_id={att1_id} returns historical Attempt #1
    msg_hist = client.get(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/messages",
        params={"attempt_id": att1_id},
    )
    assert msg_hist.status_code == 200
    hist_body = msg_hist.json()
    assert hist_body["attempt_id"] == att1_id
    assert hist_body["attempt_index"] == 1
    assert not any(m.get("attemptTransition") is not None for m in hist_body["messages"])

    # 7. GET /stream?attempt_id={att1_id}&follow=false works; unknown attempt_id -> 404
    stream_hist = client.get(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/stream",
        params={"attempt_id": att1_id, "follow": "false"},
    )
    assert stream_hist.status_code == 200
    assert "Attempt 1 prompt" in stream_hist.text
    assert "ATTEMPT_TRANSITION" not in stream_hist.text

    bad_stream = client.get(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/stream",
        params={"attempt_id": "00000000-0000-0000-0000-000000000999"},
    )
    assert bad_stream.status_code == 404

    # 8. POST /branch with attempt_id records parent_attempt_id
    branch_res = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session/{session_data['id']}/branch",
        json={
            "target_id": "a-att-1",
            "position": "after",
            "attempt_id": att1_id,
            "name": "branch-from-att1",
        },
    )
    assert branch_res.status_code == 201
    assert branch_res.json()["provenance"]["parent_attempt_id"] == att1_id

    # 9. Verify OpenAPI schema generates cleanly with new routes & Attempt schemas
    openapi_res = client.get("/openapi.json")
    assert openapi_res.status_code == 200
    schema = openapi_res.json()
    assert (
        "/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/attempts"
        in schema["paths"]
    )
    assert (
        "/api/v-alpha/agent/{agent_identifier}/session/{session_identifier}/attempts/retry"
        in schema["paths"]
    )


def test_tree_exposes_usage_costs_and_usage_updated_is_non_persisted(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify /tree returns agent/session/thread costs and USAGE_UPDATED is never persisted."""
    from decimal import Decimal
    from uuid import UUID

    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.events import compact_event_list, is_persisted_event

    assert is_persisted_event({"type": "USAGE_UPDATED", "delta_cost_usd": 0.01}) is False
    compacted = compact_event_list(
        [
            (0, "USAGE_UPDATED", {"type": "USAGE_UPDATED", "delta_cost_usd": 0.01}, None, None),
            (
                1,
                "TEXT_MESSAGE_START",
                {"type": "TEXT_MESSAGE_START", "message_id": "m1"},
                None,
                None,
            ),
        ]
    )
    assert len(compacted) == 1
    assert compacted[0][1] == "TEXT_MESSAGE_START"

    agent = client.post("/api/v-alpha/agents", json={"name": "tree-cost-agent"}).json()
    agent_id = UUID(agent["id"])
    sess = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session",
        json={"name": "tree-cost-sess"},
    ).json()
    sess_id = UUID(sess["id"])
    thread_id = UUID(sess["threads"][0]["id"])
    session_obj = get_harness_store().resolve_agent(str(agent_id)).sessions[sess_id]
    prior_attempt_id = uuid4()
    prior_thread_id = uuid4()
    prior_attempt = Attempt(
        id=prior_attempt_id,
        session_id=sess_id,
        index=0,
        status=AttemptStatus.SUPERSEDED,
        trigger=AttemptTrigger.INITIAL,
        config=session_obj.head_attempt.config,
    )
    shared_thread = Thread(id=thread_id, is_open=False)
    prior_attempt.threads[thread_id] = shared_thread
    prior_attempt.threads[prior_thread_id] = Thread(
        id=prior_thread_id, is_open=False, parent_thread_id=thread_id
    )
    session_obj.attempts[prior_attempt_id] = prior_attempt
    prior_ids = {thread_id, prior_thread_id}

    async def fake_agent_totals(self: object) -> dict[UUID, tuple[Decimal | None, Decimal | None]]:
        return {agent_id: (Decimal("0.0125"), Decimal("0.0500"))}

    async def fake_session_costs(self: object, _ids: object) -> dict[UUID, Decimal | None]:
        return {sess_id: Decimal("0.0125")}

    async def fake_thread_costs(self: object, ids: list[UUID]) -> dict[UUID, Decimal | None]:
        assert prior_ids.issubset(set(ids))
        assert ids.count(thread_id) == 1
        return {
            thread_id: Decimal("0.0075"),
            prior_thread_id: Decimal("0.0025"),
        }

    monkeypatch.setattr(SqlPersistenceRepository, "get_agent_cost_totals", fake_agent_totals)
    monkeypatch.setattr(SqlPersistenceRepository, "get_session_costs", fake_session_costs)
    monkeypatch.setattr(SqlPersistenceRepository, "get_thread_costs", fake_thread_costs)

    tree_res = client.get("/api/v-alpha/tree")
    assert tree_res.status_code == 200
    tree = tree_res.json()
    target_agent = next(a for a in tree if a["id"] == str(agent_id))
    assert target_agent["cost_usd"] == pytest.approx(0.0125)
    assert target_agent["total_cost_usd"] == pytest.approx(0.05)

    target_sess = next(s for s in target_agent["sessions"] if s["id"] == str(sess_id))
    assert target_sess["cost_usd"] == pytest.approx(0.0125)
    target_thread = next(t for t in target_sess["threads"] if t["id"] == str(thread_id))
    assert target_thread["cost_usd"] == pytest.approx(0.01)


def test_agent_order_endpoint_and_invalid_ids(client: TestClient) -> None:
    """Agent order endpoint persists exact active sets and rejects stale or duplicate ids."""
    first = client.post("/api/v-alpha/agents", json={"name": "ordered-first"}).json()
    second = client.post("/api/v-alpha/agents", json={"name": "ordered-second"}).json()
    third = client.post("/api/v-alpha/agents", json={"name": "ordered-third"}).json()

    response = client.post(
        "/api/v-alpha/agents/order",
        json={"agent_ids": [third["id"], first["id"], second["id"]]},
    )
    assert response.status_code == 204
    assert [a["id"] for a in client.get("/api/v-alpha/agents").json()] == [
        third["id"],
        first["id"],
        second["id"],
    ]
    assert [a["id"] for a in client.get("/api/v-alpha/tree").json()] == [
        third["id"],
        first["id"],
        second["id"],
    ]

    for ids in (
        [third["id"], first["id"], first["id"]],
        [third["id"], first["id"]],
        [third["id"], first["id"], second["id"], str(uuid4())],
    ):
        invalid = client.post("/api/v-alpha/agents/order", json={"agent_ids": ids})
        assert invalid.status_code == 400


@pytest.mark.asyncio
async def test_session_move_and_order_endpoints(client: TestClient) -> None:
    """POST .../move relocates a session and POST .../sessions/order persists the tree order."""
    import asyncio
    from unittest.mock import MagicMock

    from seamus.harness.runner import get_runner_registry
    from seamus.harness.store import get_harness_store

    source = client.post("/api/v-alpha/agents", json={"name": "move-src"}).json()
    target = client.post("/api/v-alpha/agents", json={"name": "move-dst"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{source['id']}/session", json={"name": "movable"}
    ).json()

    mock_ws = MagicMock()
    mock_ws.move_session_between_agents.side_effect = lambda session, **_kw: (
        Path("/nonexistent") / str(_kw["target_agent"].id) / str(session.id)
    )
    mock_ws.get_session_workspace_path.side_effect = lambda a_id, s_id: (
        Path("/nonexistent") / str(a_id) / str(s_id)
    )

    with patch("seamus.harness.store.get_workspace_manager", return_value=mock_ws):
        # Same-agent move is rejected as a bad request.
        same_res = client.post(
            f"/api/v-alpha/agent/{source['id']}/session/{session['id']}/move",
            json={"target_agent_id": source["id"]},
        )
        assert same_res.status_code == 400

        # Busy sessions are refused with the pause-or-kill explanation.
        store = get_harness_store()
        source_agent = store.resolve_agent(source["id"])
        session_obj = source_agent.sessions[UUID(session["id"])]
        runner = get_runner_registry().get_runner(session_obj, agent=source_agent)
        busy_task = asyncio.create_task(asyncio.sleep(10))
        runner._active_task = busy_task
        busy_res = client.post(
            f"/api/v-alpha/agent/{source['id']}/session/{session['id']}/move",
            json={"target_agent_id": target["id"]},
        )
        assert busy_res.status_code == 409
        assert "pause or kill" in busy_res.json()["detail"]
        busy_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await busy_task
        runner._active_task = None

        move_res = client.post(
            f"/api/v-alpha/agent/{source['id']}/session/{session['id']}/move",
            json={"target_agent_id": target["id"]},
        )
        assert move_res.status_code == 200
        moved = move_res.json()
        assert moved["agent_id"] == target["id"]
        assert moved["id"] == session["id"]

        unknown_res = client.post(
            f"/api/v-alpha/agent/{source['id']}/session/{session['id']}/move",
            json={"target_agent_id": str(uuid4())},
        )
        assert unknown_res.status_code == 404

    # Duplicate names in the target agent are auto-suffixed rather than rejected.
    duplicate = client.post(
        f"/api/v-alpha/agent/{source['id']}/session", json={"name": "movable"}
    ).json()
    with patch("seamus.harness.store.get_workspace_manager", return_value=mock_ws):
        dup_res = client.post(
            f"/api/v-alpha/agent/{source['id']}/session/{duplicate['id']}/move",
            json={"target_agent_id": target["id"]},
        )
    assert dup_res.status_code == 200
    assert dup_res.json()["name"] == "movable1"

    # Manual ordering: reverse the target agent's sessions and read them back from /tree.
    target_detail = client.get(f"/api/v-alpha/agent/{target['id']}").json()
    ordered = [s["id"] for s in target_detail["sessions"]]
    # The target agent starts with its own unnamed session, then receives the two moves.
    assert ordered[1:] == [session["id"], duplicate["id"]]
    reversed_ids = list(reversed(ordered))
    order_res = client.post(
        f"/api/v-alpha/agent/{target['id']}/sessions/order",
        json={"session_ids": reversed_ids},
    )
    assert order_res.status_code == 204

    tree = client.get("/api/v-alpha/tree").json()
    target_node = next(a for a in tree if a["id"] == target["id"])
    assert [s["id"] for s in target_node["sessions"]] == reversed_ids
    assert [s["position"] for s in target_node["sessions"]] == [0, 1, 2]

    bad_order = client.post(
        f"/api/v-alpha/agent/{target['id']}/sessions/order",
        json={"session_ids": reversed_ids[:1]},
    )
    assert bad_order.status_code == 400


def test_pin_session_endpoint(client: TestClient) -> None:
    """POST /pin toggles the persisted flag, surfaces it on /tree, and 404s archived."""
    agent = client.post("/api/v-alpha/agents", json={"name": "pin-agent"}).json()
    session = client.post(
        f"/api/v-alpha/agent/{agent['id']}/session", json={"name": "pin-session"}
    ).json()
    session_id = session["id"]
    pin_url = f"/api/v-alpha/agent/{agent['id']}/session/{session_id}/pin"

    assert session["pinned"] is False

    # Pin -> detail reflects it and /tree carries pinned: true
    pin_res = client.post(pin_url, json={"pinned": True})
    assert pin_res.status_code == 200
    assert pin_res.json()["pinned"] is True
    tree = client.get("/api/v-alpha/tree").json()
    node = next(a for a in tree if a["id"] == agent["id"])
    assert next(s for s in node["sessions"] if s["id"] == session_id)["pinned"] is True

    # Unpin -> false everywhere
    unpin_res = client.post(pin_url, json={"pinned": False})
    assert unpin_res.status_code == 200
    assert unpin_res.json()["pinned"] is False
    tree = client.get("/api/v-alpha/tree").json()
    node = next(a for a in tree if a["id"] == agent["id"])
    assert next(s for s in node["sessions"] if s["id"] == session_id)["pinned"] is False

    # Invalid bodies are rejected by schema validation
    assert client.post(pin_url, json={"pinned": "not-a-bool"}).status_code == 422
    assert client.post(pin_url, json={}).status_code == 422

    # Archived sessions are not resolvable in the store -> 404
    assert (
        client.post(f"/api/v-alpha/agent/{agent['id']}/session/{session_id}/archive").status_code
        == 204
    )
    assert client.post(pin_url, json={"pinned": True}).status_code == 404
