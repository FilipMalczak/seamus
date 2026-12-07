"""End-to-end tests asserting exact inference-level message history across branch, retry & switch.

Uses the real FastAPI app, HarnessStore, SessionAgentRunner, GitCheckpointSaver,
StubSandboxBackend, and SteerableChatModel — inspecting ``SteerableInstance.invocations``
on every LLM call to verify the exact ``BaseMessage`` trajectory sent to the model.
"""

from __future__ import annotations

import asyncio
from collections.abc import Sequence
from typing import Any

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from seamus.domain.entities import AgentStatus, SessionStatus
from seamus.domain.modes import PlanPhase
from seamus.harness.messages import extract_branchable_bubbles
from seamus.harness.runner import get_runner_registry
from seamus.harness.steerable import (
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    get_steerable_registry,
)
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.sql_checkpointer import AsyncSqlCheckpointSaver


async def _drain_all(runner: Any, *, timeout: float = 30.0) -> None:
    """Drain the runner's active task including chained phase transitions and async resume."""
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout
    while loop.time() < deadline:
        await asyncio.sleep(0)
        task = runner._active_task
        if task is None:
            open_thread = runner.session.get_open_thread()
            if (
                runner.session.is_active
                and open_thread is not None
                and open_thread.status in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL)
            ):
                await asyncio.sleep(0.01)
                continue
            return
        if not task.done():
            remaining = max(0.1, deadline - loop.time())
            await asyncio.wait_for(asyncio.shield(task), timeout=remaining)
        else:
            await asyncio.sleep(0.02)
            if runner._active_task is not None and runner._active_task is not task:
                continue
            open_thread = runner.session.get_open_thread()
            if (
                runner.session.is_active
                and open_thread is not None
                and open_thread.status in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL)
            ):
                continue
            return


async def _wait_for_session_status(
    session: Any,
    status: SessionStatus,
    *,
    timeout: float = 15.0,
) -> None:
    deadline = asyncio.get_running_loop().time() + timeout
    while asyncio.get_running_loop().time() < deadline:
        if session.status is status:
            return
        await asyncio.sleep(0.05)
    raise AssertionError(f"Session did not reach status {status!r} within {timeout}s")


def _queue_error(session_id: str, preset: str = "out_of_cash") -> None:
    instance = get_steerable_registry().get_or_create(agent_instance_id(session_id), "agent")
    instance.push(SteerableResponse.for_error(preset))


def _non_system(msgs: Sequence[BaseMessage]) -> list[BaseMessage]:
    return [m for m in msgs if not isinstance(m, SystemMessage)]


def _extract_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        return "".join(
            str(item.get("text", ""))
            for item in content
            if isinstance(item, dict) and item.get("type") == "text"
        )
    return str(content or "")


def _bubble_text(events: Sequence[Any], bubble: Any) -> str:
    parts: list[str] = []
    for ev in events[bubble.start_idx : bubble.end_idx + 1]:
        val = (
            getattr(ev, "delta", None)
            or getattr(ev, "content", None)
            or (ev.get("delta") or ev.get("content") if isinstance(ev, dict) else None)
        )
        if val:
            parts.append(str(val))
    return "".join(parts)


def _assert_balanced_tool_calls(msgs: Sequence[BaseMessage]) -> None:
    """Assert every ToolMessage matches a preceding AIMessage.tool_calls and none are orphaned."""
    assert msgs, "Expected non-empty messages list"
    assert isinstance(msgs[0], SystemMessage), "First message must be dynamic SystemMessage"
    non_sys = _non_system(msgs)
    assert non_sys, "Expected non-empty non-system inference history"
    assert not isinstance(non_sys[0], ToolMessage), "History cannot start with orphaned ToolMessage"

    pending_tc_ids: set[str] = set()
    for msg in non_sys:
        if isinstance(msg, HumanMessage):
            assert not pending_tc_ids, (
                f"HumanMessage encountered with unanswered tool calls: {pending_tc_ids}"
            )
        elif isinstance(msg, AIMessage):
            assert not pending_tc_ids, (
                f"AIMessage encountered with unanswered tool calls: {pending_tc_ids}"
            )
            for tc in getattr(msg, "tool_calls", None) or []:
                tc_id = str(tc.get("id") or "")
                if tc_id:
                    pending_tc_ids.add(tc_id)
        elif isinstance(msg, ToolMessage):
            tc_id = str(getattr(msg, "tool_call_id", None) or "")
            assert tc_id in pending_tc_ids, f"Orphaned ToolMessage for tool_call_id={tc_id!r}"
            pending_tc_ids.remove(tc_id)


def _assert_no_synthetic_begin(msgs: Sequence[BaseMessage]) -> None:
    for msg in msgs:
        if isinstance(msg, HumanMessage):
            txt = _extract_text(msg.content)
            assert not txt.startswith("Begin execution for mode "), (
                f"Unexpected synthetic fallback prompt in inference history: {txt!r}"
            )


