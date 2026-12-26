"""Unit tests for session health monitoring, recovery ladder, and seed plumbing."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from langchain_core.messages import AIMessage, HumanMessage
from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import Checkpoint
from pydantic import SecretStr

from seamus.config.models import (
    AgentConfig,
    HealthJudgeConfig,
    HealthMode,
    InferenceProvider,
    SessionHealthConfig,
)
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.health import (
    ErrorDisposition,
    HealthJudgeAction,
    ResponderKind,
    SessionHealthMiddleware,
    SessionHealthSupervisor,
    SignalKind,
    classify_provider_error,
    classify_transient_provider_error,
    derive_session_seed,
    infer_tool_result_is_error,
    is_seed_unsupported_error,
)
from seamus.harness.health_judge import parse_health_judge_decision
from seamus.harness.messages import (
    aggregate_events_to_chat_messages,
    extract_branchable_bubbles,
    paginate_chat_messages,
)
from seamus.harness.prompt import build_effective_system_prompt
from seamus.harness.runner import ReasoningChatOpenAI
from seamus.harness.supervision import SUPERVISION_DIRECTIVE_KWARG
from seamus.persistence.checkpointer import GitCheckpointSaver
from seamus.persistence.events import NON_PERSISTED_EVENT_TYPES, STRUCTURAL_FLUSH_TYPES


def test_derive_session_seed_is_deterministic_and_31bit() -> None:
    sid = uuid4()
    s0 = derive_session_seed(sid, 0)
    s0_again = derive_session_seed(sid, 0)
    s1 = derive_session_seed(sid, 1)
    s2 = derive_session_seed(sid, 2)

    assert s0 == s0_again
    assert len({s0, s1, s2}) == 3
    for val in (s0, s1, s2):
        assert 0 <= val <= 0x7FFFFFFF


def test_reasoning_chat_openai_injects_seed_only_when_enabled() -> None:
    llm = ReasoningChatOpenAI(
        model="openai/gpt-oss-120b",
        api_key=SecretStr("sk-test"),
        base_url="https://openrouter.ai/api/v1",
    )
    llm._provider = InferenceProvider.OPENROUTER
    llm._seed_value = 123456
    llm._seed_enabled = True

    payload = llm._get_request_payload([HumanMessage(content="hi")])
    assert payload["seed"] == 123456

    llm._seed_enabled = False
    payload_disabled = llm._get_request_payload([HumanMessage(content="hi")])
    assert "seed" not in payload_disabled

    llm._seed_enabled = True
    llm._provider = InferenceProvider.OLLAMA
    payload_ollama = llm._get_request_payload([HumanMessage(content="hi")])
    assert "seed" not in payload_ollama


def test_config_fingerprint_excludes_health_and_keeps_resample_k() -> None:
    base = AgentConfig()
    assert base.health.mode == HealthMode.OBSERVE
    assert base.inference.resample_k == 0

    toggled_health = base.copy_with_overrides(
        AgentConfig(health=SessionHealthConfig(mode=HealthMode.ACTIVE))
    )
    assert toggled_health.health.mode == HealthMode.ACTIVE
    assert base.execution_fingerprint() == toggled_health.execution_fingerprint()

    reseeded = base.model_copy(deep=True)
    reseeded.inference.resample_k = 1
    assert base.execution_fingerprint() != reseeded.execution_fingerprint()

    # Legacy daemons.autocontinue migrates into health.judge and is excluded from fingerprint
    migrated = AgentConfig.model_validate(
        {
            "daemons": {
                "autocontinue": {
                    "enabled": True,
                    "provider": {"format": "openrouter"},
                    "model": "google/gemini-2.5-flash",
                }
            }
        }
    )
    assert migrated.health.judge.enabled is True
    assert migrated.health.judge.provider is not None
    assert migrated.health.judge.provider.provider == InferenceProvider.OPENROUTER
    assert migrated.health.judge.model == "google/gemini-2.5-flash"
    assert base.execution_fingerprint() == migrated.execution_fingerprint()


def test_error_disposition_classification_and_seed_unsupported() -> None:
    class RateLimitError(Exception):
        status_code = 429

    class BadRequestError(Exception):
        status_code = 400

    class AuthenticationError(Exception):
        status_code = 401

    class CustomProviderError(Exception):
        pass

    class SteerableQueueEmptyError(Exception):
        pass

    assert (
        classify_provider_error(RateLimitError("Rate limit reached"))[0]
        == ErrorDisposition.TRANSIENT
    )
    assert (
        classify_provider_error(RateLimitError("Exceeded your current quota"))[0]
        == ErrorDisposition.PERMANENT
    )
    assert (
        classify_provider_error(AuthenticationError("Invalid token"))[0]
        == ErrorDisposition.PERMANENT
    )
    assert (
        classify_provider_error(SteerableQueueEmptyError("No queued responses"))[0]
        == ErrorDisposition.PERMANENT
    )
    assert (
        classify_provider_error(CustomProviderError("mystery glitch"))[0]
        == ErrorDisposition.AMBIGUOUS
    )
    assert classify_transient_provider_error(RateLimitError("Rate limit reached"))[0] is True
    assert (
        classify_transient_provider_error(RateLimitError("Exceeded your current quota"))[0] is False
    )
    assert is_seed_unsupported_error(BadRequestError("Unknown parameter: 'seed'")) is True
    assert is_seed_unsupported_error(BadRequestError("Invalid model")) is False


def test_parse_health_judge_decision_structured_and_fallback() -> None:
    d_reseed = parse_health_judge_decision(
        '```json\n{"action": "retry_with_reseed", "reason": "bad", "delay_seconds": 2}\n```',
        entry_point="crash",
    )
    assert d_reseed.action == HealthJudgeAction.RETRY_WITH_RESEED
    assert d_reseed.delay_seconds == 2.0

    # INJECT_GUIDANCE normalizes to RETRY_CLEAN_POINT on crash entry point
    d_crash_inject = parse_health_judge_decision(
        '{"action": "inject_guidance", "guidance_note": "check file first"}',
        entry_point="crash",
    )
    assert d_crash_inject.action == HealthJudgeAction.RETRY_CLEAN_POINT
    assert d_crash_inject.guidance_note == "check file first"

    # FAIL normalizes to PAUSE_CONSULT on pre_pause_stall entry point
    d_stall_fail = parse_health_judge_decision(
        '{"action": "fail", "reason": "needs user"}',
        entry_point="pre_pause_stall",
    )
    assert d_stall_fail.action == HealthJudgeAction.PAUSE_CONSULT

    # Loose yes/no backward compatibility
    assert (
        parse_health_judge_decision("YES", entry_point="crash").action
        == HealthJudgeAction.RETRY_CLEAN_POINT
    )
    assert parse_health_judge_decision("NO", entry_point="crash").action == HealthJudgeAction.FAIL


def test_infer_tool_result_is_error() -> None:
    assert infer_tool_result_is_error({"is_error": True}, "ok") is True
    assert infer_tool_result_is_error({"status": "error"}, "ok") is True
    assert infer_tool_result_is_error({}, "Error: path not found") is True
    assert infer_tool_result_is_error({}, "boom\n[Command failed with exit code 1]") is True
    assert infer_tool_result_is_error({}, "all good\n[Command succeeded with exit code 0]") is False


def test_observe_mode_records_signal_without_mutating_guidance_or_bans() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(mode=HealthMode.OBSERVE, identical_call_threshold=3),
    )
    for i in range(3):
        dec = sup.on_tool_call_completed(
            tool_name="execute",
            args={"command": "pwd"},
            result_text="/workspace",
            is_error=False,
            workspace_sha="abc",
            mode="chat",
            phase=None,
        )
        if i < 2:
            assert dec.events == []
        else:
            assert len(dec.events) == 2
            assert dec.events[0]["type"] == "HEALTH_SIGNAL"
            assert dec.events[0]["kind"] == SignalKind.IDENTICAL_TOOL_CALL.value
            assert dec.events[1]["type"] == "HEALTH_INTERVENTION"
            assert dec.events[1]["status"] == "observed_only"
            assert sup.get_active_guidance_notes() == []
            assert sup.temporary_disabled_tools == set()
            assert dec.request_drain is None
            assert sup.score < 100.0


def test_pre_pause_stall_drains_to_judge_when_enabled() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(
            mode=HealthMode.ACTIVE,
            identical_call_threshold=3,
            max_interventions_per_attempt=3,
            max_reseed_forks_per_session=0,
            judge=HealthJudgeConfig(enabled=True, max_judge_interventions_per_session=2),
        ),
    )
    # 1..3 -> R2, 4+5 -> R6, 6+7 -> Stage 3 drain "judge"
    for _ in range(6):
        sup.on_tool_call_completed(
            tool_name="read_file",
            args={"file_path": "/workspace/missing.txt"},
            result_text="Error: path not found",
            is_error=True,
            workspace_sha="abc",
            mode="chat",
            phase=None,
        )
    dec = sup.on_tool_call_completed(
        tool_name="read_file",
        args={"file_path": "/workspace/missing.txt"},
        result_text="Error: path not found",
        is_error=True,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    assert dec.request_drain == "judge"
    assert dec.stall_signal is not None
    assert any(ev.get("type") == "HEALTH_SIGNAL" for ev in dec.events)


def test_active_mode_ladder_escalation_and_recovery() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(
            mode=HealthMode.ACTIVE,
            identical_call_threshold=3,
            max_interventions_per_attempt=4,
            max_reseed_forks_per_session=1,
            judge=HealthJudgeConfig(enabled=False),
        ),
    )
    schemas: dict[str, Any] = {
        "read_file": {
            "properties": {"file_path": {}, "offset": {}, "limit": {}},
        }
    }

    # Calls 1..3 -> R2 EvidenceNote
    for _ in range(3):
        d1 = sup.on_tool_call_completed(
            tool_name="read_file",
            args={"file_path": "/workspace/missing.txt"},
            result_text="Error: path not found",
            is_error=True,
            workspace_sha="abc",
            mode="chat",
            phase=None,
            available_tool_schemas=schemas,
        )
    assert d1.events[1]["responder"] == ResponderKind.EVIDENCE_NOTE.value
    assert len(sup.get_active_guidance_notes()) == 1
    assert "offset" in sup.get_active_guidance_notes()[0]

    # Call 4 (cooldown), Call 5 -> R6 ToolkitSwap
    sup.on_tool_call_completed(
        tool_name="read_file",
        args={"file_path": "/workspace/missing.txt"},
        result_text="Error: path not found",
        is_error=True,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    d2 = sup.on_tool_call_completed(
        tool_name="read_file",
        args={"file_path": "/workspace/missing.txt"},
        result_text="Error: path not found",
        is_error=True,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    assert d2.events[1]["responder"] == ResponderKind.TOOLKIT_SWAP.value
    assert "read_file" in sup.temporary_disabled_tools

    # Call 6 (cooldown), Call 7 -> R4-B + R5 CleanPointReseed drain
    sup.on_tool_call_completed(
        tool_name="read_file",
        args={"file_path": "/workspace/missing.txt"},
        result_text="Error: path not found",
        is_error=True,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    d3 = sup.on_tool_call_completed(
        tool_name="read_file",
        args={"file_path": "/workspace/missing.txt"},
        result_text="Error: path not found",
        is_error=True,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    assert d3.events[1]["responder"] == ResponderKind.CLEAN_POINT_RESEED.value
    assert d3.request_drain == "reseed"

    # Simulate Attempt #2 reset with exhausted reseed forks -> escalates to R7 PauseConsult
    sup.reset_for_new_attempt(
        resample_k=1,
        reseed_forks_this_session=1,
        initial_guidance=d3.reseed_note,
    )
    assert sup.get_active_guidance_notes() == [d3.reseed_note]
    # First non-error varied call clears reseed carryover
    sup.on_tool_call_completed(
        tool_name="ls",
        args={"path": "/workspace"},
        result_text="notes.md",
        is_error=False,
        workspace_sha="abc",
        mode="chat",
        phase=None,
    )
    assert sup.get_active_guidance_notes() == []


def test_workspace_stagnation_suppressed_in_plan_discuss_and_make() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(
            mode=HealthMode.ACTIVE,
            loop_detection=False,
            workspace_stagnation_turns=3,
        ),
    )
    for i in range(4):
        dec = sup.on_tool_call_completed(
            tool_name="execute",
            args={"command": f"echo {i}"},
            result_text=f"{i}",
            is_error=False,
            workspace_sha="same-sha",
            mode="plan",
            phase="discuss",
        )
        assert dec.events == []

    # Same in chat mode triggers WORKSPACE_STAGNATION
    sup_chat = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(
            mode=HealthMode.ACTIVE,
            loop_detection=False,
            workspace_stagnation_turns=3,
        ),
    )
    last_dec = None
    for i in range(3):
        last_dec = sup_chat.on_tool_call_completed(
            tool_name="execute",
            args={"command": f"echo {i}"},
            result_text=f"{i}",
            is_error=False,
            workspace_sha="same-sha",
            mode="chat",
            phase=None,
        )
    assert last_dec is not None and len(last_dec.events) == 2
    assert last_dec.events[0]["kind"] == SignalKind.WORKSPACE_STAGNATION.value


def test_empty_turn_autocontinue_and_exempt_tools() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(mode=HealthMode.ACTIVE, max_empty_continues=1),
    )
    # Exempt tool does not fire
    exempt_dec = sup.on_run_finished(
        had_error=False,
        saw_text_since_last_non_text=False,
        saw_artifact_since_last_non_text=False,
        last_non_text_kind="tool_call",
        last_tool_name="wait_for_click",
        is_paused=False,
        has_pending_transition=False,
        has_pending_wait=False,
    )
    assert exempt_dec.events == []

    # Non-exempt tool fires AUTO_CONTINUE once, then budget caps on 2nd
    dec1 = sup.on_run_finished(
        had_error=False,
        saw_text_since_last_non_text=False,
        saw_artifact_since_last_non_text=False,
        last_non_text_kind="tool_call",
        last_tool_name="execute",
        is_paused=False,
        has_pending_transition=False,
        has_pending_wait=False,
    )
    assert dec1.auto_continue_message is not None
    assert dec1.auto_continue_message.startswith(SUPERVISORY_MESSAGE_INDICATOR)
    assert SYNTHETIC_MESSAGE_INDICATOR not in dec1.auto_continue_message
    assert dec1.events[1]["status"] == "applied"

    dec2 = sup.on_run_finished(
        had_error=False,
        saw_text_since_last_non_text=False,
        saw_artifact_since_last_non_text=False,
        last_non_text_kind="tool_call",
        last_tool_name="execute",
        is_paused=False,
        has_pending_transition=False,
        has_pending_wait=False,
    )
    assert dec2.auto_continue_message is None
    assert dec2.events[1]["status"] == "skipped_budget"


def test_prompt_conditional_supervisory_explanation_and_rehydration() -> None:
    xml_without = build_effective_system_prompt(
        include_dynamic_context=True,
        include_supervisory_messages=False,
    )
    assert "<session_health_guidance>" not in xml_without
    assert SUPERVISORY_MESSAGE_INDICATOR not in xml_without

    xml_with = build_effective_system_prompt(
        include_dynamic_context=True,
        include_supervisory_messages=True,
    )
    assert "<session_health_guidance>" not in xml_with
    assert SUPERVISORY_MESSAGE_INDICATOR in xml_with
    assert "does NOT come from the human user" in xml_with
    assert "authoritative" in xml_with

    assert "HEALTH_SIGNAL" in STRUCTURAL_FLUSH_TYPES
    assert "HEALTH_INTERVENTION" in STRUCTURAL_FLUSH_TYPES
    assert "HEALTH_UPDATED" in NON_PERSISTED_EVENT_TYPES

    events: list[dict[str, Any]] = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "hi"},
        {
            "type": "HEALTH_SIGNAL",
            "id": "hsig-s1",
            "signal_id": "s1",
            "family": "model_loop",
            "kind": "identical_tool_call",
            "severity": "warning",
            "summary": "Repeated pwd 3x",
            "evidence": {"tool_name": "execute", "count": 3},
            "score": 85,
            "mode": "active",
            "timestamp": "2026-12-08T00:00:00Z",
        },
        {
            "type": "HEALTH_INTERVENTION",
            "id": "hint-i1",
            "intervention_id": "i1",
            "signal_id": "s1",
            "responder": "evidence_note",
            "status": "applied",
            "summary": "Injected guidance",
            "details": {"guidance_note": "FACTS: ..."},
            "score": 85,
            "mode": "active",
            "timestamp": "2026-12-08T00:00:01Z",
        },
    ]

    msgs = aggregate_events_to_chat_messages(events)
    assert len(msgs) == 2
    assert msgs[1].healthEvent is not None
    assert msgs[1].healthEvent.signalId == "s1"
    assert msgs[1].healthEvent.responder == "evidence_note"
    assert msgs[1].healthEvent.interventionStatus == "applied"

    # include_health=False filters health cards cleanly
    page_hidden = paginate_chat_messages(msgs, include_health=False)
    assert len(page_hidden.messages) == 1

    # Rehydration restores score, intervention count, and ledger
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(mode=HealthMode.ACTIVE),
    )
    sup.rehydrate_from_events(events, prior_reseed_count=1)
    assert sup.score < 100.0
    assert sup.interventions_this_attempt == 1
    assert sup.reseed_forks_this_session == 1
    assert len(sup.get_snapshot().incidents) == 2


def test_rewind_plan_ignores_health_events() -> None:
    saver = GitCheckpointSaver(agent_id=uuid4(), session_id=uuid4())
    tid = uuid4().hex
    cfg: RunnableConfig = {"configurable": {"thread_id": tid, "checkpoint_ns": ""}}
    cp = cast(
        Checkpoint,
        {
            "v": 1,
            "id": "cp-1",
            "ts": "2026-12-08T00:00:00Z",
            "channel_values": {"messages": [HumanMessage(id="u1", content="hello")]},
            "channel_versions": {"messages": 1},
            "versions_seen": {},
            "updated_channels": [],
        },
    )
    saver.put(
        cfg,
        cp,
        {"source": "loop", "step": 1},
        {},
    )
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "hello"},
        {"type": "HEALTH_SIGNAL", "id": "hsig-1", "signal_id": "1", "summary": "loop"},
        {"type": "HEALTH_INTERVENTION", "id": "hint-1", "signal_id": "1", "summary": "note"},
    ]
    selected, keep, _ = saver._compute_rewind_plan(tid, events)
    assert selected == "cp-1"
    assert "cp-1" in keep


def test_steerable_showcase_queues_are_valid() -> None:
    from seamus.harness.steerable import SteerableResponse

    showcase_dir = Path("examples/steerable/session-health")
    files = sorted(showcase_dir.glob("*.json"))
    assert len(files) == 8
    for path in files:
        data = json.loads(path.read_text(encoding="utf-8"))
        assert isinstance(data.get("responses"), list) and len(data["responses"]) >= 3
        for item in data["responses"]:
            parsed = SteerableResponse.model_validate(item)
            assert parsed is not None


@pytest.mark.asyncio
async def test_health_middleware_injects_one_shot_supervisory_directives_with_tool_safety() -> None:
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(mode=HealthMode.ACTIVE),
    )
    emitted: list[tuple[str, str]] = []

    async def on_directive(text: str, msg_id: str) -> None:
        emitted.append((text, msg_id))

    async def emit_events(_evs: Any) -> None:
        return None

    mw = SessionHealthMiddleware(
        get_supervisor=lambda: sup,
        emit_events=emit_events,
        is_aborting=lambda: False,
        on_directive=on_directive,
    )

    # Queue judge guidance and verify deferral when pending tool calls exist
    sup.apply_judge_guidance("Switch from grep to reading the module directly.")
    pending_tool_state = {
        "messages": [
            HumanMessage(content="investigate"),
            AIMessage(
                content="",
                tool_calls=[{"id": "tc-1", "name": "grep", "args": {"pattern": "foo"}}],
            ),
        ]
    }
    assert await mw.abefore_model(cast(Any, pending_tool_state), cast(Any, None)) is None
    assert sup.has_pending_directives()

    # Once tool calls are answered, abefore_model drains and injects once
    clean_state = {"messages": [HumanMessage(content="investigate")]}
    update = await mw.abefore_model(cast(Any, clean_state), cast(Any, None))
    assert update is not None
    msgs = update["messages"]
    assert len(msgs) == 1
    assert isinstance(msgs[0], HumanMessage)
    assert str(msgs[0].content).startswith(f"{SUPERVISORY_MESSAGE_INDICATOR}\n")
    assert "Switch from grep" in str(msgs[0].content)
    assert msgs[0].additional_kwargs.get(SUPERVISION_DIRECTIVE_KWARG) is True
    assert len(emitted) == 1
    assert emitted[0] == (str(msgs[0].content), str(msgs[0].id))

    # Drained — subsequent call injects nothing
    assert await mw.abefore_model(cast(Any, clean_state), cast(Any, None)) is None


def test_supervisory_messages_excluded_from_user_bubbles_and_naming_formatter() -> None:
    sup_text = f"{SUPERVISORY_MESSAGE_INDICATOR}\n**Session health directive:**\nChange approach."
    events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "u1", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u1", "delta": "Fix the bug"},
        {"type": "TEXT_MESSAGE_END", "message_id": "u1"},
        {"type": "TEXT_MESSAGE_START", "message_id": "s1", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "s1", "delta": sup_text},
        {"type": "TEXT_MESSAGE_END", "message_id": "s1"},
    ]
    bubbles = extract_branchable_bubbles(events, synthetic_indicator=SYNTHETIC_MESSAGE_INDICATOR)
    by_id = {b.rep_id: b for b in bubbles}
    assert by_id["u1"].item_type == "user_message"
    assert by_id["s1"].item_type == "system_event"

    transcript = format_thread_history(events)
    assert "Fix the bug" in transcript
    assert SUPERVISORY_MESSAGE_INDICATOR not in transcript
    assert "Session health directive" not in transcript


def test_subagent_lane_events_are_structurally_flushed() -> None:
    """Subagent lane events must flush inline so lane ordering survives persistence."""
    for event_type in (
        "STEP_STARTED",
        "STEP_FINISHED",
        "SUBAGENT_STARTED",
        "SUBAGENT_FINISHED",
        "SUBAGENT_ERROR",
    ):
        assert event_type in STRUCTURAL_FLUSH_TYPES


# ---------------------------------------------------------------------------
# 0105: Session Health Grounding & False-Positive Fixes
# ---------------------------------------------------------------------------


def test_distinct_successful_edit_file_calls_do_not_trip_identical_output() -> None:
    """Distinct successful edit_file calls must not trip identical_tool_output."""
    sup = SessionHealthSupervisor(
        session_id=uuid4(),
        config=SessionHealthConfig(mode=HealthMode.ACTIVE, identical_output_threshold=3),
    )
    boilerplate = "Successfully replaced 1 instance(s) of the string in '/projects/seamus/app.py'"
    for idx in range(4):
        dec = sup.on_tool_call_completed(
            tool_name="edit_file",
            args={
                "file_path": "/projects/seamus/app.py",
                "old_string": f"a{idx}",
                "new_string": f"b{idx}",
            },
            result_text=boilerplate,
            is_error=False,
            workspace_sha=f"sha-{idx}",
            mode="plan",
            phase="execute",
        )
        assert not any(
            ev.get("kind") == SignalKind.IDENTICAL_TOOL_OUTPUT.value for ev in dec.events
        )

    # Identical failing edit_file calls STILL trip error/loop detection.
    err_signals: list[dict[str, Any]] = []
    for _ in range(3):
        dec = sup.on_tool_call_completed(
            tool_name="edit_file",
            args={
                "file_path": "/projects/seamus/app.py",
                "old_string": "missing",
                "new_string": "x",
            },
            result_text="Error: String 'missing' not found",
            is_error=True,
            workspace_sha="sha-err",
            mode="plan",
            phase="execute",
        )
        err_signals.extend(ev for ev in dec.events if ev.get("type") == "HEALTH_SIGNAL")
    assert err_signals


def test_compute_workspace_digest_tracks_mounted_external_repo_changes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """_compute_workspace_digest hashes mounted /projects/<name> repos in addition to /workspace."""
    from seamus.config.models import InferenceConfig
    from seamus.domain.entities import Session
    from seamus.harness.runner import SessionAgentRunner
    from seamus.persistence import external_repo as ext_mod
    from seamus.persistence import workspace as ws_mod

    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    (ws_dir / "plan.md").write_text("# Plan\n", encoding="utf-8")

    projects_dir = tmp_path / "projects"
    repo_dir = projects_dir / "seamus"
    repo_dir.mkdir(parents=True)
    target_file = repo_dir / "app.py"
    target_file.write_text("print('v1')\n", encoding="utf-8")

    class _FakeWsMgr:
        def get_session_data_dir(self, _aid: Any, _sid: Any) -> Path:
            return ws_dir

    class _FakeExtMgr:
        def get_session_projects_dir(self, _aid: Any, _sid: Any) -> Path:
            return projects_dir

    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(inference=InferenceConfig(provider=InferenceProvider.STEERABLE)),
    )
    runner = SessionAgentRunner(session)

    monkeypatch.setattr(ws_mod, "get_workspace_manager", lambda: _FakeWsMgr())
    monkeypatch.setattr(ext_mod, "get_external_repo_manager", lambda: _FakeExtMgr())
    monkeypatch.setattr("seamus.harness.runner.get_workspace_manager", lambda: _FakeWsMgr())
    monkeypatch.setattr("seamus.harness.runner.get_external_repo_manager", lambda: _FakeExtMgr())

    digest_before = runner._compute_workspace_digest()
    assert digest_before is not None

    # Mutating only the mounted external repo (leaving /workspace untouched) changes the digest.
    target_file.write_text("print('v2 - updated content')\n", encoding="utf-8")
    digest_after = runner._compute_workspace_digest()
    assert digest_after != digest_before


def test_resolve_clean_reseed_target_avoids_rewinding_to_proceed_in_plan_execute() -> None:
    """In plan/execute after mutations, reseed cuts at the last clean bubble, not Proceed."""
    from seamus.config.models import InferenceConfig
    from seamus.domain.entities import Session, Thread
    from seamus.harness.runner import SessionAgentRunner

    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(inference=InferenceConfig(provider=InferenceProvider.STEERABLE)),
    )
    thread = Thread(mode="plan", phase="execute")
    session.head_attempt.threads[thread.id] = thread
    thread.append_event({"type": "TEXT_MESSAGE_START", "message_id": "u-proceed", "role": "user"})
    thread.append_event(
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u-proceed", "delta": "Proceed"}
    )
    thread.append_event({"type": "TEXT_MESSAGE_END", "message_id": "u-proceed"})
    thread.append_event(
        {"type": "TOOL_CALL_START", "tool_call_id": "tc-1", "tool_call_name": "edit_file"}
    )
    thread.append_event({"type": "TOOL_CALL_END", "tool_call_id": "tc-1"})
    thread.append_event({"type": "TOOL_CALL_RESULT", "tool_call_id": "tc-1", "content": "ok"})

    runner = SessionAgentRunner(session)
    target = runner._resolve_clean_reseed_target(thread)
    assert target is not None
    _, target_id, item_type = target
    assert target_id == "tc-1"
    assert item_type == "tool_call"


def test_format_health_judge_payload_includes_ground_truth(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """HealthJudge payload includes plan excerpt, todos, and execute supervision record."""
    from seamus.config.models import InferenceConfig
    from seamus.domain.entities import Session, Thread, TodoItem
    from seamus.harness.health_judge import format_health_judge_payload
    from seamus.harness.runner import SessionAgentRunner

    ws_dir = tmp_path / "workspace"
    ws_dir.mkdir()
    (ws_dir / "plan.md").write_text("# Approved Plan\n- Step 1: edit app.py\n", encoding="utf-8")

    class _FakeWsMgr:
        def get_session_data_dir(self, _aid: Any, _sid: Any) -> Path:
            return ws_dir

        def get_session_artifacts_dir(self, _aid: Any, _sid: Any) -> Path:
            return tmp_path / "artifacts"

    monkeypatch.setattr(
        "seamus.harness.execution_context.get_workspace_manager", lambda: _FakeWsMgr()
    )

    session = Session(
        agent_id=uuid4(),
        config=AgentConfig(inference=InferenceConfig(provider=InferenceProvider.STEERABLE)),
    )
    thread = Thread(mode="plan", phase="execute")
    thread.todos.append(TodoItem(id="a1b2", content="Implement feature", status="done"))
    session.head_attempt.threads[thread.id] = thread

    runner = SessionAgentRunner(session)
    runner._last_execute_supervision_record = {
        "phase": "execute",
        "assessment": "on_track",
        "plan_progress": {"completed": ["Step 1"], "in_progress": [], "remaining": []},
    }

    payload = format_health_judge_payload(runner, thread, entry_point="pre_pause_stall")
    assert "Execution Ground Truth:" in payload
    assert "Approved Plan" in payload
    assert "[DONE] (a1b2) Implement feature" in payload
    assert '"assessment": "on_track"' in payload


def test_format_thread_history_ignores_daemon_answers() -> None:
    daemon_meta = {"daemon": {"kind": "health_judge", "label": "Health Judge", "scope": "thread"}}
    events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "u1", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u1", "delta": "Fix the bug"},
        {"type": "TEXT_MESSAGE_END", "message_id": "u1"},
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "d1",
            "role": "system",
            "metadata": daemon_meta,
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "d1",
            "delta": '{"action": "pause_consult"}',
            "metadata": daemon_meta,
        },
        {"type": "TEXT_MESSAGE_END", "message_id": "d1", "metadata": daemon_meta},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "Fixed."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]
    transcript = format_thread_history(events)
    assert "Fix the bug" in transcript
    assert "Fixed." in transcript
    assert "pause_consult" not in transcript


def test_find_last_successful_bubble_ignores_daemon_answers() -> None:
    from seamus.domain.entities import Session
    from seamus.harness.health_judge import find_last_successful_bubble

    cfg = AgentConfig(inference={"credential": "test-key"})  # type: ignore[arg-type]
    session = Session(agent_id=uuid4(), config=cfg)
    thread = session.create_thread()
    daemon_meta = {"daemon": {"kind": "naming", "label": "Thread Naming", "scope": "thread"}}
    thread.events = [
        {"type": "USER_INPUT", "message_id": "u1", "content": "step 1"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "ok"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "d1",
            "role": "system",
            "metadata": daemon_meta,
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "d1",
            "delta": "some-thread-slug",
            "metadata": daemon_meta,
        },
        {"type": "TEXT_MESSAGE_END", "message_id": "d1", "metadata": daemon_meta},
    ]

    found = find_last_successful_bubble(thread)
    assert found is not None
    target_id, item_type = found
    # The retry anchor stays on the assistant reply, never on the daemon answer.
    assert target_id == "a1"
    assert item_type == "bot_message"
