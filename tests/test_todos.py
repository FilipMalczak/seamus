"""Unit tests for native LMXML task planning toolset and tree restructuring."""

import asyncio
from datetime import UTC, datetime
from typing import Any
from unittest.mock import MagicMock
from uuid import uuid4

import pytest
from langchain.agents.middleware.types import ToolCallRequest
from langchain_core.messages import AIMessage, ToolMessage
from langgraph.prebuilt.tool_node import ToolNode

from seamus.domain.entities import Thread, TodoItem
from seamus.harness.todos import (
    SeamusTodoMiddleware,
    apply_child_added_rule,
    move_item,
    normalize_status,
    propagate_state_changes,
    reconstruct_todos_at_slice,
    render_plan_text,
)


def test_normalize_status() -> None:
    """Verify case-insensitivity, whitespace trimming, and alias mapping."""
    assert normalize_status("PENDING") == "pending"
    assert normalize_status("  Todo  ") == "pending"
    assert normalize_status("wip") == "wip"
    assert normalize_status("In_Progress") == "wip"
    assert normalize_status("done") == "done"
    assert normalize_status("Completed") == "done"
    assert normalize_status("abandoned") == "abandoned"
    assert normalize_status("Skipped") == "abandoned"
    assert normalize_status("omitted") == "abandoned"

    with pytest.raises(ValueError, match="Invalid status 'unknown'"):
        normalize_status("unknown")


def test_render_plan_text_hierarchy() -> None:
    """Verify hierarchical 1-based paths, 2-space indentation, and display tokens."""
    # Empty plan
    assert render_plan_text([]) is None

    t0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    items = [
        TodoItem(id="abcd", content="foo", status="wip", parent_id=None, position=1, created_at=t0),
        TodoItem(
            id="1abc", content="bar", status="done", parent_id="abcd", position=1, created_at=t0
        ),
        TodoItem(
            id="2abc", content="baz", status="wip", parent_id="abcd", position=2, created_at=t0
        ),
        TodoItem(
            id="ab3d",
            content="barbaz",
            status="pending",
            parent_id="abcd",
            position=3,
            created_at=t0,
        ),
        TodoItem(
            id="8e1f",
            content="skipped",
            status="abandoned",
            parent_id="abcd",
            position=4,
            created_at=t0,
        ),
        TodoItem(
            id="1234",
            content="top second",
            status="pending",
            parent_id=None,
            position=2,
            created_at=t0,
        ),
    ]

    expected = (
        "1. (abcd) [WIP] foo\n"
        "  1.1. (1abc) [DONE] bar\n"
        "  1.2. (2abc) [WIP] baz\n"
        "  1.3. (ab3d) [TODO] barbaz\n"
        "  1.4. (8e1f) [ABANDONED] skipped\n"
        "2. (1234) [TODO] top second"
    )
    assert render_plan_text(items) == expected


def test_move_item_reordering_under_same_parent() -> None:
    """Verify reordering sibling items using 1-based new_position."""
    t0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    items = [
        TodoItem(id="root", content="foo", parent_id=None, position=1, created_at=t0),
        TodoItem(id="bar", content="bar", parent_id="root", position=1, created_at=t0),
        TodoItem(id="baz", content="baz", parent_id="root", position=2, created_at=t0),
        TodoItem(id="qux", content="qux", parent_id="root", position=3, created_at=t0),
    ]

    # Move qux to position 1
    ok, msg = move_item(items, "qux", new_parent=None, new_position=1)
    assert ok, msg
    assert msg == "OK"

    # Sibling order under root should now be qux (1), bar (2), baz (3)
    by_id = {it.id: it for it in items}
    assert by_id["qux"].position == 1
    assert by_id["bar"].position == 2
    assert by_id["baz"].position == 3


