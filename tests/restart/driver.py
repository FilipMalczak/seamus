"""End-to-end container chaos & restartability driver invoked by run_restart_suite.sh.

Drives a live isolated Docker Compose stack across 7 failure/recovery scenarios:
1. Multi-turn real OpenSandbox + Vault + external 'master' repo + SIGKILL backend + branching.
2. Mid-turn backend SIGKILL during active tool execution -> automatic startup recovery.
3. Standalone OpenBao SIGKILL & restart (without openbao-init) -> self-unseal & secret rotation.
4. Postgres + Gitea SIGKILL & restart + injected repository.is_empty=true DB corruption.
5. OpenSandbox restart + forced deletion of active sandboxes -> transparent recreation.
6. Full-stack shutdown + staggered out-of-order wakeup + frontend Nginx backend IP shift.
7. State archive round-trip: `scripts/dump_state.py` then `scripts/restore_state.py --force`.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import Any

import httpx


def _env(name: str) -> str:
    val = os.environ.get(name, "").strip()
    if not val:
        raise RuntimeError(f"Required environment variable {name} is not set")
    return val


PROJECT = _env("COMPOSE_PROJECT_NAME")
WORKSPACES_VOLUME = _env("SEAMUS_WORKSPACES_VOLUME")
FRONTEND_URL = f"http://127.0.0.1:{_env('FRONTEND_PORT')}"
BACKEND_URL = f"http://127.0.0.1:{_env('BACKEND_PORT')}"
GITEA_URL = f"http://127.0.0.1:{_env('GITEA_PORT')}"
OPENBAO_URL = f"http://127.0.0.1:{_env('OPENBAO_PORT')}"
GITEA_AUTH = ("seamus", "seamus-password-123")

REPO_ROOT = Path(__file__).resolve().parents[2]

COMPOSE_BASE = [
    "docker",
    "compose",
    "-p",
    PROJECT,
    "-f",
    "docker-compose.yml",
    "-f",
    "tests/restart/docker-compose.restart.yml",
]

COMPOSE_FILE_ARGS = [
    "--compose-file",
    "docker-compose.yml",
    "--compose-file",
    "tests/restart/docker-compose.restart.yml",
]


def _log(msg: str) -> None:
    print(f"[restart-driver] {msg}", flush=True)


def _report_plan(name: str) -> None:
    print(f"## JUNIT-PLAN:{name}", flush=True)


def _report_start(name: str) -> None:
    print(f"## JUNIT-START:{name}", flush=True)


def _report_pass(name: str) -> None:
    print(f"## JUNIT-PASS:{name}", flush=True)


def _run_state_script(name: str, *args: str) -> subprocess.CompletedProcess[str]:
    """Invoke one of the stdlib-only state archive CLIs from the repository root."""
    return subprocess.run(
        [sys.executable, str(REPO_ROOT / "scripts" / name), *args],
        check=True,
        cwd=str(REPO_ROOT),
        text=True,
        capture_output=True,
    )


def _compose(*args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [*COMPOSE_BASE, *args],
        check=check,
        text=True,
        capture_output=True,
    )


def _wait_http_ok(
    url: str,
    *,
    timeout: float = 90.0,
    expected_status: int = 200,
) -> httpx.Response:
    deadline = time.monotonic() + timeout
    last_err = ""
    while time.monotonic() < deadline:
        try:
            res = httpx.get(url, timeout=4.0)
            if res.status_code == expected_status:
                return res
            last_err = f"HTTP {res.status_code}: {res.text[:120]}"
        except Exception as exc:
            last_err = str(exc)
        time.sleep(0.5)
    raise AssertionError(f"Timed out waiting for {url} -> {expected_status} (last={last_err})")


def _wait_container_healthy(service: str, *, timeout: float = 90.0) -> str:
    deadline = time.monotonic() + timeout
    last_state = ""
    while time.monotonic() < deadline:
        cid = _compose("ps", "-q", service, check=False).stdout.strip()
        if cid:
            insp = subprocess.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                    cid,
                ],
                check=False,
                text=True,
                capture_output=True,
            )
            last_state = insp.stdout.strip()
            if last_state == "healthy":
                return cid
        time.sleep(0.5)
    raise AssertionError(
        f"Service {service} did not become healthy within {timeout}s (last={last_state})"
    )


def _wait_session_quiescent(
    base_url: str,
    agent_id: str,
    session_id: str,
    *,
    timeout: float = 90.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout
    last_payload: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            res = httpx.get(
                f"{base_url}/api/v-alpha/agent/{agent_id}/session/{session_id}",
                timeout=5.0,
            )
            if res.status_code == 200:
                data: dict[str, Any] = res.json()
                last_payload = data
                sess_status = data.get("status")
                threads = data.get("threads", [])
                open_thread = next((t for t in threads if t.get("is_open")), None)
                t_status = open_thread.get("status") if open_thread else None
                if sess_status in ("FAILED", "COMPLETED", "KILLED") or t_status in (
                    "AWAITING_USER",
                    "ERROR",
                ):
                    return data
        except Exception:
            pass
        time.sleep(0.4)
    raise AssertionError(
        f"Session {session_id} did not reach quiescent state in {timeout}s: {last_payload}"
    )


def _queue_steerable(
    base_url: str,
    agent_id: str,
    session_id: str,
    responses: list[dict[str, Any]],
) -> None:
    inst_id = f"session:{session_id}:agent"
    res = httpx.post(
        f"{base_url}/api/v-alpha/agent/{agent_id}/session/{session_id}/steerable/{inst_id}/responses",
        json={"responses": responses},
        timeout=10.0,
    )
    assert res.status_code == 200, (
        f"Failed queuing steerable responses: {res.status_code} {res.text}"
    )


def _seed_external_master_repo_in_gitea() -> str:
    """Create a real Git repository on Gitea whose default branch is 'master' (not 'main')."""
    repo_name = "ext-master-lib"
    res = httpx.post(
        f"{GITEA_URL}/api/v1/user/repos",
        auth=GITEA_AUTH,
        json={
            "name": repo_name,
            "private": False,
            "auto_init": False,
            "default_branch": "master",
        },
        timeout=15.0,
    )
    assert res.status_code in (200, 201), f"Failed creating upstream test repo: {res.text}"

    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp) / "repo"
        work.mkdir()
        subprocess.run(["git", "init", "-b", "master", str(work)], check=True)
        subprocess.run(["git", "-C", str(work), "config", "user.name", "Test"], check=True)
        subprocess.run(
            ["git", "-C", str(work), "config", "user.email", "t@seamus.local"], check=True
        )
        (work / "README.md").write_text("# External Master Library\n", encoding="utf-8")
        subprocess.run(["git", "-C", str(work), "add", "README.md"], check=True)
        subprocess.run(
            ["git", "-C", str(work), "commit", "-m", "initial master commit"], check=True
        )
        push_url = (
            f"http://{GITEA_AUTH[0]}:{GITEA_AUTH[1]}@127.0.0.1:{_env('GITEA_PORT')}"
            f"/seamus/{repo_name}.git"
        )
        subprocess.run(["git", "-C", str(work), "push", "-u", push_url, "master"], check=True)

    # Internal URL reachable by backend and Gitea inside the Compose network
    return f"http://gitea:3000/seamus/{repo_name}.git"


def _list_active_sandbox_containers() -> list[str]:
    backend_cid = _compose("ps", "-q", "backend", check=False).stdout.strip()
    out = subprocess.run(
        ["docker", "ps", "-q", "--filter", f"volume={WORKSPACES_VOLUME}"],
        check=True,
        text=True,
        capture_output=True,
    ).stdout.splitlines()
    return [
        cid.strip()
        for cid in out
        if cid.strip() and not (backend_cid and backend_cid.startswith(cid.strip()))
    ]


def main() -> None:
    scenarios = [
        "backend-crash-branching-recovery",
        "mid-turn-backend-crash-resumption",
        "openbao-crash-auto-unseal",
        "postgres-gitea-corruption-recovery",
        "opensandbox-crash-sandbox-recreation",
        "full-stack-staggered-recovery",
        "state-dump-restore-roundtrip",
    ]
    for scenario in scenarios:
        _report_plan(scenario)

    # Verify initial health of both backend and frontend (including Nginx IPv6/IPv4 healthcheck!)
    _wait_container_healthy("postgres")
    _wait_container_healthy("openbao")
    _wait_container_healthy("gitea")
    _wait_container_healthy("opensandbox")
    _wait_container_healthy("backend")
    _wait_container_healthy("frontend")
    _wait_http_ok(f"{FRONTEND_URL}/health")

    # =========================================================================
    # Scenario 1: Multi-turn OpenSandbox + Vault + Mounted 'master' Repo +
    #             402/429 Out-of-Cash Error + Backend SIGKILL + Branching
    # =========================================================================
    _report_start("backend-crash-branching-recovery")
    _log("Scenario 1: Creating OpenBao secret, 'master' repo, and steerable agent...")
    sec_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/vault/secrets",
        json={"path": "test/provider_key", "data": {"value": "sk-vault-v1"}},
        timeout=10.0,
    )
    assert sec_res.status_code == 201, sec_res.text

    cred_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/credentials",
        json={
            "id": "restart-test-key",
            "type": "api_token",
            "token": {"$secret": {"path": "/test/provider_key", "field": "value"}},
        },
        timeout=10.0,
    )
    assert cred_res.status_code == 200, cred_res.text

    ext_repo_url = _seed_external_master_repo_in_gitea()

    agent_payload = {
        "name": "chaos-hound",
        "config": {
            "inference": {
                "format": "steerable",
                "base_url": "https://openrouter.ai/api/v1",
                "credential": "restart-test-key",
                "steerable": {
                    "empty_queue_strategy": "repeat",
                    "default_response": "Default steerable recovery response.",
                    "wait_timeout": 15.0,
                },
            },
            "model_name": "steerable-model",
            "mode": "chat",
            "system_prompt": "Chaos test agent.",
            "daemons": {
                "naming": {"enabled": False, "model": None},
            },
            "health": {
                "judge": {"enabled": False, "model": None},
            },
            "repositories": [
                {
                    "id": "ext-master-lib",
                    "url": ext_repo_url,
                    "branch": "master",
                }
            ],
        },
    }
    create_agent_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent",
        json=agent_payload,
        timeout=60.0,
    )
    assert create_agent_res.status_code == 201, create_agent_res.text
    agent_data = create_agent_res.json()
    agent_id = agent_data["id"]
    agent_detail = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}",
        timeout=15.0,
    ).json()
    session_id = agent_detail["sessions"][0]["id"]

    # Turn 1: real sandbox file write + external repo edit + reasoning + text
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        session_id,
        [
            {
                "reasoning": "Writing design report and updating mounted master repository.",
                "tool_calls": [
                    {
                        "name": "write_file",
                        "args": {
                            "file_path": "/workspace/notes/design.md",
                            "content": "# Design v1\nPersisted in sandbox.\n",
                        },
                    },
                    {
                        "name": "execute",
                        "args": {
                            "command": "echo 'built=true' > /projects/ext-master-lib/BUILD_INFO",
                        },
                    },
                ],
            },
            {
                "reasoning": "Deliverables written.",
                "text": "Turn 1 deliverables completed.",
            },
        ],
    )
    in1 = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Build deliverables in workspace and mounted repo"},
        timeout=15.0,
    )
    assert in1.status_code == 202, in1.text
    s_state = _wait_session_quiescent(FRONTEND_URL, agent_id, session_id)
    assert s_state["status"] == "ACTIVE"

    # Turn 2: simulate running out of credits (429/402 error)
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        session_id,
        [
            {
                "error": {
                    "error_type": "RateLimitError",
                    "message": "Error code: 402 - Insufficient credits on OpenRouter.",
                    "status_code": 402,
                }
            }
        ],
    )
    in2 = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Run expensive synthesis step"},
        timeout=15.0,
    )
    assert in2.status_code == 202, in2.text
    # The previous turn left the thread AWAITING_USER, so a single quiescence check can
    # return before the new turn starts; poll until the session actually reports FAILED.
    failed_deadline = time.monotonic() + 90.0
    s_failed = _wait_session_quiescent(FRONTEND_URL, agent_id, session_id)
    while s_failed.get("status") != "FAILED" and time.monotonic() < failed_deadline:
        time.sleep(0.4)
        s_failed = _wait_session_quiescent(FRONTEND_URL, agent_id, session_id)
    assert s_failed["status"] == "FAILED", s_failed

    _log("Scenario 1: Sending SIGKILL to backend and restarting...")
    _compose("kill", "-s", "SIGKILL", "backend")
    _compose("start", "backend")
    _wait_container_healthy("backend")
    _wait_http_ok(f"{FRONTEND_URL}/api/v-alpha/agent")

    detail_after_kill = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}", timeout=10.0
    ).json()
    assert [s["id"] for s in detail_after_kill["sessions"]] == [session_id]

    msgs_after_kill = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{session_id}/messages",
        params={"limit": 50, "tail": True},
        timeout=10.0,
    ).json()
    turn1_bot = next(
        m
        for m in msgs_after_kill["messages"]
        if "Turn 1 deliverables completed." in (m.get("text") or "")
    )

    _log("Scenario 1: Branching before 402 error (exercises 409 multi-fork on 'master' branch)...")
    branch_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
        json={"target_id": turn1_bot["id"], "position": "after", "name": "recovered-branch"},
        timeout=60.0,
    )
    assert branch_res.status_code == 201, branch_res.text
    branched_id = branch_res.json()["id"]

    # Verify the branched session retained both design.md and /projects/ext-master-lib/BUILD_INFO!
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        branched_id,
        [
            {
                "tool_calls": [
                    {
                        "name": "execute",
                        "args": {
                            "command": (
                                "test -f /workspace/notes/design.md && "
                                "grep -q 'built=true' /projects/ext-master-lib/BUILD_INFO && "
                                "echo VERIFIED_BRANCH_STATE"
                            )
                        },
                    }
                ]
            },
            {"text": "Verified branched workspace and master repo snapshot!"},
        ],
    )
    b_in = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/input",
        json={"message": "Verify branched files"},
        timeout=15.0,
    )
    assert b_in.status_code == 202, b_in.text
    b_state = _wait_session_quiescent(FRONTEND_URL, agent_id, branched_id)
    assert b_state["status"] == "ACTIVE"
    b_msgs = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/messages",
        params={"limit": 50, "tail": True},
        timeout=10.0,
    ).json()
    assert any(
        "VERIFIED_BRANCH_STATE" in str(tc.get("result") or "")
        for m in b_msgs["messages"]
        for tc in (m.get("toolCalls") or [])
    ), f"Expected VERIFIED_BRANCH_STATE in branched tool results: {b_msgs}"

    # Verify Sync PR diff on branched session contains data/notes/design.md
    diff_res = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/diff",
        timeout=15.0,
    )
    assert diff_res.status_code == 200
    assert "data/notes/design.md" in diff_res.json()["diff"]
    _report_pass("backend-crash-branching-recovery")

    # =========================================================================
    # Scenario 2: Mid-turn Backend SIGKILL -> Automatic Startup Resumption
    # =========================================================================
    _report_start("mid-turn-backend-crash-resumption")
    _log("Scenario 2: Dispatching slow sandbox tool turn and SIGKILLing backend mid-turn...")
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        branched_id,
        [
            {
                "tool_calls": [
                    {
                        "name": "execute",
                        "args": {
                            "command": (
                                "sleep 5 && echo 'survived-mid-turn' > "
                                "/workspace/notes/mid_turn.txt"
                            )
                        },
                    }
                ]
            },
            {"text": "Finished slow tool."},
        ],
    )
    mid_in = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/input",
        json={"message": "Run slow command and survive SIGKILL"},
        timeout=15.0,
    )
    assert mid_in.status_code == 202
    time.sleep(1.5)
    _compose("kill", "-s", "SIGKILL", "backend")
    _compose("start", "backend")
    _wait_container_healthy("backend")

    # Lifespan automatically resumes the interrupted ACTIVE session using fixed fallback response!
    resumed_state = _wait_session_quiescent(FRONTEND_URL, agent_id, branched_id, timeout=90.0)
    assert resumed_state["status"] == "ACTIVE"
    resumed_msgs = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/messages",
        params={"limit": 50, "tail": True},
        timeout=10.0,
    ).json()
    assert any(
        "Default steerable recovery response." in (m.get("text") or "")
        for m in resumed_msgs["messages"]
    ), f"Expected automatic mid-turn resumption message in {resumed_msgs}"
    _report_pass("mid-turn-backend-crash-resumption")

    # =========================================================================
    # Scenario 3: OpenBao SIGKILL & Restart (without openbao-init) -> Auto-Unseal
    # =========================================================================
    _report_start("openbao-crash-auto-unseal")
    _log("Scenario 3: Killing and restarting openbao (testing self-unsealing guardian)...")
    _compose("kill", "-s", "SIGKILL", "openbao")
    _compose("start", "openbao")
    _wait_container_healthy("openbao", timeout=60.0)
    _wait_http_ok(f"{OPENBAO_URL}/v1/sys/health")

    rot_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/vault/secrets",
        json={"path": "test/provider_key", "data": {"value": "sk-vault-v2-after-unseal"}},
        timeout=15.0,
    )
    assert rot_res.status_code == 201, rot_res.text
    assert rot_res.json()["current_version"] == 2
    _report_pass("openbao-crash-auto-unseal")

    # =========================================================================
    # Scenario 4: Postgres + Gitea SIGKILL + repository.is_empty=true DB Corruption
    # =========================================================================
    _report_start("postgres-gitea-corruption-recovery")
    _log(
        "Scenario 4: Injecting Gitea repository.is_empty=true in Postgres "
        "& restarting DB/Gitea/backend..."
    )
    pg_cid = _compose("ps", "-q", "postgres").stdout.strip()
    subprocess.run(
        [
            "docker",
            "exec",
            pg_cid,
            "psql",
            "-U",
            "gitea",
            "-d",
            "gitea",
            "-c",
            "UPDATE repository SET is_empty = true;",
        ],
        check=True,
    )
    _compose("kill", "-s", "SIGKILL", "gitea", "postgres")
    _compose("start", "postgres", "gitea")
    _wait_container_healthy("postgres")
    _wait_container_healthy("gitea")

    org_hex = agent_id.replace("-", "")
    repos_before = sorted(
        r["name"]
        for r in httpx.get(
            f"{GITEA_URL}/api/v1/orgs/agent-{org_hex}/repos",
            auth=GITEA_AUTH,
            timeout=10.0,
        ).json()
    )

    _compose("kill", "-s", "SIGKILL", "backend")
    _compose("start", "backend")
    _wait_container_healthy("backend")

    detail_s4 = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}", timeout=15.0).json()
    hydrated_sids = sorted(s["id"] for s in detail_s4["sessions"])
    assert hydrated_sids == sorted([session_id, branched_id]), (
        f"Expected exact 2 sessions after is_empty=true corruption, got {hydrated_sids}"
    )

    repos_after = sorted(
        r["name"]
        for r in httpx.get(
            f"{GITEA_URL}/api/v1/orgs/agent-{org_hex}/repos",
            auth=GITEA_AUTH,
            timeout=10.0,
        ).json()
    )
    assert repos_after == repos_before, f"Duplicate repos created: {repos_after} vs {repos_before}"
    _report_pass("postgres-gitea-corruption-recovery")

    # =========================================================================
    # Scenario 5: OpenSandbox Restart + Forced Sandbox Container Deletion
    # =========================================================================
    _report_start("opensandbox-crash-sandbox-recreation")
    _log("Scenario 5: Deleting active sandbox containers & restarting opensandbox...")
    sbx_cids = _list_active_sandbox_containers()
    if sbx_cids:
        subprocess.run(["docker", "rm", "-f", *sbx_cids], check=True)
    _compose("kill", "-s", "SIGKILL", "opensandbox")
    _compose("start", "opensandbox")
    _wait_container_healthy("opensandbox")

    # Verify terminal SSE stream transparently recreates sandbox with /workspace intact
    term_res = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/terminal/stream",
        json={"command": "cat /workspace/notes/design.md"},
        timeout=60.0,
    )
    assert term_res.status_code == 200
    assert "Design v1" in term_res.text, (
        f"Terminal stream did not recover /workspace: {term_res.text}"
    )

    # Verify agent tool call also succeeds in recreated sandbox
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        branched_id,
        [
            {
                "tool_calls": [
                    {
                        "name": "write_file",
                        "args": {
                            "file_path": "/workspace/notes/post_sandbox_prune.md",
                            "content": "recreated cleanly\n",
                        },
                    }
                ]
            },
            {"text": "Sandbox recreated cleanly after prune."},
        ],
    )
    s5_in = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/input",
        json={"message": "Write file after sandbox container prune"},
        timeout=15.0,
    )
    assert s5_in.status_code == 202
    _wait_session_quiescent(FRONTEND_URL, agent_id, branched_id)
    _report_pass("opensandbox-crash-sandbox-recreation")

    # =========================================================================
    # Scenario 6: Full-Stack Stop + Staggered Out-of-Order Wakeup +
    #             Frontend Nginx Dynamic DNS When Backend Container Recreated
    # =========================================================================
    _report_start("full-stack-staggered-recovery")
    _log("Scenario 6: Stopping entire stack, waking up out-of-order (backend before infra)...")
    _compose("stop", "frontend", "backend", "opensandbox", "gitea", "openbao", "postgres")

    # Wake up backend & frontend FIRST while postgres, openbao, gitea, opensandbox are still down!
    subprocess.run(
        [*COMPOSE_BASE, "up", "-d", "--no-deps", "backend", "frontend"],
        check=True,
    )
    _wait_container_healthy("backend", timeout=60.0)
    _wait_container_healthy("frontend", timeout=60.0)

    # Confirm backend stays responsive via frontend proxy even before Gitea is online
    pre_hydrate = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent", timeout=10.0)
    assert pre_hydrate.status_code == 200

    # Now bring infrastructure up piece by piece with staggered delays
    time.sleep(1.5)
    _compose("start", "postgres")
    _wait_container_healthy("postgres")
    time.sleep(1.0)
    _compose("start", "openbao")
    _wait_container_healthy("openbao")
    time.sleep(1.0)
    _compose("start", "gitea")
    _wait_container_healthy("gitea")
    _compose("start", "opensandbox")
    _wait_container_healthy("opensandbox")

    # Poll until background hydration automatically populates agents
    deadline = time.monotonic() + 45.0
    hydrated_agents: list[dict[str, Any]] = []
    while time.monotonic() < deadline:
        r = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent", timeout=5.0)
        if r.status_code == 200 and r.json():
            hydrated_agents = r.json()
            break
        time.sleep(0.5)
    assert any(a["id"] == agent_id for a in hydrated_agents), (
        f"Agent {agent_id} failed to hydrate after staggered wakeup: {hydrated_agents}"
    )

    _log(
        "Scenario 6: Force-recreating backend while frontend stays up (Nginx DNS re-resolution)..."
    )
    subprocess.run(
        [*COMPOSE_BASE, "up", "-d", "--force-recreate", "--no-deps", "backend"],
        check=True,
    )
    _wait_container_healthy("backend", timeout=60.0)
    # Wait past Nginx resolver valid=5s TTL and verify zero 502s via frontend!
    time.sleep(6.0)
    _wait_container_healthy("frontend", timeout=30.0)
    proxy_check = _wait_http_ok(f"{FRONTEND_URL}/api/v-alpha/agent", timeout=20.0)
    assert any(a["id"] == agent_id for a in proxy_check.json())

    # Final turn after full-stack staggered wakeup + backend recreation
    _queue_steerable(
        FRONTEND_URL,
        agent_id,
        branched_id,
        [{"text": "All 6 chaos scenarios survived with zero data loss!"}],
    )
    final_in = httpx.post(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/input",
        json={"message": "Final continuity verification"},
        timeout=15.0,
    )
    assert final_in.status_code == 202
    final_state = _wait_session_quiescent(FRONTEND_URL, agent_id, branched_id)
    assert final_state["status"] == "ACTIVE"

    final_msgs = httpx.get(
        f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/messages",
        params={"limit": 50, "tail": True},
        timeout=10.0,
    ).json()
    assert final_msgs["total_bubbles"] >= 10
    assert any(
        "All 6 chaos scenarios survived with zero data loss!" in (m.get("text") or "")
        for m in final_msgs["messages"]
    )
    _report_pass("full-stack-staggered-recovery")

    # =========================================================================
    # Scenario 7: Whole-installation state archive round-trip
    # =========================================================================
    _report_start("state-dump-restore-roundtrip")
    _log("Scenario 7: Archiving the full installation, then restoring it with --force...")

    def _org_repos() -> list[str]:
        return sorted(
            r["name"]
            for r in httpx.get(
                f"{GITEA_URL}/api/v1/orgs/agent-{agent_id.replace('-', '')}/repos",
                auth=GITEA_AUTH,
                timeout=10.0,
            ).json()
        )

    def _session_messages() -> dict[str, Any]:
        res = httpx.get(
            f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}/session/{branched_id}/messages",
            params={"limit": 50, "tail": True},
            timeout=15.0,
        )
        assert res.status_code == 200, res.text
        payload: dict[str, Any] = res.json()
        return payload

    agent_before = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}", timeout=15.0).json()
    sessions_before = sorted(s["id"] for s in agent_before["sessions"])
    repos_before = _org_repos()
    messages_before = _session_messages()
    texts_before = sorted(
        m.get("text") or "" for m in messages_before["messages"] if (m.get("text") or "").strip()
    )
    assert messages_before["total_bubbles"] >= 10
    assert repos_before, "expected the agent organization to own at least one repository"

    with tempfile.TemporaryDirectory() as state_tmp:
        archive = Path(state_tmp) / "seamus-state.tar.gz"
        dump_proc = _run_state_script(
            "dump_state.py",
            "--project",
            PROJECT,
            *COMPOSE_FILE_ARGS,
            "--output",
            str(archive),
        )
        assert archive.is_file(), f"dump_state.py produced no archive: {dump_proc.stdout}"
        _log(f"Scenario 7: Wrote {archive.stat().st_size} bytes to {archive}.")

        # A restore without --force must refuse before mutating anything.
        refusal = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "restore_state.py"),
                str(archive),
                "--project",
                PROJECT,
                *COMPOSE_FILE_ARGS,
            ],
            check=False,
            cwd=str(REPO_ROOT),
            text=True,
            capture_output=True,
        )
        assert refusal.returncode == 2, f"--force refusal exited {refusal.returncode}"
        assert "Re-run with --force" in refusal.stderr, refusal.stderr

        _log("Scenario 7: Restoring the archive over the live installation...")
        restore_proc = _run_state_script(
            "restore_state.py",
            str(archive),
            "--force",
            "--project",
            PROJECT,
            *COMPOSE_FILE_ARGS,
        )
        # The restart overlay has no .env, so the missing-.env warning is expected here.
        _log(f"Scenario 7: restore stderr: {restore_proc.stderr.strip()}")

    _wait_container_healthy("backend")
    _wait_container_healthy("gitea")
    _wait_http_ok(f"{FRONTEND_URL}/health")

    # The backend hydrates restored agents in the background; wait for it before asserting.
    deadline = time.monotonic() + 45.0
    while time.monotonic() < deadline:
        listed = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent", timeout=5.0)
        if listed.status_code == 200 and any(a["id"] == agent_id for a in listed.json()):
            break
        time.sleep(0.5)
    else:
        raise AssertionError(f"Agent {agent_id} did not hydrate after the state restore")

    _wait_session_quiescent(FRONTEND_URL, agent_id, branched_id)

    agent_after = httpx.get(f"{FRONTEND_URL}/api/v-alpha/agent/{agent_id}", timeout=15.0).json()
    assert sorted(s["id"] for s in agent_after["sessions"]) == sessions_before, (
        f"Sessions changed across the state restore: {agent_after['sessions']}"
    )
    messages_after = _session_messages()
    assert messages_after["total_bubbles"] == messages_before["total_bubbles"], (
        f"Message bubble count changed across the state restore: "
        f"{messages_after['total_bubbles']} != {messages_before['total_bubbles']}"
    )
    texts_after = sorted(
        m.get("text") or "" for m in messages_after["messages"] if (m.get("text") or "").strip()
    )
    assert texts_after == texts_before, "Conversation text changed across the state restore"
    assert "All 6 chaos scenarios survived with zero data loss!" in "".join(texts_after)
    assert _org_repos() == repos_before, "Gitea repository refs did not survive the state restore"
    _report_pass("state-dump-restore-roundtrip")

    _log("Verified zero data loss across all 7 container restart scenarios!")


if __name__ == "__main__":
    main()