async def _drive_to_execute_phase(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    *,
    name: str = "inf-hist-agent",
    autocontinue: bool = False,
    artifacts_implementation: str | None = None,
) -> tuple[dict[str, Any], Any, Any]:
    """Drive a session through discuss -> plan() -> make -> execute."""
    ctx = make_session(
        name,
        mode="plan",
        phase=PlanPhase.DISCUSS.value,
        artifacts_implementation=artifacts_implementation,
    )
    session = resolve_session(ctx["session_id"])
    session.config.daemons.autocontinue.enabled = autocontinue
    session.head_attempt.config.daemons.autocontinue.enabled = autocontinue
    runner = get_runner_registry().get_runner(session)

    # Discuss turn -> calls plan()
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Requirements clear.",
        text="Moving to planning.",
        tool_calls=[SteerableToolCall(name="plan", args={})],
    )
    if artifacts_implementation == "none":
        queue_agent_turn(ctx["session_id"], text="Plan notes drafted. Please confirm proceed.")
    else:
        queue_agent_turn(
            ctx["session_id"],
            reasoning="Drafting plan artifact.",
            tool_calls=[
                SteerableToolCall(
                    name="make_plan",
                    args={"title": "Impl Plan", "content": "# Plan\n\nStep 1: create files."},
                )
            ],
        )
        queue_agent_turn(ctx["session_id"], text="Plan ready. Please confirm proceed.")

    res1 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Build the feature."},
    )
    assert res1.status_code == 202
    await _drain_all(runner)
    assert session.get_open_thread().phase == PlanPhase.MAKE.value

    if artifacts_implementation == "none":
        queue_agent_turn(
            ctx["session_id"],
            text="Starting execution.",
            tool_calls=[SteerableToolCall(name="start_executing", args={})],
        )
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Step 1: write alpha.",
        text="Creating alpha.txt first.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/alpha.txt", "content": "alpha-1\n"},
            )
        ],
    )
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Step 2: read alpha back.",
        text="Verifying alpha.txt.",
        tool_calls=[
            SteerableToolCall(name="read_file", args={"file_path": "/workspace/alpha.txt"})
        ],
    )
    queue_agent_turn(ctx["session_id"], text="Alpha verified.")

    if artifacts_implementation == "none":
        res2 = await client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
            json={"message": "proceed"},
        )
        assert res2.status_code == 202
    else:
        plan_id = session.active_plan_id
        assert plan_id is not None
        res2 = await client.post(
            f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}"
            f"/artifact/plans/{plan_id}/click",
            json={"button_id": "proceed_btn"},
        )
        assert res2.status_code == 200
    await _drain_all(runner)
    assert session.get_open_thread().phase == PlanPhase.EXECUTE.value
    return ctx, session, runner


@pytest.mark.asyncio
async def test_branch_after_bot_message_with_tool_calls_in_execute_preserves_full_history(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """REQ-063 / INV-078: exact reproduction of branch after bot_message + out_of_cash crash."""
    ctx, session, runner = await _drive_to_execute_phase(
        client,
        make_session,
        queue_agent_turn,
        resolve_session,
        name="repro-branch",
        artifacts_implementation="none",
    )
    exec_thread = session.get_open_thread()

    # Do one more execute turn with reasoning + text + tool call, then crash with out_of_cash
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Step 3: write beta.",
        text="Writing beta.txt before failure.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/beta.txt", "content": "beta-1\n"},
            )
        ],
    )
    _queue_error(ctx["session_id"], "out_of_cash")

    res3 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Continue with beta."},
    )
    assert res3.status_code == 202
    await _drain_all(runner)
    await _wait_for_session_status(session, SessionStatus.FAILED)

    parent_inst = get_steerable_registry().get(agent_instance_id(ctx["session_id"]))
    assert parent_inst is not None
    # Pre-error invocation had the full history up through write_file(beta.txt) ToolMessage
    pre_crash_non_sys = _non_system(parent_inst.invocations[-1])

    # Locate the bot_message bubble "Writing beta.txt before failure." (with tool_call)
    bubbles = extract_branchable_bubbles(exec_thread.events)
    beta_bot_bubble = next(
        b
        for b in bubbles
        if b.item_type == "bot_message"
        and "Writing beta.txt before failure." in _bubble_text(exec_thread.events, b)
    )

    branch_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": beta_bot_bubble.rep_id,
            "position": "after",
            "item_type": "bot_message",
        },
    )
    assert branch_res.status_code == 201, branch_res.text
    child_id = branch_res.json()["id"]

    # Queue response for child's auto-resumed inference and drain
    queue_agent_turn(child_id, text="Resumed with full context!")
    child_session = resolve_session(child_id)
    child_runner = get_runner_registry().get_runner(child_session)
    await _drain_all(child_runner)

    child_inst = get_steerable_registry().get(agent_instance_id(child_id))
    assert child_inst is not None
    assert len(child_inst.invocations) >= 1

    first_child_call = child_inst.invocations[0]
    _assert_balanced_tool_calls(first_child_call)
    _assert_no_synthetic_begin(first_child_call)

    child_non_sys = _non_system(first_child_call)
    # Branching after bot_message (that has tool_calls) rewinds right before that AIMessage,
    # keeping all overlap + alpha write + alpha read + "Alpha verified." + "Continue with beta."!
    expected_prefix = pre_crash_non_sys[
        :-2
    ]  # drops AIMessage("Writing beta...") + ToolMessage(beta)
    assert len(child_non_sys) == len(expected_prefix)
    assert [_extract_text(m.content) for m in child_non_sys] == [
        _extract_text(m.content) for m in expected_prefix
    ]
    assert any("Alpha verified." in _extract_text(m.content) for m in child_non_sys)
    assert any("Creating alpha.txt first." in _extract_text(m.content) for m in child_non_sys)
    assert any("Continue with beta." in _extract_text(m.content) for m in child_non_sys)