def test_move_item_reparenting_and_cycle_prevention() -> None:
    """Verify moving an item to a new parent, to root, and preventing cycles."""
    t0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    items = [
        TodoItem(id="p1", content="parent 1", parent_id=None, position=1, created_at=t0),
        TodoItem(id="c1", content="child 1", parent_id="p1", position=1, created_at=t0),
        TodoItem(id="gc1", content="grandchild 1", parent_id="c1", position=1, created_at=t0),
        TodoItem(id="p2", content="parent 2", parent_id=None, position=2, created_at=t0),
    ]

    # Prevent self-parenting
    ok, err = move_item(items, "p1", new_parent="p1", new_position=None)
    assert not ok
    assert "cannot become its own parent" in err

    # Prevent cycles (moving p1 under grandchild gc1)
    ok, err = move_item(items, "p1", new_parent="gc1", new_position=None)
    assert not ok
    assert "cycle detected" in err

    # Out of bounds position check
    ok, err = move_item(items, "c1", new_parent="p2", new_position=99)
    assert not ok
    assert "Invalid new_position" in err

    # Valid move: move c1 under p2 (omitting new_position -> append)
    ok, msg = move_item(items, "c1", new_parent="p2", new_position=None)
    assert ok
    c1_item = next(it for it in items if it.id == "c1")
    assert c1_item.parent_id == "p2"
    assert c1_item.position == 1

    # Promote c1 to root
    ok, msg = move_item(items, "c1", new_parent="root", new_position=1)
    assert ok
    assert c1_item.parent_id is None
    assert c1_item.position == 1


def test_auto_state_rule_1_parent_closed() -> None:
    """Rule 1: Parent becomes CLOSED -> WIP children match parent, PENDING become ABANDONED."""
    items = [
        TodoItem(id="p", content="parent", status="wip", parent_id=None, position=1),
        TodoItem(id="c_wip", content="c1", status="wip", parent_id="p", position=1),
        TodoItem(id="c_todo", content="c2", status="pending", parent_id="p", position=2),
        TodoItem(id="c_done", content="c3", status="done", parent_id="p", position=3),
        TodoItem(id="c_sub", content="c4", status="pending", parent_id="c_wip", position=1),
    ]

    # Parent transitions to DONE
    propagate_state_changes(items, "p", old_status="wip", new_status="done")
    by_id = {it.id: it for it in items}
    assert by_id["c_wip"].status == "done"
    assert by_id["c_todo"].status == "abandoned"
    assert by_id["c_done"].status == "done"  # Preserved
    assert by_id["c_sub"].status == "abandoned"  # Cascaded down

    # Test parent becoming ABANDONED
    items2 = [
        TodoItem(id="p", content="parent", status="wip", parent_id=None, position=1),
        TodoItem(id="c_wip", content="c1", status="wip", parent_id="p", position=1),
        TodoItem(id="c_todo", content="c2", status="pending", parent_id="p", position=2),
    ]
    propagate_state_changes(items2, "p", old_status="wip", new_status="abandoned")
    by_id2 = {it.id: it for it in items2}
    assert by_id2["c_wip"].status == "abandoned"
    assert by_id2["c_todo"].status == "abandoned"


def test_auto_state_rule_2_child_added_open_to_done_parent() -> None:
    """Rule 2: Parent is DONE and child is added OPEN -> parent becomes WIP depth-first."""
    items = [
        TodoItem(id="root", content="root", status="done", parent_id=None, position=1),
        TodoItem(id="sub", content="sub", status="done", parent_id="root", position=1),
    ]

    new_child = TodoItem(id="leaf", content="leaf", status="pending", parent_id="sub", position=1)
    items.append(new_child)
    apply_child_added_rule(items, new_child)

    by_id = {it.id: it for it in items}
    assert by_id["sub"].status == "wip"
    assert by_id["root"].status == "wip"


def test_auto_state_rule_3_child_reopened_to_open() -> None:
    """Rule 3: Child reopened from CLOSED to OPEN under DONE parent -> parent becomes WIP."""
    items = [
        TodoItem(id="root", content="root", status="done", parent_id=None, position=1),
        TodoItem(id="sub", content="sub", status="done", parent_id="root", position=1),
        TodoItem(id="leaf", content="leaf", status="done", parent_id="sub", position=1),
    ]

    # Reopen leaf from done to wip
    leaf = next(it for it in items if it.id == "leaf")
    leaf.status = "wip"
    propagate_state_changes(items, "leaf", old_status="done", new_status="wip")

    by_id = {it.id: it for it in items}
    assert by_id["sub"].status == "wip"
    assert by_id["root"].status == "wip"


