"""Internal RPC endpoint for the in-sandbox Git shim."""

from __future__ import annotations

from typing import Annotated, Any

from fastapi import APIRouter, Header, HTTPException, status
from pydantic import BaseModel, Field

from seamus.harness.git_shim import execute_git_rpc, resolve_git_rpc_token

router = APIRouter(prefix="/internal", tags=["internal"])


class GitRpcRequest(BaseModel):
    """Payload sent by the in-sandbox `git` shim."""

    cwd: str
    args: list[str] = Field(default_factory=list)


class GitRpcResponse(BaseModel):
    """Sanitized Git command result returned to the sandbox."""

    returncode: int
    stdout: str = ""
    stderr: str = ""


@router.post("/git-rpc", response_model=GitRpcResponse)
async def handle_git_rpc(
    payload: GitRpcRequest,
    x_seamus_git_token: Annotated[str | None, Header()] = None,
) -> GitRpcResponse:
    """Execute a governed Git command for an authenticated sandbox session."""
    if not x_seamus_git_token:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Missing X-Seamus-Git-Token header.",
        )
    resolved = resolve_git_rpc_token(x_seamus_git_token)
    if resolved is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or expired Git RPC token.",
        )
    agent_id, session_id = resolved
    result: dict[str, Any] = execute_git_rpc(
        agent_id=agent_id,
        session_id=session_id,
        cwd=payload.cwd,
        args=payload.args,
    )
    return GitRpcResponse(
        returncode=int(result["returncode"]),
        stdout=str(result.get("stdout", "")),
        stderr=str(result.get("stderr", "")),
    )