@pytest.mark.asyncio
async def test_branch_cut_point_matrix_on_overlap_seeded_execute_thread(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """REQ-063 / INV-078: every branch target & position keeps exact inference history."""
    ctx, session, runner = await _drive_to_execute_phase(
        client, make_session, queue_agent_turn, resolve_session, name="cut-matrix"
    )

    # Add one user follow-up U with reasoning + tool_call + final text
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Reasoning on user follow-up.",
        text="Running follow-up tool.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/gamma.txt", "content": "gamma\n"},
            )
        ],
    )
    queue_agent_turn(ctx["session_id"], text="Gamma complete.")
    res_u = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Follow-up U"},
    )
    assert res_u.status_code == 202
    await _drain_all(runner)

    exec_thread = session.get_open_thread()
    bubbles = extract_branchable_bubbles(exec_thread.events)
    parent_inst = get_steerable_registry().get(agent_instance_id(ctx["session_id"]))
    assert parent_inst is not None
    # Final invocation was after ToolMessage(gamma), before "Gamma complete."
    # Full thread messages = last invocation non-sys + final AIMessage("Gamma complete.")
    full_non_sys = _non_system(parent_inst.invocations[-1])

    user_u_bubble = next(
        b for b in bubbles if b.item_type == "user_message" and "Follow-up U" in b.user_text
    )
    gamma_reason_bubble = next(
        b for b in bubbles if b.item_type == "bot_thinking" and b.start_idx > user_u_bubble.end_idx
    )
    gamma_tool_bubble = next(
        b for b in bubbles if b.item_type == "tool_call" and b.start_idx > user_u_bubble.end_idx
    )
    gamma_final_bot = next(
        b
        for b in bubbles
        if b.item_type == "bot_message" and "Gamma complete." in _bubble_text(exec_thread.events, b)
    )
    first_bubble = bubbles[0]

    # 1. Branch AFTER tool_call (gamma) -> ends with ToolMessage(gamma), resumes immediately
    r1 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={"target_id": gamma_tool_bubble.rep_id, "position": "after", "item_type": "tool_call"},
    )
    assert r1.status_code == 201
    c1 = r1.json()["id"]
    queue_agent_turn(c1, text="After tool branch done.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(c1)))
    c1_msgs = get_steerable_registry().get(agent_instance_id(c1)).invocations[0]
    _assert_balanced_tool_calls(c1_msgs)
    _assert_no_synthetic_begin(c1_msgs)
    c1_non_sys = _non_system(c1_msgs)
    assert isinstance(c1_non_sys[-1], ToolMessage)
    assert len(c1_non_sys) == len(full_non_sys)

    # 2. Branch BEFORE tool_call (gamma) -> re-executes tool, then sends history + new ToolMessage
    r2 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": gamma_tool_bubble.rep_id,
            "position": "before",
            "item_type": "tool_call",
        },
    )
    assert r2.status_code == 201
    c2 = r2.json()["id"]
    queue_agent_turn(c2, text="Re-executed tool branch done.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(c2)))
    c2_msgs = get_steerable_registry().get(agent_instance_id(c2)).invocations[0]
    _assert_balanced_tool_calls(c2_msgs)
    _assert_no_synthetic_begin(c2_msgs)
    c2_non_sys = _non_system(c2_msgs)
    assert isinstance(c2_non_sys[-1], ToolMessage)
    assert "gamma.txt" in _extract_text(c2_non_sys[-1].content)
    assert "did not complete" not in _extract_text(c2_non_sys[-1].content)
    assert len(c2_non_sys) == len(full_non_sys)

    # 3. Branch AFTER user_message U -> LLM sees prior history + U once (no duplicate U)
    r3 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": user_u_bubble.rep_id,
            "position": "after",
            "item_type": "user_message",
        },
    )
    assert r3.status_code == 201
    c3 = r3.json()["id"]
    queue_agent_turn(c3, text="Retried U.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(c3)))
    c3_msgs = get_steerable_registry().get(agent_instance_id(c3)).invocations[0]
    _assert_balanced_tool_calls(c3_msgs)
    _assert_no_synthetic_begin(c3_msgs)
    c3_non_sys = _non_system(c3_msgs)
    assert isinstance(c3_non_sys[-1], HumanMessage)
    assert _extract_text(c3_non_sys[-1].content) == "Follow-up U"
    assert (
        sum(
            1
            for m in c3_non_sys
            if isinstance(m, HumanMessage) and _extract_text(m.content) == "Follow-up U"
        )
        == 1
    )
    assert any("Alpha verified." in _extract_text(m.content) for m in c3_non_sys)

    # 4. Branch BEFORE user_message U -> waits for user; sending U' sends prior history + U' (no U)
    r4 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": user_u_bubble.rep_id,
            "position": "before",
            "item_type": "user_message",
        },
    )
    assert r4.status_code == 201
    c4 = r4.json()["id"]
    s4 = resolve_session(c4)
    assert s4.get_open_thread().status == AgentStatus.AWAITING_USER
    queue_agent_turn(c4, text="Handled U prime.")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{c4}/input",
        json={"message": "Follow-up U-prime"},
    )
    await _drain_all(get_runner_registry().get_runner(s4))
    c4_msgs = get_steerable_registry().get(agent_instance_id(c4)).invocations[0]
    _assert_balanced_tool_calls(c4_msgs)
    _assert_no_synthetic_begin(c4_msgs)
    c4_non_sys = _non_system(c4_msgs)
    assert _extract_text(c4_non_sys[-1].content) == "Follow-up U-prime"
    assert all(_extract_text(m.content) != "Follow-up U" for m in c4_non_sys)
    assert any("Alpha verified." in _extract_text(m.content) for m in c4_non_sys)

    # 5. Branch AFTER final bot_message (no tools) -> waits for user; U' includes "Gamma complete."
    r5 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": gamma_final_bot.rep_id,
            "position": "after",
            "item_type": "bot_message",
        },
    )
    assert r5.status_code == 201
    c5 = r5.json()["id"]
    s5 = resolve_session(c5)
    assert s5.get_open_thread().status == AgentStatus.AWAITING_USER
    queue_agent_turn(c5, text="After final bot ok.")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{c5}/input",
        json={"message": "Next step after gamma"},
    )
    await _drain_all(get_runner_registry().get_runner(s5))
    c5_msgs = get_steerable_registry().get(agent_instance_id(c5)).invocations[0]
    _assert_balanced_tool_calls(c5_msgs)
    c5_non_sys = _non_system(c5_msgs)
    assert _extract_text(c5_non_sys[-2].content) == "Gamma complete."
    assert _extract_text(c5_non_sys[-1].content) == "Next step after gamma"

    # 6. Branch BEFORE bot_thinking (gamma) -> resumes immediately right after Follow-up U
    r6 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": gamma_reason_bubble.rep_id,
            "position": "before",
            "item_type": "bot_thinking",
        },
    )
    assert r6.status_code == 201
    c6 = r6.json()["id"]
    queue_agent_turn(c6, text="Before thinking ok.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(c6)))
    c6_msgs = get_steerable_registry().get(agent_instance_id(c6)).invocations[0]
    _assert_balanced_tool_calls(c6_msgs)
    c6_non_sys = _non_system(c6_msgs)
    assert _extract_text(c6_non_sys[-1].content) == "Follow-up U"

    # 7. Branch BEFORE the first item of plan/execute -> preserves overlap seed from Make!
    from seamus.persistence.checkpointer import get_thread_seed_messages

    _seed_cp, expected_seed = get_thread_seed_messages(runner.checkpointer, exec_thread.id.hex)
    r7 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": first_bubble.rep_id,
            "position": "before",
            "item_type": first_bubble.item_type,
        },
    )
    assert r7.status_code == 201
    c7 = r7.json()["id"]
    queue_agent_turn(c7, text="Fresh execute with overlap.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(c7)))
    c7_msgs = get_steerable_registry().get(agent_instance_id(c7)).invocations[0]
    _assert_balanced_tool_calls(c7_msgs)
    _assert_no_synthetic_begin(c7_msgs)
    c7_non_sys = _non_system(c7_msgs)
    assert [getattr(m, "id", None) for m in c7_non_sys] == [
        getattr(m, "id", None) for m in expected_seed
    ]
    assert len(c7_non_sys) == len(expected_seed) >= 5
    assert all("Alpha verified." not in _extract_text(m.content) for m in c7_non_sys)
    assert any(
        "Plan ready. Please confirm proceed." in _extract_text(m.content)
        for m in c7_non_sys
        if isinstance(m, AIMessage)
    )


@pytest.mark.asyncio
async def test_retry_cut_points_and_chained_retries_preserve_history_without_duplicating_overlap(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """REQ-063 / INV-078: Make/Execute retries & chained retries preserve inference history."""
    ctx = make_session("retry-chain", mode="plan", phase=PlanPhase.DISCUSS.value)
    session = resolve_session(ctx["session_id"])
    session.config.daemons.autocontinue.enabled = False
    session.head_attempt.config.daemons.autocontinue.enabled = False
    runner = get_runner_registry().get_runner(session)

    # Discuss -> Make
    queue_agent_turn(
        ctx["session_id"],
        text="Done discussing.",
        tool_calls=[SteerableToolCall(name="plan", args={})],
    )
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Make reasoning.",
        tool_calls=[
            SteerableToolCall(name="make_plan", args={"title": "Retry Plan", "content": "# Step 1"})
        ],
    )
    _queue_error(ctx["session_id"], "out_of_cash")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Discuss topic."},
    )
    await _drain_all(runner)
    await _wait_for_session_status(session, SessionStatus.FAILED)

    # Retry in Make (Attempt 2) after make_plan tool_call -> finishes Make cleanly
    make_bubbles = extract_branchable_bubbles(session.get_open_thread().events)
    make_plan_tool = next(b for b in make_bubbles if b.item_type == "tool_call")
    queue_agent_turn(ctx["session_id"], text="Plan ready after Make retry.")
    att2_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/attempts/retry",
        json={"target_id": make_plan_tool.rep_id, "position": "after", "item_type": "tool_call"},
    )
    assert att2_res.status_code == 201
    await _drain_all(runner)

    inst = get_steerable_registry().get(agent_instance_id(ctx["session_id"]))
    assert inst is not None
    make_retry_non_sys = _non_system(inst.invocations[-1])
    _assert_balanced_tool_calls(inst.invocations[-1])
    _assert_no_synthetic_begin(inst.invocations[-1])
    assert any(
        isinstance(m, ToolMessage) and session.active_plan_id in _extract_text(m.content)
        for m in make_retry_non_sys
    )

    # Proceed to Execute via plan proceed_btn click -> do two turns + fail with out_of_cash
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Exec step 1.",
        text="Writing f1.",
        tool_calls=[
            SteerableToolCall(
                name="write_file", args={"file_path": "/workspace/f1.txt", "content": "one\n"}
            )
        ],
    )
    queue_agent_turn(ctx["session_id"], text="f1 done.")
    plan_id = session.active_plan_id
    assert plan_id is not None
    proceed_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}"
        f"/artifact/plans/{plan_id}/click",
        json={"button_id": "proceed_btn"},
    )
    assert proceed_res.status_code == 200
    await _drain_all(runner)

    queue_agent_turn(
        ctx["session_id"],
        reasoning="Exec step 2.",
        text="Writing f2.",
        tool_calls=[
            SteerableToolCall(
                name="write_file", args={"file_path": "/workspace/f2.txt", "content": "two\n"}
            )
        ],
    )
    _queue_error(ctx["session_id"], "out_of_cash")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Execute second part"},
    )
    await _drain_all(runner)
    await _wait_for_session_status(session, SessionStatus.FAILED)

    # Retry Attempt 3: after user_message ("Execute second part")
    exec_bubbles = extract_branchable_bubbles(
        session.resolve_thread_events(session.get_open_thread().id)
    )
    u2_bubble = next(
        b
        for b in exec_bubbles
        if b.item_type == "user_message" and "Execute second part" in b.user_text
    )
    queue_agent_turn(
        ctx["session_id"],
        text="Writing f2 on retry.",
        tool_calls=[
            SteerableToolCall(
                name="write_file", args={"file_path": "/workspace/f2.txt", "content": "two-r\n"}
            )
        ],
    )
    queue_agent_turn(ctx["session_id"], text="f2 done on attempt 3.")
    att3_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/attempts/retry",
        json={"target_id": u2_bubble.rep_id, "position": "after", "item_type": "user_message"},
    )
    assert att3_res.status_code == 201
    await _drain_all(runner)

    att3_call = inst.invocations[-2]
    _assert_balanced_tool_calls(att3_call)
    _assert_no_synthetic_begin(att3_call)
    att3_non_sys = _non_system(att3_call)
    assert _extract_text(att3_non_sys[-1].content) == "Execute second part"
    assert (
        sum(
            1
            for m in att3_non_sys
            if isinstance(m, AIMessage)
            and "Plan ready after Make retry." in _extract_text(m.content)
        )
        == 1
    )
    assert any("f1 done." in _extract_text(m.content) for m in att3_non_sys)

    # Retry Attempt 4: before tool_call(write f2) -> re-executes tool cleanly
    exec3_bubbles = extract_branchable_bubbles(
        session.resolve_thread_events(session.get_open_thread().id)
    )
    f2_tool_bubble = next(b for b in reversed(exec3_bubbles) if b.item_type == "tool_call")
    queue_agent_turn(ctx["session_id"], text="f2 done on attempt 4.")
    att4_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/attempts/retry",
        json={
            "target_id": f2_tool_bubble.rep_id,
            "position": "before",
            "item_type": "tool_call",
        },
    )
    assert att4_res.status_code == 201
    await _drain_all(runner)
    att4_call = inst.invocations[-1]
    _assert_balanced_tool_calls(att4_call)
    _assert_no_synthetic_begin(att4_call)
    att4_non_sys = _non_system(att4_call)
    assert isinstance(att4_non_sys[-1], ToolMessage)
    assert "f2.txt" in _extract_text(att4_non_sys[-1].content)
    assert "did not complete" not in _extract_text(att4_non_sys[-1].content)
    assert (
        sum(
            1
            for m in att4_non_sys
            if isinstance(m, AIMessage)
            and "Plan ready after Make retry." in _extract_text(m.content)
        )
        == 1
    )
    assert any("f1 done." in _extract_text(m.content) for m in att4_non_sys)

    # Now branch off Attempt 4's "f2 done on attempt 4." into a new session and send a user turn
    exec4_events = session.resolve_thread_events(session.get_open_thread().id)
    exec4_bubbles = extract_branchable_bubbles(exec4_events)
    f2_bot_bubble = next(
        b
        for b in exec4_bubbles
        if b.item_type == "bot_message" and "f2 done on attempt 4." in _bubble_text(exec4_events, b)
    )
    br_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={"target_id": f2_bot_bubble.rep_id, "position": "after", "item_type": "bot_message"},
    )
    assert br_res.status_code == 201
    child_id = br_res.json()["id"]
    queue_agent_turn(child_id, text="Branched from attempt 4!")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{child_id}/input",
        json={"message": "Check state"},
    )
    await _drain_all(get_runner_registry().get_runner(resolve_session(child_id)))
    child_call = get_steerable_registry().get(agent_instance_id(child_id)).invocations[0]
    _assert_balanced_tool_calls(child_call)
    _assert_no_synthetic_begin(child_call)
    child_non_sys = _non_system(child_call)
    assert (
        sum(
            1
            for m in child_non_sys
            if isinstance(m, AIMessage)
            and "Plan ready after Make retry." in _extract_text(m.content)
        )
        == 1
    )
    assert any("f1 done." in _extract_text(m.content) for m in child_non_sys)
    assert any("f2 done on attempt 4." in _extract_text(m.content) for m in child_non_sys)
    assert _extract_text(child_non_sys[-1].content) == "Check state"


