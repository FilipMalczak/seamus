"""Unit and integration tests for session pause toggle and post-checkpointer drain."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any, TypedDict

import httpx
import pytest
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langgraph.graph import END, START, StateGraph
from langgraph.graph.message import add_messages

from seamus.config.models import (
    AgentConfig,
    ChatSupervisionConfig,
    DaemonNamingConfig,
    DaemonsConfig,
    InferenceConfig,
    InferenceProvider,
    SteerableConfig,
    SteerableEmptyQueueStrategy,
)
from seamus.config.settings import SystemSettings, SystemSettingsStore, reset_system_settings_store
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.domain.artifacts import SYNTHETIC_MESSAGE_INDICATOR
from seamus.domain.entities import AgentStatus, AttemptTrigger, SessionStatus
from seamus.domain.modes import ModeName, PlanPhase
from seamus.harness.runner import (
    SeamusLangGraphAgent,
    SessionAgentRunner,
    get_runner_registry,
    reset_runner_registry,
)
from seamus.harness.steerable import (
    SteerableChatModel,
    SteerableResponse,
    SteerableToolCall,
    agent_instance_id,
    daemon_instance_id,
    get_steerable_registry,
    reset_steerable_registry,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.harness.supervision import SUPERVISION_DIRECTIVE_KWARG
from seamus.persistence.checkpointer import GitCheckpointSaver
from seamus.persistence.config import get_persistence_settings
from seamus.persistence.events import normalize_event_type_name
from seamus.persistence.workspace import get_workspace_manager, reset_workspace_manager
from seamus.server.app import create_app


class _GraphState(TypedDict):
    messages: Annotated[list[BaseMessage], add_messages]


def _make_steerable_config(*, mode: str = "chat", system_prompt: str = "initial") -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            provider=InferenceProvider.STEERABLE,
            base_url="https://openrouter.ai/api/v1",
            steerable=SteerableConfig(
                empty_queue_strategy=SteerableEmptyQueueStrategy.WAIT,
                wait_timeout=5.0,
            ),
        ),
        model_name="steerable-model",
        mode=mode,
        system_prompt=system_prompt,
    )


def _setup_store(
    monkeypatch: pytest.MonkeyPatch, config: AgentConfig | None = None
) -> tuple[HarnessStore, AgentConfig]:
    monkeypatch.setenv("SEAMUS_PERSISTENCE_ENABLED", "false")
    get_persistence_settings.cache_clear()
    reset_workspace_manager(None)
    cfg = config or _make_steerable_config()
    reset_config_template_store(ConfigTemplateStore(initial_template=cfg))
    reset_system_settings_store(SystemSettingsStore(initial_settings=SystemSettings()))
    reset_runner_registry()
    reset_steerable_registry()
    store = HarnessStore()
    reset_harness_store(store)
    return store, cfg


def _attach_gated_graph_runner(
    store: HarnessStore,
    agent_id: Any,
    session: Any,
    *,
    llm_started: asyncio.Event | None = None,
    allow_llm_finish: asyncio.Event | None = None,
    tool_started: asyncio.Event | None = None,
    allow_tool_finish: asyncio.Event | None = None,
    tool_calls: list[dict[str, Any]] | None = None,
    recorded_invocations: list[list[BaseMessage]] | None = None,
) -> tuple[SessionAgentRunner, dict[str, int]]:
    """Build a runner backed by a real StateGraph + GitCheckpointSaver with controllable gates."""
    counts = {"model": 0, "tool": 0}
    requested_calls = tool_calls or [
        {
            "name": "slow_tool",
            "args": {"step": 1},
            "id": "call-pause-1",
            "type": "tool_call",
        }
    ]
    ws_mgr = get_workspace_manager()
    agent_entity = store.resolve_agent(str(agent_id))
    ws_mgr.create_session_workspace(session, agent_entity)
    saver = GitCheckpointSaver(
        agent_id=session.agent_id,
        session_id=session.id,
        workspace_manager=ws_mgr,
        session=session,
    )

    async def model_node(state: _GraphState) -> dict[str, Any]:
        counts["model"] += 1
        call_idx = counts["model"]
        if recorded_invocations is not None:
            recorded_invocations.append(list(state["messages"]))
        if call_idx == 1:
            if llm_started is not None:
                llm_started.set()
            if allow_llm_finish is not None:
                await allow_llm_finish.wait()
            return {
                "messages": [
                    AIMessage(
                        id=f"ai-{call_idx}",
                        content="",
                        tool_calls=requested_calls,
                    )
                ]
            }
        return {"messages": [AIMessage(id=f"ai-{call_idx}", content="Done after resume.")]}

    async def tools_node(state: _GraphState) -> dict[str, Any]:
        counts["tool"] += 1
        if tool_started is not None:
            tool_started.set()
        if allow_tool_finish is not None:
            await allow_tool_finish.wait()
        return {
            "messages": [
                ToolMessage(
                    id=f"tool-msg-{idx + 1}",
                    content="tool completed",
                    tool_call_id=tc["id"],
                    name=tc["name"],
                )
                for idx, tc in enumerate(requested_calls)
            ]
        }

    def route(state: _GraphState) -> str:
        last = state["messages"][-1]
        if isinstance(last, AIMessage) and getattr(last, "tool_calls", None):
            return "tools"
        return END

    graph = StateGraph(_GraphState)
    graph.add_node("model", model_node)
    graph.add_node("tools", tools_node)
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", route, {"tools": "tools", END: END})
    graph.add_edge("tools", "model")
    compiled = graph.compile(checkpointer=saver)

    lg_agent = SeamusLangGraphAgent(
        name=f"test-pause-{session.id}",
        graph=compiled,
        emit_raw_events=False,
    )
    runner = SessionAgentRunner(session=session, agent=lg_agent, agent_entity=agent_entity)
    runner.checkpointer = saver
    get_runner_registry().set_runner(str(session.id), runner)
    return runner, counts


@pytest.mark.asyncio
async def test_pause_toggle_idle_blocks_input_retry_and_kill_clears_pause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="pause-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="pause-session")

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Toggle ON via empty POST
        r_on = await client.post(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/pause")
        assert r_on.status_code == 200
        assert r_on.json()["paused"] is True

        # Tree and session detail reflect paused=True
        r_tree = await client.get("/api/v-alpha/tree")
        assert r_tree.status_code == 200
        tree_sessions = {s["id"]: s for s in r_tree.json()[0]["sessions"]}
        assert tree_sessions[str(session.id)]["paused"] is True

        r_get = await client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}")
        assert r_get.status_code == 200
        assert r_get.json()["paused"] is True

        # Retry remains disallowed while paused
        r_retry = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/attempts/retry",
            json={"reason": "test"},
        )
        assert r_retry.status_code == 409
        assert "paused" in r_retry.json()["detail"].lower()

        # User input while idle+paused is accepted, auto-unpauses, and runs inference
        import seamus.harness.runner as runner_module
        from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

        monkeypatch.setattr(
            runner_module,
            "SeamusOpenSandboxBackend",
            lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
        )
        agent_inst = get_steerable_registry().get_or_create(
            agent_instance_id(session.id), role="agent"
        )
        agent_inst.push(SteerableResponse(text="Auto-unpaused answer!"))

        r_in = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/input",
            json={"message": "hello while paused"},
        )
        assert r_in.status_code == 202

        runner = get_runner_registry().get_runner(session, agent=agent)
        if runner._active_task is not None:
            await asyncio.wait_for(runner._active_task, timeout=10.0)
        assert session.paused is False

        r_get_unpaused = await client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}")
        assert r_get_unpaused.status_code == 200
        assert r_get_unpaused.json()["paused"] is False

        r_tree_unpaused = await client.get("/api/v-alpha/tree")
        tree_sessions_2 = {s["id"]: s for s in r_tree_unpaused.json()[0]["sessions"]}
        assert tree_sessions_2[str(session.id)]["paused"] is False

        # Re-enable pause cleanly before testing explicit /pause off and kill
        r_on_again = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/pause",
            json={"paused": True},
        )
        assert r_on_again.status_code == 200
        assert r_on_again.json()["paused"] is True

        # Explicit unpause
        r_off = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/pause",
            json={"paused": False},
        )
        assert r_off.status_code == 200
        assert r_off.json()["paused"] is False

        # Pause again, then kill -> kill clears pause and further /pause returns 409
        r_on2 = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/pause",
            json={"paused": True},
        )
        assert r_on2.status_code == 200
        assert r_on2.json()["paused"] is True

        r_kill = await client.post(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/kill")
        assert r_kill.status_code == 200
        assert r_kill.json()["status"] == SessionStatus.KILLED.value
        assert r_kill.json()["paused"] is False

        r_after_kill = await client.post(
            f"/api/v-alpha/agent/{agent.id}/session/{session.id}/pause"
        )
        assert r_after_kill.status_code == 409


@pytest.mark.asyncio
async def test_pause_mid_tool_finishes_tool_and_checkpoints_before_next_inference(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="mid-tool-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="mid-tool-session")

    tool_started = asyncio.Event()
    allow_tool_finish = asyncio.Event()
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        tool_started=tool_started,
        allow_tool_finish=allow_tool_finish,
    )

    queue = runner.broadcaster.subscribe()
    try:
        await runner.dispatch_user_input("run tool")
        await asyncio.wait_for(tool_started.wait(), timeout=5.0)

        # Turn pause ON while tool is executing
        paused_session = await store.set_session_paused_async(
            str(agent.id), str(session.id), paused=True
        )
        assert paused_session.paused is True
        assert runner.is_draining() is True
        assert counts["model"] == 1
        assert counts["tool"] == 1

        # Let currently running tool complete
        allow_tool_finish.set()
        assert runner._active_task is not None
        await asyncio.wait_for(runner._active_task, timeout=5.0)

        # Tool finished and checkpointed, but second inference must NOT have run
        assert counts["tool"] == 1
        assert counts["model"] == 1
        open_thread = session.get_open_thread()
        assert open_thread.status == AgentStatus.AWAITING_USER

        state = await runner.agent.graph.aget_state(
            {"configurable": {"thread_id": open_thread.id.hex}}
        )
        assert state.next == ("model",)
        assert any(isinstance(m, ToolMessage) for m in state.values["messages"])

        # Drain emitted events: no RUN_ERROR and no RUN_FINISHED on pause drain
        seen_events: list[dict[str, Any]] = []
        while not queue.empty():
            ev = queue.get_nowait()
            ev_type = getattr(ev, "type", None) or (
                ev.get("type") if isinstance(ev, dict) else None
            )
            seen_events.append({"type": str(ev_type), "raw": ev})
        assert not any("RUN_ERROR" in e["type"] for e in seen_events)
        assert not any("RUN_FINISHED" in e["type"] for e in seen_events)
        assert any(
            e["type"] == "SESSION_PAUSED" and e["raw"].get("draining") is False for e in seen_events
        )

        # Unpause -> resumes from checkpoint and sends second inference
        await store.set_session_paused_async(str(agent.id), str(session.id), paused=False)
        assert runner._active_task is not None
        await asyncio.wait_for(runner._active_task, timeout=5.0)

        assert counts["model"] == 2
        assert open_thread.status == AgentStatus.AWAITING_USER
        final_state = await runner.agent.graph.aget_state(
            {"configurable": {"thread_id": open_thread.id.hex}}
        )
        assert final_state.next == ()
        assert "Done after resume." in str(final_state.values["messages"][-1].content)
    finally:
        runner.broadcaster.unsubscribe(queue)


@pytest.mark.asyncio
async def test_pause_mid_llm_before_tools_does_not_start_tools(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="mid-llm-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="mid-llm-session")

    llm_started = asyncio.Event()
    allow_llm_finish = asyncio.Event()
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        llm_started=llm_started,
        allow_llm_finish=allow_llm_finish,
    )

    await runner.dispatch_user_input("start llm")
    await asyncio.wait_for(llm_started.wait(), timeout=5.0)

    await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)
    allow_llm_finish.set()
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=5.0)

    # Model checkpointed tool call, but tools node was NOT entered
    assert counts["model"] == 1
    assert counts["tool"] == 0
    open_thread = session.get_open_thread()
    state = await runner.agent.graph.aget_state({"configurable": {"thread_id": open_thread.id.hex}})
    assert state.next == ("tools",)

    # Unpause -> runs tools and second inference
    await store.set_session_paused_async(str(agent.id), str(session.id), paused=False)
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=5.0)
    assert counts["tool"] == 1
    assert counts["model"] == 2


@pytest.mark.asyncio
async def test_pause_on_then_off_before_tool_finishes_continues_automatically(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="toggle-back-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="toggle-back-session")

    tool_started = asyncio.Event()
    allow_tool_finish = asyncio.Event()
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        tool_started=tool_started,
        allow_tool_finish=allow_tool_finish,
    )

    await runner.dispatch_user_input("run")
    await asyncio.wait_for(tool_started.wait(), timeout=5.0)

    await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)
    assert runner.is_draining() is True
    # Turn pause back OFF before tool completes
    await store.set_session_paused_async(str(agent.id), str(session.id), paused=False)
    assert session.paused is False

    allow_tool_finish.set()
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=5.0)
    # Give automatic resume task a tick to schedule/finish if chained
    if runner._active_task is not None:
        await asyncio.wait_for(runner._active_task, timeout=5.0)

    assert counts["model"] == 2
    assert session.get_open_thread().status == AgentStatus.AWAITING_USER


@pytest.mark.asyncio
async def test_reconfigure_while_paused_preserves_phase_and_applies_on_unpause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    cfg = _make_steerable_config(mode=ModeName.PLAN.value, system_prompt="PROMPT_V1")
    store, cfg = _setup_store(monkeypatch, cfg)
    agent = store.create_agent(config=cfg, name="reconf-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="reconf-session")
    # Advance open thread to plan/execute to verify phase preservation on reconfigure
    open_th = session.get_open_thread()
    open_th.mode = ModeName.PLAN.value
    open_th.phase = PlanPhase.EXECUTE.value

    tool_started = asyncio.Event()
    allow_tool_finish = asyncio.Event()
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        tool_started=tool_started,
        allow_tool_finish=allow_tool_finish,
    )

    await runner.dispatch_user_input("work in execute phase")
    await asyncio.wait_for(tool_started.wait(), timeout=5.0)

    await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)
    allow_tool_finish.set()
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=5.0)
    assert counts["model"] == 1

    # Reconfigure execution config (system_prompt) AND naming daemon while paused
    # Note: use steerable runner for resume verification after fork, or stub _build_deep_agent
    new_cfg = session.config.model_copy(
        update={
            "system_prompt": "PROMPT_V2",
            "daemons": DaemonsConfig(
                naming=DaemonNamingConfig(enabled=True, model="steerable-model")
            ),
        },
        deep=True,
    )

    # Queue daemon naming slug to verify deferred/reconfigured daemon execution
    daemon_inst = get_steerable_registry().get_or_create(
        daemon_instance_id(session.id), role="daemon"
    )
    daemon_inst.push(SteerableResponse(text="reconfigured-paused-slug"))

    # Queue steerable agent response for the resumed inference on Attempt #2
    agent_inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    agent_inst.push(SteerableResponse(text="Resumed with V2!"))

    updated = await store.update_session_async(
        str(agent.id), str(session.id), config=new_cfg, name=session.name
    )
    assert updated.paused is True
    assert updated.head_attempt.index == 2
    assert updated.head_attempt.trigger == AttemptTrigger.RECONFIGURE
    new_thread = updated.get_open_thread()
    assert new_thread.mode == ModeName.PLAN.value
    assert new_thread.phase == PlanPhase.EXECUTE.value
    assert updated.config.system_prompt == "PROMPT_V2"

    # Unpause -> resumes Attempt #2 with PROMPT_V2 and runs deferred naming
    resumed_session = await store.set_session_paused_async(
        str(agent.id), str(session.id), paused=False
    )
    assert resumed_session.paused is False
    reloaded_runner = get_runner_registry().get_runner(resumed_session, agent=agent)
    if reloaded_runner._active_task is not None:
        await asyncio.wait_for(reloaded_runner._active_task, timeout=10.0)
    await asyncio.sleep(0.1)

    assert "PROMPT_V2" in reloaded_runner.effective_system_prompt
    assert any(
        "Resumed with V2!" in str(ev.delta)
        for ev in new_thread.events
        if getattr(ev, "delta", None)
    )
    # Naming daemon also ran with the reconfigured daemon setting
    assert daemon_inst.pending_count == 0


@pytest.mark.asyncio
async def test_restart_hydration_skips_paused_session_and_resumes_on_unpause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="restart-pause-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="restart-pause-session")

    tool_started = asyncio.Event()
    allow_tool_finish = asyncio.Event()
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        tool_started=tool_started,
        allow_tool_finish=allow_tool_finish,
    )

    await runner.dispatch_user_input("hello restart")
    await asyncio.wait_for(tool_started.wait(), timeout=5.0)
    await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)
    allow_tool_finish.set()
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=5.0)
    assert counts["model"] == 1

    # Simulate backend restart: fresh store & runner registry, hydrate from SQL
    reset_runner_registry()
    fresh_store = HarnessStore()
    reset_harness_store(fresh_store)
    await fresh_store.hydrate_from_sql()

    hydrated_agent = fresh_store.resolve_agent(str(agent.id))
    hydrated_session = hydrated_agent.sessions[session.id]
    assert hydrated_session.paused is True

    resumed_count = await fresh_store.resume_interrupted_sessions()
    assert resumed_count == 0
    assert hydrated_session.paused is True

    # Queue response for the steerable runner that gets built on unpause
    agent_inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    agent_inst.push(SteerableResponse(text="Resumed after restart!"))
    # Prevent _seed_thread_overlap / real sandbox creation by using StubSandboxBackend
    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )

    await fresh_store.set_session_paused_async(str(agent.id), str(session.id), paused=False)
    fresh_runner = get_runner_registry().get_runner(hydrated_session, agent=hydrated_agent)
    assert fresh_runner._active_task is not None
    await asyncio.wait_for(fresh_runner._active_task, timeout=10.0)

    open_th = hydrated_session.get_open_thread()
    assert open_th.status == AgentStatus.AWAITING_USER
    assert any("Resumed after restart!" in str(getattr(ev, "delta", "")) for ev in open_th.events)


@pytest.mark.asyncio
async def test_pause_before_tool_user_message_cancels_pending_tools_and_auto_unpauses(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    store, cfg = _setup_store(monkeypatch)
    agent = store.create_agent(config=cfg, name="cancel-tools-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="cancel-tools-session")

    llm_started = asyncio.Event()
    allow_llm_finish = asyncio.Event()
    recorded_invocations: list[list[BaseMessage]] = []
    parallel_calls = [
        {"name": "tool_alpha", "args": {"x": 1}, "id": "call-cancel-1", "type": "tool_call"},
        {"name": "tool_beta", "args": {"y": 2}, "id": "call-cancel-2", "type": "tool_call"},
    ]
    runner, counts = _attach_gated_graph_runner(
        store,
        agent.id,
        session,
        llm_started=llm_started,
        allow_llm_finish=allow_llm_finish,
        tool_calls=parallel_calls,
        recorded_invocations=recorded_invocations,
    )

    queue = runner.broadcaster.subscribe()
    try:
        await runner.dispatch_user_input("initial task")
        await asyncio.wait_for(llm_started.wait(), timeout=5.0)

        await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)

        # Sending input while still draining raises SessionBusyError (409)
        with pytest.raises(Exception, match="currently pausing"):
            await runner.dispatch_user_input("too early while draining")

        allow_llm_finish.set()
        assert runner._active_task is not None
        await asyncio.wait_for(runner._active_task, timeout=5.0)

        assert counts["model"] == 1
        assert counts["tool"] == 0
        open_thread = session.get_open_thread()
        state_paused = await runner.agent.graph.aget_state(
            {"configurable": {"thread_id": open_thread.id.hex}}
        )
        assert state_paused.next == ("tools",)

        # Send new user message while paused & drained -> cancels both pending tools + auto-unpauses
        await runner.dispatch_user_input("change direction")
        assert session.paused is False
        assert runner._active_task is not None
        await asyncio.wait_for(runner._active_task, timeout=5.0)

        assert counts["tool"] == 0
        assert counts["model"] == 2
        expected_cancel = f"{SYNTHETIC_MESSAGE_INDICATOR} Cancelled due to user interruption"

        assert len(recorded_invocations) == 2
        second_msgs = recorded_invocations[1]
        tool_msgs = [m for m in second_msgs if isinstance(m, ToolMessage)]
        assert [(m.tool_call_id, m.content) for m in tool_msgs] == [
            ("call-cancel-1", expected_cancel),
            ("call-cancel-2", expected_cancel),
        ]
        assert isinstance(second_msgs[-1], HumanMessage)
        assert "change direction" in str(second_msgs[-1].content)

        # Verify TOOL_CALL_RESULT events + SESSION_PAUSED(paused=False) were persisted/broadcast
        result_events = [
            ev
            for ev in open_thread.events
            if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else None))
            == "TOOL_CALL_RESULT"
        ]
        assert len(result_events) == 2
        assert all(ev["content"] == expected_cancel for ev in result_events)

        broadcasted: list[Any] = []
        while not queue.empty():
            broadcasted.append(queue.get_nowait())
        assert any(
            isinstance(ev, dict)
            and ev.get("type") == "SESSION_PAUSED"
            and ev.get("paused") is False
            for ev in broadcasted
        )
        assert (
            sum(
                1
                for ev in broadcasted
                if isinstance(ev, dict)
                and ev.get("type") == "TOOL_CALL_RESULT"
                and ev.get("content") == expected_cancel
            )
            == 2
        )
    finally:
        runner.broadcaster.unsubscribe(queue)


@pytest.mark.asyncio
async def test_pause_reconfigure_then_user_message_cancels_pending_tools_on_forked_attempt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # The gated `SteerableChatModel._astream` below patches every steerable instance,
    # including the Chat supervision prep daemon; disable chat supervision so only the
    # scripted agent model participates in this cancellation scenario.
    store, cfg = _setup_store(
        monkeypatch,
        _make_steerable_config().model_copy(
            update={"chat_supervision": ChatSupervisionConfig(enabled=False)}, deep=True
        ),
    )
    agent = store.create_agent(config=cfg, name="reconf-cancel-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="reconf-cancel-session")

    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )

    llm_entered = asyncio.Event()
    allow_llm_exit = asyncio.Event()
    original_astream = SteerableChatModel._astream

    async def gated_astream(self: SteerableChatModel, *args: Any, **kwargs: Any) -> Any:
        if not llm_entered.is_set():
            llm_entered.set()
            await asyncio.wait_for(allow_llm_exit.wait(), timeout=5.0)
        async for chunk in original_astream(self, *args, **kwargs):
            yield chunk

    monkeypatch.setattr(SteerableChatModel, "_astream", gated_astream)

    agent_inst = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    agent_inst.push(
        SteerableResponse(
            tool_calls=[
                SteerableToolCall(
                    name="write_file",
                    args={"file_path": "/workspace/x.txt", "content": "x"},
                )
            ]
        )
    )

    runner = get_runner_registry().get_runner(session, agent=agent)
    await runner.dispatch_user_input("initial prompt")
    await asyncio.wait_for(llm_entered.wait(), timeout=5.0)
    await store.set_session_paused_async(str(agent.id), str(session.id), paused=True)
    allow_llm_exit.set()
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=10.0)

    new_cfg = session.config.model_copy(
        update={"system_prompt": "RECONFIG_BEFORE_CANCEL"}, deep=True
    )
    agent_inst.push(SteerableResponse(text="Handled new prompt after cancelling pending tool!"))

    updated = await store.update_session_async(
        str(agent.id), str(session.id), config=new_cfg, name=session.name
    )
    assert updated.paused is True
    assert updated.head_attempt.index == 2
    forked_thread = updated.get_open_thread()

    reloaded_runner = get_runner_registry().get_runner(updated, agent=agent)
    await reloaded_runner.dispatch_user_input("skip that tool and answer")
    assert updated.paused is False
    assert reloaded_runner._active_task is not None
    await asyncio.wait_for(reloaded_runner._active_task, timeout=10.0)

    expected_cancel = f"{SYNTHETIC_MESSAGE_INDICATOR} Cancelled due to user interruption"
    last_msgs = agent_inst.last_invocation or []
    assert any(
        getattr(m, "type", None) == "system" and "RECONFIG_BEFORE_CANCEL" in str(m.content)
        for m in last_msgs
    )
    assert any(isinstance(m, ToolMessage) and expected_cancel in str(m.content) for m in last_msgs)
    assert any(
        isinstance(m, HumanMessage) and "skip that tool and answer" in str(m.content)
        for m in last_msgs
    )
    assert any(
        (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, dict) else None))
        == "TOOL_CALL_RESULT"
        for ev in forked_thread.events
    )


def _make_budget_config(**budget_kwargs: Any) -> AgentConfig:
    """Steerable config carrying a small session token budget."""
    from seamus.config.models import BudgetConfig, BudgetRule

    cfg = _make_steerable_config(mode=ModeName.CHAT.value)
    # Background daemons share the steerable queue and would consume/time-out scripted
    # responses; budget accounting is the only concern in these tests.
    cfg.chat_supervision = ChatSupervisionConfig(enabled=False)
    cfg.daemons = DaemonsConfig(naming=DaemonNamingConfig(enabled=False))
    rule = BudgetRule(scope="session", token_limit=100, token_kind="total", thresholds=[0.5])
    cfg.budget = BudgetConfig(rules=[rule], on_exhausted="pause", **budget_kwargs)
    return cfg


@pytest.mark.asyncio
async def test_budget_exhaustion_pauses_once_and_unpause_does_not_repause(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A budget drain pauses the session; a later user turn must not immediately re-pause."""
    store, cfg = _setup_store(monkeypatch, _make_budget_config())
    agent = store.create_agent(config=cfg, name="budget-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="budget-session")

    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )

    agent_fixture = get_steerable_registry().get_or_create(
        agent_instance_id(session.id), role="agent"
    )
    # Turn 1 crosses the 50% threshold (60 of 100 tokens), turn 2 exceeds the allowance.
    agent_fixture.push(SteerableResponse(text="half way", input_tokens=50, output_tokens=10))
    agent_fixture.push(SteerableResponse(text="over budget", input_tokens=60, output_tokens=10))
    agent_fixture.push(SteerableResponse(text="free running", input_tokens=10, output_tokens=5))

    runner = get_runner_registry().get_runner(session, agent=agent)
    await runner.dispatch_user_input("first turn")
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=15.0)

    event_types = [normalize_event_type_name(ev) for ev in session.get_open_thread().events]
    assert "BUDGET_THRESHOLD" in event_types
    assert "BUDGET_EXHAUSTED" not in event_types
    assert session.paused is False

    await runner.dispatch_user_input("second turn")
    await asyncio.wait_for(runner._active_task, timeout=15.0)

    event_types = [normalize_event_type_name(ev) for ev in session.get_open_thread().events]
    assert "BUDGET_EXHAUSTED" in event_types
    assert session.paused is True
    # Budget pause must not schedule an automatic wake.
    assert runner._pending_pause_wake is False

    # A user message auto-unpauses the session; the latch keeps it running.
    await runner.dispatch_user_input("third turn")
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=15.0)
    assert session.paused is False


