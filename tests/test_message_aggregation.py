"""Unit tests for event-to-bubble aggregation, bubble extraction, and pagination."""

from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR
from seamus.harness.messages import (
    aggregate_events_to_chat_messages,
    build_conversation_map,
    extract_branchable_bubbles,
    extract_bubbles_from_messages,
    paginate_chat_messages,
)
from seamus.server.schemas import (
    ChatMessageResponse,
    CommentInfoSchema,
    MessagePartSchema,
    ThreadTransitionInfoSchema,
    ToolCallRecordSchema,
)


def test_aggregate_events_user_and_assistant_turn() -> None:
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "Hello agent"},
        {"type": "REASONING_START", "message_id": "r1"},
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "Thinking about plan"},
        {"type": "REASONING_END", "message_id": "r1"},
        {
            "type": "TOOL_CALL_START",
            "tool_call_id": "c1",
            "tool_call_name": "list_files",
        },
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "c1", "delta": '{"path": "."}'},
        {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": ["file1.txt", "file2.txt"]},
        {"type": "TEXT_MESSAGE_START", "message_id": "t1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "t1", "delta": "I found 2 files."},
        {"type": "TEXT_MESSAGE_END", "message_id": "t1"},
    ]

    messages = aggregate_events_to_chat_messages(events)
    assert len(messages) == 2

    # User message
    user_msg = messages[0]
    assert user_msg.id == "u1"
    assert user_msg.role == "user"
    assert user_msg.text == "Hello agent"

    # Assistant message
    asst_msg = messages[1]
    assert asst_msg.role == "assistant"
    assert asst_msg.parts is not None
    assert len(asst_msg.parts) == 3
    assert asst_msg.parts[0].type == "reasoning"
    assert asst_msg.parts[0].content == "Thinking about plan"
    assert asst_msg.parts[1].type == "tool_call"
    assert asst_msg.parts[1].toolCall is not None
    assert asst_msg.parts[1].toolCall.name == "list_files"
    assert asst_msg.parts[1].toolCall.result == ["file1.txt", "file2.txt"]
    assert asst_msg.parts[2].type == "text"
    assert asst_msg.parts[2].content == "I found 2 files."

    # Visual bubbles: 1 user bubble + 3 assistant bubbles = 4 bubbles
    bubbles = extract_bubbles_from_messages(messages)
    assert len(bubbles) == 4
    assert [b[0] for b in bubbles] == ["u1", "r1", "c1", "t1"]


def test_pagination_tail_and_cursors() -> None:
    # Build 100 simple user messages (100 bubbles)
    events = [
        {"type": "USER_MESSAGE", "id": f"msg-{i}", "content": f"Message {i}"} for i in range(100)
    ]
    messages = aggregate_events_to_chat_messages(events)
    bubbles = extract_bubbles_from_messages(messages)
    assert len(bubbles) == 100

    # Default / tail: 50 items
    res_tail = paginate_chat_messages(messages, limit=50, tail=True)
    assert len(res_tail.messages) == 50
    assert res_tail.total_bubbles == 100
    assert res_tail.has_more_before is True
    assert res_tail.has_more_after is False
    assert res_tail.oldest_bubble_id == "msg-50"
    assert res_tail.newest_bubble_id == "msg-99"

    # Backward pagination before msg-50
    res_before = paginate_chat_messages(messages, limit=50, before_id="msg-50")
    assert len(res_before.messages) == 50
    assert res_before.has_more_before is False
    assert res_before.has_more_after is True
    assert res_before.oldest_bubble_id == "msg-0"
    assert res_before.newest_bubble_id == "msg-49"

    # Forward pagination after msg-49
    res_after = paginate_chat_messages(messages, limit=25, after_id="msg-49")
    assert len(res_after.messages) == 25
    assert res_after.oldest_bubble_id == "msg-50"
    assert res_after.newest_bubble_id == "msg-74"
    assert res_after.has_more_after is True


def test_pagination_empty() -> None:
    res = paginate_chat_messages([], limit=50)
    assert len(res.messages) == 0
    assert res.total_bubbles == 0
    assert res.has_more_before is False
    assert res.has_more_after is False


def test_focus_pagination_ignores_dense_non_text_bubbles_and_pages_by_eligible_text() -> None:
    messages = aggregate_events_to_chat_messages(
        [
            {"type": "USER_MESSAGE", "id": "older-user", "content": "Earlier prompt"},
            {"type": "TOOL_CALL_START", "tool_call_id": "tool-1", "tool_call_name": "tool"},
            {"type": "TOOL_CALL_END", "tool_call_id": "tool-1"},
            {"type": "REASONING_START", "message_id": "reason-1"},
            {"type": "REASONING_MESSAGE_CONTENT", "message_id": "reason-1", "delta": "Thought"},
            {"type": "REASONING_END", "message_id": "reason-1"},
            {"type": "TEXT_MESSAGE_START", "message_id": "answer", "role": "assistant"},
            {"type": "TEXT_MESSAGE_CONTENT", "message_id": "answer", "delta": "Answer"},
            {"type": "TEXT_MESSAGE_END", "message_id": "answer"},
        ]
    )

    # Standard pagination continues to count tools and reasoning.
    standard = paginate_chat_messages(messages, limit=2, tail=True)
    assert standard.total_bubbles > 2
    assert standard.messages[0].role == "assistant"

    focused = paginate_chat_messages(messages, limit=1, tail=True, focus_only=True)
    assert focused.total_bubbles == 2
    assert focused.messages[0].text == "Answer"
    assert focused.oldest_bubble_id == "answer"
    assert focused.has_more_before is True
    assert focused.has_more_after is False

    older = paginate_chat_messages(
        messages, limit=1, before_id=focused.oldest_bubble_id, focus_only=True
    )
    assert [message.id for message in older.messages] == ["older-user"]
    assert older.has_more_before is False
    assert older.has_more_after is True


def test_focus_pagination_filters_blank_and_synthetic_or_supervisory_text() -> None:
    messages = [
        ChatMessageResponse(id="blank-user", role="user", text="   ", timestamp="12:00:00"),
        ChatMessageResponse(
            id="synthetic-user",
            role="user",
            text="<SYNTHETIC MESSAGE INDICATOR> hidden",
            timestamp="12:00:00",
        ),
        ChatMessageResponse(
            id="supervisory-user",
            role="user",
            text=f"{SUPERVISORY_MESSAGE_INDICATOR} hidden",
            timestamp="12:00:00",
        ),
        ChatMessageResponse(
            id="hidden-part",
            role="assistant",
            text="visible assembled text",
            parts=[
                MessagePartSchema(
                    type="text",
                    id="hidden-part-text",
                    content="<SYNTHETIC MESSAGE INDICATOR> hidden",
                ),
                MessagePartSchema(type="text", id="visible-part", content="visible assembled text"),
            ],
            timestamp="12:00:00",
        ),
        ChatMessageResponse(
            id="ordinary-assistant",
            role="assistant",
            text="   ",
            parts=[MessagePartSchema(type="text", id="ordinary-part", content=" reply ")],
            timestamp="12:00:00",
        ),
    ]
    focused = paginate_chat_messages(messages, limit=10, focus_only=True)
    assert focused.total_bubbles == 1
    assert focused.messages[0].id == "ordinary-assistant"
    assert [part.id for part in focused.messages[0].parts or []] == ["ordinary-part"]
    assert focused.oldest_bubble_id == "ordinary-part"
    assert focused.newest_bubble_id == "ordinary-part"


def test_focus_pagination_all_ineligible_has_no_cursors() -> None:
    messages = [
        ChatMessageResponse(id="blank", role="user", text="  ", timestamp="12:00:00"),
        ChatMessageResponse(
            id="assistant-tool",
            role="assistant",
            text="",
            parts=[
                MessagePartSchema(
                    type="tool_call",
                    id="tool-only",
                    toolCall=ToolCallRecordSchema(id="tool-only", name="cmd"),
                )
            ],
            timestamp="12:00:00",
        ),
    ]
    standard = paginate_chat_messages(messages, limit=10, focus_only=False)
    assert standard.total_bubbles == 2

    focused = paginate_chat_messages(messages, limit=1, focus_only=True)
    assert focused.messages == []
    assert focused.total_bubbles == 0
    assert focused.has_more_before is False
    assert focused.has_more_after is False
    assert focused.oldest_bubble_id is None
    assert focused.newest_bubble_id is None


def test_pagination_slices_parts_within_single_assistant_message() -> None:
    """A long turn with 100 tool calls in a single assistant message is paginated across parts."""
    parts = [
        MessagePartSchema(
            type="tool_call",
            id=f"call-{i}",
            toolCall=ToolCallRecordSchema(id=f"call-{i}", name="cmd"),
        )
        for i in range(100)
    ]
    tool_calls = [ToolCallRecordSchema(id=f"call-{i}", name="cmd") for i in range(100)]
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=parts,
        toolCalls=tool_calls,
        timestamp="12:00:00",
    )

    # Tail 40
    res_tail = paginate_chat_messages([msg], limit=40, tail=True)
    assert res_tail.total_bubbles == 100
    assert res_tail.has_more_before is True
    assert res_tail.has_more_after is False
    assert len(res_tail.messages) == 1
    assert len(res_tail.messages[0].parts or []) == 40
    assert res_tail.oldest_bubble_id == "call-60"
    assert res_tail.newest_bubble_id == "call-99"

    # Previous 40 before oldest
    res_prev = paginate_chat_messages([msg], limit=40, before_id=res_tail.oldest_bubble_id)
    assert res_prev.total_bubbles == 100
    assert res_prev.has_more_before is True
    assert res_prev.has_more_after is True
    assert len(res_prev.messages) == 1
    assert len(res_prev.messages[0].parts or []) == 40
    assert res_prev.oldest_bubble_id == "call-20"
    assert res_prev.newest_bubble_id == "call-59"

    # Remaining 20 before that
    res_first = paginate_chat_messages([msg], limit=40, before_id=res_prev.oldest_bubble_id)
    assert res_first.total_bubbles == 100
    assert res_first.has_more_before is False
    assert res_first.has_more_after is True
    assert len(res_first.messages) == 1
    assert len(res_first.messages[0].parts or []) == 20
    assert res_first.oldest_bubble_id == "call-0"
    assert res_first.newest_bubble_id == "call-19"