@pytest.mark.asyncio
async def test_thread_switch_overlap_seeding_with_retries_branches_and_zero_overlap(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """REQ-063 / INV-078: overlap backward expansion, mode switch post-retry, and zero overlap."""
    # 1. Branched execute session -> mode switch to chat inherits overlap from branched execute
    ctx, session, runner = await _drive_to_execute_phase(
        client, make_session, queue_agent_turn, resolve_session, name="overlap-switch"
    )
    exec_bubbles = extract_branchable_bubbles(session.get_open_thread().events)
    alpha_done = next(
        b
        for b in exec_bubbles
        if b.item_type == "bot_message"
        and "Alpha verified." in _bubble_text(session.get_open_thread().events, b)
    )
    br_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={"target_id": alpha_done.rep_id, "position": "after", "item_type": "bot_message"},
    )
    assert br_res.status_code == 201
    child_id = br_res.json()["id"]
    child_sess = resolve_session(child_id)

    # Switch branched session mode from plan -> chat
    mode_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{child_id}/mode",
        json={"mode": "chat"},
    )
    assert mode_res.status_code == 200
    queue_agent_turn(child_id, text="Chat response after branch + mode switch.")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{child_id}/input",
        json={"message": "Summarize what happened"},
    )
    await _drain_all(get_runner_registry().get_runner(child_sess))

    chat_call = get_steerable_registry().get(agent_instance_id(child_id)).invocations[0]
    _assert_balanced_tool_calls(chat_call)
    _assert_no_synthetic_begin(chat_call)
    chat_non_sys = _non_system(chat_call)
    # Overlap from branched execute thread includes "Alpha verified." and has balanced tool calls
    assert any("Alpha verified." in _extract_text(m.content) for m in chat_non_sys)
    assert _extract_text(chat_non_sys[-1].content) == "Summarize what happened"

    # 2. Zero overlap: thread_message_overlap=0 injects "Begin execution..." ONLY when empty
    ctx_zero = make_session(
        "zero-overlap",
        mode="plan",
        phase=PlanPhase.MAKE.value,
        artifacts_implementation="none",
    )
    s_zero = resolve_session(ctx_zero["session_id"])
    s_zero.config.thread_message_overlap = 0
    s_zero.head_attempt.config.thread_message_overlap = 0
    r_zero = get_runner_registry().get_runner(s_zero)

    queue_agent_turn(
        ctx_zero["session_id"],
        tool_calls=[SteerableToolCall(name="start_executing", args={})],
    )
    queue_agent_turn(ctx_zero["session_id"], text="Executed with zero overlap.")
    await client.post(
        f"/api/v-alpha/agent/{ctx_zero['agent_id']}/session/{ctx_zero['session_id']}/input",
        json={"message": "go"},
    )
    await _drain_all(r_zero)

    inst_zero = get_steerable_registry().get(agent_instance_id(ctx_zero["session_id"]))
    assert inst_zero is not None
    exec_zero_msgs = _non_system(inst_zero.invocations[-1])
    assert len(exec_zero_msgs) == 1
    assert isinstance(exec_zero_msgs[0], HumanMessage)
    assert (
        _extract_text(exec_zero_msgs[0].content)
        == "Begin execution for mode 'plan' phase 'execute'."
    )


