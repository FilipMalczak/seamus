"""Unit and integration tests for the session transcript export renderer and route."""

from __future__ import annotations

from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel

from seamus.config.models import AgentConfig, InferenceConfig, InferenceFormat
from seamus.config.settings import (
    SystemSettings,
    SystemSettingsStore,
    reset_system_settings_store,
)
from seamus.config.template import ConfigTemplateStore, reset_config_template_store
from seamus.domain.artifacts import (
    SUPERVISORY_MESSAGE_INDICATOR,
    SYNTHETIC_MESSAGE_INDICATOR,
)
from seamus.domain.entities import (
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    Session,
    Thread,
)
from seamus.export.transcript import (
    DEFAULT_PRESET,
    PRESETS,
    BranchMarker,
    Rewound,
    TimelineBubble,
    TranscriptContext,
    TranscriptOptions,
    build_session_timeline,
    render_transcript,
)
from seamus.harness.messages import aggregate_events_to_chat_messages
from seamus.harness.runner import reset_runner_registry
from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
from seamus.server.app import create_app
from seamus.server.schemas import ChatMessageResponse

# --------------------------------------------------------------------------------------
# Fixtures
# --------------------------------------------------------------------------------------


def _config(model: str = "openai/gpt-oss-120b") -> AgentConfig:
    return AgentConfig(
        inference=InferenceConfig(
            format=InferenceFormat.OPENAI,
            base_url="https://openrouter.ai/api/v1",
            credential="test-api-key",
        ),
        model_name=model,
    )


def _turn(user_id: str, text: str) -> list[dict[str, Any]]:
    asst_id = f"a-{user_id}"
    return [
        {"type": "USER_MESSAGE", "id": user_id, "content": text},
        {"type": "TEXT_MESSAGE_START", "message_id": asst_id, "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": asst_id, "delta": f"reply {text}"},
        {"type": "TEXT_MESSAGE_END", "message_id": asst_id},
    ]


def _timeline_from_messages(messages: list[ChatMessageResponse]) -> list[TimelineBubble]:
    from seamus.harness.messages import extract_typed_bubbles

    items: list[TimelineBubble] = []
    for bubble_id, msg_index, kind in extract_typed_bubbles(messages):
        message = messages[msg_index]
        resolved = "thread_transition" if kind == "transition" else kind
        if kind == "transition" and message.attemptTransition is not None:
            resolved = "attempt_transition"
        part = None
        for candidate in message.parts or []:
            if candidate.id == bubble_id:
                part = candidate
                break
        items.append(
            TimelineBubble(bubble_id=bubble_id, kind=resolved, message=message, part=part)  # type: ignore[arg-type]
        )
    return items


def _context(**overrides: Any) -> TranscriptContext:
    base: dict[str, Any] = {
        "agent_name": "seamus",
        "session_name": "export-demo",
        "session_id": str(uuid4()),
        "attempt_index": 2,
        "attempt_count": 2,
        "attempt_status": "ACTIVE",
        "thread_count": 3,
        "model_name": "openai/gpt-oss-120b",
        "provider_format": "openai",
        "created_at": "2026-12-11 18:00 UTC",
        "last_touched_at": "2026-12-11 18:42 UTC",
        "usage": {
            "input_tokens": 1234,
            "output_tokens": 2100,
            "cached_input_tokens": 8000,
            "reasoning_tokens": 900,
            "cost_usd": 0.0123,
            "cost_sources": ["provider"],
        },
    }
    base.update(overrides)
    return TranscriptContext(**base)


# --------------------------------------------------------------------------------------
# Renderer: header
# --------------------------------------------------------------------------------------


def test_header_renders_session_usage_and_provenance() -> None:
    text = render_transcript([], PRESETS["showcase"], _context())
    assert "### Session: export-demo · Attempt #2/2" in text
    assert "**Model:** `openai/gpt-oss-120b` via `openai`" in text
    assert "**Tokens:** 1,234 in / 2,100 out (cached 8,000, reasoning 900)" in text
    assert "**Cost:** $0.0123 (provider)" in text
    assert "**Threads:** 3 · **Status:** ACTIVE" in text
    assert "**Started:** 2026-12-11 18:00 UTC · **Last activity:** 2026-12-11 18:42 UTC" in text
    assert text.endswith("---\n")