def test_extract_bubbles_skips_empty_reasoning_parts() -> None:
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=[
            MessagePartSchema(type="reasoning", id="r-empty", content="   "),
            MessagePartSchema(type="reasoning", id="r-real", content="actual thought"),
            MessagePartSchema(
                type="tool_call",
                id="call-1",
                toolCall=ToolCallRecordSchema(id="call-1", name="cmd"),
            ),
        ],
        timestamp="12:00:00",
    )
    res = paginate_chat_messages([msg], limit=50, tail=True)
    assert res.total_bubbles == 2
    assert res.oldest_bubble_id == "r-real"
    assert res.newest_bubble_id == "call-1"


def test_pagination_unknown_before_id_returns_beginning_not_tail() -> None:
    messages = [
        ChatMessageResponse(id=f"u-{i}", role="user", text=f"msg {i}", timestamp="12:00:00")
        for i in range(10)
    ]
    res = paginate_chat_messages(messages, limit=3, before_id="non-existent-cursor")
    assert [m.id for m in res.messages] == ["u-0", "u-1", "u-2"]
    assert res.has_more_before is False
    assert res.has_more_after is True


def test_aggregate_recovers_missing_user_messages_from_langgraph_raw_without_duplication() -> None:
    events = [
        # Initial user message missing from SQL, only present in RAW LangGraph on_chain_start
        {
            "type": "RAW",
            "timestamp": 1796225951587,
            "event": {
                "name": "LangGraph",
                "event": "on_chain_start",
                "data": {
                    "input": {
                        "messages": [
                            {
                                "id": "user-turn-1",
                                "type": "human",
                                "content": [{"text": "Initial user prompt"}],
                            }
                        ]
                    }
                },
            },
        },
        {"type": "TEXT_MESSAGE_START", "message_id": "a-1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a-1", "delta": "First reply."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a-1"},
        # Second turn HAS its user message explicitly recorded -> RAW must not duplicate it
        {"type": "TEXT_MESSAGE_START", "message_id": "user-turn-2", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "user-turn-2", "delta": "Follow up"},
        {"type": "TEXT_MESSAGE_END", "message_id": "user-turn-2"},
        {
            "type": "RAW",
            "timestamp": 1796225960000,
            "event": {
                "name": "LangGraph",
                "event": "on_chain_start",
                "data": {
                    "input": {
                        "messages": [
                            {
                                "id": "user-turn-1",
                                "type": "human",
                                "content": "Initial user prompt",
                            },
                            {"id": "user-turn-2", "type": "human", "content": "Follow up"},
                        ]
                    }
                },
            },
        },
        {"type": "TEXT_MESSAGE_START", "message_id": "a-2", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a-2", "delta": "Second reply."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a-2"},
    ]

    messages = aggregate_events_to_chat_messages(events)
    user_msgs = [m for m in messages if m.role == "user"]
    assert [(m.id, m.text) for m in user_msgs] == [
        ("user-turn-1", "Initial user prompt"),
        ("user-turn-2", "Follow up"),
    ]


def test_tool_call_group_id_distinguishes_parallel_vs_sequential() -> None:
    events = [
        {"type": "TOOL_CALL_START", "tool_call_id": "p1", "tool_call_name": "read_file"},
        {"type": "TOOL_CALL_START", "tool_call_id": "p2", "tool_call_name": "read_file"},
        {"type": "TOOL_CALL_END", "tool_call_id": "p1"},
        {"type": "TOOL_CALL_END", "tool_call_id": "p2"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "p1", "result": "ok"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "p2", "result": "ok"},
        {"type": "TOOL_CALL_START", "tool_call_id": "s1", "tool_call_name": "execute"},
        {"type": "TOOL_CALL_END", "tool_call_id": "s1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "s1", "result": "done"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    assert len(messages) == 1
    tcs = messages[0].toolCalls or []
    assert [tc.id for tc in tcs] == ["p1", "p2", "s1"]
    assert tcs[0].groupId == "p1"
    assert tcs[1].groupId == "p1"
    assert tcs[2].groupId == "s1"


def test_paginate_with_visibility_filters_hidden_cursor_and_around_id() -> None:
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=[
            MessagePartSchema(type="reasoning", id="r1", content="Thought 1"),
            MessagePartSchema(
                type="tool_call",
                id="c1",
                toolCall=ToolCallRecordSchema(id="c1", name="cmd"),
            ),
            MessagePartSchema(type="text", id="t1", content="Answer 1"),
            MessagePartSchema(type="reasoning", id="r2", content="Thought 2"),
            MessagePartSchema(
                type="tool_call",
                id="c2",
                toolCall=ToolCallRecordSchema(id="c2", name="cmd"),
            ),
            MessagePartSchema(type="text", id="t2", content="Answer 2"),
            MessagePartSchema(type="text", id="t3", content="Answer 3"),
        ],
        timestamp="12:00:00",
    )

    # Filter out reasoning and tool calls: only t1, t2, t3 remain
    res_filtered = paginate_chat_messages(
        [msg], limit=2, tail=True, include_reasoning=False, include_tool_calls=False
    )
    assert res_filtered.total_bubbles == 3
    assert [p.id for p in (res_filtered.messages[0].parts or [])] == ["t2", "t3"]
    assert res_filtered.has_more_before is True

    # before_id pointing to a hidden bubble (c2) still resolves before t2
    res_before_hidden = paginate_chat_messages(
        [msg],
        limit=2,
        before_id="c2",
        include_reasoning=False,
        include_tool_calls=False,
    )
    assert [p.id for p in (res_before_hidden.messages[0].parts or [])] == ["t1"]
    assert res_before_hidden.has_more_before is False

    # Re-enabling both with around_id="t2" centers a window of 4 around t2 (index 5 of 7)
    res_around = paginate_chat_messages(
        [msg],
        limit=4,
        around_id="t2",
        include_reasoning=True,
        include_tool_calls=True,
    )
    assert res_around.total_bubbles == 7
    assert [p.id for p in (res_around.messages[0].parts or [])] == ["r2", "c2", "t2", "t3"]


def test_attempt_transition_aggregation_and_build_attempt_chat_messages() -> None:
    """ATTEMPT_TRANSITION aggregates into AttemptTransitionInfoSchema and counts as a transition."""
    from uuid import uuid4

    from seamus.config.models import AgentConfig, InferenceConfig
    from seamus.domain.entities import Attempt, AttemptTrigger, Thread
    from seamus.harness.messages import (
        aggregate_events_to_chat_messages,
        build_attempt_chat_messages,
    )

    a1_id = uuid4()
    a2_id = uuid4()
    s_id = uuid4()
    t2 = Thread()
    t2.events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "Run deploy"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "Checking..."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
        {
            "type": "ATTEMPT_TRANSITION",
            "from_attempt_id": str(a1_id),
            "from_attempt_index": 1,
            "from_attempt_status": "FAILED",
            "to_attempt_id": str(a2_id),
            "to_attempt_index": 2,
            "trigger": "recovery",
            "failure_reason": "APITimeoutError",
            "timestamp": 1700000001000,
        },
        {"type": "TEXT_MESSAGE_START", "message_id": "a2", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a2", "delta": "Recovered!"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a2"},
    ]

    msgs = aggregate_events_to_chat_messages(t2.events)
    transitions = [m for m in msgs if m.attemptTransition is not None]
    assert len(transitions) == 1
    tr = transitions[0].attemptTransition
    assert tr is not None
    assert tr.fromAttemptId == str(a1_id)
    assert tr.fromAttemptIndex == 1
    assert tr.toAttemptId == str(a2_id)
    assert tr.toAttemptIndex == 2
    assert tr.trigger == "recovery"
    assert tr.fromAttemptStatus == "FAILED"
    assert tr.failureReason == "APITimeoutError"

    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    att = Attempt(id=a2_id, session_id=s_id, index=2, trigger=AttemptTrigger.RECOVERY, config=cfg)
    att.threads = {t2.id: t2}
    att_msgs = build_attempt_chat_messages(att)
    assert any(m.attemptTransition is not None for m in att_msgs)
    assert any(m.role == "user" and m.text == "Run deploy" for m in att_msgs)
    page = paginate_chat_messages(att_msgs, limit=10, tail=True)
    assert page.total_bubbles == 4  # u1, a1, attemptTransition, a2


def test_run_error_aggregates_inline_marks_wip_tools_and_survives_filters() -> None:
    """RUN_ERROR emits inline runError, marks wip tools error, and is never filtered."""
    events = [
        {"type": "RUN_STARTED", "run_id": "r1"},
        {"type": "USER_MESSAGE", "id": "u1", "content": "Build it"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "execute"},
        {"type": "TOOL_CALL_END", "tool_call_id": "tc1"},
        {
            "type": "RUN_ERROR",
            "message": "Error code: 403 - Key limit exceeded",
            "error_type": "OpenAIPermissionDeniedError",
            "traceback": "Traceback...\nOpenAIPermissionDeniedError",
        },
    ]

    msgs = aggregate_events_to_chat_messages(events)
    assert len(msgs) == 3
    asst = msgs[1]
    assert asst.toolCalls is not None
    assert asst.toolCalls[0].status == "error"
    err_msg = msgs[2]
    assert err_msg.role == "system"
    assert err_msg.runError is not None
    assert err_msg.runError.errorType == "OpenAIPermissionDeniedError"
    assert "403" in err_msg.runError.message
    assert err_msg.runError.traceback is not None

    page = paginate_chat_messages(
        msgs, limit=10, tail=True, include_reasoning=False, include_tool_calls=False
    )
    assert any(m.runError is not None for m in page.messages)


def test_legacy_attempt_transition_backfills_failure_reason_from_parent_attempt() -> None:
    """Legacy ATTEMPT_TRANSITION with failure_reason=None is backfilled from parent RUN_ERROR."""
    from uuid import uuid4

    from seamus.config.models import AgentConfig, InferenceConfig
    from seamus.domain.entities import Attempt, AttemptStatus, AttemptTrigger, Thread
    from seamus.harness.messages import build_attempt_chat_messages

    cfg = AgentConfig(inference=InferenceConfig(credential="test-key"))
    a1_id = uuid4()
    a2_id = uuid4()
    s_id = uuid4()
    t1 = Thread()
    t1.events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "Run"},
        {
            "type": "RUN_ERROR",
            "message": "403 Key limit exceeded",
            "error_type": "PermissionDeniedError",
        },
    ]
    a1 = Attempt(
        id=a1_id,
        session_id=s_id,
        index=1,
        status=AttemptStatus.FAILED,
        trigger=AttemptTrigger.INITIAL,
        config=cfg,
        failure_reason=None,
        threads={t1.id: t1},
    )

    t2 = Thread()
    t2.events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "Run"},
        {
            "type": "ATTEMPT_TRANSITION",
            "from_attempt_id": str(a1_id),
            "from_attempt_index": 1,
            "from_attempt_status": "FAILED",
            "to_attempt_id": str(a2_id),
            "to_attempt_index": 2,
            "trigger": "retry",
            "failure_reason": None,
        },
        {
            "type": "RUN_ERROR",
            "message": "403 Key limit exceeded again",
            "error_type": "PermissionDeniedError",
        },
    ]
    a2 = Attempt(
        id=a2_id,
        session_id=s_id,
        index=2,
        parent_attempt_id=a1_id,
        status=AttemptStatus.FAILED,
        trigger=AttemptTrigger.RETRY,
        config=cfg,
        threads={t2.id: t2},
    )

    msgs = build_attempt_chat_messages(a2, attempts_by_id={str(a1_id): a1, str(a2_id): a2})
    transitions = [m for m in msgs if m.attemptTransition is not None]
    assert len(transitions) == 1
    assert transitions[0].attemptTransition is not None
    assert transitions[0].attemptTransition.failureReason == "403 Key limit exceeded"
    assert transitions[0].attemptTransition.failureErrorType == "PermissionDeniedError"
    errors = [m for m in msgs if m.runError is not None]
    assert len(errors) == 1
    assert errors[0].runError is not None
    assert errors[0].runError.message == "403 Key limit exceeded again"


