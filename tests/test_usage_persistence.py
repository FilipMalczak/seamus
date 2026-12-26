"""SQL persistence tests for the append-only llm_usage ledger and aggregations."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select, update

from seamus.harness.inspector import build_usage_inspect_info
from seamus.harness.usage import UsageRecord
from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.db.tables import llm_usage_table, sessions_table


@pytest.fixture
async def usage_repo(tmp_path: Path) -> AsyncIterator[SqlPersistenceRepository]:
    db = DatabaseManager(
        DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path}/usage_test.db")
    )
    await db.init_schema()
    try:
        yield SqlPersistenceRepository(db)
    finally:
        await db.close()


async def _seed_hierarchy(
    repo: SqlPersistenceRepository,
    *,
    archived_session: bool = False,
) -> tuple[UUID, UUID, UUID, UUID]:
    agent_id = uuid4()
    session_id = uuid4()
    attempt_id = uuid4()
    thread_id = uuid4()
    now = datetime.now(UTC)

    async with repo.db.transaction() as conn:
        await repo.upsert_agent(
            conn,
            agent_id=agent_id,
            custom_name=None,
            generated_name=f"agent-{agent_id.hex[:6]}",
            config_json={"model_name": "openai/gpt-4o-mini"},
            archived=False,
            created_at=now,
            updated_at=now,
        )
        await repo.upsert_session(
            conn,
            session_id=session_id,
            agent_id=agent_id,
            head_attempt_id=attempt_id,
            custom_name=None,
            daemon_name=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            status="ACTIVE",
            paused=False,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=archived_session,
            created_at=now,
            touched_at=now,
        )
        await repo.upsert_attempt(
            conn,
            attempt_id=attempt_id,
            session_id=session_id,
            index=1,
            parent_attempt_id=None,
            status="ACTIVE",
            trigger="initial",
            trigger_reason=None,
            failure_reason=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            active_plan_id=None,
            secret_versions_json={},
            provenance_json=None,
            tip_commit=None,
            created_at=now,
            touched_at=now,
        )
        await repo.upsert_thread(
            conn,
            thread_id=thread_id,
            session_id=session_id,
            attempt_id=attempt_id,
            custom_name=None,
            daemon_name=None,
            mode="plan",
            phase="discuss",
            status="AWAITING_USER",
            is_open=True,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=now,
            touched_at=now,
        )
    return agent_id, session_id, attempt_id, thread_id


async def test_usage_batch_scopes_and_archived_totals(usage_repo: SqlPersistenceRepository) -> None:
    agent_id, sess_active, att_active, th_active = await _seed_hierarchy(
        usage_repo, archived_session=False
    )
    sess_arch = uuid4()
    att_arch = uuid4()
    th_arch = uuid4()
    prior_attempt_id = uuid4()
    prior_thread_id = uuid4()
    session_only_thread_id = uuid4()
    now = datetime.now(UTC)

    async with usage_repo.db.transaction() as conn:
        await usage_repo.upsert_session(
            conn,
            session_id=sess_arch,
            agent_id=agent_id,
            head_attempt_id=att_arch,
            custom_name=None,
            daemon_name=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            status="ACTIVE",
            paused=False,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=True,
            created_at=now,
            touched_at=now,
        )
        await usage_repo.upsert_attempt(
            conn,
            attempt_id=att_arch,
            session_id=sess_arch,
            index=1,
            parent_attempt_id=None,
            status="ACTIVE",
            trigger="initial",
            trigger_reason=None,
            failure_reason=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            active_plan_id=None,
            secret_versions_json={},
            provenance_json=None,
            tip_commit=None,
            created_at=now,
            touched_at=now,
        )
        await usage_repo.upsert_thread(
            conn,
            thread_id=th_arch,
            session_id=sess_arch,
            attempt_id=att_arch,
            custom_name=None,
            daemon_name=None,
            mode="chat",
            phase=None,
            status="AWAITING_USER",
            is_open=True,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=now,
            touched_at=now,
        )

        await usage_repo.upsert_attempt(
            conn,
            attempt_id=prior_attempt_id,
            session_id=sess_active,
            index=0,
            parent_attempt_id=None,
            status="SUPERSEDED",
            trigger="initial",
            trigger_reason=None,
            failure_reason=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            active_plan_id=None,
            secret_versions_json={},
            provenance_json=None,
            tip_commit=None,
            created_at=now,
            touched_at=now,
        )
        rows = [
            UsageRecord(
                agent_id=agent_id,
                session_id=sess_active,
                attempt_id=att_active,
                thread_id=th_active,
                role="agent",
                model="anthropic/claude-sonnet-4",
                provider_format="openrouter",
                input_tokens=1000,
                output_tokens=200,
                cached_input_tokens=100,
                reasoning_tokens=50,
                cost_usd=Decimal("0.01234567"),
                cost_source="provider",
                usage_source="stream",
            ),
            UsageRecord(
                agent_id=agent_id,
                session_id=sess_active,
                attempt_id=att_active,
                thread_id=None,  # Session-level daemon
                role="daemon",
                daemon_kind="naming",
                model="openai/gpt-oss-20b",
                provider_format="openrouter",
                input_tokens=200,
                output_tokens=10,
                cost_usd=Decimal("0.00100000"),
                cost_source="estimated",
                usage_source="response",
            ),
            UsageRecord(
                agent_id=agent_id,
                session_id=sess_active,
                attempt_id=prior_attempt_id,
                thread_id=prior_thread_id,
                role="agent",
                model="anthropic/claude-sonnet-4",
                provider_format="openrouter",
                input_tokens=300,
                output_tokens=60,
                cost_usd=Decimal("0.00300000"),
                cost_source="provider",
                usage_source="response",
            ),
            UsageRecord(
                agent_id=agent_id,
                session_id=sess_active,
                attempt_id=None,
                thread_id=session_only_thread_id,
                role="agent",
                model="openai/session-only",
                provider_format="openrouter",
                input_tokens=50,
                output_tokens=10,
                cost_usd=Decimal("0.00500000"),
                cost_source="provider",
                usage_source="response",
            ),
            UsageRecord(
                agent_id=agent_id,
                session_id=sess_arch,
                attempt_id=att_arch,
                thread_id=th_arch,
                role="agent",
                model="anthropic/claude-sonnet-4",
                provider_format="openrouter",
                input_tokens=500,
                output_tokens=100,
                cost_usd=Decimal("0.05000000"),
                cost_source="provider",
                usage_source="response",
            ),
        ]
        await usage_repo.append_llm_usage_batch(conn, records=rows)

    raw_report = await usage_repo.get_usage_report(
        agent_id=agent_id,
        session_id=sess_active,
        attempt_id=att_active,
        thread_id=th_active,
    )
    info = build_usage_inspect_info(raw_report)
    assert info.thread.cost_usd == pytest.approx(0.01234567, abs=1e-8)
    assert info.attempt.cost_usd == pytest.approx(0.01334567, abs=1e-8)
    assert info.attempt_chain.cost_usd == pytest.approx(0.01634567, abs=1e-8)
    assert info.attempt_chain.input_tokens == 1500
    assert info.session.cost_usd == pytest.approx(0.02134567, abs=1e-8)
    assert info.session_excluding_daemons.cost_usd == pytest.approx(0.02034567, abs=1e-8)
    assert info.daemons.cost_usd == pytest.approx(0.00100000, abs=1e-8)
    assert info.agent.cost_usd == pytest.approx(0.02134567, abs=1e-8)
    assert info.agent_including_archived.cost_usd == pytest.approx(0.07134567, abs=1e-8)
    assert len(info.by_model) == 3

    agent_totals = await usage_repo.get_agent_cost_totals()
    active_dec, all_dec = agent_totals[agent_id]
    assert active_dec == Decimal("0.02134567")
    assert all_dec == Decimal("0.07134567")

    sess_costs = await usage_repo.get_session_costs([sess_active, sess_arch])
    assert sess_costs[sess_active] == Decimal("0.02134567")
    assert sess_costs[sess_arch] == Decimal("0.05000000")

    th_costs = await usage_repo.get_thread_costs([th_active, th_arch])
    assert th_costs[th_active] == Decimal("0.01234567")
    assert th_costs[th_arch] == Decimal("0.05000000")


async def test_usage_cascade_on_session_and_agent_purge(
    usage_repo: SqlPersistenceRepository,
) -> None:
    agent_id, session_id, attempt_id, thread_id = await _seed_hierarchy(usage_repo)
    async with usage_repo.db.transaction() as conn:
        await usage_repo.append_llm_usage_batch(
            conn,
            records=[
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=thread_id,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openrouter",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=Decimal("0.00020000"),
                    cost_source="provider",
                    usage_source="response",
                )
            ],
        )

    async with usage_repo.db.transaction() as conn:
        await usage_repo.purge_session_sql(conn, session_id)

    async with usage_repo.db.connection() as conn:
        count = (await conn.execute(select(func.count()).select_from(llm_usage_table))).scalar_one()
        assert int(count) == 0

    # Also test agent purge cascade
    session2 = uuid4()
    now = datetime.now(UTC)
    async with usage_repo.db.transaction() as conn:
        await usage_repo.upsert_session(
            conn,
            session_id=session2,
            agent_id=agent_id,
            custom_name=None,
            daemon_name=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            status="ACTIVE",
            paused=False,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=False,
            created_at=now,
            touched_at=now,
        )
        await usage_repo.append_llm_usage_batch(
            conn,
            records=[
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session2,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openrouter",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=Decimal("0.00050000"),
                    cost_source="provider",
                    usage_source="response",
                )
            ],
        )

    async with usage_repo.db.transaction() as conn:
        await usage_repo.purge_agent_sql(conn, agent_id)

    async with usage_repo.db.connection() as conn:
        count_after = (
            await conn.execute(select(func.count()).select_from(llm_usage_table))
        ).scalar_one()
        assert int(count_after) == 0


async def test_budget_totals_per_scope_and_daemon_filter(
    usage_repo: SqlPersistenceRepository,
) -> None:
    agent_id, session_id, attempt_id, thread_id = await _seed_hierarchy(usage_repo)
    now = datetime.now(UTC)
    other_thread_id = uuid4()

    async with usage_repo.db.transaction() as conn:
        await usage_repo.upsert_thread(
            conn,
            thread_id=other_thread_id,
            session_id=session_id,
            attempt_id=attempt_id,
            custom_name=None,
            daemon_name=None,
            mode="execute",
            phase="execute",
            status="AWAITING_USER",
            is_open=False,
            exchange_count=0,
            active_skills_json=[],
            todos_json=[],
            created_at=now,
            touched_at=now,
        )
        await usage_repo.append_llm_usage_batch(
            conn,
            records=[
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=thread_id,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openrouter",
                    input_tokens=100,
                    output_tokens=50,
                    cached_input_tokens=20,
                    cost_usd=Decimal("0.01000000"),
                    cost_source="provider",
                    usage_source="stream",
                ),
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=None,  # Session-level daemon: never joins a thread or mode.
                    role="daemon",
                    daemon_kind="naming",
                    model="openai/gpt-oss-20b",
                    provider_format="openrouter",
                    input_tokens=7,
                    output_tokens=3,
                    cost_usd=Decimal("0.00100000"),
                    cost_source="estimated",
                    usage_source="response",
                ),
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=other_thread_id,
                    role="agent",
                    model="steerable",
                    provider_format="steerable",
                    input_tokens=5,
                    output_tokens=1,
                    cost_usd=None,
                    cost_source="unavailable",
                    usage_source="response",
                ),
            ],
        )

    thread_totals = await usage_repo.get_budget_totals(
        agent_id=None, session_id=None, attempt_id=None, thread_ids=[thread_id]
    )
    assert thread_totals["input_tokens"] == 100
    assert thread_totals["output_tokens"] == 50
    assert thread_totals["cached_input_tokens"] == 20
    assert thread_totals["cost_usd"] == Decimal("0.01000000")
    assert thread_totals["call_count"] == 1
    assert thread_totals["unavailable_cost_calls"] == 0

    session_totals = await usage_repo.get_budget_totals(session_id=session_id)
    assert session_totals["input_tokens"] == 112
    assert session_totals["call_count"] == 3
    # Only provider + estimated rows contribute USD; the unavailable row is counted.
    assert session_totals["cost_usd"] == Decimal("0.01100000")
    assert session_totals["unavailable_cost_calls"] == 1

    no_daemons = await usage_repo.get_budget_totals(session_id=session_id, include_daemons=False)
    assert no_daemons["input_tokens"] == 105
    assert no_daemons["cost_usd"] == Decimal("0.01000000")

    execute_mode = await usage_repo.get_budget_totals(session_id=session_id, mode="execute")
    assert execute_mode["input_tokens"] == 5
    assert execute_mode["call_count"] == 1

    attempt_totals = await usage_repo.get_budget_totals(attempt_id=attempt_id)
    assert attempt_totals["input_tokens"] == 112

    agent_totals = await usage_repo.get_budget_totals(agent_id=agent_id)
    assert agent_totals["input_tokens"] == 112
    empty_ids = await usage_repo.get_budget_totals(thread_ids=[])
    assert empty_ids["call_count"] == 0
    assert empty_ids["cost_usd"] is None


async def test_budget_totals_exclude_archived_sessions_from_agent_scope(
    usage_repo: SqlPersistenceRepository,
) -> None:
    agent_id, session_id, attempt_id, thread_id = await _seed_hierarchy(usage_repo)
    archived_session = uuid4()
    now = datetime.now(UTC)

    async with usage_repo.db.transaction() as conn:
        await usage_repo.upsert_session(
            conn,
            session_id=archived_session,
            agent_id=agent_id,
            head_attempt_id=None,
            custom_name=None,
            daemon_name=None,
            config_json={"model_name": "openai/gpt-4o-mini"},
            status="ARCHIVED",
            paused=False,
            active_plan_id=None,
            provenance_json=None,
            lineage_json=[],
            total_exchange_count=0,
            archived=True,
            created_at=now,
            touched_at=now,
        )
        await usage_repo.append_llm_usage_batch(
            conn,
            records=[
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=thread_id,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openrouter",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=Decimal("0.01000000"),
                    cost_source="provider",
                    usage_source="response",
                ),
                UsageRecord(
                    agent_id=agent_id,
                    session_id=archived_session,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openrouter",
                    input_tokens=999,
                    output_tokens=1,
                    cost_usd=Decimal("5.00000000"),
                    cost_source="provider",
                    usage_source="response",
                ),
            ],
        )

    agent_totals = await usage_repo.get_budget_totals(agent_id=agent_id)
    assert agent_totals["input_tokens"] == 10
    assert agent_totals["cost_usd"] == Decimal("0.01000000")

    # A session-scoped query still sees the archived session's own rows.
    archived_totals = await usage_repo.get_budget_totals(session_id=archived_session)
    assert archived_totals["input_tokens"] == 999


async def test_agent_cost_totals_follow_session_ownership(
    usage_repo: SqlPersistenceRepository,
) -> None:
    """Aggregation derives the agent from sessions.agent_id, not the ledger's agent_id."""
    agent_id, session_id, attempt_id, thread_id = await _seed_hierarchy(usage_repo)
    other_agent_id = uuid4()
    now = datetime.now(UTC)

    async with usage_repo.db.transaction() as conn:
        await usage_repo.upsert_agent(
            conn,
            agent_id=other_agent_id,
            custom_name=None,
            generated_name=f"agent-{other_agent_id.hex[:6]}",
            config_json={"model_name": "openai/gpt-4o-mini"},
            archived=False,
            created_at=now,
            updated_at=now,
        )
        await usage_repo.append_llm_usage_batch(
            conn,
            records=[
                UsageRecord(
                    agent_id=agent_id,
                    session_id=session_id,
                    attempt_id=attempt_id,
                    thread_id=thread_id,
                    role="agent",
                    model="openai/gpt-4o-mini",
                    provider_format="openai",
                    input_tokens=10,
                    output_tokens=5,
                    cost_usd=Decimal("0.02000000"),
                    cost_source="provider",
                    usage_source="stream",
                )
            ],
        )
        # Simulate a move: the session now belongs to the other agent while the ledger row is
        # still written with the agent captured at request time.
        await conn.execute(
            update(sessions_table)
            .where(sessions_table.c.id == session_id)
            .values(agent_id=other_agent_id)
        )

    totals = await usage_repo.get_agent_cost_totals()
    assert agent_id not in totals
    active_dec, all_dec = totals[other_agent_id]
    assert active_dec == Decimal("0.02000000")
    assert all_dec == Decimal("0.02000000")