def test_header_is_omitted_when_disabled_or_context_missing() -> None:
    no_header = TranscriptOptions(include_header=False)
    assert "### Session" not in render_transcript([], no_header, _context())
    assert "### Session" not in render_transcript([], PRESETS["showcase"], None)


@pytest.mark.parametrize(
    ("cost", "sources", "expected"),
    [
        (None, [], "**Cost:** — (unavailable)"),
        (0, ["estimated"], "**Cost:** $0.00 (estimated)"),
        (0.00001, ["estimated", "provider"], "**Cost:** < $0.0001 (mixed)"),
    ],
)
def test_cost_placeholders(cost: float | None, sources: list[str], expected: str) -> None:
    ctx = _context(
        usage={
            "input_tokens": 1,
            "output_tokens": 1,
            "cost_usd": cost,
            "cost_sources": sources,
        }
    )
    assert expected in render_transcript([], PRESETS["showcase"], ctx)


# --------------------------------------------------------------------------------------
# Renderer: elements
# --------------------------------------------------------------------------------------


def test_user_and_assistant_labels_are_grouped_per_run() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            *_turn("u1", "First"),
            {
                "type": "TEXT_MESSAGE_START",
                "message_id": "a-extra",
                "role": "assistant",
            },
            {
                "type": "TEXT_MESSAGE_CONTENT",
                "message_id": "a-extra",
                "delta": "Second paragraph",
            },
            {"type": "TEXT_MESSAGE_END", "message_id": "a-extra"},
        ]
    )
    text = render_transcript(_timeline_from_messages(messages), PRESETS["showcase"], None)
    assert "# User\n\nFirst" in text
    assert text.count("# Assistant") == 1
    assert "reply First\n\nSecond paragraph" in text


def test_speakers_render_as_level_one_headings() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            *_turn("u1", "Ask"),
            {
                "type": "USER_MESSAGE",
                "id": "sup",
                "content": f"{SUPERVISORY_MESSAGE_INDICATOR} Keep going",
            },
            {
                "type": "USER_MESSAGE",
                "id": "syn",
                "content": f"{SYNTHETIC_MESSAGE_INDICATOR} Button clicked",
            },
        ]
    )
    text = render_transcript(_timeline_from_messages(messages), PRESETS["showcase"], None)
    lines = [line for line in text.split("\n") if line.startswith("#")]
    assert lines == ["# User", "# Assistant", "# Supervisor", "# Synthetic event"]


def test_pr_preset_keeps_events_and_drops_metadata() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            *_turn("u1", "Ask"),
            {"type": "RUN_ERROR", "message": "boom", "error_type": "ValueError"},
            {
                "type": "HEALTH_SIGNAL",
                "id": "e1",
                "signal_id": "s1",
                "family": "loop",
                "kind": "repeat",
                "severity": "warning",
                "summary": "Repeating the same tool call",
            },
            {
                "type": "USER_MESSAGE",
                "id": "guidance",
                "content": f"{SUPERVISORY_MESSAGE_INDICATOR} Try a different approach",
            },
        ]
    )
    items = _timeline_from_messages(messages)
    text = render_transcript(items, PRESETS["pr"], _context())
    assert "# User" in text
    assert "> **Run error** (ValueError) — boom" in text
    # The health signal row is a harness diagnostic, so PR mode hides it...
    assert "> **Health**" not in text
    # ...but the guidance it produced is a supervisory message and stays.
    assert "# Supervisor" in text
    assert "Try a different approach" in text
    assert "### Session" not in text
    assert "_1 reasoning section" not in text
    assert "<details>" not in text


def test_thread_and_attempt_markers() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {
                "type": "THREAD_TRANSITION",
                "thread_id": "t-2",
                "thread_name": "execute",
                "mode": "plan",
                "phase": "execute",
                "is_first": False,
            },
            {
                "type": "ATTEMPT_TRANSITION",
                "to_attempt_id": "att-2",
                "to_attempt_index": 2,
                "from_attempt_id": "att-1",
                "from_attempt_index": 1,
                "trigger": "retry",
                "trigger_reason": "manual retry",
            },
        ]
    )
    text = render_transcript(_timeline_from_messages(messages), PRESETS["showcase"], None)
    assert "--- **Thread:** `execute` · plan/execute ---" in text
    assert "--- **Attempt #1 forked here → Attempt #2** · manual retry ---" in text


