"""Shared ground-truth execution context helpers for supervision and health triage."""

from __future__ import annotations

import logging
import subprocess
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from seamus.config.models import ArtifactsImplementation, ExternalRepositoryConfig
from seamus.domain.entities import Thread
from seamus.harness.artifacts import PlanBuilder
from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager
from seamus.persistence.workspace import get_workspace_manager

logger = logging.getLogger(__name__)

_GIT_TIMEOUT_SECONDS = 3.0
_TODO_STATUS_LABELS: dict[str, str] = {
    "done": "DONE",
    "wip": "WIP",
    "pending": "TODO",
    "abandoned": "ABANDONED",
}


def read_active_plan_text(
    *,
    agent_id: UUID,
    session_id: UUID,
    active_plan_id: str | None,
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    max_chars: int = 12000,
) -> tuple[str | None, str | None]:
    """Read the session's approved plan document from artifacts or ``/workspace/plan.md``.

    Returns ``(source_label, plan_text)`` or ``(None, None)`` if no plan document is present.
    """
    ws_mgr = get_workspace_manager()

    if artifacts_implementation != ArtifactsImplementation.NONE and active_plan_id:
        try:
            artifacts_dir = ws_mgr.get_session_artifacts_dir(agent_id, session_id)
            content, title = PlanBuilder.read_plan(artifacts_dir, active_plan_id)
            if content and content.strip():
                label = f"/artifacts/plans/{active_plan_id}/plan.md ({title})"
                return label, _truncate_text(content.strip(), max_chars)
        except Exception:
            logger.debug(
                "Could not read active plan artifact %s for session %s",
                active_plan_id,
                session_id,
                exc_info=True,
            )

    try:
        ws_plan = ws_mgr.get_session_data_dir(agent_id, session_id) / "plan.md"
        if ws_plan.is_file():
            content = ws_plan.read_text(encoding="utf-8", errors="replace").strip()
            if content:
                return "/workspace/plan.md", _truncate_text(content, max_chars)
    except Exception:
        logger.debug("Could not read /workspace/plan.md for session %s", session_id, exc_info=True)

    return None, None


def _run_git_readonly(repo_dir: Path, args: Sequence[str]) -> str | None:
    """Run a bounded read-only local git command, returning stdout or None on failure."""
    if not (repo_dir / ".git").exists():
        return None
    try:
        proc = subprocess.run(
            ["git", *args],
            cwd=str(repo_dir),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_SECONDS,
            check=False,
        )
        if proc.returncode != 0:
            return None
        return proc.stdout.strip()
    except Exception:
        return None


def _format_single_repo_snapshot(label: str, repo_dir: Path, *, max_lines: int) -> str | None:
    if not repo_dir.is_dir() or not (repo_dir / ".git").exists():
        return None

    branch = _run_git_readonly(repo_dir, ["branch", "--show-current"])
    if not branch:
        branch = _run_git_readonly(repo_dir, ["rev-parse", "--short", "HEAD"]) or "detached"
    status_raw = _run_git_readonly(repo_dir, ["status", "--short"]) or ""
    diff_stat = _run_git_readonly(repo_dir, ["diff", "--stat"]) or ""
    staged_stat = _run_git_readonly(repo_dir, ["diff", "--cached", "--stat"]) or ""

    lines = [f"Repo `{label}` (branch: `{branch}`):"]
    if status_raw:
        status_lines = status_raw.splitlines()
        shown = status_lines[:max_lines]
        lines.append("  git status --short:")
        lines.extend(f"    {ln}" for ln in shown)
        if len(status_lines) > max_lines:
            lines.append(f"    ... (+{len(status_lines) - max_lines} more files)")
    else:
        lines.append("  git status: clean")

    if staged_stat:
        staged_lines = staged_stat.splitlines()[-min(10, max_lines) :]
        lines.append("  git diff --cached --stat:")
        lines.extend(f"    {ln}" for ln in staged_lines)

    if diff_stat:
        diff_lines = diff_stat.splitlines()[-min(12, max_lines) :]
        lines.append("  git diff --stat (unstaged):")
        lines.extend(f"    {ln}" for ln in diff_lines)

    return "\n".join(lines)


def collect_repo_git_snapshot(
    *,
    agent_id: UUID,
    session_id: UUID,
    repositories: Sequence[ExternalRepositoryConfig] | None = None,
    max_lines: int = 30,
) -> str:
    """Collect a compact, read-only Git snapshot across mounted repos (or ``/workspace``)."""
    blocks: list[str] = []
    repos = list(repositories or ())

    if repos:
        projects_dir = get_external_repo_manager().get_session_projects_dir(agent_id, session_id)
        mount_map = calculate_mount_paths(repos)
        for repo in repos:
            mount_path = mount_map.get(repo.id)
            if not mount_path:
                continue
            mount_name = mount_path.rsplit("/", 1)[-1]
            repo_dir = projects_dir / mount_name
            block = _format_single_repo_snapshot(mount_path, repo_dir, max_lines=max_lines)
            if block:
                blocks.append(block)
    else:
        ws_dir = get_workspace_manager().get_session_data_dir(agent_id, session_id)
        block = _format_single_repo_snapshot("/workspace", ws_dir, max_lines=max_lines)
        if block:
            blocks.append(block)

    return "\n".join(blocks) if blocks else "(no git repository state available)"