@pytest.mark.asyncio
async def test_reasoning_only_turn_and_restart_reconciliation_preserve_history(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    steerable_store: Any,
) -> None:
    """INV-078: reasoning-only turns and restart reconciliation preserve exact inference history."""
    ctx, session, runner = await _drive_to_execute_phase(
        client, make_session, queue_agent_turn, resolve_session, name="reason-recon"
    )
    # Add a reasoning-only assistant turn + follow-up text turn
    queue_agent_turn(ctx["session_id"], reasoning="Deep silent analysis.")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Think silently"},
    )
    await _drain_all(runner)

    exec_thread = session.get_open_thread()
    # Persist checkpoints + simulate truncated thread_events before crash & restart reconciliation
    sql_repo = SqlPersistenceRepository()
    from seamus.persistence.backfill import persist_entities_to_sql

    agent = steerable_store.resolve_agent(ctx["agent_id"])
    await persist_entities_to_sql(agent, session, list(session.all_threads().values()))

    # Manually copy memory checkpoints to AsyncSqlCheckpointSaver tables by checking count
    saver = AsyncSqlCheckpointSaver()
    cp_count = await saver.count_thread_checkpoints_sql(exec_thread.id)
    assert cp_count > 0
    # Truncate tail events and run reconciliation
    exec_thread.events = exec_thread.events[:5]
    await steerable_store._reconcile_thread_events_from_sql_checkpoints(sql_repo, exec_thread)
    # Ensure Make predecessor messages ("Plan ready. Please confirm proceed.") were NOT leaked
    ev_text = str(exec_thread.events)
    assert "Plan ready. Please confirm proceed." not in ev_text

    # Branch after the reasoning-only bubble and verify full history is preserved
    bubbles = extract_branchable_bubbles(exec_thread.events)
    reason_bubble = next(b for b in reversed(bubbles) if b.item_type == "bot_thinking")
    br_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={
            "target_id": reason_bubble.rep_id,
            "position": "after",
            "item_type": "bot_thinking",
        },
    )
    assert br_res.status_code == 201
    child_id = br_res.json()["id"]
    queue_agent_turn(child_id, text="Continued after reasoning.")
    await _drain_all(get_runner_registry().get_runner(resolve_session(child_id)))

    child_call = get_steerable_registry().get(agent_instance_id(child_id)).invocations[0]
    _assert_balanced_tool_calls(child_call)
    _assert_no_synthetic_begin(child_call)
    child_non_sys = _non_system(child_call)
    assert any("Think silently" in _extract_text(m.content) for m in child_non_sys)
    assert any(
        "Deep silent analysis."
        in str(getattr(m, "additional_kwargs", {}).get("reasoning_content", ""))
        for m in child_non_sys
    )


