"""Naming daemons for automated thread and session slug generation."""

from __future__ import annotations

import logging
from typing import TYPE_CHECKING

from seamus.harness.daemons.engine import flush_runner_usage, format_daemon_prompt, invoke_daemon
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.daemons.parser import parse_loose_slug
from seamus.harness.steerable import daemon_instance_id

if TYPE_CHECKING:
    from seamus.domain.entities import Thread
    from seamus.harness.runner import SessionAgentRunner

logger = logging.getLogger(__name__)

THREAD_NAMING_INSTRUCTIONS = (
    "You are an expert conversation naming daemon.\n"
    "Analyze the provided user and assistant messages (including created artifacts and actions) "
    "for this conversation thread and name its stable, overarching core topic or goal.\n"
    "Prioritize that underlying intent over the most recent incidental activity, implementation, "
    "or testing details. Compare it with the current name and its provenance. If the current "
    "effective name still accurately captures the core topic, output exactly <no-change> rather "
    "than renaming it. Do not make generic or recency-driven changes.\n\n"
    "Requirements:\n"
    "- Slug format: lowercase alphanumeric characters and single hyphens only "
    "(^[a-z0-9]+(-[a-z0-9]+)*$).\n"
    "- Length: 2 to 5 words (maximum 40 characters).\n"
    "- Specificity: Be descriptive and concrete (e.g., 'fix-docker-networking', "
    "'token-redirect-bug', 'database-backend-selection').\n"
    "- Avoid generic names like 'chat', 'session', 'test', 'untitled', 'conversation'.\n"
    "- Slugs to avoid: Do NOT reuse any slug listed in Occupied Slugs.\n"
    "- Output: Print ONLY the raw slug string or the exact marker <no-change>. "
    "Do NOT add markdown, quotes, explanations, or punctuation."
)

SESSION_NAMING_INSTRUCTIONS = (
    "You are an expert project workspace naming daemon.\n"
    "Analyze the names and summaries of all visible conversation threads within this session "
    "and name the stable, overarching project, feature, or objective of the entire session.\n"
    "Prioritize that underlying intent over recent incidental activity, implementation, or testing "
    "details. Compare it with the current session name and provenance. If the effective name still "
    "accurately captures the core topic, output exactly <no-change> rather than "
    "renaming it. Do not make generic or recency-driven changes.\n\n"
    "Requirements:\n"
    "- Slug format: lowercase alphanumeric characters and single hyphens only "
    "(^[a-z0-9]+(-[a-z0-9]+)*$).\n"
    "- Length: 2 to 5 words (maximum 40 characters).\n"
    "- Specificity: Synthesize the broader goal across all threads "
    "(e.g., 'sandbox-docker-isolation', 'vault-secrets-integration').\n"
    "- Avoid generic names like 'work', 'project', 'agent', 'development'.\n"
    "- Slugs to avoid: Do NOT reuse any slug listed in Occupied Session Slugs.\n"
    "- Output: Print ONLY the raw slug string or the exact marker <no-change>. "
    "Do NOT add markdown, quotes, explanations, or punctuation."
)


def is_stepback_trigger(count: int) -> bool:
    """Return True if count matches the doubling stepback sequence 2^k - 1 (1, 3, 7, 15, ...)."""
    return count > 0 and ((count + 1) & count) == 0


