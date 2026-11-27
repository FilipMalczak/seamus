"""Async database engine and session management for Seamus."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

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


class DatabaseManager:
    """Manages the async SQLAlchemy engine and schema initialization."""

    def __init__(self, settings: DatabaseSettings | None = None) -> None:
        self.settings = settings or get_database_settings()
        url = self.settings.database_url
        _normalize_sqlite_parent(url)

        engine_kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if url.startswith("sqlite"):
            engine_kwargs["connect_args"] = {"check_same_thread": False}
            if ":memory:" not in url:
                engine_kwargs["poolclass"] = NullPool
        else:
            engine_kwargs["pool_size"] = self.settings.pool_size
            engine_kwargs["max_overflow"] = self.settings.max_overflow

        self.engine: AsyncEngine = create_async_engine(url, **engine_kwargs)
        self._schema_initialized = False
        self._init_lock = asyncio.Lock()

    async def init_schema(self) -> None:
        """Create all tables and indexes idempotently."""
        if self._schema_initialized:
            return
        async with self._init_lock:
            if self._schema_initialized:
                return
            async with self.engine.begin() as conn:
                if self.settings.database_url.startswith("sqlite"):
                    await conn.exec_driver_sql("PRAGMA journal_mode=WAL")
                    await conn.exec_driver_sql("PRAGMA foreign_keys=ON")
                await conn.run_sync(metadata.create_all)
            self._schema_initialized = True
            logger.info("Initialized SQL schema (%s)", self.engine.dialect.name)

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

