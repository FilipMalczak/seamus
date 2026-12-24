"""Portable single-archive Session Export and Import.

Exports a complete session (metadata, attempts, threads, events, daemon calls,
comments, usage, external-repo checkpoints, LangGraph checkpoints, un-resolved
config, referenced credentials, and the session's workspace Git repository) into
a checksum-verified ``.tar.gz`` archive, and imports it back under a chosen
target agent.
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import io
import json
import logging
import shutil
import tarfile
import tempfile
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from uuid import UUID, uuid4

from pydantic import BaseModel, Field, TypeAdapter

from seamus.config.models import AgentConfig
from seamus.credentials.models import Credential, collect_credential_ids_from_config
from seamus.credentials.store import CredentialStore, get_credential_store
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    EntityMetadata,
    Session,
    SessionBranchProvenance,
    SessionStatus,
    Thread,
    ThreadComment,
    TodoItem,
)
from seamus.export.transcript import (
    BranchMarker,
    TranscriptContext,
    TranscriptOptions,
    build_session_timeline,
    render_transcript,
)
from seamus.git import get_git_client
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.events import serialize_event_for_storage
from seamus.persistence.external_repo import calculate_mount_paths, get_external_repo_manager
from seamus.persistence.workspace import (
    GitWorkspaceManager,
    get_workspace_manager,
    parse_stored_event,
)

logger = logging.getLogger(__name__)

ARCHIVE_FORMAT_VERSION = 1
ARCHIVE_EXTENSION = ".seamus.tar.gz"

_CREDENTIAL_ADAPTER: TypeAdapter[Credential] = TypeAdapter(Credential)


class SessionArchiveError(RuntimeError):
    """Raised when exporting, validating, or importing a session archive fails."""


class SessionArchiveManifest(BaseModel):
    """Top-level manifest describing a portable session archive."""

    format_version: int = ARCHIVE_FORMAT_VERSION
    created_at: str
    source_agent_id: str
    source_agent_name: str | None = None
    source_session_id: str
    source_session_name: str | None = None
    archived: bool = False
    has_workspace_bundle: bool = False
    has_uncommitted_overlay: bool = False
    counts: dict[str, int] = Field(default_factory=dict)
    entries: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class SessionImportResult:
    """Outcome of importing a session archive into a target agent."""

    session: Session
    uuid_remapped: bool
    credentials_created: list[str]
    credentials_reused: list[str]
    warnings: list[str]


def _sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _json_default(obj: Any) -> Any:
    if isinstance(obj, UUID):
        return str(obj)
    if isinstance(obj, datetime):
        return obj.isoformat()
    if isinstance(obj, Decimal):
        return str(obj)
    raise TypeError(f"Object of type {type(obj).__name__} is not JSON serializable")


def _dump_json_bytes(payload: Any) -> bytes:
    return json.dumps(payload, indent=2, sort_keys=True, default=_json_default).encode("utf-8")


def _encode_bytes(data: bytes | None) -> str | None:
    if data is None:
        return None
    return base64.b64encode(data).decode("ascii")


def _decode_bytes(data: str | None) -> bytes | None:
    if data is None:
        return None
    return base64.b64decode(data.encode("ascii"))


def _parse_dt(value: Any) -> datetime:
    if isinstance(value, datetime):
        return value if value.tzinfo is not None else value.replace(tzinfo=UTC)
    if isinstance(value, str):
        parsed = datetime.fromisoformat(value)
        return parsed if parsed.tzinfo is not None else parsed.replace(tzinfo=UTC)
    return datetime.now(UTC)


def _archive_filename(session: Session) -> str:
    raw = (session.custom_name or session.daemon_name or str(session.id)).strip()
    safe = "".join(ch if ch.isalnum() or ch in ("-", "_", ".") else "-" for ch in raw).strip("-")
    if not safe:
        safe = str(session.id)
    return f"session-{safe}{ARCHIVE_EXTENSION}"


def _collect_session_credentials(
    session: Session,
    attempts: Sequence[Attempt],
    cred_store: CredentialStore,
) -> list[dict[str, Any]]:
    """Collect all Credential definitions referenced by the session or its attempts.

    Never resolves ``$secret`` leaves to secret values.
    """
    cred_ids: list[str] = []
    seen: set[str] = set()

    for cid in collect_credential_ids_from_config(session.config):
        if cid not in seen:
            seen.add(cid)
            cred_ids.append(cid)
    for att in attempts:
        for cid in collect_credential_ids_from_config(att.config):
            if cid not in seen:
                seen.add(cid)
                cred_ids.append(cid)

    exported: list[dict[str, Any]] = []
    for cid in cred_ids:
        cred = cred_store.get(cid)
        if cred is not None:
            exported.append(cred.model_dump(mode="json", by_alias=True))
            continue
        # Fallback to any snapshot captured on an attempt
        for att in reversed(list(attempts)):
            snap = getattr(att, "credentials_snapshot", None)
            if isinstance(snap, dict) and cid in snap:
                exported.append(snap[cid])
                break
    return exported


def _collect_uncommitted_workspace_overlay(
    session_dir: Path,
    *,
    has_bundle: bool,
) -> bytes | None:
    """Pack uncommitted workspace files (data/, artifacts/) into a tar.gz bytes buffer."""
    if not session_dir.exists():
        return None

    rel_paths: list[Path] = []
    if has_bundle and (session_dir / ".git").exists():
        git = get_git_client()
        status_res = git.run(
            session_dir,
            ["status", "--porcelain", "-uall", "--", "data", "artifacts"],
            check=False,
        )
        if status_res.returncode == 0 and status_res.stdout.strip():
            for line in status_res.stdout.splitlines():
                if len(line) < 4:
                    continue
                code = line[:2]
                if "D" in code:
                    continue
                raw_path = line[3:].strip()
                if " -> " in raw_path:
                    raw_path = raw_path.split(" -> ", 1)[1]
                raw_path = raw_path.strip('"')
                candidate = session_dir / raw_path
                if candidate.exists() and candidate.is_file():
                    rel_paths.append(Path(raw_path))
    else:
        for sub in ("data", "artifacts"):
            sub_dir = session_dir / sub
            if sub_dir.exists():
                for p in sorted(sub_dir.rglob("*")):
                    if p.is_file():
                        rel_paths.append(p.relative_to(session_dir))

    if not rel_paths:
        return None

    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz", compresslevel=1) as tf:
        for rel in rel_paths:
            tf.add(session_dir / rel, arcname=rel.as_posix())
    return buf.getvalue()


def _serialize_session_meta(session: Session) -> dict[str, Any]:
    return {
        "id": str(session.id),
        "agent_id": str(session.agent_id),
        "custom_name": session.custom_name,
        "daemon_name": session.daemon_name,
        "created_at": session.created_at.isoformat(),
        "last_touched_at": session.last_touched_at.isoformat(),
        "status": session.status.value,
        "paused": session.paused,
        "pinned": session.pinned,
        "position": session.position,
        "provenance": session.provenance.model_dump(mode="json") if session.provenance else None,
        "lineage": [p.model_dump(mode="json") for p in session.lineage],
        "past_ids": [str(pid) for pid in session.past_ids],
        "head_attempt_id": str(session.head_attempt_id) if session.head_attempt_id else None,
        "metadata": session.metadata.model_dump(mode="json"),
    }


def _serialize_attempt(attempt: Attempt) -> dict[str, Any]:
    return {
        "id": str(attempt.id),
        "session_id": str(attempt.session_id),
        "index": attempt.index,
        "parent_attempt_id": str(attempt.parent_attempt_id) if attempt.parent_attempt_id else None,
        "created_at": attempt.created_at.isoformat(),
        "last_touched_at": attempt.last_touched_at.isoformat(),
        "status": attempt.status.value,
        "trigger": attempt.trigger.value,
        "trigger_reason": attempt.trigger_reason,
        "failure_reason": attempt.failure_reason,
        "config": attempt.config.model_dump(mode="json"),
        "credentials_snapshot": getattr(attempt, "credentials_snapshot", None),
        "active_plan_id": attempt.active_plan_id,
        "secret_versions": dict(attempt.secret_versions or {}),
        "provenance": attempt.provenance.model_dump(mode="json") if attempt.provenance else None,
    }


def _serialize_thread(thread: Thread, attempt_id: UUID) -> dict[str, Any]:
    return {
        "id": str(thread.id),
        "attempt_id": str(attempt_id),
        "parent_thread_id": str(thread.parent_thread_id) if thread.parent_thread_id else None,
        "parent_event_cutoff": thread.parent_event_cutoff,
        "base_commit_sha": thread.base_commit_sha,
        "custom_name": thread.custom_name,
        "daemon_name": thread.daemon_name,
        "mode": thread.mode,
        "phase": thread.phase,
        "status": thread.status.value,
        "is_open": thread.is_open,
        "exchange_count": thread.exchange_count,
        "active_skills": list(thread.active_skills),
        "todos": [td.model_dump(mode="json") for td in thread.todos],
        "pending_wait": thread.pending_wait,
        "metadata": thread.metadata.model_dump(mode="json"),
        "created_at": thread.created_at.isoformat(),
        "last_touched_at": thread.last_touched_at.isoformat(),
    }


async def export_session_archive_bytes(
    *,
    agent: Agent,
    session: Session,
    sql_repo: SqlPersistenceRepository,
    ws_mgr: GitWorkspaceManager | None = None,
    cred_store: CredentialStore | None = None,
    session_dir_override: Path | None = None,
    archived: bool = False,
) -> tuple[bytes, str]:
    """Export ``session`` into an in-memory ``.tar.gz`` archive and suggested filename."""
    ws = ws_mgr or get_workspace_manager()
    creds = cred_store or get_credential_store()

    attempts = session.ordered_attempts()
    all_threads: list[tuple[UUID, Thread]] = []
    for att in attempts:
        for th in sorted(att.threads.values(), key=lambda t: (t.created_at, str(t.id))):
            all_threads.append((att.id, th))

    thread_ids = [th.id for _, th in all_threads]
    sql_data = await sql_repo.export_session_sql_data(session.id, thread_ids)

    # Merge any in-memory events on hot threads that haven't been flushed yet
    events_by_thread: dict[str, list[dict[str, Any]]] = {}
    for er in sql_data["thread_events"]:
        tid_str = str(er["thread_id"])
        events_by_thread.setdefault(tid_str, []).append(
            {
                "thread_id": tid_str,
                "seq": int(er["seq"]),
                "event_type": str(er["event_type"]),
                "payload_json": er["payload_json"],
                "git_commit_sha": er.get("git_commit_sha"),
                "checkpoint_id": er.get("checkpoint_id"),
                "created_at": _parse_dt(er["created_at"]).isoformat(),
            }
        )
    for _, th in all_threads:
        tid_str = str(th.id)
        if th.events_loaded and len(th.events) > len(events_by_thread.get(tid_str, [])):
            existing_seqs = {e["seq"] for e in events_by_thread.get(tid_str, [])}
            bucket = events_by_thread.setdefault(tid_str, [])
            for idx, ev in enumerate(th.events):
                if idx not in existing_seqs:
                    ev_type, payload = serialize_event_for_storage(ev)
                    bucket.append(
                        {
                            "thread_id": tid_str,
                            "seq": idx,
                            "event_type": ev_type,
                            "payload_json": payload,
                            "git_commit_sha": None,
                            "checkpoint_id": None,
                            "created_at": th.last_touched_at.isoformat(),
                        }
                    )
            bucket.sort(key=lambda item: item["seq"])

    flat_events = [
        item for tid_str in sorted(events_by_thread) for item in events_by_thread[tid_str]
    ]

    comments_out = [
        {
            "id": str(c["id"]),
            "thread_id": str(c["thread_id"]),
            "text": c["text"],
            "anchor_seq": int(c["anchor_seq"]),
            "sort_order": int(c["sort_order"]),
            "created_at": _parse_dt(c["created_at"]).isoformat(),
            "updated_at": _parse_dt(c["updated_at"]).isoformat(),
        }
        for c in sql_data["thread_comments"]
    ]

    ext_checkpoints_out = [
        {
            "thread_id": str(r["thread_id"]),
            "checkpoint_id": str(r["checkpoint_id"]),
            "manifest_json": r["manifest_json"],
            "created_at": _parse_dt(r["created_at"]).isoformat(),
        }
        for r in sql_data["thread_external_checkpoints"]
    ]
    mounted_prs_out = [
        {
            "session_id": str(r["session_id"]),
            "repo_id": str(r["repo_id"]),
            "forge_id": str(r["forge_id"]),
            "pr_number": int(r["pr_number"]),
            "pr_url": str(r["pr_url"]),
            "title": str(r["title"]),
            "body": str(r["body"]),
            "head_branch": str(r["head_branch"]),
            "base_branch": str(r["base_branch"]),
            "state": str(r["state"]),
            "gitea_pr_number": (
                int(r["gitea_pr_number"]) if r.get("gitea_pr_number") is not None else None
            ),
            "gitea_pr_url": r.get("gitea_pr_url"),
            "created_at": _parse_dt(r["created_at"]).isoformat(),
            "updated_at": _parse_dt(r["updated_at"]).isoformat(),
        }
        for r in sql_data["mounted_repo_prs"]
    ]

    usage_out = [
        {
            "agent_id": str(u["agent_id"]),
            "session_id": str(u["session_id"]),
            "attempt_id": str(u["attempt_id"]) if u.get("attempt_id") else None,
            "thread_id": str(u["thread_id"]) if u.get("thread_id") else None,
            "role": str(u["role"]),
            "daemon_kind": u.get("daemon_kind"),
            "model": str(u["model"]),
            "provider_format": str(u["provider_format"]),
            "input_tokens": int(u["input_tokens"] or 0),
            "output_tokens": int(u["output_tokens"] or 0),
            "cached_input_tokens": int(u["cached_input_tokens"] or 0),
            "reasoning_tokens": int(u["reasoning_tokens"] or 0),
            "cost_usd": str(u["cost_usd"]) if u.get("cost_usd") is not None else None,
            "cost_source": str(u["cost_source"]),
            "usage_source": str(u["usage_source"]),
            "provider_generation_id": u.get("provider_generation_id"),
            "created_at": _parse_dt(u["created_at"]).isoformat(),
        }
        for u in sql_data["llm_usage"]
    ]

    checkpoints_out = {
        "lg_checkpoints": [
            {
                "thread_id": str(r["thread_id"]),
                "checkpoint_ns": str(r["checkpoint_ns"]),
                "checkpoint_id": str(r["checkpoint_id"]),
                "parent_checkpoint_id": r.get("parent_checkpoint_id"),
                "checkpoint_type": str(r["checkpoint_type"]),
                "checkpoint_blob": _encode_bytes(r["checkpoint_blob"]),
                "metadata_type": str(r["metadata_type"]),
                "metadata_blob": _encode_bytes(r["metadata_blob"]),
                "git_commit_sha": r.get("git_commit_sha"),
                "created_at": _parse_dt(r["created_at"]).isoformat(),
            }
            for r in sql_data["lg_checkpoints"]
        ],
        "lg_checkpoint_writes": [
            {
                "thread_id": str(r["thread_id"]),
                "checkpoint_ns": str(r["checkpoint_ns"]),
                "checkpoint_id": str(r["checkpoint_id"]),
                "task_id": str(r["task_id"]),
                "idx": int(r["idx"]),
                "channel": str(r["channel"]),
                "val_type": str(r["val_type"]),
                "val_blob": _encode_bytes(r["val_blob"]),
                "task_path": str(r.get("task_path") or ""),
            }
            for r in sql_data["lg_checkpoint_writes"]
        ],
        "lg_checkpoint_blobs": [
            {
                "thread_id": str(r["thread_id"]),
                "checkpoint_ns": str(r["checkpoint_ns"]),
                "channel": str(r["channel"]),
                "version": str(r["version"]),
                "blob_type": str(r["blob_type"]),
                "blob_hash": r.get("blob_hash"),
                "blob_data": _encode_bytes(r.get("blob_data")),
            }
            for r in sql_data["lg_checkpoint_blobs"]
        ],
        "lg_blob_data": [
            {
                "blob_hash": str(r["blob_hash"]),
                "blob_type": str(r["blob_type"]),
                "blob_data": _encode_bytes(r["blob_data"]),
            }
            for r in sql_data["lg_blob_data"]
        ],
    }

    credentials_out = _collect_session_credentials(session, attempts, creds)

    # Workspace Git repository bundle + uncommitted overlay (never external /projects/*)
    session_dir = session_dir_override or ws.get_session_workspace_path(agent.id, session.id)
    bundle_bytes: bytes | None = None
    if (session_dir / ".git").exists():
        with tempfile.TemporaryDirectory(prefix="seamus-export-") as tmpdir:
            bundle_path = Path(tmpdir) / "workspace.bundle"
            git = get_git_client()
            has_head = git.rev_parse(session_dir, "HEAD") is not None
            if has_head:
                res = git.run(
                    session_dir,
                    ["bundle", "create", str(bundle_path), "--all"],
                    check=False,
                )
                if res.returncode == 0 and bundle_path.exists():
                    bundle_bytes = bundle_path.read_bytes()

    overlay_bytes = _collect_uncommitted_workspace_overlay(
        session_dir, has_bundle=bundle_bytes is not None
    )

    members: dict[str, bytes] = {
        "session.json": _dump_json_bytes(_serialize_session_meta(session)),
        "attempts.json": _dump_json_bytes([_serialize_attempt(a) for a in attempts]),
        "threads.json": _dump_json_bytes([_serialize_thread(th, aid) for aid, th in all_threads]),
        "events.json": _dump_json_bytes({"events": flat_events, "comments": comments_out}),
        "external_checkpoints.json": _dump_json_bytes(
            {
                "thread_external_checkpoints": ext_checkpoints_out,
                "mounted_repo_prs": mounted_prs_out,
            }
        ),
        "usage.json": _dump_json_bytes(usage_out),
        "checkpoints.json": _dump_json_bytes(checkpoints_out),
        "credentials.json": _dump_json_bytes(credentials_out),
    }
    if bundle_bytes is not None:
        members["workspace.bundle"] = bundle_bytes
    if overlay_bytes is not None:
        members["workspace_uncommitted.tar.gz"] = overlay_bytes

    manifest = SessionArchiveManifest(
        created_at=datetime.now(UTC).isoformat(),
        source_agent_id=str(agent.id),
        source_agent_name=agent.custom_name or agent.generated_name,
        source_session_id=str(session.id),
        source_session_name=session.custom_name or session.daemon_name,
        archived=archived,
        has_workspace_bundle=bundle_bytes is not None,
        has_uncommitted_overlay=overlay_bytes is not None,
        counts={
            "attempts": len(attempts),
            "threads": len(all_threads),
            "events": len(flat_events),
            "comments": len(comments_out),
            "external_checkpoints": len(ext_checkpoints_out),
            "usage_records": len(usage_out),
            "lg_checkpoints": len(checkpoints_out["lg_checkpoints"]),
            "credentials": len(credentials_out),
        },
        entries={name: _sha256_bytes(data) for name, data in sorted(members.items())},
    )
    members["manifest.json"] = _dump_json_bytes(manifest.model_dump(mode="json"))

    out_buf = io.BytesIO()
    with tarfile.open(fileobj=out_buf, mode="w:gz", compresslevel=1) as tf:
        for name in sorted(members):
            data = members[name]
            info = tarfile.TarInfo(name=name)
            info.size = len(data)
            info.mtime = int(datetime.now(UTC).timestamp())
            tf.addfile(info, io.BytesIO(data))

    return out_buf.getvalue(), _archive_filename(session)


def _unpack_and_verify_archive(
    archive_bytes: bytes,
) -> tuple[SessionArchiveManifest, dict[str, bytes]]:
    """Unpack a ``.tar.gz`` session archive in memory and verify SHA-256 checksums."""
    members: dict[str, bytes] = {}
    try:
        with tarfile.open(fileobj=io.BytesIO(archive_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    raise SessionArchiveError(f"Unsafe archive member path: {member.name}")
                extracted = tf.extractfile(member)
                if extracted is None:
                    raise SessionArchiveError(f"Failed to read archive member: {member.name}")
                members[member.name] = extracted.read()
    except tarfile.TarError as exc:
        raise SessionArchiveError(f"Invalid or corrupted session archive: {exc}") from exc

    if "manifest.json" not in members:
        raise SessionArchiveError("Archive is missing manifest.json")

    try:
        manifest = SessionArchiveManifest.model_validate(json.loads(members["manifest.json"]))
    except Exception as exc:
        raise SessionArchiveError(f"Invalid manifest.json: {exc}") from exc

    if manifest.format_version != ARCHIVE_FORMAT_VERSION:
        raise SessionArchiveError(f"Unsupported archive format version: {manifest.format_version}")

    for name, expected_hash in manifest.entries.items():
        if name not in members:
            raise SessionArchiveError(f"Archive is missing expected member: {name}")
        actual_hash = _sha256_bytes(members[name])
        if actual_hash != expected_hash:
            raise SessionArchiveError(
                f"Checksum mismatch for '{name}': expected {expected_hash}, got {actual_hash}"
            )

    return manifest, members


def _reconstruct_domain_from_members(
    members: dict[str, bytes],
) -> tuple[
    Session,
    dict[UUID, list[dict[str, Any]]],
    dict[UUID, list[ThreadComment]],
    list[dict[str, Any]],
]:
    """Reconstruct Session, events-by-thread, comments-by-thread, and usage from archive members."""
    sess_meta = json.loads(members["session.json"])
    attempts_raw = json.loads(members["attempts.json"])
    threads_raw = json.loads(members["threads.json"])
    events_payload = json.loads(members["events.json"])
    usage_raw = json.loads(members["usage.json"])

    threads_by_attempt: dict[UUID, dict[UUID, Thread]] = {}
    events_by_thread: dict[UUID, list[Any]] = {}
    raw_events_by_thread: dict[UUID, list[dict[str, Any]]] = {}
    for ev in events_payload.get("events", []):
        tid = UUID(str(ev["thread_id"]))
        raw_events_by_thread.setdefault(tid, []).append(ev)
        events_by_thread.setdefault(tid, []).append(parse_stored_event(ev["payload_json"]))

    comments_by_thread: dict[UUID, list[ThreadComment]] = {}
    for c in events_payload.get("comments", []):
        tid = UUID(str(c["thread_id"]))
        comments_by_thread.setdefault(tid, []).append(
            ThreadComment(
                id=UUID(str(c["id"])),
                thread_id=tid,
                text=c["text"],
                anchor_seq=int(c["anchor_seq"]),
                sort_order=int(c["sort_order"]),
                created_at=_parse_dt(c["created_at"]),
                updated_at=_parse_dt(c["updated_at"]),
            )
        )

    for th_raw in threads_raw:
        tid = UUID(str(th_raw["id"]))
        aid = UUID(str(th_raw["attempt_id"]))
        th_events = events_by_thread.get(tid, [])
        th_comments = comments_by_thread.get(tid, [])
        thread = Thread(
            id=tid,
            custom_name=th_raw.get("custom_name"),
            daemon_name=th_raw.get("daemon_name"),
            mode=th_raw["mode"],
            phase=th_raw.get("phase"),
            status=AgentStatus(th_raw["status"]),
            is_open=bool(th_raw.get("is_open", False)),
            exchange_count=int(th_raw.get("exchange_count") or 0),
            active_skills=list(th_raw.get("active_skills") or []),
            todos=[TodoItem.model_validate(td) for td in (th_raw.get("todos") or [])],
            events=th_events,
            parent_thread_id=(
                UUID(str(th_raw["parent_thread_id"])) if th_raw.get("parent_thread_id") else None
            ),
            parent_event_cutoff=th_raw.get("parent_event_cutoff"),
            base_commit_sha=th_raw.get("base_commit_sha"),
            persisted_event_count=len(th_events),
            events_loaded=True,
            comments=th_comments,
            comments_loaded=True,
            pending_wait=th_raw.get("pending_wait"),
            metadata=EntityMetadata.model_validate(th_raw.get("metadata") or {}),
            created_at=_parse_dt(th_raw["created_at"]),
            last_touched_at=_parse_dt(th_raw["last_touched_at"]),
        )
        threads_by_attempt.setdefault(aid, {})[tid] = thread

    attempts_map: dict[UUID, Attempt] = {}
    for att_raw in attempts_raw:
        aid = UUID(str(att_raw["id"]))
        att_prov = att_raw.get("provenance")
        att = Attempt(
            id=aid,
            session_id=UUID(str(att_raw["session_id"])),
            index=int(att_raw["index"]),
            parent_attempt_id=(
                UUID(str(att_raw["parent_attempt_id"]))
                if att_raw.get("parent_attempt_id")
                else None
            ),
            created_at=_parse_dt(att_raw["created_at"]),
            last_touched_at=_parse_dt(att_raw["last_touched_at"]),
            status=AttemptStatus(att_raw["status"]),
            trigger=AttemptTrigger(att_raw["trigger"]),
            trigger_reason=att_raw.get("trigger_reason"),
            failure_reason=att_raw.get("failure_reason"),
            config=AgentConfig.model_validate(att_raw["config"]),
            active_plan_id=att_raw.get("active_plan_id"),
            secret_versions={
                str(k): int(v) for k, v in (att_raw.get("secret_versions") or {}).items()
            },
            provenance=att_prov,
            threads=threads_by_attempt.get(aid, {}),
        )
        if att_raw.get("credentials_snapshot") is not None:
            att.credentials_snapshot = att_raw["credentials_snapshot"]  # type: ignore[attr-defined]
        attempts_map[aid] = att

    session = Session(
        id=UUID(str(sess_meta["id"])),
        agent_id=UUID(str(sess_meta["agent_id"])),
        custom_name=sess_meta.get("custom_name"),
        daemon_name=sess_meta.get("daemon_name"),
        created_at=_parse_dt(sess_meta["created_at"]),
        last_touched_at=_parse_dt(sess_meta["last_touched_at"]),
        status=SessionStatus(sess_meta["status"]),
        paused=bool(sess_meta.get("paused", False)),
        pinned=bool(sess_meta.get("pinned", False)),
        position=int(sess_meta.get("position") or 0),
        provenance=(
            SessionBranchProvenance.model_validate(sess_meta["provenance"])
            if sess_meta.get("provenance")
            else None
        ),
        lineage=[
            SessionBranchProvenance.model_validate(p) for p in (sess_meta.get("lineage") or [])
        ],
        past_ids=[UUID(str(pid)) for pid in (sess_meta.get("past_ids") or [])],
        attempts=attempts_map,
        head_attempt_id=(
            UUID(str(sess_meta["head_attempt_id"])) if sess_meta.get("head_attempt_id") else None
        ),
        metadata=EntityMetadata.model_validate(sess_meta.get("metadata") or {}),
    )
    return session, raw_events_by_thread, comments_by_thread, usage_raw


def render_transcript_from_archive(
    archive_bytes: bytes,
    options: TranscriptOptions | None = None,
) -> str:
    """Derive a PR-pasteable Markdown transcript directly from an exported session archive."""
    manifest, members = _unpack_and_verify_archive(archive_bytes)
    session, _, _, usage_raw = _reconstruct_domain_from_members(members)
    opts = options or TranscriptOptions()

    total_in = sum(int(u.get("input_tokens") or 0) for u in usage_raw)
    total_out = sum(int(u.get("output_tokens") or 0) for u in usage_raw)
    total_cost = sum(
        Decimal(str(u["cost_usd"])) for u in usage_raw if u.get("cost_usd") is not None
    )
    usage_dict: dict[str, Any] | None = None
    if usage_raw:
        usage_dict = {
            "total_calls": len(usage_raw),
            "total_input_tokens": total_in,
            "total_output_tokens": total_out,
            "total_cost_usd": float(total_cost),
            "formatted_cost": f"${total_cost:.4f}",
        }

    branches: list[BranchMarker] = []
    if session.provenance and session.provenance.parent_message_id:
        branches.append(
            BranchMarker(
                anchor_bubble_id=session.provenance.parent_message_id,
                parent_session_name=session.provenance.parent_session_name,
                position=session.provenance.branch_position,
            )
        )

    timeline = build_session_timeline(session)
    ctx = TranscriptContext(
        agent_name=manifest.source_agent_name,
        session_name=session.custom_name or session.daemon_name,
        session_id=str(session.id),
        attempt_index=session.head_attempt.index,
        attempt_count=len(session.attempts),
        attempt_status=session.head_attempt.status.value,
        thread_count=len(session.resolve_attempt_threads()),
        model_name=session.config.model_name,
        provider_format=session.config.inference.format.value,
        created_at=session.created_at.strftime("%Y-%m-%d %H:%M UTC"),
        last_touched_at=session.last_touched_at.strftime("%Y-%m-%d %H:%M UTC"),
        usage=usage_dict,
        branches=tuple(branches),
    )
    return render_transcript(timeline, opts, ctx)


def _unique_imported_session_name(candidate: str | None, existing_names: set[str]) -> str | None:
    if not candidate:
        return candidate
    if candidate not in existing_names:
        return candidate
    suffix = 2
    while f"{candidate}-{suffix}" in existing_names:
        suffix += 1
    return f"{candidate}-{suffix}"


def _remap_event_payload(
    payload: dict[str, Any],
    attempt_id_map: dict[UUID, UUID],
    thread_id_map: dict[UUID, UUID],
) -> dict[str, Any]:
    if not payload:
        return payload
    out = dict(payload)
    meta = out.get("metadata")
    if isinstance(meta, dict):
        new_meta = dict(meta)
        for key in ("fromAttemptId", "toAttemptId"):
            raw = new_meta.get(key)
            if raw:
                try:
                    uid = UUID(str(raw))
                    if uid in attempt_id_map:
                        new_meta[key] = str(attempt_id_map[uid])
                except ValueError:
                    pass
        for key in ("fromThreadId", "toThreadId"):
            raw = new_meta.get(key)
            if raw:
                try:
                    uid = UUID(str(raw))
                    if uid in thread_id_map:
                        new_meta[key] = str(thread_id_map[uid])
                except ValueError:
                    pass
        out["metadata"] = new_meta
    return out


def _restore_workspace_from_archive(
    *,
    ws_mgr: GitWorkspaceManager,
    target_agent: Agent,
    session_id: UUID,
    bundle_bytes: bytes | None,
    overlay_bytes: bytes | None,
    attempt_id_map: dict[UUID, UUID],
) -> Path:
    """Recreate the session's local Git workspace and push it to Gitea if enabled."""
    session_dir = ws_mgr.get_session_workspace_path(target_agent.id, session_id)
    if session_dir.exists():
        shutil.rmtree(session_dir)
    session_dir.parent.mkdir(parents=True, exist_ok=True)

    git = get_git_client()
    has_commits = False
    if bundle_bytes is not None:
        with tempfile.TemporaryDirectory(prefix="seamus-import-bundle-") as tmpdir:
            bundle_path = Path(tmpdir) / "workspace.bundle"
            bundle_path.write_bytes(bundle_bytes)
            git.run(session_dir.parent, ["clone", str(bundle_path), session_dir.name])
            has_commits = git.rev_parse(session_dir, "HEAD") is not None

            # Remap refs/seamus/attempts/{old_id}/tip when attempt IDs were remapped
            for old_aid, new_aid in attempt_id_map.items():
                if old_aid == new_aid:
                    continue
                old_ref = f"refs/seamus/attempts/{old_aid}/tip"
                sha = git.rev_parse(session_dir, old_ref)
                if sha:
                    git.run(
                        session_dir,
                        ["update-ref", f"refs/seamus/attempts/{new_aid}/tip", sha],
                        check=False,
                    )
                    git.run(session_dir, ["update-ref", "-d", old_ref], check=False)
    else:
        session_dir.mkdir(parents=True, exist_ok=True)
        git.init(session_dir, initial_branch="main")

    (session_dir / "data").mkdir(parents=True, exist_ok=True)
    (session_dir / "data" / "skills").mkdir(parents=True, exist_ok=True)
    (session_dir / "data" / ".skills").mkdir(parents=True, exist_ok=True)
    (session_dir / "artifacts").mkdir(parents=True, exist_ok=True)

    if overlay_bytes is not None:
        with tarfile.open(fileobj=io.BytesIO(overlay_bytes), mode="r:gz") as tf:
            for member in tf.getmembers():
                if not member.isfile():
                    continue
                if member.name.startswith("/") or ".." in Path(member.name).parts:
                    raise SessionArchiveError(f"Unsafe overlay path: {member.name}")
                dest = session_dir / member.name
                dest.parent.mkdir(parents=True, exist_ok=True)
                extracted = tf.extractfile(member)
                if extracted is not None:
                    dest.write_bytes(extracted.read())

    if ws_mgr.settings.enabled:
        ws_mgr.initialize_agent_repo(target_agent)
        org_name = ws_mgr.get_agent_org_name(target_agent.id)
        repo_name = ws_mgr.get_session_repo_name(session_id)
        ws_mgr.client.get_or_create_repo(repo_name, owner=org_name)
        auth_url = ws_mgr.client.get_authenticated_clone_url(repo_name, owner=org_name)
        remotes = git.list_remotes(session_dir)
        if "origin" in remotes:
            git.remote_set_url(session_dir, "origin", auth_url)
        else:
            git.remote_add(session_dir, "origin", auth_url)
        if has_commits:
            git.run(session_dir, ["push", "--all", "--force", "origin"], check=False)
            git.run(
                session_dir,
                ["push", "--force", "origin", "refs/seamus/*:refs/seamus/*"],
                check=False,
            )

    return session_dir


