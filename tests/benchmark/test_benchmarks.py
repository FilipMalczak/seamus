"""Core happy-path benchmark scenarios measuring Seamus system overhead.

These tests use the ``steerable`` inference provider and ``StubSandboxBackend``
so measurements reflect Seamus's own routing, store, SQL/WAL, Git/Gitea, and
streaming overhead rather than LLM inference or container startup latency.
"""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from seamus.config.models import OperationalMode
from seamus.harness.runner import reset_runner_registry
from seamus.harness.steerable import SteerableToolCall
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.workspace import get_workspace_manager, reset_workspace_manager
from seamus.server.app import create_app
from tests.benchmark.conftest import BenchmarkCollector


@pytest.mark.asyncio
async def test_bench_01_cold_startup_and_hydration(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 1: Cold startup and store hydration against populated state."""
    for idx in range(2):
        ctx = make_bench_session(f"hydrate-agent-{idx}")
        for turn in range(2):
            queue_turn(ctx["session_id"], text=f"Hydration turn {turn}")
            await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], f"hi {turn}")

    reset_runner_registry()
    reset_harness_store(None)
    reset_workspace_manager(None)

    with benchmark_collector.measure("01_cold_startup_and_hydration"):
        fresh_store = HarnessStore()
        reset_harness_store(fresh_store)
        fresh_store.hydrate_from_gitea()
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/v-alpha/tree")
            assert res.status_code == 200


@pytest.mark.asyncio
async def test_bench_02_agent_session_create_and_tree(
    bench_client: httpx.AsyncClient,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 2: Create agent (with default session/thread) and fetch tree."""
    with benchmark_collector.measure("02_agent_session_create_and_tree"):
        create_res = await bench_client.post(
            "/api/v-alpha/agents",
            json={"name": "bench-created-agent"},
        )
        assert create_res.status_code == 201
        tree_res = await bench_client.get("/api/v-alpha/tree")
        assert tree_res.status_code == 200


@pytest.mark.asyncio
async def test_bench_03_single_turn_chat(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 3: Single-turn chat without tool calls + SSE replay."""
    ctx = make_bench_session("single-turn")
    queue_turn(ctx["session_id"], reasoning="Thinking.", text="Done.")

    with benchmark_collector.measure("03_single_turn_chat"):
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], "Hello")
        stream_res = await bench_client.get(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/stream",
            params={"follow": "false", "replay": "true"},
        )
        assert stream_res.status_code == 200


@pytest.mark.asyncio
async def test_bench_04_multi_step_tool_call_turn(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 4: Turn with multiple sequential tool calls in StubSandboxBackend."""
    ctx = make_bench_session("tool-turn")
    queue_turn(
        ctx["session_id"],
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/hello.txt", "content": "hello"},
            )
        ],
    )
    queue_turn(
        ctx["session_id"],
        tool_calls=[
            SteerableToolCall(
                name="read_file",
                args={"file_path": "/workspace/hello.txt"},
            )
        ],
    )
    queue_turn(ctx["session_id"], text="All tool steps complete.")

    with benchmark_collector.measure("04_multi_step_tool_call_turn"):
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], "Write and read a file")


@pytest.mark.asyncio
async def test_bench_05_plan_mode_and_switch_to_chat(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 5: Single turn in plan mode, switch to chat mode, and follow-up turn."""
    ctx = make_bench_session("mode-switch", mode=OperationalMode.PLAN)
    queue_turn(ctx["session_id"], text="Initial plan.")
    queue_turn(ctx["session_id"], text="Executing in chat mode.")

    with benchmark_collector.measure("05_plan_mode_and_switch_to_chat"):
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], "Draft a plan")
        mode_res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/mode",
            json={"mode": "chat"},
        )
        assert mode_res.status_code == 200
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], "Proceed")


@pytest.mark.asyncio
async def test_bench_06_plan_discussion_and_switch_to_chat(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 6: Multi-turn plan discussion, mode switch to chat, and follow-up turns."""
    ctx = make_bench_session("plan-discuss-switch", mode=OperationalMode.PLAN)
    for i in range(4):
        queue_turn(ctx["session_id"], text=f"Plan discussion reply {i}")
    for i in range(3):
        queue_turn(ctx["session_id"], text=f"Chat continuation reply {i}")

    with benchmark_collector.measure("06_plan_discussion_and_switch_to_chat"):
        for i in range(4):
            await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], f"Plan question {i}")
        mode_res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/mode",
            json={"mode": "chat"},
        )
        assert mode_res.status_code == 200
        for i in range(3):
            await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], f"Chat follow-up {i}")