@pytest.mark.asyncio
async def test_budget_advisory_reaches_the_model_on_the_next_turn(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A threshold crossed on one turn must be reported to the model on the next one."""
    from seamus.config.models import BudgetConfig, BudgetRule

    cfg = _make_steerable_config(mode=ModeName.CHAT.value)
    cfg.chat_supervision = ChatSupervisionConfig(enabled=False)
    cfg.daemons = DaemonsConfig(naming=DaemonNamingConfig(enabled=False))
    cfg.budget = BudgetConfig(
        rules=[BudgetRule(scope="session", token_limit=1000, token_kind="total", thresholds=[0.5])],
        on_exhausted="pause",
    )
    store, cfg = _setup_store(monkeypatch, cfg)
    agent = store.create_agent(config=cfg, name="budget-advisory-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="budget-advisory-session")

    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )

    fixture = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    # Turn 1 crosses the 50% report-at threshold; turn 2 must be told about it.
    fixture.push(SteerableResponse(text="first", input_tokens=400, output_tokens=200))
    fixture.push(SteerableResponse(text="second", input_tokens=50, output_tokens=50))

    runner = get_runner_registry().get_runner(session, agent=agent)
    await runner.dispatch_user_input("first turn")
    assert runner._active_task is not None
    await asyncio.wait_for(runner._active_task, timeout=15.0)

    event_types = [normalize_event_type_name(ev) for ev in session.get_open_thread().events]
    assert "BUDGET_THRESHOLD" in event_types
    first_turn_invocations = len(fixture.invocations)

    await runner.dispatch_user_input("second turn")
    await asyncio.wait_for(runner._active_task, timeout=15.0)

    # The advisory queued by turn 1's crossing has to survive the meter re-seed that starts
    # turn 2 and show up as a supervisory directive in that turn's model input.
    second_turn_invocations = fixture.invocations[first_turn_invocations:]
    assert second_turn_invocations, "the second turn never reached the model"
    advisories = [
        msg
        for invocation in second_turn_invocations
        for msg in invocation
        if (getattr(msg, "additional_kwargs", {}) or {}).get(SUPERVISION_DIRECTIVE_KWARG)
    ]
    assert advisories, "the crossed threshold produced no advisory message"
    assert "Budget status" in str(advisories[0].content)
    assert "60% used" in str(advisories[0].content)


@pytest.mark.asyncio
async def test_threshold_advisory_example_delivers_advisories_end_to_end(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run `examples/steerable/budgeting/01-threshold-advisory.json` and assert delivery."""
    import json
    from pathlib import Path

    from seamus.config.models import BudgetConfig, BudgetRule

    showcase = Path("examples/steerable/budgeting/01-threshold-advisory.json")
    payload = json.loads(showcase.read_text(encoding="utf-8"))

    cfg = _make_steerable_config(mode=ModeName.CHAT.value)
    cfg.chat_supervision = ChatSupervisionConfig(enabled=False)
    cfg.daemons = DaemonsConfig(naming=DaemonNamingConfig(enabled=False))
    # Limits mirror the README table for this queue.
    cfg.budget = BudgetConfig(
        rules=[
            BudgetRule(
                scope="session",
                token_limit=10000,
                token_kind="total",
                thresholds=[0.5, 0.8],
            )
        ],
        on_exhausted="pause",
        when_over_budget="nothing",
    )
    store, cfg = _setup_store(monkeypatch, cfg)
    agent = store.create_agent(config=cfg, name="budget-example-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="budget-example-session")

    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )

    fixture = get_steerable_registry().get_or_create(agent_instance_id(session.id), role="agent")
    for item in payload["responses"]:
        fixture.push(SteerableResponse.model_validate(item))

    runner = get_runner_registry().get_runner(session, agent=agent)
    for turn in range(len(payload["responses"])):
        await runner.dispatch_user_input(f"turn {turn + 1}")
        assert runner._active_task is not None
        await asyncio.wait_for(runner._active_task, timeout=20.0)

    thread = session.get_open_thread()
    assert thread is not None
    budget_events = [
        normalize_event_type_name(ev)
        for ev in thread.events
        if normalize_event_type_name(ev).startswith("BUDGET")
    ]
    # Both report-at thresholds fire exactly once, and the queue stays under 100%.
    assert budget_events.count("BUDGET_THRESHOLD") == 2
    assert "BUDGET_EXHAUSTED" not in budget_events
    assert session.paused is False

    snapshot = runner._budget.snapshot()
    assert snapshot.rules[0].counter == 8900.0
    assert snapshot.rules[0].thresholds_fired == [0.5, 0.8]

    advisories = [
        msg
        for invocation in fixture.invocations
        for msg in invocation
        if (getattr(msg, "additional_kwargs", {}) or {}).get(SUPERVISION_DIRECTIVE_KWARG)
    ]
    assert advisories, "the example's thresholds produced no advisory message"
    text = "\n".join(str(msg.content) for msg in advisories)
    assert "50% used" in text
    assert "80% used" in text


@pytest.mark.asyncio
async def test_budget_endpoints_reset_and_extend(monkeypatch: pytest.MonkeyPatch) -> None:
    """Reset zeroes the enforced counter; extend raises the limit and clears the latch."""
    store, cfg = _setup_store(monkeypatch, _make_budget_config())
    agent = store.create_agent(config=cfg, name="budget-api-agent")
    session = store.create_session(agent_identifier=str(agent.id), name="budget-api-session")

    import seamus.harness.runner as runner_module
    from tests.e2e.stub_sandbox import StubSandboxBackend, StubSandboxSettings

    monkeypatch.setattr(
        runner_module,
        "SeamusOpenSandboxBackend",
        lambda **kwargs: StubSandboxBackend(**{**kwargs, "settings": StubSandboxSettings()}),
    )
    # Budget mutations require a live runner.
    get_runner_registry().get_runner(session, agent=agent)

    app = create_app()
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        base = f"/api/v-alpha/agent/{agent.id}/session/{session.id}/budget"

        r_reset = await client.post(f"{base}/reset")
        assert r_reset.status_code == 200
        assert r_reset.json()["rules"][0]["counter"] == 0.0

        r_extend = await client.post(f"{base}/extend", json={"token_limit": 500})
        assert r_extend.status_code == 200
        assert r_extend.json()["rules"][0]["limit"] == 500.0

        r_disable = await client.post(f"{base}/disable")
        assert r_disable.status_code == 200
        assert r_disable.json()["disabled"] is True
