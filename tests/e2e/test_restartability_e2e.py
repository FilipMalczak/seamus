"""End-to-end tests for process restart hydration, out-of-credits branching, and turn resumption."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import httpx
import pytest

from seamus.config.models import SteerableEmptyQueueStrategy
from seamus.domain.entities import AgentStatus, SessionStatus
from seamus.harness.runner import get_runner_registry, reset_runner_registry
from seamus.harness.steerable import (
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    get_steerable_registry,
)
from seamus.harness.store import get_harness_store, reset_harness_store
from seamus.persistence import resolve_checkpoint_messages
from seamus.persistence.workspace import get_workspace_manager, reset_workspace_manager
from seamus.server.app import create_app


async def _drain(runner: Any, *, timeout: float = 45.0) -> None:
    """Await any active background task on runner."""
    for _ in range(20):
        task = runner._active_task
        if task is not None and not task.done():
            await asyncio.wait_for(asyncio.shield(task), timeout=timeout)
            return
        await asyncio.sleep(0.02)


@pytest.mark.gitea
@pytest.mark.asyncio
async def test_e2e_gitea_restart_hydration_and_branching_after_out_of_cash(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    gitea_enabled: None,
) -> None:
    """Full multi-turn session hits 402/429 error, survives restart, and branches cleanly."""
    ctx = make_session("petrel-restart-e2e", mode="chat")
    agent_id = ctx["agent_id"]
    session_id = ctx["session_id"]
    session_obj = resolve_session(session_id)
    session_obj.config.daemons.autocontinue.enabled = False
    expected_session_ids = sorted(str(sid) for sid in ctx["agent"].sessions)

    # Turn 1: reasoning + write_file tool call + assistant summary
    queue_agent_turn(
        session_id,
        reasoning="Drafting report 1 in workspace notes.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={
                    "file_path": "/workspace/notes/01-architecture.md",
                    "content": "# Architecture Report\nVerified.\n",
                },
            )
        ],
    )
    queue_agent_turn(
        session_id,
        reasoning="File written cleanly.",
        text="Completed report 01-architecture.md.",
    )

    resp1 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Write architecture report"},
    )
    assert resp1.status_code == 202
    session_obj = resolve_session(session_id)
    await _drain(get_runner_registry().get_runner(session_obj))

    # Turn 2: second deliverable + assistant reply
    queue_agent_turn(
        session_id,
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={
                    "file_path": "/workspace/notes/02-resilience.md",
                    "content": "# Resilience Report\nAtomic.\n",
                },
            )
        ],
    )
    queue_agent_turn(session_id, text="Completed report 02-resilience.md.")

    resp2 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Write resilience report"},
    )
    assert resp2.status_code == 202
    await _drain(get_runner_registry().get_runner(session_obj))

    # Turn 3: simulate running out of OpenRouter credits!
    inst = get_steerable_registry().get_or_create(agent_instance_id(session_id), "agent")
    inst.push(SteerableResponse.for_error("out_of_cash"))

    resp3 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Continue with phase 3"},
    )
    assert resp3.status_code == 202
    failed_user_msg_id = resp3.json()["message_id"]
    await _drain(get_runner_registry().get_runner(session_obj))
    assert session_obj.status == SessionStatus.FAILED

    # Also truncate SQL thread_events to the first 3 events to prove checkpoint self-healing!
    from seamus.persistence.db.repository import SqlPersistenceRepository

    thread_obj = session_obj.get_open_thread()
    sql_repo = SqlPersistenceRepository()
    existing_rows = await sql_repo.get_thread_events(thread_obj.id)
    truncated_rows = [
        (r["seq"], r["event_type"], r["payload_json"], r["git_commit_sha"], r["checkpoint_id"])
        for r in existing_rows[:3]
    ]
    async with sql_repo.db.transaction() as conn:
        await sql_repo.replace_thread_events(conn, thread_id=thread_obj.id, events=truncated_rows)

    # Simulate abrupt backend container restart: wipe all in-memory registries
    reset_runner_registry()
    reset_workspace_manager(None)
    reset_harness_store(None)

    restarted_app = create_app()
    transport = httpx.ASGITransport(app=restarted_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client2:
        # 1. Verify hydrated agent has the exact pre-restart sessions (zero phantom sessions!)
        agents_res = await client2.get("/api/v-alpha/agent")
        assert agents_res.status_code == 200
        agent_detail = await client2.get(f"/api/v-alpha/agent/{agent_id}")
        assert agent_detail.status_code == 200
        sessions_list = agent_detail.json()["sessions"]
        assert sorted(s["id"] for s in sessions_list) == expected_session_ids
        hydrated_target = next(s for s in sessions_list if s["id"] == session_id)
        assert hydrated_target["status"] == "FAILED"

        # 2. Verify full bubble history was reconstructed from checkpoints.json!
        msgs_res = await client2.get(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/messages",
            params={"limit": 50, "tail": True},
        )
        assert msgs_res.status_code == 200
        msgs_body = msgs_res.json()
        assert msgs_body["total_bubbles"] >= 6
        all_texts = [m.get("text", "") for m in msgs_body["messages"]]
        assert any("Completed report 01-architecture.md." in t for t in all_texts)
        assert any("Completed report 02-resilience.md." in t for t in all_texts)

        # Locate the Turn 2 assistant message ID and Turn 2 tool call ID for branching
        turn2_bot_msg = next(
            m
            for m in msgs_body["messages"]
            if "Completed report 02-resilience.md." in (m.get("text") or "")
        )
        turn2_tool_id = next(
            tc["id"]
            for m in msgs_body["messages"]
            for tc in (m.get("toolCalls") or [])
            if "02-resilience.md" in json.dumps(tc.get("args") or {})
        )

        # 3. Branch AFTER Turn 2 bot message (right before the failed Turn 3!) -> AWAITING_USER
        branch_idle_res = await client2.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
            json={"target_id": turn2_bot_msg["id"], "position": "after"},
        )
        assert branch_idle_res.status_code == 201
        branched_idle_id = branch_idle_res.json()["id"]

        # Verify steerable route works immediately after restart and checkpoint memory is intact
        steer_list = await client2.get(
            f"/api/v-alpha/agent/{agent_id}/session/{branched_idle_id}/steerable"
        )
        assert steer_list.status_code == 200
        assert len(steer_list.json()) >= 1

        hydrated_store = get_harness_store()
        hydrated_agent = hydrated_store.resolve_agent(agent_id)
        branched_idle_session = hydrated_agent.sessions[
            next(k for k in hydrated_agent.sessions if str(k) == branched_idle_id)
        ]
        idle_runner = get_runner_registry().get_runner(branched_idle_session, agent=hydrated_agent)
        idle_thread = branched_idle_session.get_open_thread()
        assert idle_runner.checkpointer is not None
        rewound_msgs = resolve_checkpoint_messages(idle_runner.checkpointer, idle_thread.id.hex)
        # Must include Turn 1 & Turn 2 messages and exclude the failed Turn 3 prompt!
        assert any(
            "Completed report 02-resilience.md." in str(getattr(m, "content", ""))
            for m in rewound_msgs
        )
        assert not any(
            "Continue with phase 3" in str(getattr(m, "content", "")) for m in rewound_msgs
        )
        # Deliverables from parent session are preserved in the branched workspace
        idle_data_dir = get_workspace_manager().get_session_data_dir(
            hydrated_agent.id, branched_idle_session.id
        )
        assert (idle_data_dir / "notes" / "01-architecture.md").is_file()
        assert (idle_data_dir / "notes" / "02-resilience.md").is_file()

        # Continue conversation in the branched session with full prior context!
        queue_agent_turn(branched_idle_id, text="Phase 3 succeeded after credit top-up!")
        cont_res = await client2.post(
            f"/api/v-alpha/agent/{agent_id}/session/{branched_idle_id}/input",
            json={"message": "Now run phase 3 with fresh credits"},
        )
        assert cont_res.status_code == 202
        await _drain(idle_runner)
        assert idle_thread.status == AgentStatus.AWAITING_USER

        # 4. Branch AFTER the failed user message (retry Turn 3 directly!)
        # Use REPEAT fallback strategy so auto-resumed turn succeeds immediately on creation
        hydrated_parent = hydrated_agent.sessions[session_obj.id]
        assert hydrated_parent.config.inference.steerable is not None
        hydrated_parent.config.inference.steerable.empty_queue_strategy = (
            SteerableEmptyQueueStrategy.REPEAT
        )
        hydrated_parent.config.inference.steerable.default_response = "Retried turn succeeded!"
        branch_retry_res = await client2.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
            json={"target_id": failed_user_msg_id, "position": "after"},
        )
        assert branch_retry_res.status_code == 201
        branched_retry_id = branch_retry_res.json()["id"]
        branched_retry_sess = hydrated_agent.sessions[
            next(k for k in hydrated_agent.sessions if str(k) == branched_retry_id)
        ]
        retry_runner = get_runner_registry().get_runner(branched_retry_sess, agent=hydrated_agent)
        await _drain(retry_runner)
        assert branched_retry_sess.get_open_thread().status == AgentStatus.AWAITING_USER

        # 5. Branch BEFORE Turn 2 tool call -> re-executes write_file and resumes model cleanly!
        branch_tool_res = await client2.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
            json={"target_id": turn2_tool_id, "position": "before"},
        )
        assert branch_tool_res.status_code == 201
        branched_tool_id = branch_tool_res.json()["id"]
        branched_tool_sess = hydrated_agent.sessions[
            next(k for k in hydrated_agent.sessions if str(k) == branched_tool_id)
        ]
        tool_runner = get_runner_registry().get_runner(branched_tool_sess, agent=hydrated_agent)
        await _drain(tool_runner)
        assert branched_tool_sess.get_open_thread().status == AgentStatus.AWAITING_USER


@pytest.mark.gitea
@pytest.mark.asyncio
async def test_e2e_interrupted_mid_turn_session_auto_resumes_on_startup(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    gitea_enabled: None,
) -> None:
    """An ACTIVE session interrupted mid-turn automatically resumes on backend startup."""
    ctx = make_session("mid-turn-crash-agent", mode="chat")
    agent_id = ctx["agent_id"]
    session_id = ctx["session_id"]
    session_obj = resolve_session(session_id)
    thread_obj = session_obj.get_open_thread()

    # Simulate crash right after dispatch_user_input persisted events & AWAITING_LLM status to SQL
    from seamus.persistence.db.repository import SqlPersistenceRepository
    from seamus.persistence.events import serialize_event_for_storage

    thread_obj.status = AgentStatus.AWAITING_LLM
    thread_obj.events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "u-crash-1", "role": "user"},
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "u-crash-1",
            "delta": "Create /workspace/recovered_after_crash.txt",
        },
        {"type": "TEXT_MESSAGE_END", "message_id": "u-crash-1"},
    ]
    sql_repo = SqlPersistenceRepository()
    sql_rows = []
    for idx, ev in enumerate(thread_obj.events):
        ev_type, payload = serialize_event_for_storage(ev)
        sql_rows.append((idx, ev_type, payload, None, None))
    async with sql_repo.db.transaction() as conn:
        await sql_repo.update_thread_status(conn, thread_id=thread_obj.id, status="AWAITING_LLM")
        await sql_repo.replace_thread_events(conn, thread_id=thread_obj.id, events=sql_rows)

    # Wipe all in-memory state to simulate container restart
    reset_runner_registry()
    reset_workspace_manager(None)
    reset_harness_store(None)

    # Pre-queue steerable responses for the resumed turn
    queue_agent_turn(
        session_id,
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={
                    "file_path": "/workspace/recovered_after_crash.txt",
                    "content": "survived container restart\n",
                },
            )
        ],
    )
    queue_agent_turn(session_id, text="Finished writing recovered_after_crash.txt after restart.")

    hydrated_store = get_harness_store()
    resumed_count = await hydrated_store.resume_interrupted_sessions()
    assert resumed_count >= 1

    hydrated_agent = hydrated_store.resolve_agent(agent_id)
    hydrated_session = hydrated_agent.sessions[session_obj.id]
    runner = get_runner_registry().get_runner(hydrated_session, agent=hydrated_agent)
    await _drain(runner)

    hydrated_thread = hydrated_session.get_open_thread()
    assert hydrated_thread.status == AgentStatus.AWAITING_USER
    data_dir = get_workspace_manager().get_session_data_dir(hydrated_agent.id, hydrated_session.id)
    assert (data_dir / "recovered_after_crash.txt").read_text(
        encoding="utf-8"
    ) == "survived container restart\n"


@pytest.mark.asyncio
async def test_e2e_in_memory_branch_rewind_prunes_post_slice_turns(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """Branching after Turn 1 prunes Turn 2 from child checkpoints even without Gitea."""
    ctx = make_session("in-mem-rewind", mode="chat")
    agent_id = ctx["agent_id"]
    session_id = ctx["session_id"]
    session_obj = resolve_session(session_id)

    queue_agent_turn(session_id, text="Turn 1 canonical reply.")
    await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "First prompt"},
    )
    await _drain(get_runner_registry().get_runner(session_obj))

    queue_agent_turn(session_id, text="Turn 2 divergent reply that must be pruned.")
    await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Second prompt"},
    )
    await _drain(get_runner_registry().get_runner(session_obj))

    msgs_res = await client.get(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/messages",
        params={"limit": 50, "tail": True},
    )
    t1_bot = next(
        m for m in msgs_res.json()["messages"] if "Turn 1 canonical reply." in (m.get("text") or "")
    )

    branch_res = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
        json={"target_id": t1_bot["id"], "position": "after"},
    )
    assert branch_res.status_code == 201
    child_id = branch_res.json()["id"]
    child_session = resolve_session(child_id)
    child_runner = get_runner_registry().get_runner(child_session)
    child_thread = child_session.get_open_thread()
    assert child_runner.checkpointer is not None

    child_msgs = resolve_checkpoint_messages(child_runner.checkpointer, child_thread.id.hex)
    contents = [str(getattr(m, "content", "")) for m in child_msgs]
    assert any("Turn 1 canonical reply." in c for c in contents)
    assert not any("Turn 2 divergent reply" in c for c in contents)
