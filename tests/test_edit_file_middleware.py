"""Unit tests for ``MultiHunkEditMiddleware``."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool

from seamus.harness.edit_file_middleware import MultiHunkEditInput, MultiHunkEditMiddleware


@dataclass
class _FakeEditResult:
    path: str | None = "/workspace/app.py"
    occurrences: int | None = 1
    error: str | None = None


class _FakeBackend:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, str, bool]] = []

    def edit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        *,
        replace_all: bool = False,
    ) -> _FakeEditResult:
        self.calls.append((file_path, old_string, new_string, replace_all))
        return _FakeEditResult(path=file_path, occurrences=1)

    async def aedit(
        self,
        file_path: str,
        old_string: str,
        new_string: str,
        *,
        replace_all: bool = False,
    ) -> _FakeEditResult:
        return self.edit(file_path, old_string, new_string, replace_all=replace_all)


class _FakeRequest:
    def __init__(self, tool_call: dict[str, Any]) -> None:
        self.tool_call = tool_call


class _FakeModelRequest:
    def __init__(self, tools: list[Any]) -> None:
        self.tools = tools

    def override(self, **kwargs: Any) -> _FakeModelRequest:
        return _FakeModelRequest(tools=kwargs.get("tools", self.tools))


def test_multi_hunk_edit_applies_sequentially() -> None:
    backend = _FakeBackend()
    mw = MultiHunkEditMiddleware(backend=backend)
    req = _FakeRequest(
        {
            "id": "tc-1",
            "name": "edit_file",
            "args": {
                "file_path": "/workspace/app.py",
                "edits": [
                    {"old_string": "foo", "new_string": "bar"},
                    {"old_string": "baz", "new_string": "qux", "replace_all": True},
                ],
            },
        }
    )

    def _fail_handler(_r: Any) -> ToolMessage:
        raise AssertionError("handler should not be called for multi-hunk edits")

    res = mw.wrap_tool_call(req, _fail_handler)  # type: ignore[arg-type]
    assert isinstance(res, ToolMessage)
    assert res.status == "success"
    assert "2 edit(s)" in str(res.content)
    assert backend.calls == [
        ("/workspace/app.py", "foo", "bar", False),
        ("/workspace/app.py", "baz", "qux", True),
    ]


async def test_multi_hunk_edit_rejects_ambiguous_args() -> None:
    backend = _FakeBackend()
    mw = MultiHunkEditMiddleware(backend=backend)
    req = _FakeRequest(
        {
            "id": "tc-2",
            "name": "edit_file",
            "args": {
                "file_path": "/workspace/app.py",
                "old_string": "a",
                "new_string": "b",
                "edits": [{"old_string": "c", "new_string": "d"}],
            },
        }
    )

    async def _fail_handler(_r: Any) -> ToolMessage:
        raise AssertionError("handler should not be called")

    res = await mw.awrap_tool_call(req, _fail_handler)  # type: ignore[arg-type]
    assert isinstance(res, ToolMessage)
    assert res.status == "error"
    assert "not both" in str(res.content)


def test_prepare_model_request_patches_edit_file_and_grep() -> None:
    backend = _FakeBackend()
    mw = MultiHunkEditMiddleware(backend=backend)
    edit_tool = StructuredTool.from_function(
        name="edit_file",
        description="Edit a file.",
        func=lambda file_path, old_string, new_string: "ok",
    )
    grep_tool = StructuredTool.from_function(
        name="grep",
        description="Search files.",
        func=lambda pattern: "ok",
    )
    patched = mw._prepare_model_request(_FakeModelRequest([edit_tool, grep_tool]))  # type: ignore[arg-type]
    assert isinstance(patched.tools[0], BaseTool)
    assert isinstance(patched.tools[1], BaseTool)
    assert patched.tools[0].args_schema is MultiHunkEditInput
    assert "edits" in MultiHunkEditInput.model_fields
    assert "LITERAL" in patched.tools[1].description