@pytest.mark.asyncio
async def test_branch_and_retry_after_unemitted_tool_validation_error_preserve_history(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """INV-078: branch & retry after ToolNode validation errors without TOOL_CALL_RESULT."""
    ctx, session, runner = await _drive_to_execute_phase(
        client, make_session, queue_agent_turn, resolve_session, name="tool-err-e2e"
    )

    # Turn 1: missing required `file_path` triggers ToolNode ValidationError (status='error',
    # with no TOOL_CALL_RESULT event emitted by ag_ui_langgraph), then model writes recovered.txt
    queue_agent_turn(
        ctx["session_id"],
        reasoning="Attempting malformed edit first.",
        tool_calls=[
            SteerableToolCall(
                name="edit_file",
                args={"old_string": "a", "new_string": "b"},
            )
        ],
    )
    queue_agent_turn(
        ctx["session_id"],
        text="Recovering after validation error.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/recovered.txt", "content": "ok\n"},
            )
        ],
    )
    queue_agent_turn(ctx["session_id"], text="Recovered cleanly.")
    res1 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Try edit then recover"},
    )
    assert res1.status_code == 202
    await _drain_all(runner)

    # Turn 2: follow-up turn writing step2.txt
    queue_agent_turn(
        ctx["session_id"],
        text="Writing step2.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/step2.txt", "content": "two\n"},
            )
        ],
    )
    queue_agent_turn(ctx["session_id"], text="Step 2 complete.")
    res2 = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/input",
        json={"message": "Second step after error"},
    )
    assert res2.status_code == 202
    await _drain_all(runner)

    # Confirm the reproduced production gap: edit_file validation error has NO TOOL_CALL_RESULT
    exec_thread = session.get_open_thread()
    ev_tool_starts = [
        (
            getattr(e, "tool_call_id", None)
            or (e.get("tool_call_id") if isinstance(e, dict) else None),
            getattr(e, "tool_call_name", None)
            or (e.get("tool_call_name") if isinstance(e, dict) else None),
        )
        for e in exec_thread.events
        if str(getattr(e, "type", None) or (e.get("type") if isinstance(e, dict) else ""))
        .upper()
        .endswith("TOOL_CALL_START")
    ]
    ev_tool_results = {
        str(
            getattr(e, "tool_call_id", None)
            or (e.get("tool_call_id") if isinstance(e, dict) else "")
        )
        for e in exec_thread.events
        if str(getattr(e, "type", None) or (e.get("type") if isinstance(e, dict) else ""))
        .upper()
        .endswith("TOOL_CALL_RESULT")
    }
    err_tc_ids = [tc_id for tc_id, name in ev_tool_starts if name == "edit_file"]
    assert err_tc_ids and all(str(tc_id) not in ev_tool_results for tc_id in err_tc_ids)

    # 1. Branch after "Step 2 complete." and verify full inference history is intact
    bubbles = extract_branchable_bubbles(exec_thread.events)
    step2_bot = next(
        b
        for b in bubbles
        if b.item_type == "bot_message"
        and "Step 2 complete." in _bubble_text(exec_thread.events, b)
    )
    br_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/branch",
        json={"target_id": step2_bot.rep_id, "position": "after", "item_type": "bot_message"},
    )
    assert br_res.status_code == 201
    child_id = br_res.json()["id"]
    queue_agent_turn(child_id, text="Follow-up ok.")
    await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{child_id}/input",
        json={"message": "Continue after errors"},
    )
    await _drain_all(get_runner_registry().get_runner(resolve_session(child_id)))

    child_msgs = get_steerable_registry().get(agent_instance_id(child_id)).invocations[0]
    _assert_balanced_tool_calls(child_msgs)
    _assert_no_synthetic_begin(child_msgs)
    child_non_sys = _non_system(child_msgs)
    assert any(
        isinstance(m, ToolMessage)
        and str(getattr(m, "tool_call_id", "")) == str(err_tc_ids[0])
        and "file_path" in _extract_text(m.content)
        for m in child_non_sys
    )
    assert any("Recovered cleanly." in _extract_text(m.content) for m in child_non_sys)
    assert any("Step 2 complete." in _extract_text(m.content) for m in child_non_sys)
    assert _extract_text(child_non_sys[-1].content) == "Continue after errors"

    # 2. Retry BEFORE step2.txt write_file tool_call -> re-executes tool & keeps full history
    step2_tool = next(b for b in reversed(bubbles) if b.item_type == "tool_call")
    queue_agent_turn(ctx["session_id"], text="Retried step 2 cleanly.")
    retry_res = await client.post(
        f"/api/v-alpha/agent/{ctx['agent_id']}/session/{ctx['session_id']}/attempts/retry",
        json={"target_id": step2_tool.rep_id, "position": "before", "item_type": "tool_call"},
    )
    assert retry_res.status_code == 201
    await _drain_all(runner)

    retry_msgs = get_steerable_registry().get(agent_instance_id(ctx["session_id"])).invocations[-1]
    _assert_balanced_tool_calls(retry_msgs)
    _assert_no_synthetic_begin(retry_msgs)
    retry_non_sys = _non_system(retry_msgs)
    assert isinstance(retry_non_sys[-1], ToolMessage)
    assert "step2.txt" in _extract_text(retry_non_sys[-1].content)
    assert "did not complete" not in _extract_text(retry_non_sys[-1].content)
    assert any("Recovered cleanly." in _extract_text(m.content) for m in retry_non_sys)