def test_inference_stopped_emitted_only_on_empty_terminal_run() -> None:
    """RUN_FINISHED without trailing text emits inferenceStopped unless exempt or normal reply."""
    empty_after_tool = [
        {"type": "RUN_STARTED", "run_id": "run-empty"},
        {"type": "USER_MESSAGE", "id": "u1", "content": "Do UI revamp"},
        {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "execute"},
        {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": "ok"},
        {"type": "RUN_FINISHED", "run_id": "run-empty"},
    ]
    msgs_empty = aggregate_events_to_chat_messages(empty_after_tool)
    assert msgs_empty[-1].inferenceStopped is not None
    assert msgs_empty[-1].inferenceStopped.lastPartKind == "tool_call"
    assert msgs_empty[-1].inferenceStopped.runId == "run-empty"
    page = paginate_chat_messages(
        msgs_empty, limit=10, tail=True, include_reasoning=False, include_tool_calls=False
    )
    assert any(m.inferenceStopped is not None for m in page.messages)

    normal_reply = [
        {"type": "RUN_STARTED", "run_id": "run-ok"},
        {"type": "USER_MESSAGE", "id": "u1", "content": "Hi"},
        {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "execute"},
        {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": "ok"},
        {"type": "TEXT_MESSAGE_START", "message_id": "t1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "t1", "delta": "All done!"},
        {"type": "TEXT_MESSAGE_END", "message_id": "t1"},
        {"type": "RUN_FINISHED", "run_id": "run-ok"},
    ]
    assert not any(
        m.inferenceStopped is not None for m in aggregate_events_to_chat_messages(normal_reply)
    )

    exempt_tool = [
        {"type": "RUN_STARTED", "run_id": "run-plan"},
        {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "wait_for_click"},
        {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": "waiting"},
        {"type": "RUN_FINISHED", "run_id": "run-plan"},
    ]
    assert not any(
        m.inferenceStopped is not None for m in aggregate_events_to_chat_messages(exempt_tool)
    )

    with_thread_transition = [
        {"type": "RUN_STARTED", "run_id": "run-switch"},
        {"type": "TOOL_CALL_START", "tool_call_id": "c1", "tool_call_name": "execute"},
        {"type": "TOOL_CALL_END", "tool_call_id": "c1"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "c1", "result": "ok"},
        {"type": "RUN_FINISHED", "run_id": "run-switch"},
        {
            "type": "THREAD_TRANSITION",
            "to_thread_id": "thread-2",
            "mode": "plan",
            "phase": "make",
            "is_first": False,
        },
    ]
    assert not any(
        m.inferenceStopped is not None
        for m in aggregate_events_to_chat_messages(with_thread_transition)
    )


def test_paginate_hidden_gap_summary_for_parts_message() -> None:
    """Gap summaries mirror the original message's non-empty reasoning and tool parts."""
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=[
            MessagePartSchema(type="reasoning", id="r1", content="Thought 1"),
            MessagePartSchema(type="reasoning", id="r-empty", content="   "),
            MessagePartSchema(
                type="tool_call",
                id="c1",
                toolCall=ToolCallRecordSchema(id="c1", name="cmd"),
            ),
            MessagePartSchema(type="text", id="t1", content="Answer 1"),
            MessagePartSchema(type="reasoning", id="r2", content="Thought 2"),
        ],
        timestamp="12:00:00",
    )

    res = paginate_chat_messages(
        [msg], limit=10, tail=True, include_reasoning=False, include_tool_calls=False
    )
    assert len(res.messages) == 1
    out = res.messages[0]
    assert out.hiddenBefore is not None
    # Only the text bubble anchors a gap; it hides r1 + c1 (empty reasoning excluded).
    gap = out.hiddenBefore["t1"]
    assert gap.reasoningCount == 1
    assert gap.toolCallCount == 1
    assert gap.pixelKinds == ["reasoning", "tool"]
    # The trailing gap after the last text bubble holds r2.
    assert res.trailingHidden is not None
    assert res.trailingHidden.reasoningCount == 1
    assert res.trailingHidden.toolCallCount == 0
    assert res.trailingHidden.pixelKinds == ["reasoning"]

    # Includes on: summaries are None (nothing hidden anywhere).
    res_included = paginate_chat_messages([msg], limit=10, tail=True)
    out_inc = res_included.messages[0]
    assert out_inc.hiddenBefore is None
    assert res_included.trailingHidden is None

    # Mixed: only the omitted category appears in the summary.
    res_reason_only = paginate_chat_messages(
        [msg], limit=10, tail=True, include_reasoning=False, include_tool_calls=True
    )
    out_ro = res_reason_only.messages[0]
    assert out_ro.hiddenBefore is not None
    assert out_ro.hiddenBefore["t1"].reasoningCount == 1
    assert out_ro.hiddenBefore["t1"].toolCallCount == 0
    assert out_ro.hiddenBefore["t1"].pixelKinds == ["reasoning"]


def test_paginate_hidden_gap_summary_for_legacy_message() -> None:
    """Legacy (no-parts) messages count via reasoning/toolCalls fields."""
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="Answer",
        reasoning="Legacy reasoning",
        toolCalls=[
            ToolCallRecordSchema(id="c1", name="cmd"),
            ToolCallRecordSchema(id="c2", name="cmd"),
        ],
        timestamp="12:00:00",
    )

    res = paginate_chat_messages(
        [msg], limit=10, tail=True, include_reasoning=False, include_tool_calls=False
    )
    out = res.messages[0]
    assert out.hiddenBefore is not None
    gap = out.hiddenBefore[f"{msg.id}-text"]
    assert gap.reasoningCount == 1
    assert gap.toolCallCount == 2
    assert gap.pixelKinds == ["reasoning", "tool", "tool"]
    assert res.trailingHidden is not None
    assert res.trailingHidden.reasoningCount == 0
    assert res.trailingHidden.toolCallCount == 0


def test_paginate_hidden_gap_zero_summary_when_nothing_hidden() -> None:
    """A text bubble with nothing hidden before it still anchors a zeroed gap summary."""
    msg = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=[MessagePartSchema(type="text", id="t1", content="Answer")],
        timestamp="12:00:00",
    )
    res = paginate_chat_messages(
        [msg], limit=10, tail=True, include_reasoning=False, include_tool_calls=False
    )
    out = res.messages[0]
    assert out.hiddenBefore is not None
    gap = out.hiddenBefore["t1"]
    assert gap.reasoningCount == 0
    assert gap.toolCallCount == 0
    assert gap.pixelKinds == []
    assert res.trailingHidden is not None
    assert res.trailingHidden.reasoningCount == 0
    assert res.trailingHidden.toolCallCount == 0


def test_paginate_hidden_gap_spans_messages_and_slice_boundaries() -> None:
    """Hidden content folds across messages; a sliced page keeps full-gap counts."""
    first = ChatMessageResponse(
        id="asst-1",
        role="assistant",
        text="",
        parts=[
            MessagePartSchema(type="text", id="t1", content="Answer 1"),
            MessagePartSchema(type="reasoning", id="r-mid", content="Mid thought"),
        ],
        timestamp="12:00:00",
    )
    user = ChatMessageResponse(
        id="u-1",
        role="user",
        text="go on",
        timestamp="12:00:01",
    )
    parts = [MessagePartSchema(type="text", id=f"t{i}", content=f"Answer {i}") for i in range(2, 5)]
    parts.append(
        MessagePartSchema(
            type="tool_call",
            id="c-late",
            toolCall=ToolCallRecordSchema(id="c-late", name="cmd"),
        )
    )
    last = ChatMessageResponse(
        id="asst-2",
        role="assistant",
        text="",
        parts=parts,
        timestamp="12:00:02",
    )

    # Page shows only the last two bubbles (t3, t4): the gap between the user
    # message and t3 still reports the hidden content before it.
    res = paginate_chat_messages(
        [first, user, last],
        limit=2,
        before_id="t4",
        include_reasoning=False,
        include_tool_calls=False,
    )
    out_by_id = {m.id: m for m in res.messages}
    assert set(out_by_id) == {"asst-2"}
    hidden = out_by_id["asst-2"].hiddenBefore
    assert hidden is not None
    # Gap closed by t3: nothing hidden between the user anchor and t3
    # (r-mid was flushed into the user bubble's own gap).
    assert hidden["t3"].reasoningCount == 0
    assert hidden["t3"].toolCallCount == 0
    assert hidden["t3"].pixelKinds == []
    # Gap closed by t4: nothing (c-late trails the last text bubble).
    assert hidden["t4"].reasoningCount == 0
    assert hidden["t4"].toolCallCount == 0
    assert hidden["t4"].pixelKinds == []
    # Sliced page (has_more_after=True): the trailing gap is zeroed because
    # the conversation continues past the page end; the tail page reports the
    # true trailing summary.
    assert res.has_more_after is True
    assert res.trailingHidden is not None
    assert res.trailingHidden.reasoningCount == 0
    assert res.trailingHidden.toolCallCount == 0

    # The true tail page carries c-late in its trailing gap.
    res_tail = paginate_chat_messages(
        [first, user, last],
        limit=10,
        tail=True,
        include_reasoning=False,
        include_tool_calls=False,
    )
    assert res_tail.has_more_after is False
    assert res_tail.trailingHidden is not None
    assert res_tail.trailingHidden.reasoningCount == 0
    assert res_tail.trailingHidden.toolCallCount == 1
    assert res_tail.trailingHidden.pixelKinds == ["tool"]


def _subagent_events() -> list[dict[str, object]]:
    """A parent run delegating to one subagent, ending with the parent's summary."""
    return [
        {"type": "RUN_STARTED", "run_id": "run-1"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "task-1", "delta": '{"description": "scan"}'},
        {"type": "TOOL_CALL_END", "tool_call_id": "task-1"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "name": "general-purpose",
            "description": "scan",
            "parent_tool_call_id": "task-1",
        },
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "sa-1",
            "role": "assistant",
            "subagent_run_id": "sub-1",
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "sa-1",
            "delta": "Looking around",
            "subagent_run_id": "sub-1",
        },
        {"type": "TEXT_MESSAGE_END", "message_id": "sa-1", "subagent_run_id": "sub-1"},
        {
            "type": "TOOL_CALL_START",
            "tool_call_id": "child-1",
            "tool_call_name": "glob",
            "subagent_run_id": "sub-1",
        },
        {
            "type": "TOOL_CALL_ARGS",
            "tool_call_id": "child-1",
            "delta": "{}",
            "subagent_run_id": "sub-1",
        },
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "child-1",
            "result": ["a.py"],
            "subagent_run_id": "sub-1",
        },
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-1", "result": "found a.py"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "task-1", "result": "found a.py"},
        {"type": "TEXT_MESSAGE_START", "message_id": "p-1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "p-1", "delta": "Done."},
        {"type": "TEXT_MESSAGE_END", "message_id": "p-1"},
        {"type": "RUN_FINISHED", "run_id": "run-1"},
    ]