async def execute_thread_naming(runner: SessionAgentRunner, thread: Thread) -> str | None:
    """Execute thread naming daemon and update thread.daemon_name if enabled and triggered."""
    naming_cfg = runner.session.config.daemons.naming
    if not naming_cfg.enabled or not naming_cfg.model:
        return None

    provider = naming_cfg.provider or runner.session.config.inference
    model = naming_cfg.model

    occupied: set[str] = {
        t.name for t in runner.session.resolve_attempt_threads() if t.id != thread.id and t.name
    }
    history_text = format_thread_history(runner.session.resolve_thread_events(thread.id))

    occupied_str = "\n".join(f"- {s}" for s in sorted(occupied)) if occupied else "(none)"
    input_payload = (
        f"Current Thread Name (custom/user-set): {thread.custom_name or '(none)'}\n"
        f"Current Thread Name (daemon-generated): {thread.daemon_name or '(none)'}\n"
        f"Current Thread Name (effective): {thread.name or '(none)'}\n\n"
        f"Occupied Slugs:\n{occupied_str}\n\nMessages:\n{history_text}"
    )

    try:
        raw, reasoning = await invoke_daemon(
            provider=provider,
            model=model,
            instructions=THREAD_NAMING_INSTRUCTIONS,
            input_payload=input_payload,
            occupied_slugs=occupied,
            fallback_credential_id=runner.session.config.inference.credential,
            steerable_instance_id=daemon_instance_id(runner.session.id),
            raw=True,
            usage_sink=runner.make_daemon_usage_sink(
                daemon_kind="naming",
                thread_id=thread.id,
            ),
            openrouter_context=runner.build_openrouter_context(
                role="daemon",
                daemon_kind="naming",
                thread_id=thread.id,
                provider=provider,
            ),
        )
    finally:
        await flush_runner_usage(runner)
    if raw == "<no-change>":
        try:
            await runner._emit_daemon_answer(
                daemon_kind="naming",
                text=raw,
                reasoning=reasoning,
                thread=thread,
                scope="thread",
                model=model,
                prompt=format_daemon_prompt(THREAD_NAMING_INSTRUCTIONS, input_payload),
            )
        except Exception:
            logger.debug("Failed emitting thread naming daemon answer", exc_info=True)
        return None

    slug = parse_loose_slug(raw, occupied_slugs=occupied)
    if not slug:
        return None

    thread.daemon_name = slug
    thread.touch()
    runner.session.touch()

    # If the resolved view has only 1 thread, session slug mirrors thread slug (sans conflicts)
    if len(runner.session.resolve_attempt_threads()) == 1:
        agent_entity = runner._resolve_agent_entity()
        occupied_sessions: set[str] = (
            {s.name for s in agent_entity.sessions.values() if s.id != runner.session.id and s.name}
            if agent_entity is not None
            else set()
        )
        if slug not in occupied_sessions:
            runner.session.daemon_name = slug
        else:
            counter = 2
            while f"{slug}-{counter}" in occupied_sessions:
                counter += 1
            runner.session.daemon_name = f"{slug}-{counter}"

    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            owner_attempt = next(
                (a for a in runner.session.attempts.values() if thread.id in a.threads),
                runner.session.head_attempt,
            )
            await sql_repo.upsert_thread(
                conn,
                thread_id=thread.id,
                session_id=runner.session.id,
                attempt_id=owner_attempt.id,
                custom_name=thread.custom_name,
                daemon_name=thread.daemon_name,
                mode=thread.mode.value if hasattr(thread.mode, "value") else str(thread.mode),
                phase=(
                    thread.phase.value
                    if thread.phase is not None and hasattr(thread.phase, "value")
                    else (str(thread.phase) if thread.phase is not None else None)
                ),
                status=thread.status.value,
                is_open=thread.is_open,
                exchange_count=thread.exchange_count,
                active_skills_json=list(thread.active_skills),
                todos_json=[t.model_dump(mode="json") for t in thread.todos],
                parent_thread_id=thread.parent_thread_id,
                parent_event_cutoff=thread.parent_event_cutoff,
                base_commit_sha=thread.base_commit_sha,
                event_count=(
                    len(thread.events) if thread.events_loaded else thread.persisted_event_count
                ),
                metadata_json=thread.metadata.model_dump(mode="json"),
                pending_wait_json=thread.pending_wait,
                created_at=thread.created_at,
                touched_at=thread.last_touched_at,
            )
    except Exception:
        logger.exception("Failed to persist thread naming metadata to SQL")

    try:
        await runner._emit_daemon_answer(
            daemon_kind="naming",
            text=raw or "",
            reasoning=reasoning,
            thread=thread,
            scope="thread",
            name=slug,
            model=model,
            prompt=format_daemon_prompt(THREAD_NAMING_INSTRUCTIONS, input_payload),
        )
    except Exception:
        # Naming the thread must not fail because its answer could not be surfaced.
        logger.debug("Failed emitting thread naming daemon answer", exc_info=True)

    event = {
        "type": "THREAD_NAMED",
        "thread_id": str(thread.id),
        "thread_name": thread.name,
        "daemon_name": thread.daemon_name,
        "session_id": str(runner.session.id),
        "session_name": runner.session.name,
    }
    await runner.broadcaster.broadcast(event)
    return slug