@pytest.mark.asyncio
async def test_branch_after_plain_bot_stays_awaiting_user_despite_later_tools(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
) -> None:
    """Branching after an earlier plain-text bot_message stays AWAITING_USER despite later tools."""
    ctx = make_session("branch-plain-bot", mode="chat")
    agent_id = ctx["agent_id"]
    session_id = ctx["session_id"]
    session = resolve_session(session_id)
    runner = get_runner_registry().get_runner(session)

    # Turn 1: plain-text response (no tool calls)
    queue_agent_turn(session_id, text="Alpha explanation.")
    res1 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Explain alpha."},
    )
    assert res1.status_code == 202
    await _drain_all(runner)

    # Turn 2: response with tool calls
    queue_agent_turn(
        session_id,
        text="Writing beta.",
        tool_calls=[
            SteerableToolCall(
                name="write_file",
                args={"file_path": "/workspace/beta.txt", "content": "beta\n"},
            )
        ],
    )
    queue_agent_turn(session_id, text="Beta written.")
    res2 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
        json={"message": "Write beta."},
    )
    assert res2.status_code == 202
    await _drain_all(runner)

    thread = session.get_open_thread()
    bubbles = extract_branchable_bubbles(thread.events)
    alpha_bot = next(
        b
        for b in bubbles
        if b.item_type == "bot_message" and "Alpha explanation." in _bubble_text(thread.events, b)
    )

    branch_res = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{session_id}/branch",
        json={"target_id": alpha_bot.rep_id, "position": "after", "item_type": "bot_message"},
    )
    assert branch_res.status_code == 201, branch_res.text
    child_id = branch_res.json()["id"]
    child_session = resolve_session(child_id)
    child_runner = get_runner_registry().get_runner(child_session)
    await asyncio.sleep(0.05)

    assert child_session.get_open_thread().status == AgentStatus.AWAITING_USER
    child_inst_pre = get_steerable_registry().get(agent_instance_id(child_id))
    assert child_inst_pre is None or child_inst_pre.invocations == []

    queue_agent_turn(child_id, text="Gamma explanation.")
    res3 = await client.post(
        f"/api/v-alpha/agent/{agent_id}/session/{child_id}/input",
        json={"message": "Now explain gamma."},
    )
    assert res3.status_code == 202
    await _drain_all(child_runner)

    child_inst = get_steerable_registry().get(agent_instance_id(child_id))
    assert child_inst is not None
    first_call = child_inst.invocations[0]
    _assert_balanced_tool_calls(first_call)
    _assert_no_synthetic_begin(first_call)
    non_sys = _non_system(first_call)
    assert [_extract_text(m.content) for m in non_sys] == [
        "Explain alpha.",
        "Alpha explanation.",
        "Now explain gamma.",
    ]