def test_subagent_lane_text_is_not_treated_as_supervisory() -> None:
    """Lane text is a subagent transcript, not a supervisory directive in the parent."""
    events = _subagent_events()
    # A lane message whose text happens to start with the supervisory marker.
    for ev in events:
        if ev.get("type") == "TEXT_MESSAGE_CONTENT" and ev.get("subagent_run_id"):
            ev["delta"] = f"{SUPERVISORY_MESSAGE_INDICATOR}\nChange approach."
    messages = aggregate_events_to_chat_messages(events)
    bubbles = extract_branchable_bubbles(messages)
    assert all(b.item_type != "system_event" for b in bubbles)
    task = next(tc for m in messages for tc in (m.toolCalls or []) if tc.name == "task")
    assert task.subagent is not None
    lane_text = "".join(p.content or "" for p in task.subagent.parts if p.type == "text")
    assert SUPERVISORY_MESSAGE_INDICATOR in lane_text


def test_subagent_lane_nests_inside_task_record() -> None:
    messages = aggregate_events_to_chat_messages(_subagent_events())
    task_records = [tc for m in messages for tc in (m.toolCalls or []) if tc.id == "task-1"]
    assert len(task_records) == 1
    task = task_records[0]
    assert task.name == "task"
    assert task.subagent is not None
    run = task.subagent
    assert run.subagentRunId == "sub-1"
    assert run.name == "general-purpose"
    assert run.status == "done"
    assert run.result == "found a.py"
    text_parts = [p for p in run.parts if p.type == "text"]
    assert [p.content for p in text_parts] == ["Looking around"]
    child_tools = [p.toolCall for p in run.parts if p.type == "tool_call"]
    assert [(c.id, c.status) for c in child_tools if c is not None] == [("child-1", "done")]
    assert child_tools[0] is not None
    assert child_tools[0].result == ["a.py"]

    # Lane text never leaks into the parent transcript.
    assert all("Looking around" not in (m.text or "") for m in messages)
    parent_texts = [m.text for m in messages if m.role == "assistant" and m.text]
    assert parent_texts == ["Done."]


