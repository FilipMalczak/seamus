"""Tier-N LLM Health Judge: final-fallback triage for ambiguous crashes and stubborn stalls."""

from __future__ import annotations

import json
import logging
import re
from typing import TYPE_CHECKING, Any, Literal

from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR, SYNTHETIC_MESSAGE_INDICATOR
from seamus.harness.daemon_messages import daemon_info_from_event
from seamus.harness.daemons.engine import flush_runner_usage, invoke_daemon
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.execution_context import (
    collect_repo_git_snapshot,
    format_todos_snapshot,
    read_active_plan_text,
)
from seamus.harness.health import (
    ErrorDisposition,
    HealthJudgeAction,
    HealthJudgeDecision,
    StallSignal,
)
from seamus.harness.steerable import daemon_instance_id

if TYPE_CHECKING:
    from seamus.domain.entities import Attempt, Session, Thread
    from seamus.harness.runner import SessionAgentRunner

logger = logging.getLogger(__name__)

_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)```", re.DOTALL | re.IGNORECASE)

HEALTH_JUDGE_INSTRUCTIONS = (
    "You are the Tier-N Session Health Judge for an autonomous software engineering harness.\n"
    "You are invoked ONLY as a final fallback after lower-cost deterministic detectors and "
    "recovery steps could not resolve the issue cleanly.\n\n"
    "Analyze the entry point ('crash' or 'pre_pause_stall'), incident ledger, attempt lineage, "
    "remaining budgets, error/stall evidence, and recent conversation history, then return a "
    "single strict JSON object:\n"
    '{"action": "<action>", "reason": "<short operator summary>", '
    '"guidance_note": "<FACTS/CONSTRAINT/OPTIONS note or null>", "delay_seconds": 0}\n\n'
    "Valid actions:\n"
    "- 'retry_clean_point': Fork a RECOVERY Attempt from the last clean bubble without "
    "changing the seed (best for transient crashes on ambiguous errors).\n"
    "- 'retry_with_reseed': Fork a RECOVERY Attempt with an incremented resample seed and carry "
    "over 'guidance_note' (best when stuck in a trajectory or repeating failures).\n"
    "- 'inject_guidance': ('pre_pause_stall' only) Inject a sharp, context-specific corrective "
    "'guidance_note' as a supervisory directive into the current Attempt and resume immediately.\n"
    "- 'pause_consult': Pause the session (preserving sandbox and Sync PR) and present 'reason' "
    "to the human operator when blocked on missing info or external dependencies.\n"
    "- 'fail': ('crash' only) Fail the session when unrecoverable (auth, credits, invalid config, "
    "or repeated failed attempts).\n\n"
    "Requirements:\n"
    "- Ground every directive in the Execution Ground Truth (active plan, git status/diff, todos, "
    "and prior supervision progress) — never invent file paths or tell the agent to delete/reset "
    "already-completed work.\n"
    "- Output ONLY the JSON object. Clamp delay_seconds between 0 and 15."
)


def find_last_successful_bubble(
    thread: Thread,
    *,
    session: Session | None = None,
) -> tuple[str, str] | None:
    """Locate the last fully successful bubble (message, reasoning span, tool call set) in thread.

    Returns a tuple of ``(target_id, item_type)`` suitable for slicing via ``fork_attempt_async``.
    """
    events = session.resolve_thread_events(thread.id) if session is not None else thread.events
    if not events:
        return None

    def ev_attr(ev: Any, attr: str) -> Any:
        return getattr(ev, attr, None) or (ev.get(attr) if isinstance(ev, dict) else None)

    tool_records: list[dict[str, Any]] = []
    tool_by_id: dict[str, dict[str, Any]] = {}
    for idx, ev in enumerate(events):
        t_type = str(ev_attr(ev, "type") or "").upper()
        tcid = ev_attr(ev, "tool_call_id") or (
            ev_attr(ev, "id") if t_type.startswith("TOOL_CALL") else None
        )
        if tcid:
            tcid_str = str(tcid)
            if tcid_str not in tool_by_id:
                rec: dict[str, Any] = {
                    "tool_call_id": tcid_str,
                    "start_idx": idx,
                    "end_idx": idx,
                    "result_idx": None,
                    "is_error": False,
                }
                tool_by_id[tcid_str] = rec
                tool_records.append(rec)
            else:
                rec = tool_by_id[tcid_str]

            if t_type == "TOOL_CALL_RESULT":
                rec["result_idx"] = idx
                if ev_attr(ev, "is_error"):
                    rec["is_error"] = True
            else:
                rec["end_idx"] = idx

    tool_groups: list[list[dict[str, Any]]] = []
    for trec in tool_records:
        if not tool_groups:
            tool_groups.append([trec])
        else:
            last_group = tool_groups[-1]
            prev_res = max(
                (t["result_idx"] for t in last_group if t["result_idx"] is not None),
                default=None,
            )
            if prev_res is None or trec["start_idx"] <= prev_res:
                last_group.append(trec)
            else:
                tool_groups.append([trec])

    user_records: list[dict[str, Any]] = []
    curr_user: dict[str, Any] | None = None
    for idx, ev in enumerate(events):
        e_type = str(ev_attr(ev, "type") or "").upper()
        role = str(ev_attr(ev, "role") or "").lower()
        if daemon_info_from_event(ev) is not None:
            # Daemon answers are audit-only: they never anchor a retry and never
            # terminate an open user record.
            continue
        is_user_start = (
            e_type in ("USER_INPUT",)
            or (role == "user" and e_type in ("TEXT_MESSAGE_START",))
            or (
                role == "user"
                and not curr_user
                and e_type not in ("RUN_STARTED", "RUN_FINISHED", "RUN_ERROR")
            )
        )
        if is_user_start:
            if curr_user is not None:
                user_records.append(curr_user)
            mid = ev_attr(ev, "message_id") or ev_attr(ev, "id") or f"user-{len(user_records)}"
            delta = str(ev_attr(ev, "delta") or ev_attr(ev, "text") or ev_attr(ev, "content") or "")
            curr_user = {
                "message_id": str(mid),
                "start_idx": idx,
                "end_idx": idx,
                "is_synthetic": (
                    SYNTHETIC_MESSAGE_INDICATOR in delta or SUPERVISORY_MESSAGE_INDICATOR in delta
                ),
            }
            continue
        if curr_user is not None:
            curr_mid = str(ev_attr(ev, "message_id") or "")
            if curr_mid == curr_user["message_id"] or role == "user":
                curr_user["end_idx"] = idx
                chunk_delta = str(
                    ev_attr(ev, "delta") or ev_attr(ev, "text") or ev_attr(ev, "content") or ""
                )
                if (
                    SYNTHETIC_MESSAGE_INDICATOR in chunk_delta
                    or SUPERVISORY_MESSAGE_INDICATOR in chunk_delta
                ):
                    curr_user["is_synthetic"] = True
            elif e_type in ("RUN_STARTED", "TEXT_MESSAGE_START") or role in ("assistant", "system"):
                user_records.append(curr_user)
                curr_user = None
    if curr_user is not None:
        user_records.append(curr_user)

    reasoning_records: list[dict[str, Any]] = []
    curr_reasoning: dict[str, Any] | None = None
    for idx, ev in enumerate(events):
        e_type = str(ev_attr(ev, "type") or "").upper()
        if "REASONING" in e_type:
            rid = (
                ev_attr(ev, "message_id")
                or ev_attr(ev, "id")
                or f"reasoning-{len(reasoning_records)}"
            )
            rid_str = str(rid)
            if curr_reasoning is None:
                curr_reasoning = {"id": rid_str, "start_idx": idx, "end_idx": idx}
            else:
                curr_reasoning["end_idx"] = idx
        else:
            if curr_reasoning is not None:
                reasoning_records.append(curr_reasoning)
                curr_reasoning = None
    if curr_reasoning is not None:
        reasoning_records.append(curr_reasoning)

    bot_text_records: list[dict[str, Any]] = []
    curr_bot: dict[str, Any] | None = None
    for idx, ev in enumerate(events):
        e_type = str(ev_attr(ev, "type") or "").upper()
        role = str(ev_attr(ev, "role") or "").lower()
        mid = str(ev_attr(ev, "message_id") or ev_attr(ev, "id") or "")
        if daemon_info_from_event(ev) is not None:
            # Daemon text is system-role and must not extend a bot-text record.
            continue
        if role == "assistant" and "TEXT_MESSAGE" in e_type:
            mid_str = mid or f"asst-text-{len(bot_text_records)}"
            if curr_bot is not None and curr_bot["message_id"] != mid_str:
                bot_text_records.append(curr_bot)
                curr_bot = None
            if curr_bot is None:
                curr_bot = {"message_id": mid_str, "start_idx": idx, "end_idx": idx}
            else:
                curr_bot["end_idx"] = idx
        elif curr_bot is not None:
            if mid == curr_bot["message_id"] or "TEXT_MESSAGE" in e_type:
                curr_bot["end_idx"] = idx
            elif e_type in ("RUN_FINISHED", "RUN_ERROR"):
                curr_bot["end_idx"] = idx
                bot_text_records.append(curr_bot)
                curr_bot = None
            else:
                bot_text_records.append(curr_bot)
                curr_bot = None
    if curr_bot is not None:
        bot_text_records.append(curr_bot)

    fatal_error_idx = len(events)
    for idx in range(len(events) - 1, -1, -1):
        raw_t = ev_attr(events[idx], "type") or ev_attr(events[idx], "event")
        if hasattr(raw_t, "value"):
            raw_t = raw_t.value
        t_name = str(raw_t or "").upper()
        if t_name.startswith("EVENTTYPE."):
            t_name = t_name[len("EVENTTYPE.") :]
        if t_name == "RUN_FINISHED":
            break
        if t_name == "RUN_ERROR":
            fatal_error_idx = idx
            break

    candidates: list[tuple[int, str, str]] = []
    for group in tool_groups:
        all_completed = all(t["result_idx"] is not None for t in group)
        no_error = not any(t["is_error"] for t in group)
        if all_completed and no_error:
            last_res = max(t["result_idx"] for t in group if t["result_idx"] is not None)
            if last_res < fatal_error_idx:
                candidates.append((last_res, group[0]["tool_call_id"], "tool_call"))

    for rrec in reasoning_records:
        if rrec["end_idx"] < fatal_error_idx:
            candidates.append((rrec["end_idx"], rrec["id"], "bot_thinking"))

    for brec in bot_text_records:
        if brec["end_idx"] < fatal_error_idx:
            candidates.append((brec["end_idx"], brec["message_id"], "bot_message"))

    for urec in user_records:
        if urec["end_idx"] < fatal_error_idx:
            itype = "system_event" if urec["is_synthetic"] else "user_message"
            candidates.append((urec["end_idx"], urec["message_id"], itype))

    if not candidates:
        return None

    candidates.sort(key=lambda c: c[0])
    _, target_id, item_type = candidates[-1]
    return target_id, item_type


def find_last_successful_bubble_across_attempts(
    session: Session,
    *,
    start_attempt: Attempt | None = None,
) -> tuple[str, str, str] | None:
    """Walk the Attempt DAG ancestor chain backwards to find a valid retry checkpoint.

    Returns ``(attempt_id, target_id, item_type)`` or ``None``.
    """
    visited: set[Any] = set()
    cur: Attempt | None = start_attempt if start_attempt is not None else session.head_attempt
    while cur is not None and cur.id not in visited:
        visited.add(cur.id)
        ordered_threads = sorted(cur.threads.values(), key=lambda t: t.created_at, reverse=True)
        for th in ordered_threads:
            bubble = find_last_successful_bubble(th, session=session)
            if bubble is not None:
                return str(cur.id), bubble[0], bubble[1]
        if cur.parent_attempt_id is not None:
            cur = session.attempts.get(cur.parent_attempt_id)
        else:
            cur = None
    return None


def _normalize_decision_for_entry(
    decision: HealthJudgeDecision,
    *,
    entry_point: Literal["crash", "pre_pause_stall"],
) -> HealthJudgeDecision:
    action = decision.action
    if entry_point == "crash" and action == HealthJudgeAction.INJECT_GUIDANCE:
        action = HealthJudgeAction.RETRY_CLEAN_POINT
    elif entry_point == "pre_pause_stall" and action == HealthJudgeAction.FAIL:
        action = HealthJudgeAction.PAUSE_CONSULT
    delay = max(0.0, min(15.0, float(decision.delay_seconds or 0.0)))
    note = decision.guidance_note.strip() if decision.guidance_note else None
    return HealthJudgeDecision(
        action=action,
        reason=(decision.reason or "").strip(),
        guidance_note=note or None,
        delay_seconds=delay,
    )


def parse_health_judge_decision(
    raw_output: str | None,
    *,
    entry_point: Literal["crash", "pre_pause_stall"] = "crash",
) -> HealthJudgeDecision:
    """Parse structured JSON or loose boolean/keyword text into a HealthJudgeDecision."""
    default_fail = (
        HealthJudgeAction.FAIL if entry_point == "crash" else HealthJudgeAction.PAUSE_CONSULT
    )
    if not raw_output or not raw_output.strip():
        return HealthJudgeDecision(action=default_fail, reason="Empty judge output")

    text = raw_output.strip()
    match = _FENCE_RE.search(text)
    candidate_json = match.group(1).strip() if match else text
    if not candidate_json.startswith("{"):
        brace_start = candidate_json.find("{")
        brace_end = candidate_json.rfind("}")
        if brace_start != -1 and brace_end > brace_start:
            candidate_json = candidate_json[brace_start : brace_end + 1]

    if candidate_json.startswith("{"):
        try:
            parsed = json.loads(candidate_json)
            if isinstance(parsed, dict):
                raw_action = str(parsed.get("action") or "").strip().lower()
                action_map = {a.value: a for a in HealthJudgeAction}
                if raw_action in action_map:
                    raw_delay = parsed.get("delay_seconds", 0.0)
                    try:
                        delay = float(raw_delay)
                    except (TypeError, ValueError):
                        delay = 0.0
                    raw_note = parsed.get("guidance_note")
                    dec = HealthJudgeDecision(
                        action=action_map[raw_action],
                        reason=str(parsed.get("reason") or "").strip(),
                        guidance_note=str(raw_note).strip() if raw_note is not None else None,
                        delay_seconds=max(0.0, min(15.0, delay)),
                    )
                    return _normalize_decision_for_entry(dec, entry_point=entry_point)
        except Exception:
            pass

    cleaned = text.lower()
    for char in ('"', "'", "`", "*", ".", "!", ";", ",", ":"):
        cleaned = cleaned.replace(char, " ")
    tokens = cleaned.split()
    if not tokens:
        return HealthJudgeDecision(action=default_fail, reason="Unparseable judge output")

    first = tokens[0]
    if "pause" in tokens:
        return _normalize_decision_for_entry(
            HealthJudgeDecision(action=HealthJudgeAction.PAUSE_CONSULT, reason=text[:200]),
            entry_point=entry_point,
        )
    if first in ("yes", "true", "1", "retry", "y", "t") or (
        any(t in ("yes", "true", "1", "retry") for t in tokens)
        and not any(t in ("no", "false", "0", "dont", "stop", "never", "fail") for t in tokens)
    ):
        return _normalize_decision_for_entry(
            HealthJudgeDecision(action=HealthJudgeAction.RETRY_CLEAN_POINT, reason=text[:200]),
            entry_point=entry_point,
        )

    return _normalize_decision_for_entry(
        HealthJudgeDecision(action=default_fail, reason=text[:200]),
        entry_point=entry_point,
    )