def test_seamus_todo_middleware_tools() -> None:
    """Verify create_todo_item, edit_todo_item, and delete_todo_item tools."""
    thread = Thread()
    mock_ws = MagicMock()
    middleware = SeamusTodoMiddleware(
        get_thread=lambda: thread,
        workspace_manager=mock_ws,
        agent_id=uuid4(),
        session_id=uuid4(),
        on_todos_changed=MagicMock(),
    )

    # 1. create_todo_item
    # Content empty -> error
    res = middleware.handle_create_todo_item(content="   ")
    assert "Error: content cannot be empty" in res

    # Status abandoned on create -> error
    res = middleware.handle_create_todo_item(content="test", status="abandoned")
    assert "Cannot create a todo item with status 'abandoned'" in res

    # Missing parent -> error
    res = middleware.handle_create_todo_item(content="test", parent_id="dead")
    assert "Parent todo item 'dead' not found" in res

    # Successful create root item
    res = middleware.handle_create_todo_item(content="Root task", status="pending")
    assert "Created todo item" in res
    assert "[TODO]" in res
    assert len(thread.todos) == 1
    root_id = thread.todos[0].id

    # Create subtask under root task
    res = middleware.handle_create_todo_item(content="Child task", status="wip", parent_id=root_id)
    assert "Created todo item" in res
    assert "[WIP]" in res
    assert len(thread.todos) == 2
    child_id = thread.todos[1].id

    # 2. edit_todo_item
    # Call correctness: no arguments -> error
    res = middleware.handle_edit_todo_item(id=child_id)
    assert (
        "At least one of new_content, new_status, new_parent, or new_position must be provided"
        in res
    )

    # Empty stripped content -> error
    res = middleware.handle_edit_todo_item(id=child_id, new_content="   ")
    assert "new_content cannot be empty" in res

    # Invalid status -> error
    res = middleware.handle_edit_todo_item(id=child_id, new_status="invalid_status")
    assert "Invalid status 'invalid_status'" in res

    # Target not found -> error
    res = middleware.handle_edit_todo_item(id="nonexistent", new_content="Valid")
    assert "Todo item 'nonexistent' not found" in res

    # Edit content and status
    res = middleware.handle_edit_todo_item(
        id=child_id, new_content="Updated child", new_status="done"
    )
    assert f"Updated todo item ({child_id})" in res
    child = next(it for it in thread.todos if it.id == child_id)
    assert child.content == "Updated child"
    assert child.status == "done"

    # Cannot transition DONE to ABANDONED
    res = middleware.handle_edit_todo_item(id=child_id, new_status="abandoned")
    assert "Cannot transition todo item" in res
    assert "[DONE] to [ABANDONED]" in res

    # 3. delete_todo_item
    # Nonexistent ID -> error
    res = middleware.handle_delete_todo_item(id="bad_id")
    assert "Todo item 'bad_id' not found" in res

    # Delete root task cascades to child task
    res = middleware.handle_delete_todo_item(id=root_id)
    assert "Deleted todo item" in res
    assert "and 1 subtasks" in res
    assert len(thread.todos) == 0


def test_create_todo_item_uses_max_position_with_gaps() -> None:
    """Creating a todo when existing sibling positions have gaps avoids position collisions."""
    t0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    thread = Thread(
        todos=[
            TodoItem(id="aa11", content="first", position=1, created_at=t0),
            TodoItem(id="bb22", content="third", position=3, created_at=t0),
        ]
    )
    middleware = SeamusTodoMiddleware(
        get_thread=lambda: thread,
        workspace_manager=MagicMock(),
        agent_id=uuid4(),
        session_id=uuid4(),
    )

    res = middleware.handle_create_todo_item(content="fourth")
    assert "Created todo item" in res
    assert [t.content for t in thread.todos] == ["first", "third", "fourth"]
    assert [t.position for t in thread.todos] == [1, 3, 4]