def test_failed_attempt_marker_includes_error_type_and_reason() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {
                "type": "ATTEMPT_TRANSITION",
                "to_attempt_id": "att-2",
                "to_attempt_index": 2,
                "from_attempt_id": "att-1",
                "from_attempt_index": 1,
                "trigger": "recovery",
                "from_attempt_status": "FAILED",
                "failure_error_type": "APITimeoutError",
                "failure_reason": "Request timed out",
            }
        ]
    )
    text = render_transcript(_timeline_from_messages(messages), PRESETS["showcase"], None)
    assert (
        "--- **Attempt #1 failed here** · Auto-recovered as Attempt #2"
        " · `APITimeoutError` · Request timed out ---"
    ) in text


def test_synthetic_and_supervisory_messages_are_marked_and_filterable() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {
                "type": "USER_MESSAGE",
                "id": "s1",
                "content": f"{SYNTHETIC_MESSAGE_INDICATOR} Click submitted",
            },
            {
                "type": "USER_MESSAGE",
                "id": "s2",
                "content": f"{SUPERVISORY_MESSAGE_INDICATOR} Wrap up the plan",
            },
        ]
    )
    items = _timeline_from_messages(messages)
    text = render_transcript(items, PRESETS["showcase"], None)
    assert text.count("# Synthetic event") == 1
    assert "Click submitted" in text
    assert text.count("# Supervisor") == 1
    assert "Wrap up the plan" in text
    assert SYNTHETIC_MESSAGE_INDICATOR not in text
    assert SUPERVISORY_MESSAGE_INDICATOR not in text

    filtered = TranscriptOptions(include_synthetic=False, include_supervisory=False)
    assert render_transcript(items, filtered, None) == ""


def test_reasoning_and_tool_calls_follow_their_toggles() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {"type": "REASONING_START", "message_id": "r1"},
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "Thinking"},
            {"type": "REASONING_END", "message_id": "r1"},
            {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "list_files"},
            {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
            {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": "ok"},
        ]
    )
    items = _timeline_from_messages(messages)
    assert render_transcript(items, PRESETS["showcase"], None) == ""

    text = render_transcript(items, PRESETS["audit"], None)
    assert "> **Reasoning**" in text
    assert "> Thinking" in text
    assert "- Tool: `list_files` (done)" in text


def test_artifact_line_uses_resolved_title_with_fallback() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
            {"type": "ARTIFACT_CREATED", "artifact_id": "uuid-1", "kind": "forms"},
        ]
    )
    items = _timeline_from_messages(messages)
    ctx = _context(artifact_titles={"uuid-1": "Deployment form"})
    assert "- Artifact: forms “Deployment form”" in render_transcript(
        items, PRESETS["showcase"], ctx
    )
    assert "- Artifact: forms “uuid-1”" in render_transcript(items, PRESETS["showcase"], None)


def test_run_error_inference_stopped_and_health_render_conditionally() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {"type": "RUN_ERROR", "message": "boom", "error_type": "ValueError"},
            {"type": "RUN_STARTED", "run_id": "r1"},
            {"type": "REASONING_START", "message_id": "r1"},
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "Hmm"},
            {"type": "REASONING_END", "message_id": "r1"},
            {"type": "RUN_FINISHED"},
        ]
    )
    items = _timeline_from_messages(messages)
    text = render_transcript(items, PRESETS["showcase"], None)
    assert "> **Run error** (ValueError) — boom" in text
    assert "_Inference stopped: empty response (last part: reasoning)._" in text

    no_errors = TranscriptOptions(include_errors=False, include_inference_stopped=False)
    assert render_transcript(items, no_errors, None) == ""


def test_health_is_off_by_default_and_on_in_audit() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {
                "type": "HEALTH_SIGNAL",
                "id": "e1",
                "signal_id": "s1",
                "family": "loop",
                "kind": "repeat",
                "severity": "warning",
                "summary": "Repeating the same tool call",
            },
            {
                "type": "HEALTH_INTERVENTION",
                "signal_id": "s1",
                "id": "i1",
                "summary": "Interrupted the loop",
                "status": "applied",
            },
        ]
    )
    items = _timeline_from_messages(messages)
    assert "**Health**" not in render_transcript(items, PRESETS["showcase"], None)
    text = render_transcript(items, PRESETS["audit"], None)
    assert "> **Health** warning · repeat — Repeating the same tool call" in text
    assert "> Fix: Interrupted the loop (applied)" in text