def test_subagent_lane_does_not_change_parent_bubble_shape() -> None:
    baseline = [ev for ev in _subagent_events() if "subagent_run_id" not in ev]
    baseline = [ev for ev in baseline if ev["type"] != "SUBAGENT_STARTED"]
    baseline = [ev for ev in baseline if ev["type"] != "SUBAGENT_FINISHED"]
    with_lane = _subagent_events()

    base_msgs = aggregate_events_to_chat_messages(baseline)
    lane_msgs = aggregate_events_to_chat_messages(with_lane)
    assert len(base_msgs) == len(lane_msgs)
    assert extract_bubbles_from_messages(base_msgs) == extract_bubbles_from_messages(lane_msgs)


def test_subagent_error_sets_error_message() -> None:
    events = [
        {"type": "RUN_STARTED", "run_id": "r"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "name": "general-purpose",
            "parent_tool_call_id": "task-1",
        },
        {"type": "SUBAGENT_ERROR", "subagent_run_id": "sub-1", "message": "boom"},
        {"type": "RUN_FINISHED", "run_id": "r"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    task = next(tc for m in messages for tc in (m.toolCalls or []) if tc.id == "task-1")
    assert task.subagent is not None
    assert task.subagent.status == "error"
    assert task.subagent.error == "boom"


def test_subagent_open_run_closed_on_run_error() -> None:
    events = [
        {"type": "RUN_STARTED", "run_id": "r"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "name": "general-purpose",
            "parent_tool_call_id": "task-1",
        },
        {"type": "RUN_ERROR", "message": "provider died"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    task = next(tc for m in messages for tc in (m.toolCalls or []) if tc.id == "task-1")
    assert task.subagent is not None
    assert task.subagent.status == "error"
    assert task.subagent.error == "provider died"
    assert task.status in ("error", "pending")


def test_subagent_started_before_parent_tool_call_start_creates_record() -> None:
    events = [
        {"type": "RUN_STARTED", "run_id": "r"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "name": "general-purpose",
            "parent_tool_call_id": "task-1",
        },
        {"type": "TOOL_CALL_START", "tool_call_id": "task-1", "tool_call_name": "task"},
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-1", "result": "ok"},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "task-1", "result": "ok"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    task_records = [tc for m in messages for tc in (m.toolCalls or []) if tc.id == "task-1"]
    assert len(task_records) == 1
    assert len([p for m in messages for p in (m.parts or []) if p.type == "tool_call"]) == 1
    assert task_records[0].subagent is not None
    assert task_records[0].subagent.status == "done"
    assert task_records[0].status == "done"


def test_subagent_parallel_lanes_correlate_independently() -> None:
    events = [
        {"type": "RUN_STARTED", "run_id": "r"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-a", "tool_call_name": "task"},
        {"type": "TOOL_CALL_START", "tool_call_id": "task-b", "tool_call_name": "task"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-a",
            "name": "general-purpose",
            "parent_tool_call_id": "task-a",
        },
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-b",
            "name": "general-purpose",
            "parent_tool_call_id": "task-b",
        },
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "ta",
            "role": "assistant",
            "subagent_run_id": "sub-a",
        },
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": "tb",
            "role": "assistant",
            "subagent_run_id": "sub-b",
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "ta",
            "delta": "A",
            "subagent_run_id": "sub-a",
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": "tb",
            "delta": "B",
            "subagent_run_id": "sub-b",
        },
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-b", "result": "b-done"},
        {"type": "SUBAGENT_FINISHED", "subagent_run_id": "sub-a", "result": "a-done"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    by_id = {tc.id: tc for m in messages for tc in (m.toolCalls or [])}
    assert by_id["task-a"].subagent is not None
    assert by_id["task-a"].subagent.subagentRunId == "sub-a"
    assert by_id["task-a"].subagent.result == "a-done"
    assert [p.content for p in by_id["task-a"].subagent.parts if p.type == "text"] == ["A"]
    assert by_id["task-b"].subagent is not None
    assert by_id["task-b"].subagent.result == "b-done"
    assert [p.content for p in by_id["task-b"].subagent.parts if p.type == "text"] == ["B"]


def test_subagent_lane_step_started_does_not_split_parent_tool_group() -> None:
    events = [
        {"type": "RUN_STARTED", "run_id": "r"},
        {"type": "TOOL_CALL_START", "tool_call_id": "a", "tool_call_name": "glob"},
        {
            "type": "SUBAGENT_STARTED",
            "subagent_run_id": "sub-1",
            "name": "general-purpose",
            "parent_tool_call_id": "task-1",
        },
        {"type": "STEP_STARTED", "step_name": "agent", "subagent_run_id": "sub-1"},
        {"type": "STEP_FINISHED", "step_name": "agent", "subagent_run_id": "sub-1"},
        {"type": "TOOL_CALL_START", "tool_call_id": "b", "tool_call_name": "grep"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    a = next(tc for m in messages for tc in (m.toolCalls or []) if tc.id == "a")
    b = next(tc for m in messages for tc in (m.toolCalls or []) if tc.id == "b")
    assert a.groupId == b.groupId


def _daemon_events(
    message_id: str = "d1", text: str = "my-slug", reasoning: str | None = None
) -> list[dict[str, Any]]:
    daemon = {"kind": "naming", "label": "Thread Naming", "scope": "thread"}
    if reasoning is not None:
        daemon["reasoning"] = reasoning
    metadata = {"daemon": daemon}
    return [
        {
            "type": "TEXT_MESSAGE_START",
            "message_id": message_id,
            "role": "system",
            "metadata": metadata,
        },
        {
            "type": "TEXT_MESSAGE_CONTENT",
            "message_id": message_id,
            "delta": text,
            "metadata": metadata,
        },
        {"type": "TEXT_MESSAGE_END", "message_id": message_id, "metadata": metadata},
    ]


def test_daemon_reasoning_metadata_preserves_absent_empty_and_text() -> None:
    from seamus.harness.daemon_messages import build_daemon_answer_events

    absent_events = build_daemon_answer_events(text="answer", kind="naming")
    assert all("reasoning" not in ev["metadata"]["daemon"] for ev in absent_events)
    absent = aggregate_events_to_chat_messages(absent_events)[0]
    assert absent.daemon is not None
    assert absent.daemon.reasoning is None

    empty_events = build_daemon_answer_events(text="answer", kind="naming", reasoning="")
    assert all(ev["metadata"]["daemon"]["reasoning"] == "" for ev in empty_events)
    empty = aggregate_events_to_chat_messages(empty_events)[0]
    assert empty.daemon is not None
    assert empty.daemon.reasoning == ""

    text_events = _daemon_events(reasoning="private reasoning")
    text = aggregate_events_to_chat_messages(text_events)[0]
    assert text.daemon is not None
    assert text.daemon.reasoning == "private reasoning"


def test_daemon_events_build_single_system_message_without_touching_assistant() -> None:
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "name this thread"},
        {"type": "RUN_STARTED", "run_id": "r1"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "Sure."},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
        *_daemon_events(),
        {"type": "RUN_FINISHED", "run_id": "r1"},
    ]
    messages = aggregate_events_to_chat_messages(events)

    daemons = [m for m in messages if m.daemon is not None]
    assert len(daemons) == 1
    daemon = daemons[0]
    assert daemon.id == "d1"
    assert daemon.role == "system"
    assert daemon.text == "my-slug"
    assert daemon.daemon is not None
    assert daemon.daemon.kind == "naming"
    assert daemon.daemon.label == "Thread Naming"
    assert daemon.daemon.scope == "thread"

    # The daemon text stayed out of the assistant message and its parts.
    assistant = next(m for m in messages if m.role == "assistant")
    assert assistant.text == "Sure."
    assert [p.content for p in (assistant.parts or []) if p.type == "text"] == ["Sure."]

    # A genuine run that produced assistant text must not gain a stopped marker.
    assert all(m.inferenceStopped is None for m in messages)


def test_conversation_map_projects_comments_transitions_and_visible_messages() -> None:
    messages = [
        ChatMessageResponse(id="u1", role="user", text="first", timestamp="2025-01-01T00:00:00Z"),
        ChatMessageResponse(
            id="comment-c1",
            role="system",
            text="note",
            timestamp="2025-01-01T00:00:01Z",
            comment=CommentInfoSchema(
                id=UUID("00000000-0000-0000-0000-0000000000c1"),
                thread_id=UUID("00000000-0000-0000-0000-0000000000c1"),
                text="note",
                anchor_seq=1,
                sort_order=0,
                created_at=datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC),
                updated_at=datetime(2025, 1, 1, 0, 0, 1, tzinfo=UTC),
            ),
        ),
        ChatMessageResponse(id="u2", role="user", text="second", timestamp="2025-01-01T00:00:02Z"),
    ]

    items = build_conversation_map(messages)

    assert [(item.id, item.kind) for item in items] == [
        ("u1", "message"),
        ("comment-c1", "comment"),
        ("u2", "message"),
    ]
    assert all(not hasattr(item, "text") for item in items)


def test_conversation_map_transition_targets_next_message_and_has_truthful_bubble_count() -> None:
    from seamus.harness.messages import extract_typed_bubbles

    messages = [
        ChatMessageResponse(
            id="transition-t2",
            role="system",
            text="",
            timestamp="2025-01-01T00:00:01Z",
            threadTransition=ThreadTransitionInfoSchema(threadId="t2", threadName="Follow-up"),
        ),
        ChatMessageResponse(id="u2", role="user", text="second", timestamp="2025-01-01T00:00:02Z"),
    ]

    items = build_conversation_map(messages)

    assert [(item.id, item.kind) for item in items] == [
        ("transition-t2", "transition"),
        ("u2", "message"),
    ]
    assert len(items) == len(extract_typed_bubbles(messages))


def test_daemon_bubbles_are_one_kind_and_paginate() -> None:
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "go"},
        *_daemon_events(),
        *_daemon_events("d2", "second answer"),
    ]
    messages = aggregate_events_to_chat_messages(events)

    from seamus.harness.messages import extract_typed_bubbles

    kinds = [(b_id, kind) for b_id, _, kind in extract_typed_bubbles(messages)]
    assert kinds == [("u1", "user"), ("d1", "daemon"), ("d2", "daemon")]

    page = paginate_chat_messages(messages, limit=10, tail=True)
    assert page.total_bubbles == 3
    assert [m.id for m in page.messages] == ["u1", "d1", "d2"]
    assert page.messages[1].daemon is not None
    assert page.messages[2].text == "second answer"

    hidden_only = paginate_chat_messages(
        messages,
        limit=10,
        include_reasoning=False,
        include_tool_calls=False,
        include_daemons=False,
    )
    assert hidden_only.total_bubbles == 1
    assert [m.id for m in hidden_only.messages] == ["u1"]


def test_daemon_bubble_is_a_hidden_gap_boundary() -> None:
    from seamus.harness.messages import compute_hidden_before_map

    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "go"},
        {"type": "REASONING_START", "message_id": "r1"},
        {"type": "REASONING_MESSAGE_CONTENT", "message_id": "r1", "delta": "hidden thought"},
        {"type": "REASONING_END", "message_id": "r1"},
        *_daemon_events(),
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "done"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    hidden, trailing = compute_hidden_before_map(
        messages, include_reasoning=False, include_tool_calls=False
    )
    # The daemon answer resets the gap, so the assistant text after it reports
    # nothing hidden even though a reasoning block precedes the daemon bubble.
    assert hidden["a1"].reasoningCount == 0
    assert trailing.reasoningCount == 0

    without_daemon = [ev for ev in events if "metadata" not in ev]
    control, _ = compute_hidden_before_map(
        aggregate_events_to_chat_messages(without_daemon),
        include_reasoning=False,
        include_tool_calls=False,
    )
    assert control["a1"].reasoningCount == 1


def test_daemon_events_do_not_become_branchable_bubbles() -> None:
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "go"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "partial"},
        *_daemon_events(),
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": " tail"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
    ]
    bubbles = extract_branchable_bubbles(events)
    assert [b.item_type for b in bubbles] == ["user_message", "bot_message", "bot_message"]
    # The daemon event terminates the assistant span it interrupts and is never
    # part of one: no span carries daemon text and none is attributed to its id.
    assert all(b.rep_id != "d1" for b in bubbles)
    assert all("my-slug" not in b.user_text for b in bubbles)
    assert bubbles[1].end_idx < events.index(events[3])
    assert bubbles[2].start_idx > events.index(events[4])