@pytest.mark.asyncio
async def test_parallel_create_todo_calls_preserve_exact_order(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Parallel create_todo_item calls in a single ToolNode batch preserve [a, b, c, d, e]."""

    async def _run_batch() -> None:
        thread = Thread()
        middleware = SeamusTodoMiddleware(
            get_thread=lambda: thread,
            workspace_manager=MagicMock(),
            agent_id=uuid4(),
            session_id=uuid4(),
        )

        # Inject a deterministic delay on the first tool call during persistence/callback
        # to prove serialization prevents b..e from overtaking a.
        create_tool = next(t for t in middleware.tools if t.name == "create_todo_item")
        orig_apersist = middleware._apersist_and_notify
        call_count = 0

        async def _slow_first_persist(th: Thread) -> None:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                await asyncio.sleep(0.02)
            await orig_apersist(th)

        monkeypatch.setattr(middleware, "_apersist_and_notify", _slow_first_persist)

        tool_node = ToolNode(
            middleware.tools,
            awrap_tool_call=middleware.awrap_tool_call,
        )
        tool_calls: list[dict[str, Any]] = [
            {
                "name": "create_todo_item",
                "args": {"content": letter},
                "id": f"call_{idx}",
                "type": "tool_call",
            }
            for idx, letter in enumerate(["a", "b", "c", "d", "e"])
        ]

        # Simulate ToolNode._afunc concurrent dispatch via awrap_tool_call
        async def _run_wrapped(tc: dict[str, Any]) -> ToolMessage:
            req = ToolCallRequest(
                tool_call=tc,  # type: ignore[arg-type]
                tool=create_tool,
                state={"messages": []},
                runtime=MagicMock(),
            )

            async def _handler(r: ToolCallRequest) -> ToolMessage:
                res = await create_tool.ainvoke(r.tool_call["args"])
                return ToolMessage(content=str(res), tool_call_id=str(r.tool_call["id"]))

            out = await middleware.awrap_tool_call(req, _handler)
            assert isinstance(out, ToolMessage)
            return out

        outputs = await asyncio.gather(*(_run_wrapped(tc) for tc in tool_calls))
        assert len(outputs) == 5
        assert [t.content for t in thread.todos] == ["a", "b", "c", "d", "e"]
        assert [t.position for t in thread.todos] == [1, 2, 3, 4, 5]
        _ = tool_node  # ensure ToolNode accepts awrap_tool_call

    for _ in range(5):
        await _run_batch()


@pytest.mark.asyncio
async def test_out_of_order_arrival_still_executes_in_ai_message_order() -> None:
    """Out-of-order Send('tools', [tc]) arrivals still execute in AIMessage.tool_calls order."""
    thread = Thread()
    middleware = SeamusTodoMiddleware(
        get_thread=lambda: thread,
        workspace_manager=MagicMock(),
        agent_id=uuid4(),
        session_id=uuid4(),
    )
    create_tool = next(t for t in middleware.tools if t.name == "create_todo_item")
    tool_calls: list[dict[str, Any]] = [
        {
            "name": "create_todo_item",
            "args": {"content": letter},
            "id": f"call_{idx}",
            "type": "tool_call",
        }
        for idx, letter in enumerate(["a", "b", "c", "d", "e"])
    ]
    ai_msg = AIMessage(content="", tool_calls=tool_calls)

    # Intentionally arrive in reverse order: e, d, c, b arrive immediately; a is delayed 40ms
    # before reaching awrap_tool_call.
    pre_arrival_delays = {
        "call_0": 0.04,
        "call_1": 0.015,
        "call_2": 0.01,
        "call_3": 0.005,
        "call_4": 0.0,
    }

    async def _run_delayed(tc: dict[str, Any]) -> ToolMessage:
        await asyncio.sleep(pre_arrival_delays[str(tc["id"])])
        req = ToolCallRequest(
            tool_call=tc,  # type: ignore[arg-type]
            tool=create_tool,
            state={"messages": [ai_msg]},
            runtime=MagicMock(),
        )

        async def _handler(r: ToolCallRequest) -> ToolMessage:
            res = await create_tool.ainvoke(r.tool_call["args"])
            return ToolMessage(content=str(res), tool_call_id=str(r.tool_call["id"]))

        out = await middleware.awrap_tool_call(req, _handler)
        assert isinstance(out, ToolMessage)
        return out

    outputs = await asyncio.gather(*(_run_delayed(tc) for tc in tool_calls))
    assert len(outputs) == 5
    assert [t.content for t in thread.todos] == ["a", "b", "c", "d", "e"]
    assert [t.position for t in thread.todos] == [1, 2, 3, 4, 5]


def test_reconstruct_todos_at_slice_rewinds_and_deep_copies() -> None:
    """Reconstructing todos at a historical slice undoes later mutations and preserves IDs."""
    t0 = datetime(2026, 11, 9, 10, 0, tzinfo=UTC)
    events = [
        {"type": "TEXT_MESSAGE_START", "message_id": "u1", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u1", "delta": "Plan"},
        {"type": "TEXT_MESSAGE_END", "message_id": "u1"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc1", "delta": '{"content": "Alpha"}'},
        {"type": "TOOL_CALL_END", "tool_call_id": "tc1"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc1",
            "content": "Created todo item (aa11) [TODO]: Alpha",
            "timestamp": 1762682400000,
        },
        {"type": "TOOL_CALL_START", "tool_call_id": "tc2", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc2", "delta": '{"content": "Beta"}'},
        {"type": "TOOL_CALL_END", "tool_call_id": "tc2"},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc2",
            "content": "Created todo item (bb22) [TODO]: Beta",
            "timestamp": 1762682401000,
        },
        # Error result should be ignored during replay
        {"type": "TOOL_CALL_START", "tool_call_id": "tc_err", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc_err", "delta": '{"content": "   "}'},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc_err",
            "content": "Error: content cannot be empty.",
        },
        {"type": "RUN_FINISHED"},
        # Turn 2: edit Alpha to done, add Gamma, delete Beta
        {"type": "TEXT_MESSAGE_START", "message_id": "u2", "role": "user"},
        {"type": "TEXT_MESSAGE_CONTENT", "message_id": "u2", "delta": "Update"},
        {"type": "TEXT_MESSAGE_END", "message_id": "u2"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc3", "tool_call_name": "edit_todo_item"},
        {
            "type": "TOOL_CALL_ARGS",
            "tool_call_id": "tc3",
            "delta": '{"id": "aa11", "new_status": "done"}',
        },
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "tc3", "content": "Updated todo item (aa11)."},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc4", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc4", "delta": '{"content": "Gamma"}'},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc4",
            "content": "Created todo item (cc33) [TODO]: Gamma",
        },
        {"type": "TOOL_CALL_START", "tool_call_id": "tc5", "tool_call_name": "delete_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc5", "delta": '{"id": "bb22"}'},
        {"type": "TOOL_CALL_RESULT", "tool_call_id": "tc5", "content": "Deleted todo item (bb22)."},
        {"type": "RUN_FINISHED"},
    ]

    # End-of-thread state matches Turn 2 outcome: Alpha (done), Gamma (pending)
    thread = Thread(
        todos=[
            TodoItem(id="aa11", content="Alpha", status="done", position=1, created_at=t0),
            TodoItem(id="cc33", content="Gamma", status="pending", position=2, created_at=t0),
        ],
        events=events,
    )

    # 1. Tip slice -> deep copy
    tip = reconstruct_todos_at_slice(thread, events, len(events))
    assert [(t.id, t.content, t.status) for t in tip] == [
        ("aa11", "Alpha", "done"),
        ("cc33", "Gamma", "pending"),
    ]
    tip[0].content = "Mutated"
    assert thread.todos[0].content == "Alpha"

    # 2. Slice before any todo created -> empty list
    before_todos = reconstruct_todos_at_slice(thread, events, 3)
    assert before_todos == []

    # 3. Slice at end of Turn 1 (index 15, right after RUN_FINISHED) -> Alpha & Beta both pending
    turn1_todos = reconstruct_todos_at_slice(thread, events, 15)
    assert [(t.id, t.content, t.status, t.position) for t in turn1_todos] == [
        ("aa11", "Alpha", "pending", 1),
        ("bb22", "Beta", "pending", 2),
    ]

    # 4. Slice after all todo ops (only trailing RUN_FINISHED in tail) -> deep copy without replay
    no_tail_ops = reconstruct_todos_at_slice(thread, events, len(events) - 1)
    assert [(t.id, t.content, t.status) for t in no_tail_ops] == [
        ("aa11", "Alpha", "done"),
        ("cc33", "Gamma", "pending"),
    ]


@pytest.mark.asyncio
async def test_todo_tool_argument_aliases_and_replay() -> None:
    """Todo schemas and replay accept common aliases (status/content/parent_id/position/todo_id)."""
    from seamus.harness.todos import (
        CreateTodoItemInput,
        DeleteTodoItemInput,
        EditTodoItemInput,
    )

    # 1. JSON schema preserves canonical field names only
    assert list(EditTodoItemInput.model_json_schema()["properties"].keys()) == [
        "id",
        "new_content",
        "new_status",
        "new_parent",
        "new_position",
    ]

    # 2. CreateTodoItemInput aliases, None status fallback, and int ID coercion
    c1 = CreateTodoItemInput.model_validate(
        {"text": "Task A", "state": "in-progress", "parent": 1234}
    )
    assert c1.content == "Task A"
    assert c1.status == "in-progress"
    assert c1.parent_id == "1234"
    assert normalize_status("in-progress") == "wip"
    assert normalize_status("in progress") == "wip"

    c2 = CreateTodoItemInput.model_validate({"title": "Task B", "status": None})
    assert c2.content == "Task B"
    assert c2.status == "pending"

    # 3. EditTodoItemInput aliases and canonical precedence
    e1 = EditTodoItemInput.model_validate(
        {
            "todo_id": 1234,
            "content": "Renamed",
            "status": "done",
            "parent_id": "abcd",
            "position": 2,
        }
    )
    assert e1.id == "1234"
    assert e1.new_content == "Renamed"
    assert e1.new_status == "done"
    assert e1.new_parent == "abcd"
    assert e1.new_position == 2

    e2 = EditTodoItemInput.model_validate(
        {
            "id": "aa11",
            "item_id": "bb22",
            "new_status": "wip",
            "status": "done",
            "new_content": "Canonical",
            "content": "Alias",
        }
    )
    assert e2.id == "aa11"
    assert e2.new_status == "wip"
    assert e2.new_content == "Canonical"

    d1 = DeleteTodoItemInput.model_validate({"item_id": 5678})
    assert d1.id == "5678"

    # 4. Sync invoke and async ainvoke on StructuredTool accept aliases
    thread = Thread()
    middleware = SeamusTodoMiddleware(
        get_thread=lambda: thread,
        workspace_manager=MagicMock(),
        agent_id=uuid4(),
        session_id=uuid4(),
    )
    create_tool = next(t for t in middleware.tools if t.name == "create_todo_item")
    edit_tool = next(t for t in middleware.tools if t.name == "edit_todo_item")
    delete_tool = next(t for t in middleware.tools if t.name == "delete_todo_item")

    create_tool.invoke({"task": "Step 1", "state": "todo"})
    create_tool.invoke({"task": "Step 2", "status": "done"})
    id1, id2 = thread.todos[0].id, thread.todos[1].id

    res_sync = edit_tool.invoke({"id": id1, "status": "done", "content": "Step 1 done"})
    assert f"Updated todo item ({id1})" in res_sync
    assert thread.todos[0].status == "done"
    assert thread.todos[0].content == "Step 1 done"

    res_async = await edit_tool.ainvoke(
        {"todo_id": id2, "status": "wip", "parent": id1, "position": 1}
    )
    assert f"Updated todo item ({id2})" in res_async
    assert thread.todos[1].status == "wip"
    assert thread.todos[1].parent_id == id1
    assert thread.todos[1].position == 1
    # Rule 3: reopening closed child under DONE parent reverts parent to WIP
    assert thread.todos[0].status == "wip"

    res_del = await delete_tool.ainvoke({"item_id": id2})
    assert f"Deleted todo item ({id2})" in res_del
    assert len(thread.todos) == 1

    # 5. Historical replay reconstructs alias-based TOOL_CALL_ARGS accurately
    events = [
        {"type": "TOOL_CALL_START", "tool_call_id": "tc1", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc1", "delta": '{"title": "Alpha"}'},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc1",
            "content": "Created todo item (aa11) [TODO]: Alpha",
        },
        {"type": "TOOL_CALL_START", "tool_call_id": "tc2", "tool_call_name": "edit_todo_item"},
        {
            "type": "TOOL_CALL_ARGS",
            "tool_call_id": "tc2",
            "delta": '{"id": "aa11", "status": "done", "content": "Alpha v2"}',
        },
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc2",
            "content": "Updated todo item (aa11).",
        },
        {"type": "RUN_FINISHED"},
        {"type": "TOOL_CALL_START", "tool_call_id": "tc3", "tool_call_name": "create_todo_item"},
        {"type": "TOOL_CALL_ARGS", "tool_call_id": "tc3", "delta": '{"content": "Later"}'},
        {
            "type": "TOOL_CALL_RESULT",
            "tool_call_id": "tc3",
            "content": "Created todo item (bb22) [TODO]: Later",
        },
    ]
    replay_thread = Thread(
        todos=[
            TodoItem(id="aa11", content="Alpha v2", status="done", position=1),
            TodoItem(id="bb22", content="Later", status="pending", position=2),
        ],
        events=events,
    )
    rewound = reconstruct_todos_at_slice(replay_thread, events, 7)
    assert [(t.id, t.content, t.status) for t in rewound] == [("aa11", "Alpha v2", "done")]
