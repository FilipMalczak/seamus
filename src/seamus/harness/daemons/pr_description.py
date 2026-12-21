"""Pull Request title and description generation daemon."""

from __future__ import annotations

import json
import logging
import re
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from seamus.harness.daemons.engine import (
    flush_runner_usage,
    format_daemon_prompt,
    invoke_daemon,
)
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.steerable import daemon_instance_id
from seamus.harness.usage import OpenRouterRequestContext, RawUsage

if TYPE_CHECKING:
    from seamus.domain.entities import Session

logger = logging.getLogger(__name__)

PR_DESCRIPTION_INSTRUCTIONS = (
    "You are an expert software engineering Pull Request writer.\n"
    "Given a Git diff and the clean user/assistant conversation history from the coding session, "
    "write a clear, accurate Pull Request title and description.\n\n"
    "Requirements:\n"
    "- Title: concise imperative summary (<= 72 characters), no trailing period.\n"
    "- Description: well-structured Markdown summarizing the motivation, key changes, and "
    "any notable verification or caveats.\n"
    "- Base your summary strictly on the provided diff and conversation.\n"
    '- Output ONLY a JSON object with keys "title" and "description" '
    "(no surrounding markdown fences or extra commentary)."
)

_JSON_FENCE_RE = re.compile(r"^```(?:json)?\s*\n?(.*?)\n?```\s*$", re.DOTALL | re.IGNORECASE)


def format_session_chat_history(session: Session, max_chars: int = 8000) -> str:
    """Format only user and assistant chat messages across the session's visible threads.

    Excludes supervisory directives, health advice, reasoning traces, daemon answers,
    and tool calls.
    """
    threads = session.resolve_attempt_threads()
    sections: list[str] = []
    for thread in threads:
        events = session.resolve_thread_events(thread.id)
        transcript = format_thread_history(events, max_chars=max_chars)
        if transcript and transcript != "(empty conversation)":
            sections.append(transcript)

    combined = "\n\n---\n\n".join(sections).strip()
    if not combined:
        return "(no user/assistant messages)"
    if len(combined) > max_chars:
        half = max_chars // 2
        combined = combined[:half] + "\n\n[...]\n\n" + combined[-half:]
    return combined


def parse_pr_title_and_description(
    raw_output: str | None,
    *,
    fallback_title: str,
) -> tuple[str, str]:
    """Parse ``(title, description)`` from daemon output with structured fallbacks."""
    text = (raw_output or "").strip()
    if not text:
        return fallback_title, ""

    fence_match = _JSON_FENCE_RE.match(text)
    candidate = fence_match.group(1).strip() if fence_match else text

    try:
        parsed: Any = json.loads(candidate)
        if isinstance(parsed, dict):
            title = str(parsed.get("title") or "").strip()
            desc = str(parsed.get("description") or parsed.get("body") or "").strip()
            if title:
                return title[:120], desc
    except Exception:
        pass

    title_match = re.search(r"(?im)^title:\s*(.+)$", candidate)
    desc_match = re.search(
        r"(?ims)^(?:description|body):\s*(.+)$",
        candidate,
    )
    if title_match:
        title = title_match.group(1).strip()
        desc = desc_match.group(1).strip() if desc_match else ""
        if title:
            return title[:120], desc

    lines = [line.strip() for line in candidate.splitlines()]
    non_empty = [line for line in lines if line]
    if not non_empty:
        return fallback_title, ""
    first = non_empty[0].lstrip("#").strip()
    rest = "\n".join(lines[lines.index(non_empty[0]) + 1 :]).strip()
    return (first[:120] or fallback_title), rest


async def generate_pr_title_and_description(
    *,
    session: Session,
    diff_text: str,
    from_branch: str,
    to_branch: str,
    repo_name: str,
    runner: Any = None,
    usage_sink: Callable[[RawUsage], None] | None = None,
) -> tuple[str, str]:
    """Invoke the ``pr_description`` daemon to generate a PR title and description."""
    pr_cfg = session.config.daemons.pr_description
    if not pr_cfg.enabled or not pr_cfg.model:
        raise ValueError("PR description daemon is disabled in Agent Config.")

    provider = pr_cfg.provider or session.config.inference
    model = pr_cfg.model
    history_text = format_session_chat_history(session)
    diff_section = diff_text.strip() or "(no diff available)"

    input_payload = (
        f"Repository: {repo_name}\n"
        f"Source Branch (head): {from_branch}\n"
        f"Target Branch (base): {to_branch}\n\n"
        f"Conversation History:\n{history_text}\n\n"
        f"Git Diff ({to_branch}...{from_branch}):\n{diff_section}"
    )

    target_thread = session.get_open_thread()
    if target_thread is None:
        threads = session.resolve_attempt_threads()
        target_thread = threads[-1] if threads else None

    effective_usage_sink = usage_sink
    if effective_usage_sink is None and runner is not None:
        effective_usage_sink = runner.make_daemon_usage_sink(
            daemon_kind="pr_description",
            thread_id=target_thread.id if target_thread is not None else None,
        )

    openrouter_context = (
        runner.build_openrouter_context(
            role="daemon",
            daemon_kind="pr_description",
            thread_id=target_thread.id if target_thread is not None else None,
            provider=provider,
        )
        if runner is not None
        else OpenRouterRequestContext(
            agent_id=session.agent_id,
            session_id=session.id,
            role="daemon",
            daemon_kind="pr_description",
        )
    )

    try:
        raw, reasoning = await invoke_daemon(
            provider=provider,
            model=model,
            instructions=PR_DESCRIPTION_INSTRUCTIONS,
            input_payload=input_payload,
            fallback_credential_id=session.config.inference.credential,
            steerable_instance_id=daemon_instance_id(session.id, "pr_description"),
            raw=True,
            usage_sink=effective_usage_sink,
            openrouter_context=openrouter_context,
        )
    finally:
        if runner is not None:
            await flush_runner_usage(runner)

    if raw and runner is not None:
        try:
            await runner._emit_daemon_answer(
                daemon_kind="pr_description",
                text=raw,
                reasoning=reasoning,
                thread=target_thread,
                scope="session",
                model=model,
                prompt=format_daemon_prompt(PR_DESCRIPTION_INSTRUCTIONS, input_payload),
            )
        except Exception:
            logger.debug("Failed emitting pr_description daemon answer bubble", exc_info=True)

    fallback_title = f"Merge {from_branch} into {to_branch}"
    return parse_pr_title_and_description(raw, fallback_title=fallback_title)