async def execute_session_naming(runner: SessionAgentRunner) -> str | None:
    """Execute session naming daemon and update session.daemon_name if enabled and triggered."""
    naming_cfg = runner.session.config.daemons.naming
    if not naming_cfg.enabled or not naming_cfg.model:
        return None

    provider = naming_cfg.provider or runner.session.config.inference
    model = naming_cfg.model

    agent_entity = runner._resolve_agent_entity()
    occupied: set[str] = (
        {s.name for s in agent_entity.sessions.values() if s.id != runner.session.id and s.name}
        if agent_entity is not None
        else set()
    )

    visible_threads = runner.session.resolve_attempt_threads()
    occupied_str = "\n".join(f"- {s}" for s in sorted(occupied)) if occupied else "(none)"
    threads_str = (
        "\n".join(
            "- Thread ID: "
            f"{thread.id}; custom/user-set name: {thread.custom_name or '(none)'}; "
            f"daemon-generated name: {thread.daemon_name or '(none)'}; "
            f"effective name: {thread.name or '(none)'}"
            for thread in visible_threads
        )
        if visible_threads
        else "(none)"
    )
    input_payload = (
        f"Current Session Name (custom/user-set): {runner.session.custom_name or '(none)'}\n"
        f"Current Session Name (daemon-generated): {runner.session.daemon_name or '(none)'}\n"
        f"Current Session Name (effective): {runner.session.name or '(none)'}\n\n"
        f"Occupied Session Slugs:\n{occupied_str}\n\n"
        f"Visible Threads in Session:\n{threads_str}"
    )

    try:
        raw, reasoning = await invoke_daemon(
            provider=provider,
            model=model,
            instructions=SESSION_NAMING_INSTRUCTIONS,
            input_payload=input_payload,
            occupied_slugs=occupied,
            fallback_credential_id=runner.session.config.inference.credential,
            steerable_instance_id=daemon_instance_id(runner.session.id),
            raw=True,
            usage_sink=runner.make_daemon_usage_sink(
                daemon_kind="naming",
                thread_id=None,
            ),
            openrouter_context=runner.build_openrouter_context(
                role="daemon",
                daemon_kind="naming",
                thread_id=None,
                provider=provider,
            ),
        )
    finally:
        await flush_runner_usage(runner)
    if raw == "<no-change>":
        target_thread = runner.session.get_open_thread()
        if target_thread is not None:
            try:
                await runner._emit_daemon_answer(
                    daemon_kind="naming",
                    text=raw,
                    reasoning=reasoning,
                    thread=target_thread,
                    scope="session",
                    model=model,
                    prompt=format_daemon_prompt(SESSION_NAMING_INSTRUCTIONS, input_payload),
                )
            except Exception:
                logger.debug("Failed emitting session naming daemon answer", exc_info=True)
        return None

    slug = parse_loose_slug(raw, occupied_slugs=occupied)
    if not slug:
        return None

    runner.session.daemon_name = slug
    runner.session.touch()

    try:
        from seamus.persistence.db.repository import SqlPersistenceRepository

        sql_repo = SqlPersistenceRepository()
        async with sql_repo.db.transaction() as conn:
            await sql_repo.upsert_session(
                conn,
                session_id=runner.session.id,
                agent_id=runner.session.agent_id,
                head_attempt_id=runner.session.head_attempt_id,
                custom_name=runner.session.custom_name,
                daemon_name=runner.session.daemon_name,
                config_json=runner.session.config.model_dump(mode="json"),
                status=runner.session.status.value,
                paused=runner.session.paused,
                position=runner.session.position,
                active_plan_id=runner.session.active_plan_id,
                provenance_json=(
                    runner.session.provenance.model_dump(mode="json")
                    if runner.session.provenance
                    else None
                ),
                lineage_json=[p.model_dump(mode="json") for p in runner.session.lineage],
                total_exchange_count=runner.session.total_exchange_count,
                metadata_json=runner.session.metadata.model_dump(mode="json"),
                archived=getattr(runner.session, "archived", False),
                created_at=runner.session.created_at,
                touched_at=runner.session.last_touched_at,
            )
    except Exception:
        logger.exception("Failed to persist session naming metadata to SQL")

    target_thread = runner.session.get_open_thread()
    if target_thread is not None:
        try:
            await runner._emit_daemon_answer(
                daemon_kind="naming",
                text=raw or "",
                reasoning=reasoning,
                thread=target_thread,
                scope="session",
                name=slug,
                model=model,
                prompt=format_daemon_prompt(SESSION_NAMING_INSTRUCTIONS, input_payload),
            )
        except Exception:
            logger.debug("Failed emitting session naming daemon answer", exc_info=True)

    event = {
        "type": "SESSION_NAMED",
        "session_id": str(runner.session.id),
        "session_name": runner.session.name,
        "daemon_name": runner.session.daemon_name,
    }
    await runner.broadcaster.broadcast(event)
    return slug