def format_todos_snapshot(thread: Thread | None, *, max_items: int = 40) -> str:
    """Format the thread's todo items into a compact status list."""
    if thread is None or not thread.todos:
        return "(none)"
    items = sorted(thread.todos, key=lambda t: (t.position, t.created_at))
    lines: list[str] = []
    for item in items[:max_items]:
        label = _TODO_STATUS_LABELS.get(str(item.status).lower(), str(item.status).upper())
        indent = "  " if item.parent_id else ""
        lines.append(f"{indent}- [{label}] ({item.id}) {item.content}")
    if len(items) > max_items:
        lines.append(f"... (+{len(items) - max_items} more todos)")
    return "\n".join(lines)


def format_ground_truth_summary(
    *,
    agent_id: UUID,
    session_id: UUID,
    repositories: Sequence[ExternalRepositoryConfig] | None,
    thread: Thread | None,
) -> str:
    """Build a compact ground-truth summary of repo status and todos for recovery or triage."""
    repo_snap = collect_repo_git_snapshot(
        agent_id=agent_id,
        session_id=session_id,
        repositories=repositories,
        max_lines=25,
    )
    todos_snap = format_todos_snapshot(thread, max_items=25)
    return f"Current Repository State:\n{repo_snap}\n\nCurrent Todos:\n{todos_snap}"


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content.strip()
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, Mapping):
                if item.get("type") == "text" and isinstance(item.get("text"), str):
                    parts.append(item["text"])
        return "\n".join(p for p in parts if p).strip()
    return str(content or "").strip()


def _summarize_tool_args(name: str, args: Any) -> str:
    if not isinstance(args, Mapping):
        return _truncate_text(str(args or ""), 140)
    if name == "execute" and "command" in args:
        return repr(_truncate_text(str(args["command"]), 180))
    for key in ("file_path", "path", "pattern", "query"):
        if key in args:
            return f"{key}={args[key]!r}"
    compact = ", ".join(f"{k}={_truncate_text(str(v), 60)!r}" for k, v in list(args.items())[:4])
    return compact


def format_supervision_window(
    messages: Sequence[BaseMessage],
    *,
    max_chars: int = 8000,
) -> str:
    """Format an incremental ``SupervisionContext.messages`` window compactly for an LLM."""
    if not messages:
        return "(no messages since previous checkpoint)"

    lines: list[str] = []
    for msg in messages:
        if isinstance(msg, HumanMessage):
            text = _extract_message_text(msg.content)
            if text:
                lines.append(f"USER: {_truncate_text(text, 400)}")
        elif isinstance(msg, AIMessage):
            text = _extract_message_text(msg.content)
            if text:
                lines.append(f"ASSISTANT: {_truncate_text(text, 400)}")
            tool_calls = getattr(msg, "tool_calls", None) or []
            for tc in tool_calls:
                if isinstance(tc, Mapping):
                    tname = str(tc.get("name") or "tool")
                    targs = tc.get("args")
                else:
                    tname = str(getattr(tc, "name", "tool"))
                    targs = getattr(tc, "args", None)
                lines.append(f"  CALL {tname}({_summarize_tool_args(tname, targs)})")
        elif isinstance(msg, ToolMessage):
            tname = str(getattr(msg, "name", None) or "tool")
            text = _extract_message_text(msg.content)
            status = getattr(msg, "status", None)
            is_err = (
                str(status or "").lower() == "error"
                or text.lstrip().startswith("Error:")
                or "[Command failed with exit code " in text
            )
            tag = "ERROR" if is_err else "OK"
            single_line = " ".join(text.split())
            lines.append(f"  RESULT[{tag}] {tname}: {_truncate_text(single_line, 240)}")
        else:
            text = _extract_message_text(getattr(msg, "content", ""))
            if text:
                lines.append(f"{type(msg).__name__.upper()}: {_truncate_text(text, 240)}")

    joined = "\n".join(lines)
    if len(joined) <= max_chars:
        return joined
    # Keep the most recent portion of the window when truncating.
    return "... [earlier window entries truncated] ...\n" + joined[-max_chars:]


def _truncate_text(text: str, max_chars: int) -> str:
    if len(text) <= max_chars:
        return text
    return text[: max(0, max_chars - 15)] + " ... [truncated]"


__all__ = [
    "collect_repo_git_snapshot",
    "format_ground_truth_summary",
    "format_supervision_window",
    "format_todos_snapshot",
    "read_active_plan_text",
]