def format_health_judge_payload(
    runner: SessionAgentRunner,
    thread: Thread,
    *,
    entry_point: Literal["crash", "pre_pause_stall"],
    exc: Exception | None = None,
    err_event: dict[str, Any] | None = None,
    disposition: ErrorDisposition | None = None,
    stall_signal: StallSignal | None = None,
) -> str:
    """Format diagnostic payload (lineage, health ledger, error/stall context, history)."""
    resolved_events = runner.session.resolve_thread_events(thread.id)
    history_text = format_thread_history(resolved_events)

    ordered_attempts = runner.session.ordered_attempts()
    head_attempt = runner.session.head_attempt
    prior_attempt_lines: list[str] = []
    for att in ordered_attempts[:-1]:
        trig = att.trigger.value if hasattr(att.trigger, "value") else str(att.trigger)
        st = att.status.value if hasattr(att.status, "value") else str(att.status)
        reason = att.failure_reason or att.trigger_reason or "none"
        att_k = getattr(att.config.inference, "resample_k", 0)
        prior_attempt_lines.append(
            f"  - Attempt #{att.index} ({st}, trigger={trig}, k={att_k}): {reason}"
        )
    attempts_summary = "\n".join(prior_attempt_lines) if prior_attempt_lines else "  (none)"

    sup = runner.health_supervisor
    snap = sup.get_snapshot(is_session_paused=runner.session.paused)
    recent_incidents = snap.incidents[-8:]
    incident_lines = [
        f"  - [{inc.get('type')}] {inc.get('kind') or inc.get('responder')}: "
        f"{inc.get('summary') or ''}"
        for inc in recent_incidents
    ]
    incidents_text = "\n".join(incident_lines) if incident_lines else "  (none)"

    if entry_point == "crash":
        ed = err_event or {}
        err_type = ed.get("error_type") or (type(exc).__name__ if exc else "UnknownError")
        err_msg = ed.get("message") or (str(exc) if exc else "No error message provided.")
        tb = str(ed.get("traceback") or "")
        tb_lines = tb.strip().splitlines()
        if len(tb_lines) > 8:
            tb_lines = tb_lines[:4] + ["    ... [truncated] ..."] + tb_lines[-4:]
        formatted_tb = "\n".join(tb_lines) if tb_lines else "(no traceback available)"
        trigger_block = (
            f"Crash Details:\n"
            f"- Disposition: {disposition.value if disposition else 'unknown'}\n"
            f"- Error Type: {err_type}\n"
            f"- Error Message: {err_msg}\n"
            f"- Traceback:\n{formatted_tb}"
        )
    else:
        sig_kind = stall_signal.kind.value if stall_signal else "unknown"
        sig_sum = stall_signal.summary if stall_signal else "Pre-pause stall budget exhausted"
        sig_ev = json.dumps(stall_signal.evidence, default=str) if stall_signal else "{}"
        trigger_block = (
            f"Stall Details:\n"
            f"- Signal Kind: {sig_kind}\n"
            f"- Summary: {sig_sum}\n"
            f"- Evidence: {sig_ev}\n"
            f"- Temporary disabled tools: {snap.temporary_disabled_tools}"
        )

    lineage = runner.session.lineage or []
    prov = runner.session.provenance

    plan_label, plan_text = read_active_plan_text(
        agent_id=runner.session.agent_id,
        session_id=runner.session.id,
        active_plan_id=runner.session.active_plan_id,
        artifacts_implementation=runner.session.config.artifacts_implementation,
        max_chars=3000,
    )
    repo_snapshot = collect_repo_git_snapshot(
        agent_id=runner.session.agent_id,
        session_id=runner.session.id,
        repositories=runner.session.config.repositories,
        max_lines=25,
    )
    todos_snapshot = format_todos_snapshot(thread, max_items=25)
    latest_exec_record = getattr(runner, "_last_execute_supervision_record", None)
    exec_sup_text = (
        json.dumps(latest_exec_record, default=str)[:1200]
        if isinstance(latest_exec_record, dict) and latest_exec_record
        else "(none)"
    )
    plan_block = f"Source: {plan_label}\n{plan_text}" if plan_label and plan_text else "(none)"

    return (
        f"Entry Point: {entry_point}\n"
        f"Mode/Phase: {thread.mode}/{thread.phase or 'none'}\n"
        f"Budgets & State:\n"
        f"- Score: {snap.score}, Resample k: {snap.resample_k}, "
        f"Reseed forks: {snap.reseed_forks_this_session}/{snap.max_reseed_forks_per_session}\n"
        f"- Attempt count: {len(ordered_attempts)} "
        f"(current: #{head_attempt.index}, trigger={head_attempt.trigger.value})\n"
        f"- Transient retries this session: "
        f"{snap.transient_retries_this_session}/{snap.max_transient_retries}\n"
        f"- Judge interventions this session: "
        f"{snap.judge_interventions_this_session}/{snap.max_judge_interventions_per_session}\n"
        f"- Lineage depth: {len(lineage)}, "
        f"Parent session: {prov.parent_session_id if prov else 'none'}\n"
        f"- Prior attempts:\n{attempts_summary}\n"
        f"- Recent health incidents:\n{incidents_text}\n\n"
        f"Execution Ground Truth:\n"
        f"Repository State:\n{repo_snapshot}\n\n"
        f"Todos:\n{todos_snapshot}\n\n"
        f"Latest Execute Supervision Record:\n{exec_sup_text}\n\n"
        f"Active Plan Excerpt:\n{plan_block}\n\n"
        f"{trigger_block}\n\n"
        f"Recent Conversation Messages:\n{history_text}"
    )