@pytest.mark.asyncio
async def test_bench_07_multi_turn_and_paginated_messages(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 7: Paginated message retrieval on a multi-turn session."""
    ctx = make_bench_session("paginated-messages")
    for i in range(6):
        queue_turn(ctx["session_id"], text=f"Turn {i} response")
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], f"Turn {i}")

    with benchmark_collector.measure("07_multi_turn_and_paginated_messages"):
        page1 = await bench_client.get(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
            params={"limit": 50},
        )
        assert page1.status_code == 200
        page2 = await bench_client.get(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
            params={"limit": 5},
        )
        assert page2.status_code == 200


@pytest.mark.asyncio
async def test_bench_08_session_branch_and_thread_lifecycle(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 8: Branch a session from a message, run a turn, and accept thread."""
    ctx = make_bench_session("branch-lifecycle")
    queue_turn(ctx["session_id"], text="Base turn response.")
    await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], "Base turn")

    msgs_res = await bench_client.get(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
        params={"limit": 50},
    )
    assert msgs_res.status_code == 200
    items = msgs_res.json()["messages"]
    target_id = items[-1]["id"]

    with benchmark_collector.measure("08_session_branch_and_thread_lifecycle"):
        branch_res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
            json={"target_id": target_id, "position": "after", "name": "branched-bench"},
        )
        assert branch_res.status_code == 201
        branched = branch_res.json()
        branched_id = branched["id"]
        open_thread = next(t for t in branched["threads"] if t["is_open"])

        queue_turn(branched_id, text="Branched turn response.")
        await run_turn(bench_client, ctx["agent_id"], branched_id, "Continue on branch")

        accept_res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{branched_id}/thread/{open_thread['id']}/accept",
        )
        assert accept_res.status_code == 200


