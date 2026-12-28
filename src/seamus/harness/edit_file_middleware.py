"""Middleware extending ``edit_file`` with multi-hunk edits and clarifying ``grep``."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from typing import Any

from langchain.agents.middleware import AgentMiddleware
from langchain.agents.middleware.types import ModelRequest, ModelResponse
from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, StructuredTool
from langgraph.prebuilt.tool_node import ToolCallRequest
from langgraph.types import Command
from pydantic import BaseModel, Field

_MULTI_HUNK_DESCRIPTION = (
    "Performs exact string replacements in a file. Pass either (`old_string`, `new_string`) "
    "for a single edit, or `edits` (a list of `{old_string, new_string, replace_all?}` objects) "
    "to apply multiple non-overlapping edits to the same file in a single tool call."
)

_LITERAL_GREP_NOTE = (
    " NOTE: Matches LITERAL text only (not regex); run separate calls for alternatives."
)


class EditHunk(BaseModel):
    """Single replacement hunk within a multi-hunk ``edit_file`` call."""

    old_string: str = Field(description="Exact text to replace.")
    new_string: str = Field(description="Replacement text.")
    replace_all: bool = Field(default=False, description="Replace all occurrences of old_string.")


class MultiHunkEditInput(BaseModel):
    """Schema for ``edit_file`` supporting single or multi-hunk replacements."""

    file_path: str = Field(description="Absolute path to the file to modify.")
    old_string: str | None = Field(default=None, description="Exact text to replace (single edit).")
    new_string: str | None = Field(default=None, description="Replacement text (single edit).")
    replace_all: bool = Field(default=False, description="Replace all occurrences (single edit).")
    edits: list[EditHunk] | None = Field(
        default=None,
        description="Optional list of sequential `{old_string, new_string, replace_all?}` edits.",
    )


def _normalize_path(file_path: str) -> str:
    """Validate and normalize an absolute sandbox file path."""
    if not file_path.startswith("/") or ".." in file_path.split("/"):
        raise ValueError(f"Path must be an absolute path without '..': {file_path!r}")
    return file_path


def _patch_tool_for_model(tool: Any) -> Any:
    """Return a copy of ``tool`` with updated schema/description for ``edit_file`` and ``grep``."""
    if not isinstance(tool, BaseTool):
        return tool
    if tool.name == "edit_file":
        return StructuredTool(
            name=tool.name,
            description=_MULTI_HUNK_DESCRIPTION,
            args_schema=MultiHunkEditInput,
            func=getattr(tool, "func", None),
            coroutine=getattr(tool, "coroutine", None),
        )
    if tool.name == "grep" and _LITERAL_GREP_NOTE.strip() not in (tool.description or ""):
        return tool.model_copy(update={"description": f"{tool.description}{_LITERAL_GREP_NOTE}"})
    return tool


def _parse_hunks(args: Mapping[str, Any]) -> tuple[list[EditHunk] | None, str | None]:
    """Validate and extract multi-hunk edits, or return ``(None, None)`` for single-edit calls."""
    raw_edits = args.get("edits")
    if raw_edits is None:
        return None, None
    if args.get("old_string") is not None or args.get("new_string") is not None:
        return None, "Error: pass either `edits` or (`old_string`, `new_string`), not both."
    if not isinstance(raw_edits, list) or not raw_edits:
        return (
            None,
            "Error: `edits` must be a non-empty list of `{old_string, new_string}` objects.",
        )
    hunks: list[EditHunk] = []
    for idx, item in enumerate(raw_edits):
        if not isinstance(item, Mapping):
            return (
                None,
                f"Error: edits[{idx}] must be an object with `old_string` and `new_string`.",
            )
        try:
            hunks.append(EditHunk.model_validate(item))
        except Exception as exc:
            return None, f"Error: invalid edits[{idx}]: {exc}"
    return hunks, None


class MultiHunkEditMiddleware(AgentMiddleware):
    """Enable multi-hunk ``edit_file`` calls and clarify ``grep`` literal matching."""

    def __init__(self, *, backend: Any) -> None:
        super().__init__()
        self._backend = backend

    def _prepare_model_request(self, request: ModelRequest) -> ModelRequest:
        tools = request.tools
        if not tools:
            return request
        patched = [_patch_tool_for_model(t) for t in tools]
        return request.override(tools=patched)

    def wrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], ModelResponse],
    ) -> ModelResponse:
        return handler(self._prepare_model_request(request))

    async def awrap_model_call(
        self,
        request: ModelRequest,
        handler: Callable[[ModelRequest], Awaitable[ModelResponse]],
    ) -> ModelResponse:
        return await handler(self._prepare_model_request(request))

    def wrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], ToolMessage | Command[Any]],
    ) -> ToolMessage | Command[Any]:
        tool_call = request.tool_call
        if tool_call.get("name") != "edit_file":
            return handler(request)
        args = tool_call.get("args") or {}
        hunks, err = _parse_hunks(args)
        if err is not None:
            return ToolMessage(
                content=err,
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )
        if hunks is None:
            return handler(request)

        file_path = args.get("file_path")
        if not isinstance(file_path, str):
            return ToolMessage(
                content="Error: `file_path` must be a string.",
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )
        try:
            validated_path = _normalize_path(file_path)
        except ValueError as exc:
            return ToolMessage(
                content=f"Error: {exc}",
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )

        total_occurrences = 0
        for idx, hunk in enumerate(hunks):
            res = self._backend.edit(
                validated_path,
                hunk.old_string,
                hunk.new_string,
                replace_all=hunk.replace_all,
            )
            if res.error:
                return ToolMessage(
                    content=f"Error on edits[{idx}] after {idx} applied hunk(s): {res.error}",
                    name="edit_file",
                    tool_call_id=tool_call["id"],
                    status="error",
                )
            total_occurrences += int(res.occurrences or 0)

        return ToolMessage(
            content=(
                f"Successfully applied {len(hunks)} edit(s) "
                f"({total_occurrences} replacement(s)) in '{validated_path}'"
            ),
            name="edit_file",
            tool_call_id=tool_call["id"],
            status="success",
        )

    async def awrap_tool_call(
        self,
        request: ToolCallRequest,
        handler: Callable[[ToolCallRequest], Awaitable[ToolMessage | Command[Any]]],
    ) -> ToolMessage | Command[Any]:
        tool_call = request.tool_call
        if tool_call.get("name") != "edit_file":
            return await handler(request)
        args = tool_call.get("args") or {}
        hunks, err = _parse_hunks(args)
        if err is not None:
            return ToolMessage(
                content=err,
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )
        if hunks is None:
            return await handler(request)

        file_path = args.get("file_path")
        if not isinstance(file_path, str):
            return ToolMessage(
                content="Error: `file_path` must be a string.",
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )
        try:
            validated_path = _normalize_path(file_path)
        except ValueError as exc:
            return ToolMessage(
                content=f"Error: {exc}",
                name="edit_file",
                tool_call_id=tool_call["id"],
                status="error",
            )

        total_occurrences = 0
        for idx, hunk in enumerate(hunks):
            res = await self._backend.aedit(
                validated_path,
                hunk.old_string,
                hunk.new_string,
                replace_all=hunk.replace_all,
            )
            if res.error:
                return ToolMessage(
                    content=f"Error on edits[{idx}] after {idx} applied hunk(s): {res.error}",
                    name="edit_file",
                    tool_call_id=tool_call["id"],
                    status="error",
                )
            total_occurrences += int(res.occurrences or 0)

        return ToolMessage(
            content=(
                f"Successfully applied {len(hunks)} edit(s) "
                f"({total_occurrences} replacement(s)) in '{validated_path}'"
            ),
            name="edit_file",
            tool_call_id=tool_call["id"],
            status="success",
        )
