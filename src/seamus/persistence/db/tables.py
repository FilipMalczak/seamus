"""Async SQLAlchemy Core schema for Seamus two-tiered persistence."""

from __future__ import annotations

from sqlalchemy import (
    JSON,
    BigInteger,
    Boolean,
    Column,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    LargeBinary,
    MetaData,
    Numeric,
    Table,
    Text,
    Uuid,
    sql,
)
from sqlalchemy.dialects.postgresql import JSONB

metadata = MetaData()

JSONVariant = JSON().with_variant(JSONB(), "postgresql")
BigIntPK = BigInteger().with_variant(Integer(), "sqlite")

agents_table = Table(
    "agents",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column("custom_name", Text, nullable=True),
    Column("generated_name", Text, nullable=False),
    Column("config_json", JSONVariant, nullable=False),
    Column("credentials_snapshot_json", JSONVariant, nullable=True),
    Column("archived", Boolean, nullable=False, server_default=sql.false()),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_agents_active_custom_name",
    agents_table.c.custom_name,
    unique=True,
    postgresql_where=(agents_table.c.custom_name.is_not(None) & ~agents_table.c.archived),
    sqlite_where=(agents_table.c.custom_name.is_not(None) & ~agents_table.c.archived),
)

sessions_table = Table(
    "sessions",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "agent_id",
        Uuid(as_uuid=True),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("custom_name", Text, nullable=True),
    Column("daemon_name", Text, nullable=True),
    Column("config_json", JSONVariant, nullable=False),
    Column("status", Text, nullable=False),
    Column("paused", Boolean, nullable=False, server_default=sql.false()),
    Column("active_plan_id", Text, nullable=True),
    Column("provenance_json", JSONVariant, nullable=True),
    Column("lineage_json", JSONVariant, nullable=False),
    Column("head_attempt_id", Uuid(as_uuid=True), nullable=True),
    Column("total_exchange_count", Integer, nullable=False, server_default="0"),
    Column("archived", Boolean, nullable=False, server_default=sql.false()),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("touched_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_sessions_active_custom_name",
    sessions_table.c.agent_id,
    sessions_table.c.custom_name,
    unique=True,
    postgresql_where=(sessions_table.c.custom_name.is_not(None) & ~sessions_table.c.archived),
    sqlite_where=(sessions_table.c.custom_name.is_not(None) & ~sessions_table.c.archived),
)

attempts_table = Table(
    "attempts",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "session_id",
        Uuid(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("index", Integer, nullable=False),
    Column(
        "parent_attempt_id",
        Uuid(as_uuid=True),
        ForeignKey("attempts.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("status", Text, nullable=False),
    Column("trigger", Text, nullable=False),
    Column("trigger_reason", Text, nullable=True),
    Column("failure_reason", Text, nullable=True),
    Column("config_json", JSONVariant, nullable=False),
    Column("credentials_snapshot_json", JSONVariant, nullable=True),
    Column("active_plan_id", Text, nullable=True),
    Column("secret_versions_json", JSONVariant, nullable=False),
    Column("provenance_json", JSONVariant, nullable=True),
    Column("tip_commit", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("touched_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_attempts_session_index",
    attempts_table.c.session_id,
    attempts_table.c.index,
    unique=True,
)

threads_table = Table(
    "threads",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "session_id",
        Uuid(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column(
        "attempt_id",
        Uuid(as_uuid=True),
        ForeignKey("attempts.id", ondelete="CASCADE"),
        nullable=True,
        index=True,
    ),
    Column(
        "parent_thread_id",
        Uuid(as_uuid=True),
        ForeignKey("threads.id", ondelete="SET NULL"),
        nullable=True,
    ),
    Column("parent_event_cutoff", Integer, nullable=True),
    Column("base_commit_sha", Text, nullable=True),
    Column("custom_name", Text, nullable=True),
    Column("daemon_name", Text, nullable=True),
    Column("mode", Text, nullable=False),
    Column("phase", Text, nullable=True),
    Column("status", Text, nullable=False),
    Column("is_open", Boolean, nullable=False, server_default=sql.true()),
    Column("exchange_count", Integer, nullable=False, server_default="0"),
    Column("event_count", Integer, nullable=False, server_default="0"),
    Column("active_skills_json", JSONVariant, nullable=False),
    Column("todos_json", JSONVariant, nullable=False),
    Column("pending_wait_json", JSONVariant, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("touched_at", DateTime(timezone=True), nullable=False),
)
# Enforce INV-005 (Single Open Thread Invariant) at the database level.
Index(
    "ix_threads_single_open_per_session",
    threads_table.c.session_id,
    unique=True,
    postgresql_where=threads_table.c.is_open.is_(True),
    sqlite_where=threads_table.c.is_open.is_(True),
)

thread_events_table = Table(
    "thread_events",
    metadata,
    Column(
        "thread_id",
        Uuid(as_uuid=True),
        ForeignKey("threads.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("seq", Integer, primary_key=True),
    Column("event_type", Text, nullable=False),
    Column("payload_json", JSONVariant, nullable=False),
    Column("git_commit_sha", Text, nullable=True),
    Column("checkpoint_id", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_thread_events_thread_seq", thread_events_table.c.thread_id, thread_events_table.c.seq)

lg_checkpoints_table = Table(
    "lg_checkpoints",
    metadata,
    Column("thread_id", Text, primary_key=True),
    Column("checkpoint_ns", Text, primary_key=True),
    Column("checkpoint_id", Text, primary_key=True),
    Column("parent_checkpoint_id", Text, nullable=True),
    Column("checkpoint_type", Text, nullable=False),
    Column("checkpoint_blob", LargeBinary, nullable=False),
    Column("metadata_type", Text, nullable=False),
    Column("metadata_blob", LargeBinary, nullable=False),
    Column("git_commit_sha", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index(
    "ix_lg_checkpoints_lookup",
    lg_checkpoints_table.c.thread_id,
    lg_checkpoints_table.c.checkpoint_ns,
    lg_checkpoints_table.c.checkpoint_id,
)

lg_checkpoint_writes_table = Table(
    "lg_checkpoint_writes",
    metadata,
    Column("thread_id", Text, primary_key=True),
    Column("checkpoint_ns", Text, primary_key=True),
    Column("checkpoint_id", Text, primary_key=True),
    Column("task_id", Text, primary_key=True),
    Column("idx", Integer, primary_key=True),
    Column("channel", Text, nullable=False),
    Column("val_type", Text, nullable=False),
    Column("val_blob", LargeBinary, nullable=False),
    Column("task_path", Text, nullable=False, server_default=""),
)

lg_blob_data_table = Table(
    "lg_blob_data",
    metadata,
    Column("blob_hash", Text, primary_key=True),
    Column("blob_type", Text, nullable=False),
    Column("blob_data", LargeBinary, nullable=False),
)

lg_checkpoint_blobs_table = Table(
    "lg_checkpoint_blobs",
    metadata,
    Column("thread_id", Text, primary_key=True),
    Column("checkpoint_ns", Text, primary_key=True),
    Column("channel", Text, primary_key=True),
    Column("version", Text, primary_key=True),
    Column("blob_type", Text, nullable=False),
    Column("blob_hash", Text, nullable=True),
    Column("blob_data", LargeBinary, nullable=True),
)
Index("ix_lg_checkpoint_blobs_hash", lg_checkpoint_blobs_table.c.blob_hash)

thread_external_checkpoints_table = Table(
    "thread_external_checkpoints",
    metadata,
    Column(
        "thread_id",
        Uuid(as_uuid=True),
        ForeignKey("threads.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("checkpoint_id", Text, primary_key=True),
    Column("manifest_json", JSONVariant, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
)

git_sync_state_table = Table(
    "git_sync_state",
    metadata,
    Column("repo_key", Text, primary_key=True),
    Column("repo_path", Text, nullable=False),
    Column("sql_config_version", BigInteger, nullable=False, server_default="0"),
    Column("local_head_sha", Text, nullable=True),
    Column("remote_head_sha", Text, nullable=True),
    Column("sync_pr_number", Integer, nullable=True),
    Column("dirty_local", Boolean, nullable=False, server_default=sql.false()),
    Column("last_reconciled_at", DateTime(timezone=True), nullable=True),
    Column("last_error", Text, nullable=True),
)

git_outbox_table = Table(
    "git_outbox",
    metadata,
    Column("id", BigIntPK, primary_key=True, autoincrement=True),
    Column("repo_key", Text, nullable=False),
    Column("session_id", Uuid(as_uuid=True), nullable=True),
    Column("op_type", Text, nullable=False),
    Column("idempotency_key", Text, nullable=False, unique=True),
    Column("payload_json", JSONVariant, nullable=False),
    Column("unpushed_bundle", LargeBinary, nullable=True),
    Column("status", Text, nullable=False, server_default="PENDING"),
    Column("attempts", Integer, nullable=False, server_default="0"),
    Column("next_retry_at", DateTime(timezone=True), nullable=False),
    Column("resulting_sha", Text, nullable=True),
    Column("error_message", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("completed_at", DateTime(timezone=True), nullable=True),
)
Index(
    "ix_git_outbox_pending",
    git_outbox_table.c.status,
    git_outbox_table.c.next_retry_at,
    git_outbox_table.c.id,
)
Index(
    "ix_git_outbox_repo_status",
    git_outbox_table.c.repo_key,
    git_outbox_table.c.status,
)

external_pull_requests_table = Table(
    "external_pull_requests",
    metadata,
    Column("id", Uuid(as_uuid=True), primary_key=True),
    Column(
        "session_id",
        Uuid(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column("repo_id", Text, nullable=False),
    Column("mount_name", Text, nullable=False),
    Column("forge_kind", Text, nullable=False),
    Column("head_branch", Text, nullable=False),
    Column("base_branch", Text, nullable=False),
    Column("state", Text, nullable=False, server_default="open"),
    Column("numbers_json", JSONVariant, nullable=False),
    Column("urls_json", JSONVariant, nullable=False),
    Column("head_refs_json", JSONVariant, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)
# INV-088: at most one open external pull request per session and mounted repository.
Index(
    "ix_external_pr_open_session_repo",
    external_pull_requests_table.c.session_id,
    external_pull_requests_table.c.repo_id,
    unique=True,
    postgresql_where=external_pull_requests_table.c.state == "open",
    sqlite_where=external_pull_requests_table.c.state == "open",
)

external_pr_elements_table = Table(
    "external_pr_elements",
    metadata,
    Column("id", BigIntPK, primary_key=True, autoincrement=True),
    Column(
        "pr_id",
        Uuid(as_uuid=True),
        ForeignKey("external_pull_requests.id", ondelete="CASCADE"),
        nullable=False,
    ),
    Column("layer", Text, nullable=False),
    Column("kind", Text, nullable=False),
    Column("lineage_id", Text, nullable=False),
    Column("external_id", Text, nullable=True),
    Column("parent_lineage_id", Text, nullable=True),
    Column("body", Text, nullable=False, server_default=""),
    Column("author", Text, nullable=False, server_default=""),
    Column("updated_at", DateTime(timezone=True), nullable=True),
    Column("deleted", Boolean, nullable=False, server_default=sql.false()),
)
Index(
    "ix_external_pr_elements_layer_lineage",
    external_pr_elements_table.c.pr_id,
    external_pr_elements_table.c.layer,
    external_pr_elements_table.c.lineage_id,
    unique=True,
)
Index(
    "ix_external_pr_elements_pr_layer",
    external_pr_elements_table.c.pr_id,
    external_pr_elements_table.c.layer,
)

diff_cache_table = Table(
    "diff_cache",
    metadata,
    Column(
        "session_id",
        Uuid(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        primary_key=True,
    ),
    Column("base_sha", Text, nullable=False),
    Column("head_sha", Text, nullable=False),
    Column("diff_text", Text, nullable=False),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

system_state_table = Table(
    "system_state",
    metadata,
    Column("key", Text, primary_key=True),
    Column("value_json", JSONVariant, nullable=False),
    Column("version", BigInteger, nullable=False, server_default="1"),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

llm_usage_table = Table(
    "llm_usage",
    metadata,
    Column("id", BigIntPK, primary_key=True, autoincrement=True),
    Column(
        "agent_id",
        Uuid(as_uuid=True),
        ForeignKey("agents.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column(
        "session_id",
        Uuid(as_uuid=True),
        ForeignKey("sessions.id", ondelete="CASCADE"),
        nullable=False,
        index=True,
    ),
    Column(
        "attempt_id",
        Uuid(as_uuid=True),
        ForeignKey("attempts.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    ),
    Column(
        "thread_id",
        Uuid(as_uuid=True),
        ForeignKey("threads.id", ondelete="SET NULL"),
        nullable=True,
        index=True,
    ),
    Column("role", Text, nullable=False),
    Column("daemon_kind", Text, nullable=True),
    Column("model", Text, nullable=False),
    Column("provider_format", Text, nullable=False),
    Column("input_tokens", Integer, nullable=False, server_default="0"),
    Column("output_tokens", Integer, nullable=False, server_default="0"),
    Column("cached_input_tokens", Integer, nullable=False, server_default="0"),
    Column("reasoning_tokens", Integer, nullable=False, server_default="0"),
    Column("cost_usd", Numeric(18, 8), nullable=True),
    Column("cost_source", Text, nullable=False),
    Column("usage_source", Text, nullable=False),
    Column("provider_generation_id", Text, nullable=True),
    Column("created_at", DateTime(timezone=True), nullable=False),
)
Index("ix_llm_usage_session_role", llm_usage_table.c.session_id, llm_usage_table.c.role)
Index("ix_llm_usage_agent_created", llm_usage_table.c.agent_id, llm_usage_table.c.created_at)