@pytest.mark.asyncio
async def test_bench_09_working_copy_diff_retrieval(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 9: Retrieve working copy diff after workspace file modifications."""
    ctx = make_bench_session("diff-retrieval")
    ws_mgr = get_workspace_manager()
    ws_path = ws_mgr.get_session_workspace_path(ctx["agent"].id, ctx["session"].id)
    ws_path.mkdir(parents=True, exist_ok=True)
    (ws_path / "bench_change.txt").write_text("benchmark diff line\n", encoding="utf-8")

    with benchmark_collector.measure("09_working_copy_diff_retrieval"):
        diff_res = await bench_client.get(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/diff",
        )
        assert diff_res.status_code == 200


@pytest.mark.asyncio
async def test_bench_10_ui_polling_read_burst(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    queue_turn: Any,
    run_turn: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 10: Simulate UI polling burst across tree, messages, and diff."""
    ctx = make_bench_session("polling-burst")
    for i in range(2):
        queue_turn(ctx["session_id"], text=f"Burst setup {i}")
        await run_turn(bench_client, ctx["agent_id"], ctx["session_id"], f"Setup {i}")

    with benchmark_collector.measure("10_ui_polling_read_burst"):
        for _ in range(5):
            r_tree = await bench_client.get("/api/v-alpha/tree")
            r_msgs = await bench_client.get(
                f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages",
                params={"limit": 50},
            )
            r_diff = await bench_client.get(
                f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/diff",
            )
            assert r_tree.status_code == 200
            assert r_msgs.status_code == 200
            assert r_diff.status_code == 200


@pytest.mark.asyncio
async def test_bench_11_config_update_and_archive_lifecycle(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 11: Update agent/session config and archive session & agent."""
    ctx = make_bench_session("config-archive")
    agent_cfg = ctx["agent"].config.model_dump(mode="json")
    session_cfg = ctx["session"].config.model_dump(mode="json")

    with benchmark_collector.measure("11_config_update_and_archive_lifecycle"):
        r1 = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}",
            json={"name": "renamed-bench-agent", "config": agent_cfg},
        )
        assert r1.status_code == 200
        r2 = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}",
            json={"name": "renamed-bench-session", "config": session_cfg},
        )
        assert r2.status_code == 200
        r3 = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/archive",
        )
        assert r3.status_code == 204
        r4 = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/archive",
        )
        assert r4.status_code == 204


@pytest.mark.asyncio
@pytest.mark.parametrize("bubble_count", [10, 50, 200])
async def test_bench_12_branch_off_different_bubbles_and_lengths(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
    bubble_count: int,
) -> None:
    """Scenario 12: Branching latency across bubble types and conversation lengths."""
    ctx = make_bench_session(f"branch-len-{bubble_count}")
    session = ctx["session"]
    thread = session.get_open_thread()

    last_user_id = "u-0"
    last_reason_id = "r-0"
    last_tool_id = "tc-0"
    last_text_id = "t-0"
    for idx in range(bubble_count):
        uid = f"u-{idx}"
        rid = f"r-{idx}"
        tcid = f"tc-{idx}"
        tid = f"t-{idx}"
        last_user_id, last_reason_id, last_tool_id, last_text_id = uid, rid, tcid, tid
        thread.append_event({"type": "USER_MESSAGE", "id": uid, "content": f"Prompt {idx}"})
        thread.append_event({"type": "RUN_STARTED"})
        thread.append_event({"type": "REASONING_START", "message_id": rid})
        thread.append_event(
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": rid, "delta": f"Thinking {idx}"}
        )
        thread.append_event({"type": "REASONING_END", "message_id": rid})
        thread.append_event(
            {"type": "TOOL_CALL_START", "tool_call_id": tcid, "tool_call_name": "echo"}
        )
        thread.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": tcid, "content": "ok"})
        thread.append_event({"type": "TEXT_MESSAGE_START", "message_id": tid, "role": "assistant"})
        thread.append_event(
            {"type": "TEXT_MESSAGE_CONTENT", "message_id": tid, "delta": f"Answer {idx}"}
        )
        thread.append_event({"type": "TEXT_MESSAGE_END", "message_id": tid})
        thread.append_event({"type": "RUN_FINISHED"})

    for item_type, target_id, pos in [
        ("user_message", last_user_id, "before"),
        ("bot_thinking", last_reason_id, "after"),
        ("tool_call", last_tool_id, "after"),
        ("bot_message", last_text_id, "after"),
    ]:
        with benchmark_collector.measure(f"12_branch_{item_type}_len_{bubble_count}"):
            res = await bench_client.post(
                f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
                json={"target_id": target_id, "position": pos, "item_type": item_type},
            )
            assert res.status_code == 201


def _populate_synthetic_turns(thread: Any, count: int, prefix: str = "") -> str:
    """Populate synthetic user/reasoning/tool/assistant turns; return last assistant text ID."""
    last_text_id = f"{prefix}t-0"
    for idx in range(count):
        uid = f"{prefix}u-{idx}"
        rid = f"{prefix}r-{idx}"
        tcid = f"{prefix}tc-{idx}"
        tid = f"{prefix}t-{idx}"
        last_text_id = tid
        thread.append_event({"type": "USER_MESSAGE", "id": uid, "content": f"Prompt {idx}"})
        thread.append_event({"type": "RUN_STARTED"})
        thread.append_event({"type": "REASONING_START", "message_id": rid})
        thread.append_event(
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": rid, "delta": f"Thought {idx}"}
        )
        thread.append_event({"type": "REASONING_END", "message_id": rid})
        thread.append_event(
            {"type": "TOOL_CALL_START", "tool_call_id": tcid, "tool_call_name": "echo"}
        )
        thread.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": tcid, "content": "ok"})
        thread.append_event({"type": "TEXT_MESSAGE_START", "message_id": tid, "role": "assistant"})
        thread.append_event(
            {"type": "TEXT_MESSAGE_CONTENT", "message_id": tid, "delta": f"Answer {idx}"}
        )
        thread.append_event({"type": "TEXT_MESSAGE_END", "message_id": tid})
        thread.append_event({"type": "RUN_FINISHED"})
    return last_text_id


@pytest.mark.asyncio
async def test_bench_13_attempt_fork_and_monotonic_rewind(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 13: Measure in-session Attempt fork + monotonic rewind latency."""
    ctx = make_bench_session("attempt-fork")
    session = ctx["session"]
    thread = session.get_open_thread()
    last_text_id = _populate_synthetic_turns(thread, 10)

    with benchmark_collector.measure("13_attempt_fork_and_monotonic_rewind"):
        res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/attempts/retry",
            json={"target_id": last_text_id, "position": "after", "reason": "Bench retry"},
        )
        assert res.status_code == 201
        att2 = res.json()
        assert att2["index"] == 2
        msg_res = await bench_client.get(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/messages"
        )
        assert msg_res.status_code == 200
        assert msg_res.json()["attempt_index"] == 2


@pytest.mark.asyncio
async def test_bench_14a_cold_restart_multi_attempt_sql_hydration(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 14a: Cold restart SQL hydration of a 3-attempt session."""
    from seamus.domain.entities import AttemptTrigger
    from seamus.harness.store import get_harness_store
    from seamus.persistence.backfill import persist_entities_to_sql

    ctx = make_bench_session("restart-sql-att")
    store = get_harness_store()
    session = ctx["session"]
    agent = ctx["agent"]
    t1 = session.get_open_thread()
    last_id = _populate_synthetic_turns(t1, 5)
    await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        target_id=last_id,
        position="after",
        auto_resume=False,
    )
    await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RECONFIGURE,
        auto_resume=False,
    )
    await persist_entities_to_sql(agent, session, list(session.all_threads().values()))

    reset_runner_registry()
    reset_harness_store(None)

    with benchmark_collector.measure("14a_cold_restart_multi_attempt_sql_hydration"):
        fresh_store = HarnessStore()
        reset_harness_store(fresh_store)
        await fresh_store.hydrate_from_sql()
        hydrated_sess = fresh_store.resolve_agent(str(agent.id)).sessions[session.id]
        assert len(hydrated_sess.attempts) == 3
        assert hydrated_sess.head_attempt.index == 3


@pytest.mark.asyncio
async def test_bench_14b_cold_restart_multi_attempt_gitea_hydration(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
) -> None:
    """Scenario 14b: Cold restart Gitea/workspace hydration of a multi-attempt session."""
    from seamus.domain.entities import AttemptTrigger
    from seamus.harness.store import get_harness_store

    ctx = make_bench_session("restart-gitea-att")
    store = get_harness_store()
    session = ctx["session"]
    agent = ctx["agent"]
    t1 = session.get_open_thread()
    last_id = _populate_synthetic_turns(t1, 5)
    await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        target_id=last_id,
        position="after",
        auto_resume=False,
    )

    reset_runner_registry()
    reset_harness_store(None)
    reset_workspace_manager(None)

    with benchmark_collector.measure("14b_cold_restart_multi_attempt_gitea_hydration"):
        fresh_store = HarnessStore()
        reset_harness_store(fresh_store)
        fresh_store.hydrate_from_gitea()
        app = create_app()
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            res = await client.get("/api/v-alpha/tree")
            assert res.status_code == 200


@pytest.mark.asyncio
@pytest.mark.parametrize("bubble_count", [10, 50])
async def test_bench_15_manual_branch_from_multi_attempt_session(
    bench_client: httpx.AsyncClient,
    make_bench_session: Any,
    benchmark_collector: BenchmarkCollector,
    bench_iteration: int,
    bubble_count: int,
) -> None:
    """Scenario 15: Manual session branch targeting an ancestor Attempt in a 3-attempt session."""
    from seamus.domain.entities import AttemptTrigger
    from seamus.harness.store import get_harness_store

    ctx = make_bench_session(f"multi-att-branch-{bubble_count}")
    store = get_harness_store()
    session = ctx["session"]
    agent = ctx["agent"]
    att1 = session.head_attempt
    t1 = session.get_open_thread()
    target_id = _populate_synthetic_turns(t1, bubble_count)

    await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RETRY,
        target_id=target_id,
        position="after",
        auto_resume=False,
    )
    await store.fork_attempt_async(
        str(agent.id),
        str(session.id),
        trigger=AttemptTrigger.RECONFIGURE,
        auto_resume=False,
    )

    with benchmark_collector.measure(f"15_manual_branch_multi_attempt_len_{bubble_count}"):
        res = await bench_client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
            json={
                "target_id": target_id,
                "position": "after",
                "item_type": "bot_message",
                "attempt_id": str(att1.id),
            },
        )
        assert res.status_code == 201
        child = res.json()
        assert child["provenance"]["parent_attempt_id"] == str(att1.id)
        assert child["attempt_count"] == 1
