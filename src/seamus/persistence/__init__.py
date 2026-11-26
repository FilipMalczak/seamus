"""Persistence subsystem managing Gitea-backed Git repositories and workspaces."""

from seamus.persistence.atomic import (
    atomic_write_json,
    atomic_write_text,
    sweep_temp_files,
)
from seamus.persistence.checkpointer import (
    GitCheckpointSaver,
    extract_readable_messages,
    format_readable_messages,
    get_head_checkpoint_error,
    reconstruct_agui_events_from_messages,
    resolve_checkpoint_messages,
    sanitize_dangling_stream_events,
)
from seamus.persistence.client import GiteaClient
from seamus.persistence.config import PersistenceSettings, get_persistence_settings
from seamus.persistence.external_repo import (
    ExternalRepositoryManager,
    calculate_mount_paths,
    canonicalize_git_url,
    derive_project_id,
    derive_repository_mount_name,
    get_external_repo_manager,
    reset_external_repo_manager,
)
from seamus.persistence.git_lock import (
    clean_stale_locks,
    get_repo_lock,
    sweep_workspace_stale_locks,
)
from seamus.persistence.workspace import (
    GitWorkspaceManager,
    get_workspace_manager,
    parse_stored_event,
    reset_workspace_manager,
)

__all__ = [
    "ExternalRepositoryManager",
    "GiteaClient",
    "GitCheckpointSaver",
    "GitWorkspaceManager",
    "PersistenceSettings",
    "atomic_write_json",
    "atomic_write_text",
    "calculate_mount_paths",
    "canonicalize_git_url",
    "clean_stale_locks",
    "derive_project_id",
    "derive_repository_mount_name",
    "extract_readable_messages",
    "format_readable_messages",
    "get_external_repo_manager",
    "get_head_checkpoint_error",
    "get_persistence_settings",
    "get_repo_lock",
    "get_workspace_manager",
    "parse_stored_event",
    "reconstruct_agui_events_from_messages",
    "reset_external_repo_manager",
    "reset_workspace_manager",
    "resolve_checkpoint_messages",
    "sanitize_dangling_stream_events",
    "sweep_temp_files",
    "sweep_workspace_stale_locks",
]