@pytest.mark.asyncio
async def test_resume_interrupted_session_rewinds_before_replayed_user_message(
    client: httpx.AsyncClient,
    make_session: Any,
    queue_agent_turn: Any,
    resolve_session: Any,
    steerable_store: Any,
) -> None:
    """Interrupted-turn recovery rewinds strictly before last_u (no duplicate user or stale AI)."""
    from ag_ui.core.events import (
        TextMessageContentEvent,
        TextMessageEndEvent,
        TextMessageStartEvent,
    )

    async def _run_recovery_case(*, with_partial_assistant_events: bool, label: str) -> None:
        ctx = make_session(label, mode="chat")
        agent_id = ctx["agent_id"]
        session_id = ctx["session_id"]
        session = resolve_session(session_id)
        runner = get_runner_registry().get_runner(session)

        # Turn 1 completes cleanly
        queue_agent_turn(session_id, text="First reply.")
        res1 = await client.post(
            f"/api/v-alpha/agent/{agent_id}/session/{session_id}/input",
            json={"message": "First prompt"},
        )
        assert res1.status_code == 202
        await _drain_all(runner)

        thread = session.get_open_thread()
        u2_id = f"u-replay-{label}"

        # Inject a checkpoint where u2 + a stale partial AIMessage are already stored with next=().
        runner._agent.graph.update_state(
            {"configurable": {"thread_id": thread.id.hex}},
            {
                "messages": [
                    HumanMessage(id=u2_id, content="Second prompt"),
                    AIMessage(id=f"stale-ai-{label}", content="stale partial"),
                ]
            },
        )
        cp_state = runner._agent.graph.get_state({"configurable": {"thread_id": thread.id.hex}})
        assert not getattr(cp_state, "next", None)
        assert any(getattr(m, "id", None) == u2_id for m in cp_state.values.get("messages", []))

        # Trim/set thread.events for Turn 2 crash shape (Case a: ends at u2; Case b: partial asst)
        thread.events.append(TextMessageStartEvent(message_id=u2_id, role="user"))
        thread.events.append(TextMessageContentEvent(message_id=u2_id, delta="Second prompt"))
        thread.events.append(TextMessageEndEvent(message_id=u2_id))
        if with_partial_assistant_events:
            thread.events.append({"type": "RUN_STARTED"})
            thread.events.append(
                {
                    "type": "TOOL_CALL_START",
                    "tool_call_id": f"tc-partial-{label}",
                    "tool_call_name": "read_file",
                }
            )
        thread.status = AgentStatus.AWAITING_LLM
        runner._active_task = None

        steerable_store._interrupted_resumptions.append((session.agent_id, session.id, thread.id))
        queue_agent_turn(session_id, text="Recovered second reply.")
        resumed = await steerable_store.resume_interrupted_sessions()
        assert resumed >= 1
        await _drain_all(runner)

        inst = get_steerable_registry().get(agent_instance_id(session_id))
        assert inst is not None
        resumed_call = inst.invocations[-1]
        _assert_balanced_tool_calls(resumed_call)
        _assert_no_synthetic_begin(resumed_call)
        non_sys = _non_system(resumed_call)
        assert [_extract_text(m.content) for m in non_sys] == [
            "First prompt",
            "First reply.",
            "Second prompt",
        ]
        assert thread.status == AgentStatus.AWAITING_USER

    await _run_recovery_case(with_partial_assistant_events=False, label="recover-exact-u2")
    await _run_recovery_case(with_partial_assistant_events=True, label="recover-partial-asst")