def test_artifact_created_after_daemon_attaches_to_last_assistant() -> None:
    events = [
        {"type": "USER_MESSAGE", "id": "u1", "content": "ask me"},
        {"type": "TEXT_MESSAGE_START", "message_id": "a1", "role": "assistant"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "a1", "delta": "Please answer:"},
        {"type": "TEXT_MESSAGE_END", "message_id": "a1"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "make_questionnaire"},
        *_daemon_events(),
        {
            "type": "ARTIFACT_CREATED",
            "artifact_id": "q-uuid-1",
            "kind": "questionnaires",
            "uuid": "q-uuid-1",
        },
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "tc1", "content": "q-uuid-1"},
    ]
    messages = aggregate_events_to_chat_messages(events)
    asst = next(m for m in messages if m.id == "a1")
    assert any(
        part.type == "artifact" and part.id == "artifact-q-uuid-1" for part in (asst.parts or [])
    )


def test_focus_pagination_preserves_artifact_parts() -> None:
    messages = [
        ChatMessageResponse(
            id="asst-q",
            role="assistant",
            text="",
            parts=[
                MessagePartSchema(
                    type="tool_call",
                    id="tc1",
                    toolCall=ToolCallRecordSchema(id="tc1", name="make_questionnaire"),
                ),
                MessagePartSchema(
                    type="artifact",
                    id="artifact-q-1",
                    artifact={"uuid": "q-1", "name": "q-1", "kind": "questionnaires"},
                ),
            ],
            timestamp="12:00:00",
        )
    ]
    focused = paginate_chat_messages(messages, limit=10, focus_only=True)
    assert focused.total_bubbles == 1
    assert [part.id for part in (focused.messages[0].parts or [])] == ["artifact-q-1"]
    assert focused.oldest_bubble_id == "artifact-q-1"
    assert focused.newest_bubble_id == "artifact-q-1"