def test_hidden_gap_summary_uses_ui_pluralisation() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            *_turn("u1", "one"),
            {"type": "REASONING_START", "message_id": "r1"},
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "hmm"},
            {"type": "REASONING_END", "message_id": "r1"},
            {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "read"},
            {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
            *_turn("u2", "two"),
        ]
    )
    items = _timeline_from_messages(messages)
    from seamus.harness.messages import compute_hidden_before_map

    hidden, _trailing = compute_hidden_before_map(
        messages, include_reasoning=False, include_tool_calls=False
    )
    items = [
        TimelineBubble(
            bubble_id=item.bubble_id,
            kind=item.kind,
            message=item.message,
            part=item.part,
            hidden_before=hidden.get(item.bubble_id),
        )
        if isinstance(item, TimelineBubble)
        else item
        for item in items
    ]
    text = render_transcript(items, PRESETS["showcase"], None)
    assert "_1 reasoning section, 1 tool call_" in text


def test_timestamps_are_appended_only_when_enabled() -> None:
    messages = aggregate_events_to_chat_messages(
        [{"type": "USER_MESSAGE", "id": "u1", "content": "hi", "timestamp": 1765459200000}]
    )
    items = _timeline_from_messages(messages)
    assert " · 2025-12-11" not in render_transcript(items, PRESETS["showcase"], None)
    assert " · 2025-12-11" in render_transcript(items, PRESETS["audit"], None)


def test_truncation_keeps_both_ends_around_the_elision_marker() -> None:
    messages = aggregate_events_to_chat_messages(
        [{"type": "USER_MESSAGE", "id": "u1", "content": "H" * 15 + "T" * 15}]
    )
    items = _timeline_from_messages(messages)
    text = render_transcript(items, TranscriptOptions(max_message_chars=10), None)
    # floor(10 / 2) leading chars, ceil(10 / 2) trailing chars.
    assert "H" * 5 in text
    assert "T" * 5 in text
    assert "_[… elided 20 characters]_" in text
    assert "H" * 6 not in text
    assert "T" * 6 not in text
    assert text.index("HHHHH") < text.index("elided") < text.index("TTTTT")
    assert "H" * 15 + "T" * 15 in render_transcript(
        items, TranscriptOptions(max_message_chars=0), None
    )


def test_truncation_rounds_the_odd_budget_up_at_the_tail() -> None:
    messages = aggregate_events_to_chat_messages(
        [{"type": "USER_MESSAGE", "id": "u1", "content": "H" * 15 + "T" * 15}]
    )
    items = _timeline_from_messages(messages)
    text = render_transcript(items, TranscriptOptions(max_message_chars=7), None)
    # 7 // 2 = 3 leading, 7 - 3 = 4 trailing: the budget is spent exactly.
    assert "H" * 3 in text and "H" * 4 not in text
    assert "T" * 4 in text and "T" * 5 not in text
    # Every kept character is accounted for.
    assert "elided 23 characters" in text


def test_default_length_cap_is_one_thousand() -> None:
    assert TranscriptOptions().max_message_chars == 1000
    assert PRESETS["pr"].max_message_chars == 1000
    messages = aggregate_events_to_chat_messages(
        [{"type": "USER_MESSAGE", "id": "u1", "content": "x" * 1500}]
    )
    text = render_transcript(_timeline_from_messages(messages), PRESETS["pr"], None)
    assert "elided 500 characters" in text


# --------------------------------------------------------------------------------------
# Renderer: rewound regions and branch markers
# --------------------------------------------------------------------------------------


def _rewound_block() -> Rewound:
    inner = _timeline_from_messages(aggregate_events_to_chat_messages([*_turn("u9", "discarded")]))
    return Rewound(items=list(inner), to_attempt_index=2, trigger="retry", trigger_reason="manual")


def test_rewound_regions_render_collapsed_details() -> None:
    text = render_transcript([_rewound_block()], PRESETS["showcase"], None)
    assert "<details>\n<summary>⤺ Rewound 2 messages before Attempt #2 (retry)</summary>" in text
    assert "> *Discarded by the fork — kept here for provenance.*" in text
    assert "# User\n\ndiscarded" in text
    assert text.rstrip().endswith("</details>")


