"""Async database engine and session management for Seamus."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from weakref import WeakKeyDictionary

from sqlalchemy import inspect as sa_inspect
from sqlalchemy.ext.asyncio import (
    AsyncConnection,
    AsyncEngine,
    create_async_engine,
)
from sqlalchemy.pool import NullPool

from seamus.persistence.config import DatabaseSettings, get_database_settings
from seamus.persistence.db.tables import metadata

logger = logging.getLogger(__name__)


def _normalize_sqlite_parent(database_url: str) -> None:
    """Ensure parent directory exists for file-backed SQLite URLs."""
    for prefix in ("sqlite+aiosqlite:///", "sqlite:///"):
        if database_url.startswith(prefix):
            raw_path = database_url[len(prefix) :]
            if raw_path and raw_path != ":memory:" and not raw_path.startswith("file:"):
                Path(raw_path).parent.mkdir(parents=True, exist_ok=True)
            break


def _apply_additive_migrations(sync_conn: Any) -> None:
    """Apply idempotent additive DDL upgrades for SQLite/PostgreSQL schemas."""
    inspector = sa_inspect(sync_conn)
    dialect = sync_conn.dialect.name
    uuid_col_ddl = "UUID" if dialect == "postgresql" else "CHAR(32)"
    json_col_ddl = "JSONB" if dialect == "postgresql" else "JSON"

    existing_tables = set(inspector.get_table_names())
    if "agents" in existing_tables:
        agent_cols = {col["name"] for col in inspector.get_columns("agents")}
        if "credentials_snapshot_json" not in agent_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE agents ADD COLUMN credentials_snapshot_json {json_col_ddl}"
            )
        if "position" not in agent_cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE agents ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
            )
            sync_conn.exec_driver_sql(
                """
                UPDATE agents SET position = (
                    SELECT COUNT(*) FROM agents AS a2
                    WHERE a2.created_at < agents.created_at
                       OR (a2.created_at = agents.created_at AND a2.id < agents.id)
                )
                """
            )
        if "metadata_json" not in agent_cols:
            sync_conn.exec_driver_sql(f"ALTER TABLE agents ADD COLUMN metadata_json {json_col_ddl}")

    if "sessions" in existing_tables:
        session_cols = {col["name"] for col in inspector.get_columns("sessions")}
        if "head_attempt_id" not in session_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE sessions ADD COLUMN head_attempt_id {uuid_col_ddl}"
            )
        if "paused" not in session_cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE sessions ADD COLUMN paused BOOLEAN NOT NULL DEFAULT FALSE"
            )
        if "pinned" not in session_cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE sessions ADD COLUMN pinned BOOLEAN NOT NULL DEFAULT FALSE"
            )
        if "position" not in session_cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE sessions ADD COLUMN position INTEGER NOT NULL DEFAULT 0"
            )
            # Seed the new ordering column from creation order exactly once, when the column
            # is introduced; later boots must never re-derive (and thus clobber) manual order.
            sync_conn.exec_driver_sql(
                """
                UPDATE sessions SET position = (
                    SELECT COUNT(*) FROM sessions AS s2
                    WHERE s2.agent_id = sessions.agent_id
                      AND (s2.created_at < sessions.created_at
                           OR (s2.created_at = sessions.created_at AND s2.id < sessions.id))
                )
                """
            )
        if "metadata_json" not in session_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE sessions ADD COLUMN metadata_json {json_col_ddl}"
            )
        if "past_ids_json" not in session_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE sessions ADD COLUMN past_ids_json {json_col_ddl}"
            )

    if "attempts" in existing_tables:
        attempt_cols = {col["name"] for col in inspector.get_columns("attempts")}
        if "credentials_snapshot_json" not in attempt_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE attempts ADD COLUMN credentials_snapshot_json {json_col_ddl}"
            )

    if "threads" in existing_tables:
        thread_cols = {col["name"] for col in inspector.get_columns("threads")}
        if "attempt_id" not in thread_cols:
            sync_conn.exec_driver_sql(f"ALTER TABLE threads ADD COLUMN attempt_id {uuid_col_ddl}")
            sync_conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_threads_attempt_id ON threads (attempt_id)"
            )
        if "parent_thread_id" not in thread_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE threads ADD COLUMN parent_thread_id {uuid_col_ddl}"
            )
        if "parent_event_cutoff" not in thread_cols:
            sync_conn.exec_driver_sql("ALTER TABLE threads ADD COLUMN parent_event_cutoff INTEGER")
        if "base_commit_sha" not in thread_cols:
            sync_conn.exec_driver_sql("ALTER TABLE threads ADD COLUMN base_commit_sha TEXT")
        if "event_count" not in thread_cols:
            sync_conn.exec_driver_sql(
                "ALTER TABLE threads ADD COLUMN event_count INTEGER NOT NULL DEFAULT 0"
            )
        if "pending_wait_json" not in thread_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE threads ADD COLUMN pending_wait_json {json_col_ddl}"
            )
        if "metadata_json" not in thread_cols:
            sync_conn.exec_driver_sql(
                f"ALTER TABLE threads ADD COLUMN metadata_json {json_col_ddl}"
            )

    if "thread_events" in existing_tables:
        te_cols = {col["name"] for col in inspector.get_columns("thread_events")}
        if "checkpoint_id" not in te_cols:
            sync_conn.exec_driver_sql("ALTER TABLE thread_events ADD COLUMN checkpoint_id TEXT")

    if "lg_checkpoint_blobs" in existing_tables:
        cb_cols = {col["name"]: col for col in inspector.get_columns("lg_checkpoint_blobs")}
        if "blob_hash" not in cb_cols:
            sync_conn.exec_driver_sql("ALTER TABLE lg_checkpoint_blobs ADD COLUMN blob_hash TEXT")
            sync_conn.exec_driver_sql(
                "CREATE INDEX IF NOT EXISTS ix_lg_checkpoint_blobs_hash "
                "ON lg_checkpoint_blobs (blob_hash)"
            )
        if (
            dialect == "postgresql"
            and "blob_data" in cb_cols
            and cb_cols["blob_data"].get("nullable") is False
        ):
            sync_conn.exec_driver_sql(
                "ALTER TABLE lg_checkpoint_blobs ALTER COLUMN blob_data DROP NOT NULL"
            )


class DatabaseManager:
    """Manages the async SQLAlchemy engine and schema initialization."""

    def __init__(self, settings: DatabaseSettings | None = None) -> None:
        self.settings = settings or get_database_settings()
        url = self.settings.database_url
        _normalize_sqlite_parent(url)

        engine_kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            engine_kwargs["connect_args"] = {"check_same_thread": False, "timeout": 30.0}
            if ":memory:" not in url:
                engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs["pool_size"] = self.settings.pool_size
            engine_kwargs["max_overflow"] = self.settings.max_overflow

        self.engine: AsyncEngine = create_async_engine(url, **engine_kwargs)
        self._schema_initialized = False
        self._schema_thread_lock = threading.Lock()
        self._init_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            WeakKeyDictionary()
        )

    def _get_loop_init_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._init_locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._init_locks[loop] = lock
        return lock

    async def init_schema(self) -> None:
        """Create all tables and indexes idempotently."""
        if self._schema_initialized:
            return
        async with self._get_loop_init_lock():
            if self._schema_initialized:
                return
            await asyncio.to_thread(self._schema_thread_lock.acquire)
            try:
                if self._schema_initialized:
                    return
                async with self.engine.begin() as conn:
                    if self.settings.database_url.startswith("sqlite"):
                        await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                        await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                    await conn.run_sync(metadata.create_all)
                    await conn.run_sync(_apply_additive_migrations)
                self._schema_initialized = True
                logger.info("Initialized SQL schema (%s)", self.engine.dialect.name)
            finally:
                self._schema_thread_lock.release()

    @asynccontextmanager
    async def transaction(self) -> AsyncIterator[AsyncConnection]:
        """Yield an async database connection inside an ACID transaction."""
        await self.init_schema()
        async with self.engine.begin() as conn:
            yield conn

    @asynccontextmanager
    async def connection(self) -> AsyncIterator[AsyncConnection]:
        """Yield a read-only/autocommit async database connection."""
        await self.init_schema()
        async with self.engine.connect() as conn:
            yield conn

    async def close(self) -> None:
        """Dispose the underlying connection pool."""
        await self.engine.dispose()
        self._schema_initialized = False


_GLOBAL_DB_MANAGER: DatabaseManager | None = None


def get_db_manager() -> DatabaseManager:
    """Return the global singleton DatabaseManager."""
    global _GLOBAL_DB_MANAGER
    if _GLOBAL_DB_MANAGER is None:
        _GLOBAL_DB_MANAGER = DatabaseManager()
    return _GLOBAL_DB_MANAGER


def reset_db_manager(manager: DatabaseManager | None = None) -> None:
    """Reset or override the global DatabaseManager singleton."""
    global _GLOBAL_DB_MANAGER
    _GLOBAL_DB_MANAGER = manager
