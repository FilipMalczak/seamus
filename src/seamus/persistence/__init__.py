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
    get_thread_seed_messages,
    reconstruct_agui_events_from_messages,
    resolve_checkpoint_messages,
    sanitize_dangling_stream_events,
    strip_seed_prefix,
)
from seamus.persistence.client import GiteaClient
from seamus.persistence.config import PersistenceSettings, get_persistence_settings
from seamus.persistence.events import (
    COALESCABLE_DELTA_TYPES,
    NON_PERSISTED_EVENT_TYPES,
    STRUCTURAL_FLUSH_TYPES,
    can_coalesce_events,
    coalesce_event_into,
    compact_event_list,
    is_persisted_event,
    normalize_event_type_name,
    serialize_event_for_storage,
    subagent_run_id_of,
)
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
    "COALESCABLE_DELTA_TYPES",
    "ExternalRepositoryManager",
    "GiteaClient",
    "GitCheckpointSaver",
    "GitWorkspaceManager",
    "NON_PERSISTED_EVENT_TYPES",
    "PersistenceSettings",
    "STRUCTURAL_FLUSH_TYPES",
    "atomic_write_json",
    "atomic_write_text",
    "calculate_mount_paths",
    "can_coalesce_events",
    "canonicalize_git_url",
    "clean_stale_locks",
    "coalesce_event_into",
    "compact_event_list",
    "derive_project_id",
    "derive_repository_mount_name",
    "extract_readable_messages",
    "format_readable_messages",
    "get_external_repo_manager",
    "get_head_checkpoint_error",
    "get_persistence_settings",
    "get_repo_lock",
    "get_thread_seed_messages",
    "get_workspace_manager",
    "is_persisted_event",
    "normalize_event_type_name",
    "subagent_run_id_of",
    "parse_stored_event",
    "reconstruct_agui_events_from_messages",
    "reset_external_repo_manager",
    "reset_workspace_manager",
    "resolve_checkpoint_messages",
    "sanitize_dangling_stream_events",
    "serialize_event_for_storage",
    "strip_seed_prefix",
    "sweep_temp_files",
    "sweep_workspace_stale_locks",
]