def test_rewound_regions_can_collapse_to_one_line() -> None:
    text = render_transcript([_rewound_block()], PRESETS["minimal"], None)
    assert text.strip() == "_⤺ Rewound 2 messages before Attempt #2 (retry)._"


def test_nested_rewound_blocks_nest_details() -> None:
    outer = Rewound(items=[_rewound_block()], to_attempt_index=3, trigger="retry")
    text = render_transcript([outer], PRESETS["showcase"], None)
    assert text.count("<details>") == 2
    assert text.count("</details>") == 2


def test_branch_marker_is_anchored_to_its_bubble() -> None:
    messages = aggregate_events_to_chat_messages([*_turn("u1", "one")])
    items = _timeline_from_messages(messages)
    ctx = _context(
        branches=(BranchMarker("u1", "parent-session", "after"),),
    )
    text = render_transcript(items, PRESETS["showcase"], ctx)
    assert "↳ *Branched off from session “parent-session” here*" in text
    assert text.index("# User") < text.index("↳ *Branched off")

    missing = _context(branches=(BranchMarker("nope", "parent-session", "after"),))
    assert "Branched off" not in render_transcript(items, PRESETS["showcase"], missing)


def test_render_always_ends_with_exactly_one_newline() -> None:
    messages = aggregate_events_to_chat_messages([*_turn("u1", "one")])
    text = render_transcript(_timeline_from_messages(messages), PRESETS["showcase"], _context())
    assert text.endswith("\n") and not text.endswith("\n\n")


# --------------------------------------------------------------------------------------
# Merge: the user's A11 A12 [A13] A21 A22 A23 example
# --------------------------------------------------------------------------------------


def _build_session_chain() -> tuple[Session, Attempt, Attempt]:
    session = Session(agent_id=uuid4(), config=_config())
    att1 = session.head_attempt
    th1 = session.get_open_thread()
    th1.append_event({"type": "THREAD_TRANSITION", "thread_id": str(th1.id), "is_first": True})
    for user_id in ("u11", "u12", "u13"):
        for event in _turn(user_id, user_id):
            th1.append_event(event)
    att1.status = AttemptStatus.FAILED
    th1.is_open = False

    th2 = Thread(
        name="retry-thread",
        mode="plan",
        phase="execute",
        parent_thread_id=th1.id,
        parent_event_cutoff=8,
    )
    att2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=att1.id,
        trigger=AttemptTrigger.RETRY,
        config=_config(),
        threads={th2.id: th2},
    )
    th2.events = [
        {
            "type": "ATTEMPT_TRANSITION",
            "to_attempt_id": str(att2.id),
            "to_attempt_index": 2,
            "from_attempt_id": str(att1.id),
            "from_attempt_index": 1,
            "trigger": "retry",
        },
        *[event for user_id in ("u21", "u22", "u23") for event in _turn(user_id, user_id)],
    ]
    session.attempts[att2.id] = att2
    session.head_attempt_id = att2.id
    return session, att1, att2


def _bubble_ids(items: list[Any]) -> list[str]:
    out: list[str] = []
    for item in items:
        if isinstance(item, TimelineBubble):
            out.append(item.bubble_id)
        else:
            out.append("[")
            out.extend(_bubble_ids(item.items))
            out.append("]")
    return out


def test_merge_reproduces_the_shared_prefix_exactly_once() -> None:
    session, att1, _att2 = _build_session_chain()
    first_tid = next(iter(att1.threads))
    timeline = build_session_timeline(session)
    ids = _bubble_ids(timeline)
    assert ids == [
        f"transition-{first_tid}",
        "u11",
        "a-u11",
        "u12",
        "a-u12",
        "[",
        "u13",
        "a-u13",
        "]",
        "attempt-transition-" + str(session.head_attempt_id),
        "u21",
        "a-u21",
        "u22",
        "a-u22",
        "u23",
        "a-u23",
    ]


def test_merge_renders_the_dropped_tail_inside_details() -> None:
    session, _att1, _att2 = _build_session_chain()
    text = render_transcript(build_session_timeline(session), PRESETS["showcase"], None)
    assert text.index("reply u12") < text.index("<details>") < text.index("reply u13")
    assert text.index("reply u13") < text.index("Attempt #1 forked here")
    assert text.rstrip().endswith("reply u23")


