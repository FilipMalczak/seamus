"""Internal tool lifecycle events carried over the AG-UI custom event channel."""

from contextvars import ContextVar
from typing import Any

EARLY_TOOL_RESULT_EVENT = "SeamusEarlyToolResult"
TOOL_OUTPUT_CHUNK_EVENT = "SeamusToolOutputChunk"


def tool_output_chunk_payload(tool_call_id: str, stream: str, text: str) -> dict[str, str]:
    """Build the internal progress payload; callback order carries fragment ordering."""
    if stream not in {"stdout", "stderr"}:
        raise ValueError(f"Unsupported execute output stream: {stream}")
    return {"tool_call_id": tool_call_id, "stream": stream, "text": text}


ACTIVE_TOOL_EXECUTION: ContextVar[tuple[str, Any] | None] = ContextVar(
    "active_tool_execution", default=None
)
