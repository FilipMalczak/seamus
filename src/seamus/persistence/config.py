"""Configuration settings for Gitea-backed and SQL persistence."""

import os
from functools import lru_cache
from pathlib import Path

from pydantic import BaseModel, Field


class PersistenceSettings(BaseModel):
    """Runtime configuration for Gitea and Git workspaces."""

    gitea_url: str = Field(
        default_factory=lambda: os.getenv("GITEA_URL", "http://localhost:3001").rstrip("/")
    )
    gitea_external_url: str = Field(
        default_factory=lambda: os.getenv("GITEA_EXTERNAL_URL", "http://localhost:3001").rstrip("/")
    )
    gitea_admin_user: str = Field(default_factory=lambda: os.getenv("GITEA_ADMIN_USER", "seamus"))
    gitea_admin_password: str = Field(
        default_factory=lambda: os.getenv("GITEA_ADMIN_PASSWORD", "seamus-password-123")
    )
    gitea_admin_email: str = Field(
        default_factory=lambda: os.getenv("GITEA_ADMIN_EMAIL", "seamus@seamus.local")
    )
    workspace_dir: Path = Field(
        default_factory=lambda: Path(
            os.getenv("SEAMUS_WORKSPACE_DIR", ".seamus/workspaces")
        ).resolve()
    )
    enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SEAMUS_PERSISTENCE_ENABLED", "true").lower() in ("true", "1", "yes")
        )
    )


class DatabaseSettings(BaseModel):
    """Runtime configuration for async SQL persistence (PostgreSQL / SQLite)."""

    database_url: str = Field(
        default_factory=lambda: os.getenv(
            "DATABASE_URL",
            "sqlite+aiosqlite:///.seamus/seamus.db",
        )
    )
    pool_size: int = Field(default_factory=lambda: int(os.getenv("SEAMUS_DB_POOL_SIZE", "10")))
    max_overflow: int = Field(
        default_factory=lambda: int(os.getenv("SEAMUS_DB_MAX_OVERFLOW", "20"))
    )
    outbox_poll_interval_ms: int = Field(
        default_factory=lambda: int(os.getenv("SEAMUS_OUTBOX_POLL_MS", "250"))
    )
    reconcile_interval_s: float = Field(
        default_factory=lambda: float(os.getenv("SEAMUS_RECONCILE_INTERVAL_S", "30.0"))
    )
    max_bundle_wal_bytes: int = Field(
        default_factory=lambda: int(os.getenv("SEAMUS_MAX_BUNDLE_WAL_BYTES", str(50 * 1024 * 1024)))
    )


@lru_cache(maxsize=1)
def get_persistence_settings() -> PersistenceSettings:
    """Return the cached singleton persistence configuration settings."""
    return PersistenceSettings()


@lru_cache(maxsize=1)
def get_database_settings() -> DatabaseSettings:
    """Return the cached singleton database configuration settings."""
    return DatabaseSettings()