def test_merge_nests_deep_rewinds_without_duplicating_content() -> None:
    session, _att1, att2 = _build_session_chain()
    th2 = next(iter(att2.threads.values()))
    th3 = Thread(
        name="rewind-thread",
        mode="plan",
        phase="execute",
        parent_thread_id=th2.id,
        parent_event_cutoff=5,
    )
    att3 = Attempt(
        session_id=session.id,
        index=3,
        parent_attempt_id=att2.id,
        trigger=AttemptTrigger.RETRY,
        config=_config(),
        threads={th3.id: th3},
    )
    th3.events = [
        {
            "type": "ATTEMPT_TRANSITION",
            "to_attempt_id": str(att3.id),
            "to_attempt_index": 3,
            "from_attempt_id": str(att2.id),
            "from_attempt_index": 2,
            "trigger": "retry",
        },
        *_turn("u31", "u31"),
    ]
    session.attempts[att3.id] = att3
    session.head_attempt_id = att3.id

    timeline = build_session_timeline(session)
    text = render_transcript(timeline, PRESETS["showcase"], None)
    assert text.count("reply u21") == 1
    assert text.count("reply u13") == 1
    assert "Attempt #2 forked here" in text
    assert "Attempt #1 forked here" in text
    assert text.count("<details>") == text.count("</details>")


def test_merge_falls_back_to_append_when_the_fork_cannot_be_located() -> None:
    session = Session(agent_id=uuid4(), config=_config())
    att1 = session.head_attempt
    th1 = session.get_open_thread()
    for event in _turn("u1", "u1"):
        th1.append_event(event)
    th1.is_open = False

    th2 = Thread(name="orphan", mode="plan", parent_thread_id=th1.id, parent_event_cutoff=2)
    att2 = Attempt(
        session_id=session.id,
        index=2,
        parent_attempt_id=att1.id,
        trigger=AttemptTrigger.RETRY,
        config=_config(),
        threads={th2.id: th2},
    )
    # The transition points at an unrelated attempt id, so no marker matches.
    th2.events = [
        {
            "type": "ATTEMPT_TRANSITION",
            "to_attempt_id": str(uuid4()),
            "to_attempt_index": 2,
            "trigger": "retry",
        },
        *_turn("u2", "u2"),
    ]
    session.attempts[att2.id] = att2
    session.head_attempt_id = att2.id

    timeline = build_session_timeline(session)
    ids = _bubble_ids(timeline)
    assert ids.count("u1") == 1
    assert ids.index("u2") > ids.index("u1")
    # The inherited prefix is re-emitted by the child's own render, so no Rewound block is needed.
    assert not any(isinstance(item, Rewound) for item in timeline)


def test_timeline_is_empty_without_attempts() -> None:
    class _Empty(BaseModel):
        attempts: dict[UUID, Attempt] = {}

    assert build_session_timeline(_Empty()) == []


# --------------------------------------------------------------------------------------
# Route
# --------------------------------------------------------------------------------------


@pytest.fixture(autouse=True)
def reset_globals() -> None:
    template = _config()
    reset_config_template_store(ConfigTemplateStore(initial_template=template))
    reset_system_settings_store(
        SystemSettingsStore(
            initial_settings=SystemSettings(
                api_batch_size=50, ui_batch_size=200, memory_batch_size=300
            )
        )
    )
    reset_harness_store(HarnessStore())
    reset_runner_registry()


@pytest.fixture
def client() -> TestClient:
    return TestClient(create_app())


def _seed_session() -> tuple[Any, Session]:
    store = get_harness_store()
    agent = store.create_agent(config=_config(), name="test-agent")
    session = store.create_session(str(agent.id), name="test-session")
    thread = session.get_open_thread()
    for event in _turn("u1", "hello"):
        thread.append_event(event)
    return agent, session


def test_route_returns_markdown_with_default_preset(client: TestClient) -> None:
    agent, session = _seed_session()
    res = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript")
    assert res.status_code == 200
    assert res.headers["content-type"].startswith("text/markdown")
    assert "# User" in res.text
    assert "hello" in res.text
    # The default preset is `pr`: a PR body gets the conversation, not metadata.
    assert "### Session" not in res.text