async def import_session_archive(
    *,
    archive_bytes: bytes,
    target_agent: Agent,
    sql_repo: SqlPersistenceRepository,
    ws_mgr: GitWorkspaceManager | None = None,
    cred_store: CredentialStore | None = None,
) -> SessionImportResult:
    """Import a session archive under ``target_agent`` and recreate its exact state."""
    ws = ws_mgr or get_workspace_manager()
    creds = cred_store or get_credential_store()

    manifest, members = _unpack_and_verify_archive(archive_bytes)
    orig_session, raw_events_by_thread, _, usage_raw = _reconstruct_domain_from_members(members)

    orig_attempts = orig_session.ordered_attempts()
    orig_attempt_ids = [a.id for a in orig_attempts]
    orig_thread_ids = [
        th.id
        for a in orig_attempts
        for th in sorted(a.threads.values(), key=lambda t: (t.created_at, str(t.id)))
    ]

    collision = await sql_repo.session_exists_sql(orig_session.id)
    if not collision:
        collision = await sql_repo.any_attempt_or_thread_exists_sql(
            orig_attempt_ids, orig_thread_ids
        )
    if not collision and ws.settings.enabled:
        org_name = ws.get_agent_org_name(target_agent.id)
        repo_name = ws.get_session_repo_name(orig_session.id)
        if ws.client.get_repo(repo_name, owner=org_name) is not None:
            collision = True

    if collision:
        new_session_id = uuid4()
        attempt_id_map = {aid: uuid4() for aid in orig_attempt_ids}
        thread_id_map = {tid: uuid4() for tid in orig_thread_ids}
        past_ids = list(orig_session.past_ids)
        if not past_ids or past_ids[-1] != orig_session.id:
            past_ids.append(orig_session.id)
    else:
        new_session_id = orig_session.id
        attempt_id_map = {aid: aid for aid in orig_attempt_ids}
        thread_id_map = {tid: tid for tid in orig_thread_ids}
        past_ids = list(orig_session.past_ids)

    # Import missing credentials; preserve existing ones on target
    creds_created: list[str] = []
    creds_reused: list[str] = []
    credentials_raw = json.loads(members["credentials.json"])
    for c_dict in credentials_raw:
        cred = _CREDENTIAL_ADAPTER.validate_python(c_dict)
        if creds.get(cred.id) is None:
            creds.create(cred)
            creds_created.append(cred.id)
        else:
            creds_reused.append(cred.id)

    # Rebuild Attempts and Threads with remapped IDs & safe non-running open-thread status
    new_attempts: dict[UUID, Attempt] = {}
    attempt_rows: list[dict[str, Any]] = []
    thread_rows: list[dict[str, Any]] = []
    event_rows: list[dict[str, Any]] = []
    comment_rows: list[dict[str, Any]] = []

    was_mid_turn = False
    for att in orig_attempts:
        new_aid = attempt_id_map[att.id]
        new_parent_aid = (
            attempt_id_map.get(att.parent_attempt_id, att.parent_attempt_id)
            if att.parent_attempt_id
            else None
        )
        new_prov = att.provenance
        if new_prov is not None:
            new_prov = new_prov.model_copy(
                update={
                    "parent_attempt_id": (
                        attempt_id_map.get(new_prov.parent_attempt_id, new_prov.parent_attempt_id)
                        if new_prov.parent_attempt_id
                        else None
                    ),
                    "parent_thread_id": (
                        thread_id_map.get(new_prov.parent_thread_id, new_prov.parent_thread_id)
                        if new_prov.parent_thread_id
                        else None
                    ),
                }
            )

        new_threads: dict[UUID, Thread] = {}
        for th in sorted(att.threads.values(), key=lambda t: (t.created_at, str(t.id))):
            new_tid = thread_id_map[th.id]
            new_parent_tid = (
                thread_id_map.get(th.parent_thread_id, th.parent_thread_id)
                if th.parent_thread_id
                else None
            )
            th_status = th.status
            if th_status in (AgentStatus.AWAITING_LLM, AgentStatus.EXECUTING_TOOL):
                th_status = AgentStatus.AWAITING_USER
                was_mid_turn = True

            raw_evs = raw_events_by_thread.get(th.id, [])
            remapped_evs = []
            for ev in raw_evs:
                remapped_payload = _remap_event_payload(
                    ev["payload_json"], attempt_id_map, thread_id_map
                )
                remapped_evs.append(parse_stored_event(remapped_payload))
                event_rows.append(
                    {
                        "thread_id": new_tid,
                        "seq": int(ev["seq"]),
                        "event_type": str(ev["event_type"]),
                        "payload_json": remapped_payload,
                        "git_commit_sha": ev.get("git_commit_sha"),
                        "checkpoint_id": ev.get("checkpoint_id"),
                        "created_at": _parse_dt(ev["created_at"]),
                    }
                )

            remapped_comments: list[ThreadComment] = []
            for c in th.comments:
                new_cid = uuid4() if collision else c.id
                nc = ThreadComment(
                    id=new_cid,
                    thread_id=new_tid,
                    text=c.text,
                    anchor_seq=c.anchor_seq,
                    sort_order=c.sort_order,
                    created_at=c.created_at,
                    updated_at=c.updated_at,
                )
                remapped_comments.append(nc)
                comment_rows.append(
                    {
                        "id": new_cid,
                        "thread_id": new_tid,
                        "text": c.text,
                        "anchor_seq": c.anchor_seq,
                        "sort_order": c.sort_order,
                        "created_at": c.created_at,
                        "updated_at": c.updated_at,
                    }
                )

            new_th = Thread(
                id=new_tid,
                custom_name=th.custom_name,
                daemon_name=th.daemon_name,
                mode=th.mode,
                phase=th.phase,
                status=th_status,
                is_open=th.is_open,
                exchange_count=th.exchange_count,
                active_skills=list(th.active_skills),
                todos=list(th.todos),
                events=remapped_evs,
                parent_thread_id=new_parent_tid,
                parent_event_cutoff=th.parent_event_cutoff,
                base_commit_sha=th.base_commit_sha,
                persisted_event_count=len(remapped_evs),
                events_loaded=True,
                comments=remapped_comments,
                comments_loaded=True,
                pending_wait=th.pending_wait,
                metadata=th.metadata,
                created_at=th.created_at,
                last_touched_at=th.last_touched_at,
            )
            new_threads[new_tid] = new_th
            thread_rows.append(
                {
                    "thread_id": new_tid,
                    "session_id": new_session_id,
                    "attempt_id": new_aid,
                    "parent_thread_id": new_parent_tid,
                    "parent_event_cutoff": th.parent_event_cutoff,
                    "base_commit_sha": th.base_commit_sha,
                    "custom_name": th.custom_name,
                    "daemon_name": th.daemon_name,
                    "mode": th.mode,
                    "phase": th.phase,
                    "status": th_status.value,
                    "is_open": th.is_open,
                    "exchange_count": th.exchange_count,
                    "event_count": len(remapped_evs),
                    "active_skills_json": list(th.active_skills),
                    "todos_json": [td.model_dump(mode="json") for td in th.todos],
                    "pending_wait_json": th.pending_wait,
                    "metadata_json": th.metadata.model_dump(mode="json"),
                    "created_at": th.created_at,
                    "touched_at": th.last_touched_at,
                }
            )

        new_att = Attempt(
            id=new_aid,
            session_id=new_session_id,
            index=att.index,
            parent_attempt_id=new_parent_aid,
            created_at=att.created_at,
            last_touched_at=att.last_touched_at,
            status=att.status,
            trigger=att.trigger,
            trigger_reason=att.trigger_reason,
            failure_reason=att.failure_reason,
            config=att.config,
            active_plan_id=att.active_plan_id,
            secret_versions=dict(att.secret_versions),
            provenance=new_prov,
            threads=new_threads,
        )
        new_attempts[new_aid] = new_att
        attempt_rows.append(
            {
                "attempt_id": new_aid,
                "session_id": new_session_id,
                "index": att.index,
                "parent_attempt_id": new_parent_aid,
                "status": att.status.value,
                "trigger": att.trigger.value,
                "trigger_reason": att.trigger_reason,
                "failure_reason": att.failure_reason,
                "config_json": att.config.model_dump(mode="json"),
                "credentials_snapshot_json": getattr(att, "credentials_snapshot", None),
                "active_plan_id": att.active_plan_id,
                "secret_versions_json": dict(att.secret_versions),
                "provenance_json": new_prov.model_dump(mode="json") if new_prov else None,
                "tip_commit": None,
                "created_at": att.created_at,
                "touched_at": att.last_touched_at,
            }
        )

    existing_names = {
        s.custom_name for s in target_agent.sessions.values() if s.custom_name is not None
    }
    imported_custom_name = _unique_imported_session_name(orig_session.custom_name, existing_names)
    next_position = max((s.position for s in target_agent.sessions.values()), default=-1) + 1
    new_head_aid = attempt_id_map[orig_session.head_attempt.id]

    imported_session = Session(
        id=new_session_id,
        agent_id=target_agent.id,
        custom_name=imported_custom_name,
        daemon_name=orig_session.daemon_name,
        created_at=orig_session.created_at,
        last_touched_at=orig_session.last_touched_at,
        status=orig_session.status,
        paused=orig_session.paused or was_mid_turn,
        pinned=orig_session.pinned,
        position=next_position,
        provenance=orig_session.provenance,
        lineage=list(orig_session.lineage),
        past_ids=past_ids,
        attempts=new_attempts,
        head_attempt_id=new_head_aid,
        metadata=orig_session.metadata,
    )

    # Restore workspace repository + uncommitted overlay before SQL commit
    bundle_bytes = members.get("workspace.bundle")
    overlay_bytes = members.get("workspace_uncommitted.tar.gz")
    await asyncio.to_thread(
        _restore_workspace_from_archive,
        ws_mgr=ws,
        target_agent=target_agent,
        session_id=new_session_id,
        bundle_bytes=bundle_bytes,
        overlay_bytes=overlay_bytes,
        attempt_id_map=attempt_id_map,
    )

    # Prepare auxiliary SQL rows (external checkpoints, PRs, usage, LangGraph checkpoints)
    ext_payload = json.loads(members["external_checkpoints.json"])
    ext_checkpoint_rows = [
        {
            "thread_id": thread_id_map.get(UUID(str(r["thread_id"])), UUID(str(r["thread_id"]))),
            "checkpoint_id": str(r["checkpoint_id"]),
            "manifest_json": r["manifest_json"],
            "created_at": _parse_dt(r["created_at"]),
        }
        for r in ext_payload.get("thread_external_checkpoints", [])
    ]
    mounted_pr_rows = [
        {
            "session_id": new_session_id,
            "repo_id": str(r["repo_id"]),
            "forge_id": str(r["forge_id"]),
            "pr_number": int(r["pr_number"]),
            "pr_url": str(r["pr_url"]),
            "title": str(r["title"]),
            "body": str(r["body"]),
            "head_branch": str(r["head_branch"]),
            "base_branch": str(r["base_branch"]),
            "state": str(r["state"]),
            "gitea_pr_number": r.get("gitea_pr_number"),
            "gitea_pr_url": r.get("gitea_pr_url"),
            "created_at": _parse_dt(r["created_at"]),
            "updated_at": _parse_dt(r["updated_at"]),
        }
        for r in ext_payload.get("mounted_repo_prs", [])
    ]
    usage_rows = [
        {
            "agent_id": target_agent.id,
            "session_id": new_session_id,
            "attempt_id": (
                attempt_id_map.get(UUID(str(u["attempt_id"])), UUID(str(u["attempt_id"])))
                if u.get("attempt_id")
                else None
            ),
            "thread_id": (
                thread_id_map.get(UUID(str(u["thread_id"])), UUID(str(u["thread_id"])))
                if u.get("thread_id")
                else None
            ),
            "role": str(u["role"]),
            "daemon_kind": u.get("daemon_kind"),
            "model": str(u["model"]),
            "provider_format": str(u["provider_format"]),
            "input_tokens": int(u.get("input_tokens") or 0),
            "output_tokens": int(u.get("output_tokens") or 0),
            "cached_input_tokens": int(u.get("cached_input_tokens") or 0),
            "reasoning_tokens": int(u.get("reasoning_tokens") or 0),
            "cost_usd": Decimal(str(u["cost_usd"])) if u.get("cost_usd") is not None else None,
            "cost_source": str(u["cost_source"]),
            "usage_source": str(u["usage_source"]),
            "provider_generation_id": u.get("provider_generation_id"),
            "created_at": _parse_dt(u["created_at"]),
        }
        for u in usage_raw
    ]

    def _remap_lg_tid(raw_tid: str) -> str:
        try:
            uid = UUID(raw_tid)
        except ValueError:
            return raw_tid
        mapped = thread_id_map.get(uid, uid)
        return mapped.hex if "-" not in raw_tid else str(mapped)

    cp_payload = json.loads(members["checkpoints.json"])
    lg_blob_data_rows = [
        {
            "blob_hash": str(r["blob_hash"]),
            "blob_type": str(r["blob_type"]),
            "blob_data": _decode_bytes(r["blob_data"]) or b"",
        }
        for r in cp_payload.get("lg_blob_data", [])
    ]
    lg_checkpoint_rows = [
        {
            "thread_id": _remap_lg_tid(str(r["thread_id"])),
            "checkpoint_ns": str(r["checkpoint_ns"]),
            "checkpoint_id": str(r["checkpoint_id"]),
            "parent_checkpoint_id": r.get("parent_checkpoint_id"),
            "checkpoint_type": str(r["checkpoint_type"]),
            "checkpoint_blob": _decode_bytes(r["checkpoint_blob"]) or b"",
            "metadata_type": str(r["metadata_type"]),
            "metadata_blob": _decode_bytes(r["metadata_blob"]) or b"",
            "git_commit_sha": r.get("git_commit_sha"),
            "created_at": _parse_dt(r["created_at"]),
        }
        for r in cp_payload.get("lg_checkpoints", [])
    ]
    lg_checkpoint_write_rows = [
        {
            "thread_id": _remap_lg_tid(str(r["thread_id"])),
            "checkpoint_ns": str(r["checkpoint_ns"]),
            "checkpoint_id": str(r["checkpoint_id"]),
            "task_id": str(r["task_id"]),
            "idx": int(r["idx"]),
            "channel": str(r["channel"]),
            "val_type": str(r["val_type"]),
            "val_blob": _decode_bytes(r["val_blob"]) or b"",
            "task_path": str(r.get("task_path") or ""),
        }
        for r in cp_payload.get("lg_checkpoint_writes", [])
    ]
    lg_checkpoint_blob_rows = [
        {
            "thread_id": _remap_lg_tid(str(r["thread_id"])),
            "checkpoint_ns": str(r["checkpoint_ns"]),
            "channel": str(r["channel"]),
            "version": str(r["version"]),
            "blob_type": str(r["blob_type"]),
            "blob_hash": r.get("blob_hash"),
            "blob_data": _decode_bytes(r.get("blob_data")),
        }
        for r in cp_payload.get("lg_checkpoint_blobs", [])
    ]

    session_row = {
        "session_id": imported_session.id,
        "agent_id": target_agent.id,
        "custom_name": imported_session.custom_name,
        "daemon_name": imported_session.daemon_name,
        "config_json": imported_session.config.model_dump(mode="json"),
        "status": imported_session.status.value,
        "paused": imported_session.paused,
        "pinned": imported_session.pinned,
        "position": imported_session.position,
        "active_plan_id": imported_session.active_plan_id,
        "provenance_json": (
            imported_session.provenance.model_dump(mode="json")
            if imported_session.provenance
            else None
        ),
        "lineage_json": [p.model_dump(mode="json") for p in imported_session.lineage],
        "past_ids_json": [str(pid) for pid in imported_session.past_ids],
        "head_attempt_id": imported_session.head_attempt_id,
        "total_exchange_count": imported_session.total_exchange_count,
        "archived": False,
        "metadata_json": imported_session.metadata.model_dump(mode="json"),
        "created_at": imported_session.created_at,
        "touched_at": imported_session.last_touched_at,
    }

    await sql_repo.import_session_sql_data(
        session_row=session_row,
        attempt_rows=attempt_rows,
        thread_rows=thread_rows,
        event_rows=event_rows,
        comment_rows=comment_rows,
        ext_checkpoint_rows=ext_checkpoint_rows,
        mounted_pr_rows=mounted_pr_rows,
        usage_rows=usage_rows,
        lg_blob_data_rows=lg_blob_data_rows,
        lg_checkpoint_rows=lg_checkpoint_rows,
        lg_checkpoint_write_rows=lg_checkpoint_write_rows,
        lg_checkpoint_blob_rows=lg_checkpoint_blob_rows,
    )

    warnings: list[str] = []
    if imported_session.config.repositories:
        ext_mgr = get_external_repo_manager()
        mount_paths = calculate_mount_paths(imported_session.config.repositories)
        try:
            for repo_cfg in imported_session.config.repositories:
                mount_name = mount_paths.get(repo_cfg.id, "repo")
                await asyncio.to_thread(
                    ext_mgr.provision_session_working_copy,
                    agent_id=target_agent.id,
                    session_id=imported_session.id,
                    repo_config=repo_cfg,
                    mount_name=mount_name,
                    parent_session_id=None,
                )
        except Exception as exc:
            msg = f"External repository provisioning failed on import: {exc}"
            logger.warning("Session %s imported in FAILED state: %s", imported_session.id, msg)
            imported_session.status = SessionStatus.FAILED
            imported_session.head_attempt.status = AttemptStatus.FAILED
            imported_session.head_attempt.failure_reason = msg
            warnings.append(msg)
            async with sql_repo.db.transaction() as conn:
                await sql_repo.upsert_session(
                    conn,
                    session_id=imported_session.id,
                    agent_id=target_agent.id,
                    custom_name=imported_session.custom_name,
                    daemon_name=imported_session.daemon_name,
                    config_json=imported_session.config.model_dump(mode="json"),
                    status=SessionStatus.FAILED.value,
                    paused=imported_session.paused,
                    pinned=imported_session.pinned,
                    position=imported_session.position,
                    active_plan_id=imported_session.active_plan_id,
                    provenance_json=(
                        imported_session.provenance.model_dump(mode="json")
                        if imported_session.provenance
                        else None
                    ),
                    lineage_json=[p.model_dump(mode="json") for p in imported_session.lineage],
                    past_ids_json=[str(pid) for pid in imported_session.past_ids],
                    head_attempt_id=imported_session.head_attempt_id,
                    total_exchange_count=imported_session.total_exchange_count,
                    archived=False,
                    metadata_json=imported_session.metadata.model_dump(mode="json"),
                    created_at=imported_session.created_at,
                    touched_at=imported_session.last_touched_at,
                )
                await sql_repo.upsert_attempt(
                    conn,
                    attempt_id=imported_session.head_attempt.id,
                    session_id=imported_session.id,
                    index=imported_session.head_attempt.index,
                    parent_attempt_id=imported_session.head_attempt.parent_attempt_id,
                    status=AttemptStatus.FAILED.value,
                    trigger=imported_session.head_attempt.trigger.value,
                    trigger_reason=imported_session.head_attempt.trigger_reason,
                    failure_reason=msg,
                    config_json=imported_session.head_attempt.config.model_dump(mode="json"),
                    active_plan_id=imported_session.head_attempt.active_plan_id,
                    secret_versions_json=dict(imported_session.head_attempt.secret_versions),
                    provenance_json=(
                        imported_session.head_attempt.provenance.model_dump(mode="json")
                        if imported_session.head_attempt.provenance
                        else None
                    ),
                    tip_commit=None,
                    created_at=imported_session.head_attempt.created_at,
                    touched_at=imported_session.head_attempt.last_touched_at,
                )

    return SessionImportResult(
        session=imported_session,
        uuid_remapped=collision,
        credentials_created=creds_created,
        credentials_reused=creds_reused,
        warnings=warnings,
    )