async def invoke_health_judge(
    runner: SessionAgentRunner,
    thread: Thread,
    *,
    entry_point: Literal["crash", "pre_pause_stall"],
    exc: Exception | None = None,
    err_event: dict[str, Any] | None = None,
    disposition: ErrorDisposition | None = None,
    stall_signal: StallSignal | None = None,
) -> HealthJudgeDecision | None:
    """Invoke the Tier-N LLM Health Judge and return a structured HealthJudgeDecision."""
    judge_cfg = runner.session.config.health.judge
    if not judge_cfg.enabled or not judge_cfg.model:
        return None
    sup = runner.health_supervisor
    if sup.judge_interventions_this_session >= judge_cfg.max_judge_interventions_per_session:
        return None

    provider = judge_cfg.provider or runner.session.config.inference
    input_payload = format_health_judge_payload(
        runner,
        thread,
        entry_point=entry_point,
        exc=exc,
        err_event=err_event,
        disposition=disposition,
        stall_signal=stall_signal,
    )
    steerable_id = daemon_instance_id(runner.session.id, daemon="health_judge")

    try:
        raw_response, reasoning = await invoke_daemon(
            provider=provider,
            model=judge_cfg.model,
            instructions=HEALTH_JUDGE_INSTRUCTIONS,
            input_payload=input_payload,
            fallback_credential_id=runner.session.config.inference.credential,
            steerable_instance_id=steerable_id,
            raw=True,
            usage_sink=runner.make_daemon_usage_sink(
                daemon_kind="health_judge",
                thread_id=thread.id,
            ),
            openrouter_context=runner.build_openrouter_context(
                role="daemon",
                daemon_kind="health_judge",
                thread_id=thread.id,
                provider=provider,
            ),
        )
    finally:
        await flush_runner_usage(runner)

    try:
        from seamus.harness.daemons.engine import format_daemon_prompt

        await runner._emit_daemon_answer(
            daemon_kind="health_judge",
            text=raw_response or "",
            reasoning=reasoning,
            thread=thread,
            model=judge_cfg.model,
            prompt=format_daemon_prompt(HEALTH_JUDGE_INSTRUCTIONS, input_payload),
        )
    except Exception:
        # Surfacing the answer is presentation-only: triage must not fail because
        # the bubble could not be persisted or broadcast.
        logger.debug("Failed emitting health judge daemon answer", exc_info=True)

    sup.judge_interventions_this_session += 1
    decision = parse_health_judge_decision(raw_response, entry_point=entry_point)
    logger.info(
        "Health judge (%s) decision for session %s: action=%s reason=%r",
        entry_point,
        runner.session.id,
        decision.action.value,
        decision.reason,
    )
    return decision