def test_pr_preset_is_the_default_and_keeps_only_events() -> None:
    pr = PRESETS["pr"]
    assert DEFAULT_PRESET == "pr"
    assert pr.include_errors
    assert pr.include_synthetic
    assert pr.include_inference_stopped
    assert pr.include_supervisory
    assert pr.max_message_chars == 1000
    # Health *signal rows* are diagnostics about the harness, not conversation;
    # the guidance messages they produce arrive as supervisory messages above.
    assert not pr.include_health
    assert not pr.include_header
    assert not pr.include_artifacts
    assert not pr.include_hidden_summaries
    assert not pr.include_rewound
    assert not pr.include_reasoning
    assert not pr.include_tool_calls
    assert not pr.include_timestamps
    # Daemon answers are harness audit output, not what the agent did.
    assert not pr.include_daemons
    assert not PRESETS["minimal"].include_daemons
    assert PRESETS["showcase"].include_daemons
    assert PRESETS["audit"].include_daemons


def test_route_preset_and_explicit_override(client: TestClient) -> None:
    agent, session = _seed_session()
    minimal = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript?preset=minimal"
    )
    assert minimal.status_code == 200
    assert "### Session" not in minimal.text
    assert "hello" in minimal.text

    override = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript"
        "?preset=minimal&include_header=true"
    )
    assert "### Session" in override.text


def test_route_include_daemons_override(client: TestClient) -> None:
    agent, session = _seed_session()
    thread = session.get_open_thread()
    for event in _daemon_message():
        thread.append_event(event)
    base = f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript"

    # `pr` excludes them, but an explicit override wins in both directions.
    default = client.get(base)
    assert default.status_code == 200
    assert "thread-naming-answer" not in default.text

    included = client.get(f"{base}?preset=pr&include_daemons=true")
    assert included.status_code == 200
    assert "# Thread Naming daemon" in included.text
    assert "thread-naming-answer" in included.text

    excluded = client.get(f"{base}?preset=showcase&include_daemons=false")
    assert excluded.status_code == 200
    assert "thread-naming-answer" not in excluded.text


def test_route_rejects_unknown_preset_and_missing_session(client: TestClient) -> None:
    agent, session = _seed_session()
    bad = client.get(f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript?preset=nope")
    assert bad.status_code == 400
    missing = client.get(f"/api/v-alpha/agent/{agent.id}/session/{uuid4()}/transcript")
    assert missing.status_code == 404


def test_route_joins_artifact_titles(client: TestClient, tmp_path: Path) -> None:
    agent, session = _seed_session()
    thread = session.get_open_thread()
    thread.append_event({"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"})
    thread.append_event({"type": "ARTIFACT_CREATED", "artifact_id": "uuid-9", "kind": "forms"})

    res = client.get(
        f"/api/v-alpha/agent/{agent.id}/session/{session.id}/transcript?preset=showcase"
    )
    assert res.status_code == 200
    # No artifact directory on disk here, so the uuid is the fallback title.
    assert "- Artifact: forms “uuid-9”" in res.text


def _daemon_message() -> list[dict[str, Any]]:
    metadata = {"daemon": {"kind": "naming", "label": "Thread Naming", "scope": "thread"}}
    return [
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "d1",
            "role": "system",
            "metadata": metadata,
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "d1",
            "delta": "thread-naming-answer",
            "metadata": metadata,
        },
        {"type": "TEXT_MESSAGE_END", "message_id": "d1", "metadata": metadata},
    ]


def test_daemon_answers_render_and_are_filterable() -> None:
    messages = aggregate_events_to_chat_messages([*_turn("u1", "go"), *_daemon_message()])
    items = _timeline_from_messages(messages)

    text = render_transcript(items, PRESETS["showcase"], None)
    assert "# Thread Naming daemon" in text
    assert "thread-naming-answer" in text

    # Minimal and PR presets are for pasting: daemon audits stay out.
    for preset in ("pr", "minimal"):
        preset_text = render_transcript(items, PRESETS[preset], None)
        assert "thread-naming-answer" not in preset_text

    filtered = render_transcript(items, TranscriptOptions(include_daemons=False), None)
    assert "thread-naming-answer" not in filtered
