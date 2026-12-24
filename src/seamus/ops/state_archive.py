"""Manifest, archive, compose-discovery, Gitea, SQL, and volume primitives for state portability.

The module is the shared core of `scripts/dump_state.py` and `scripts/restore_state.py`. It is
deliberately limited to the Python standard library so both CLIs run with a plain interpreter,
and it never talks to the network or Docker directly outside of the injected `CommandRunner`;
`GiteaApi` is the single HTTP boundary and `SubprocessRunner` the single process boundary.
"""

from __future__ import annotations

import base64
import contextlib
import hashlib
import json
import os
import re
import subprocess
import tarfile
import time
import urllib.error
import urllib.parse
import urllib.request
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol, cast

from seamus.git import GitError, GitResult, SubprocessGitClient

FORMAT_NAME = "seamus-state"
FORMAT_VERSION = 1
MANIFEST_NAME = "manifest.json"

GITEA_DUMP = "dumps/gitea.pgdump"
SEAMUS_DUMP = "dumps/seamus.pgdump"
GITEA_VOLUME_ARCHIVE = "volumes/gitea-data.tar.gz"
GITEA_VOLUME_KEY = "gitea-data"
GITEA_VOLUME_INCLUDES = (
    "git/repositories",
    "git/lfs",
    "gitea/attachments",
    "gitea/avatars",
    "gitea/repo-avatars",
    "gitea/lfs",
)

DEFAULT_HELPER_IMAGE = "postgres:16-alpine"

EXCLUDED_VAULT_TABLES = ("vault_kv_store", "vault_ha_locks")

EXCLUDED_SURFACES = (
    "openbao database (vault_kv_store, vault_ha_locks)",
    "openbao-auth volume",
    "seamus-workspaces volume",
    "ollama-data volume",
    "opensandbox-data volume",
    "opensandbox-auth volume",
    ".env configuration",
)

DROP_PUBLIC_DDL = """
DO $$ DECLARE
    r RECORD;
BEGIN
    PERFORM pg_terminate_backend(pid)
    FROM pg_stat_activity
    WHERE datname = current_database()
      AND pid <> pg_backend_pid();
    FOR r IN (
        SELECT viewname
        FROM pg_views
        WHERE schemaname = 'public'
    ) LOOP
        EXECUTE 'DROP VIEW IF EXISTS public.' || quote_ident(r.viewname) || ' CASCADE';
    END LOOP;
    FOR r IN (
        SELECT matviewname
        FROM pg_matviews
        WHERE schemaname = 'public'
    ) LOOP
        EXECUTE 'DROP MATERIALIZED VIEW IF EXISTS public.'
            || quote_ident(r.matviewname) || ' CASCADE';
    END LOOP;
    FOR r IN (
        SELECT tablename
        FROM pg_tables
        WHERE schemaname = 'public'
          AND tablename NOT IN ('vault_kv_store', 'vault_ha_locks')
    ) LOOP
        EXECUTE 'DROP TABLE IF EXISTS public.' || quote_ident(r.tablename) || ' CASCADE';
    END LOOP;
    FOR r IN (
        SELECT sequencename
        FROM pg_sequences
        WHERE schemaname = 'public'
    ) LOOP
        EXECUTE 'DROP SEQUENCE IF EXISTS public.' || quote_ident(r.sequencename) || ' CASCADE';
    END LOOP;
END $$;
"""

type JsonValue = str | int | float | bool | None | list[JsonValue] | dict[str, JsonValue]


class StateArchiveError(RuntimeError):
    """A state archive could not be produced, validated, or applied."""


class CommandError(StateArchiveError):
    """A subprocess invocation that was expected to succeed returned a nonzero status."""

    def __init__(self, *, argv: Sequence[str], returncode: int, stderr: str) -> None:
        self.argv = tuple(argv)
        self.returncode = returncode
        self.stderr = stderr
        detail = stderr.strip() or "(no stderr)"
        super().__init__(f"command failed ({returncode}): {' '.join(self.argv)}: {detail}")


class GiteaApiError(StateArchiveError):
    """A Gitea admin API request failed."""

    def __init__(self, *, url: str, status: int | None, detail: str) -> None:
        self.url = url
        self.status = status
        suffix = f"HTTP {status}" if status is not None else "transport error"
        super().__init__(f"Gitea request failed ({suffix}) {url}: {detail}")


def _obj(value: JsonValue, context: str) -> dict[str, JsonValue]:
    if not isinstance(value, dict):
        raise StateArchiveError(f"{context} must be a JSON object")
    return value


def _list(value: JsonValue, context: str) -> list[JsonValue]:
    if not isinstance(value, list):
        raise StateArchiveError(f"{context} must be a JSON array")
    return value


def _str(value: JsonValue, context: str) -> str:
    if not isinstance(value, str):
        raise StateArchiveError(f"{context} must be a string")
    return value


def _int(value: JsonValue, context: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise StateArchiveError(f"{context} must be an integer")
    return value


def _bool(value: JsonValue, context: str) -> bool:
    if not isinstance(value, bool):
        raise StateArchiveError(f"{context} must be a boolean")
    return value


def _opt_str(value: JsonValue, context: str) -> str | None:
    if value is None:
        return None
    return _str(value, context)


def _field(payload: Mapping[str, JsonValue], key: str, context: str) -> JsonValue:
    if key not in payload:
        raise StateArchiveError(f"{context} is missing required field {key!r}")
    return payload[key]


@dataclass(frozen=True, slots=True)
class EntryChecksum:
    sha256: str
    size_bytes: int

    def to_dict(self) -> dict[str, JsonValue]:
        return {"sha256": self.sha256, "size_bytes": self.size_bytes}

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> EntryChecksum:
        payload = _obj(value, context)
        return cls(
            sha256=_str(_field(payload, "sha256", context), f"{context}.sha256"),
            size_bytes=_int(_field(payload, "size_bytes", context), f"{context}.size_bytes"),
        )


@dataclass(frozen=True, slots=True)
class SeamusRepoState:
    commit: str
    branch: str
    describe: str
    dirty: bool
    changed_paths: tuple[str, ...] = ()

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "commit": self.commit,
            "branch": self.branch,
            "describe": self.describe,
            "dirty": self.dirty,
            "changed_paths": list(self.changed_paths),
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> SeamusRepoState:
        payload = _obj(value, context)
        paths = _list(_field(payload, "changed_paths", context), f"{context}.changed_paths")
        return cls(
            commit=_str(_field(payload, "commit", context), f"{context}.commit"),
            branch=_str(_field(payload, "branch", context), f"{context}.branch"),
            describe=_str(_field(payload, "describe", context), f"{context}.describe"),
            dirty=_bool(_field(payload, "dirty", context), f"{context}.dirty"),
            changed_paths=tuple(
                _str(item, f"{context}.changed_paths[{i}]") for i, item in enumerate(paths)
            ),
        )


@dataclass(frozen=True, slots=True)
class DatabaseDump:
    name: str
    archive: str
    format: str = "pg_custom"
    sha256: str = ""
    size_bytes: int = 0

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "name": self.name,
            "archive": self.archive,
            "format": self.format,
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> DatabaseDump:
        payload = _obj(value, context)
        return cls(
            name=_str(_field(payload, "name", context), f"{context}.name"),
            archive=_str(_field(payload, "archive", context), f"{context}.archive"),
            format=_str(_field(payload, "format", context), f"{context}.format"),
            sha256=_str(_field(payload, "sha256", context), f"{context}.sha256"),
            size_bytes=_int(_field(payload, "size_bytes", context), f"{context}.size_bytes"),
        )


@dataclass(frozen=True, slots=True)
class VolumeDump:
    key: str
    actual_name: str
    archive: str
    includes: tuple[str, ...]
    sha256: str = ""
    size_bytes: int = 0

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "key": self.key,
            "actual_name": self.actual_name,
            "archive": self.archive,
            "includes": list(self.includes),
            "sha256": self.sha256,
            "size_bytes": self.size_bytes,
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> VolumeDump:
        payload = _obj(value, context)
        includes = _list(_field(payload, "includes", context), f"{context}.includes")
        return cls(
            key=_str(_field(payload, "key", context), f"{context}.key"),
            actual_name=_str(_field(payload, "actual_name", context), f"{context}.actual_name"),
            archive=_str(_field(payload, "archive", context), f"{context}.archive"),
            includes=tuple(
                _str(item, f"{context}.includes[{i}]") for i, item in enumerate(includes)
            ),
            sha256=_str(_field(payload, "sha256", context), f"{context}.sha256"),
            size_bytes=_int(_field(payload, "size_bytes", context), f"{context}.size_bytes"),
        )


@dataclass(frozen=True, slots=True)
class RepoRef:
    name: str
    sha: str

    def to_dict(self) -> dict[str, JsonValue]:
        return {"name": self.name, "sha": self.sha}

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> RepoRef:
        payload = _obj(value, context)
        return cls(
            name=_str(_field(payload, "name", context), f"{context}.name"),
            sha=_str(_field(payload, "sha", context), f"{context}.sha"),
        )


@dataclass(frozen=True, slots=True)
class RepoMetadata:
    owner: str
    name: str
    private: bool
    archived: bool
    mirror: bool
    empty: bool
    default_branch: str
    head_sha: str
    refs: tuple[RepoRef, ...] = ()

    @property
    def full_name(self) -> str:
        return f"{self.owner}/{self.name}"

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "owner": self.owner,
            "name": self.name,
            "private": self.private,
            "archived": self.archived,
            "mirror": self.mirror,
            "empty": self.empty,
            "default_branch": self.default_branch,
            "head_sha": self.head_sha,
            "refs": [ref.to_dict() for ref in self.refs],
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> RepoMetadata:
        payload = _obj(value, context)
        refs = _list(_field(payload, "refs", context), f"{context}.refs")
        return cls(
            owner=_str(_field(payload, "owner", context), f"{context}.owner"),
            name=_str(_field(payload, "name", context), f"{context}.name"),
            private=_bool(_field(payload, "private", context), f"{context}.private"),
            archived=_bool(_field(payload, "archived", context), f"{context}.archived"),
            mirror=_bool(_field(payload, "mirror", context), f"{context}.mirror"),
            empty=_bool(_field(payload, "empty", context), f"{context}.empty"),
            default_branch=_str(
                _field(payload, "default_branch", context), f"{context}.default_branch"
            ),
            head_sha=_str(_field(payload, "head_sha", context), f"{context}.head_sha"),
            refs=tuple(
                RepoRef.from_dict(item, f"{context}.refs[{i}]") for i, item in enumerate(refs)
            ),
        )


@dataclass(frozen=True, slots=True)
class UserMetadata:
    login: str
    email: str
    is_admin: bool
    restricted: bool
    active: bool

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "login": self.login,
            "email": self.email,
            "is_admin": self.is_admin,
            "restricted": self.restricted,
            "active": self.active,
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> UserMetadata:
        payload = _obj(value, context)
        return cls(
            login=_str(_field(payload, "login", context), f"{context}.login"),
            email=_str(_field(payload, "email", context), f"{context}.email"),
            is_admin=_bool(_field(payload, "is_admin", context), f"{context}.is_admin"),
            restricted=_bool(_field(payload, "restricted", context), f"{context}.restricted"),
            active=_bool(_field(payload, "active", context), f"{context}.active"),
        )


@dataclass(frozen=True, slots=True)
class OrgMetadata:
    name: str
    visibility: str

    def to_dict(self) -> dict[str, JsonValue]:
        return {"name": self.name, "visibility": self.visibility}

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> OrgMetadata:
        payload = _obj(value, context)
        return cls(
            name=_str(_field(payload, "name", context), f"{context}.name"),
            visibility=_str(_field(payload, "visibility", context), f"{context}.visibility"),
        )


@dataclass(frozen=True, slots=True)
class TableFingerprint:
    table: str
    columns: tuple[tuple[str, str], ...]

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "table": self.table,
            "columns": [[name, data_type] for name, data_type in self.columns],
        }

    @classmethod
    def from_dict(cls, value: JsonValue, context: str) -> TableFingerprint:
        payload = _obj(value, context)
        raw_columns = _list(_field(payload, "columns", context), f"{context}.columns")
        columns: list[tuple[str, str]] = []
        for index, raw_column in enumerate(raw_columns):
            entry = _list(raw_column, f"{context}.columns[{index}]")
            if len(entry) != 2:
                raise StateArchiveError(f"{context}.columns[{index}] must have two entries")
            columns.append(
                (
                    _str(entry[0], f"{context}.columns[{index}][0]"),
                    _str(entry[1], f"{context}.columns[{index}][1]"),
                )
            )
        return cls(
            table=_str(_field(payload, "table", context), f"{context}.table"),
            columns=tuple(columns),
        )


@dataclass(frozen=True, slots=True)
class StateManifest:
    created_at: str
    compose_project: str
    seamus_repo: SeamusRepoState
    databases: tuple[DatabaseDump, ...]
    volumes: tuple[VolumeDump, ...]
    repos: tuple[RepoMetadata, ...]
    users: tuple[UserMetadata, ...]
    orgs: tuple[OrgMetadata, ...]
    fingerprint: tuple[TableFingerprint, ...]
    counts: dict[str, int]
    system_state: dict[str, JsonValue]
    entries: dict[str, EntryChecksum]
    versions: dict[str, str] = field(default_factory=dict)
    warnings: tuple[str, ...] = ()
    excluded: tuple[str, ...] = EXCLUDED_SURFACES
    format_version: int = FORMAT_VERSION

    def to_dict(self) -> dict[str, JsonValue]:
        return {
            "format": FORMAT_NAME,
            "format_version": self.format_version,
            "created_at": self.created_at,
            "compose_project": self.compose_project,
            "seamus_repo": self.seamus_repo.to_dict(),
            "versions": dict(self.versions),
            "databases": [dump.to_dict() for dump in self.databases],
            "volumes": [volume.to_dict() for volume in self.volumes],
            "repos": [repo.to_dict() for repo in self.repos],
            "users": [user.to_dict() for user in self.users],
            "orgs": [org.to_dict() for org in self.orgs],
            "fingerprint": [table.to_dict() for table in self.fingerprint],
            "counts": dict(self.counts),
            "system_state": dict(self.system_state),
            "warnings": list(self.warnings),
            "excluded": list(self.excluded),
            "entries": {name: entry.to_dict() for name, entry in self.entries.items()},
        }

    @classmethod
    def from_dict(cls, value: JsonValue) -> StateManifest:
        payload = _obj(value, "manifest")
        if _str(_field(payload, "format", "manifest"), "manifest.format") != FORMAT_NAME:
            raise StateArchiveError("archive is not a Seamus state archive")
        version = _int(_field(payload, "format_version", "manifest"), "manifest.format_version")
        if version != FORMAT_VERSION:
            raise StateArchiveError(
                f"unsupported state archive format version {version} "
                f"(this build understands {FORMAT_VERSION})"
            )

        def items(key: str) -> list[JsonValue]:
            return _list(_field(payload, key, "manifest"), f"manifest.{key}")

        counts_payload = _obj(_field(payload, "counts", "manifest"), "manifest.counts")
        counts = {
            table: _int(value, f"manifest.counts[{table!r}]")
            for table, value in counts_payload.items()
        }
        versions_payload = _obj(_field(payload, "versions", "manifest"), "manifest.versions")
        versions = {
            service: _str(value, f"manifest.versions[{service!r}]")
            for service, value in versions_payload.items()
        }
        entries_payload = _obj(_field(payload, "entries", "manifest"), "manifest.entries")
        entries = {
            name: EntryChecksum.from_dict(value, f"manifest.entries[{name!r}]")
            for name, value in entries_payload.items()
        }
        excluded = items("excluded")
        warnings = items("warnings")

        return cls(
            created_at=_str(_field(payload, "created_at", "manifest"), "manifest.created_at"),
            compose_project=_str(
                _field(payload, "compose_project", "manifest"), "manifest.compose_project"
            ),
            seamus_repo=SeamusRepoState.from_dict(
                _field(payload, "seamus_repo", "manifest"), "manifest.seamus_repo"
            ),
            versions=versions,
            databases=tuple(
                DatabaseDump.from_dict(item, f"manifest.databases[{i}]")
                for i, item in enumerate(items("databases"))
            ),
            volumes=tuple(
                VolumeDump.from_dict(item, f"manifest.volumes[{i}]")
                for i, item in enumerate(items("volumes"))
            ),
            repos=tuple(
                RepoMetadata.from_dict(item, f"manifest.repos[{i}]")
                for i, item in enumerate(items("repos"))
            ),
            users=tuple(
                UserMetadata.from_dict(item, f"manifest.users[{i}]")
                for i, item in enumerate(items("users"))
            ),
            orgs=tuple(
                OrgMetadata.from_dict(item, f"manifest.orgs[{i}]")
                for i, item in enumerate(items("orgs"))
            ),
            fingerprint=tuple(
                TableFingerprint.from_dict(item, f"manifest.fingerprint[{i}]")
                for i, item in enumerate(items("fingerprint"))
            ),
            counts=counts,
            system_state=dict(
                _obj(_field(payload, "system_state", "manifest"), "manifest.system_state")
            ),
            entries=entries,
            warnings=tuple(
                _str(item, f"manifest.warnings[{i}]") for i, item in enumerate(warnings)
            ),
            excluded=tuple(
                _str(item, f"manifest.excluded[{i}]") for i, item in enumerate(excluded)
            ),
            format_version=version,
        )


def utc_now_iso() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def manifest_to_json(manifest: StateManifest) -> str:
    return json.dumps(manifest.to_dict(), indent=2, sort_keys=True) + "\n"


def manifest_from_json(text: str) -> StateManifest:
    try:
        payload = cast(JsonValue, json.loads(text))
    except json.JSONDecodeError as error:
        raise StateArchiveError(f"manifest is not valid JSON: {error}") from error
    return StateManifest.from_dict(payload)


def write_manifest(manifest: StateManifest, dest: Path) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_text(manifest_to_json(manifest), encoding="utf-8")


def read_manifest(archive_dir: Path) -> StateManifest:
    path = archive_dir / MANIFEST_NAME
    if not path.is_file():
        raise StateArchiveError(f"{path} is missing; not a Seamus state archive")
    return manifest_from_json(path.read_text(encoding="utf-8"))


def sha256_file(path: Path) -> tuple[str, int]:
    digest = hashlib.sha256()
    size = 0
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
            size += len(chunk)
    return digest.hexdigest(), size


def expected_members() -> frozenset[str]:
    return frozenset({MANIFEST_NAME, GITEA_DUMP, SEAMUS_DUMP, GITEA_VOLUME_ARCHIVE})


def entry_checksums(stage_dir: Path) -> dict[str, EntryChecksum]:
    checksums: dict[str, EntryChecksum] = {}
    for name in sorted(expected_members() - {MANIFEST_NAME}):
        path = stage_dir / name
        if not path.is_file():
            raise StateArchiveError(f"staged archive payload {name!r} is missing")
        digest, size = sha256_file(path)
        checksums[name] = EntryChecksum(sha256=digest, size_bytes=size)
    return checksums


def pack_archive(stage_dir: Path, output: Path) -> None:
    """Pack a staged directory into a deterministic gzip tarball."""
    if not (stage_dir / MANIFEST_NAME).is_file():
        raise StateArchiveError(f"{stage_dir / MANIFEST_NAME} is missing; cannot pack archive")
    output.parent.mkdir(parents=True, exist_ok=True)
    tmp_output = output.with_name(f".{output.name}.tmp-{os.getpid()}")
    try:
        with tarfile.open(tmp_output, "w:gz", compresslevel=1) as tar:
            for name in sorted(expected_members()):
                path = stage_dir / name
                if not path.is_file():
                    raise StateArchiveError(f"staged archive payload {name!r} is missing")
                info = tar.gettarinfo(str(path), arcname=name)
                info.uid = 0
                info.gid = 0
                info.uname = "root"
                info.gname = "root"
                info.mtime = 0
                with path.open("rb") as handle:
                    tar.addfile(info, handle)
        os.replace(tmp_output, output)
    except Exception:
        tmp_output.unlink(missing_ok=True)
        raise


_MEMBER_PATTERN = re.compile(r"^[A-Za-z0-9_./-]+$")


def _validate_member_name(name: str) -> None:
    if not name or name.startswith("/") or not _MEMBER_PATTERN.match(name):
        raise StateArchiveError(f"archive contains an unsafe member name: {name!r}")
    if any(part in ("", ".", "..") for part in name.split("/")):
        raise StateArchiveError(f"archive contains an unsafe member name: {name!r}")


def unpack_archive(archive: Path, dest: Path) -> StateManifest:
    """Extract and validate an archive, returning its manifest."""
    if not archive.is_file():
        raise StateArchiveError(f"state archive {archive} does not exist")
    dest.mkdir(parents=True, exist_ok=True)
    try:
        return _extract_and_verify(archive, dest)
    except (tarfile.TarError, OSError, EOFError) as error:
        raise StateArchiveError(f"state archive {archive} is not readable: {error}") from error


def _extract_and_verify(archive: Path, dest: Path) -> StateManifest:
    with tarfile.open(archive, "r:gz") as tar:
        names: set[str] = set()
        for member in tar.getmembers():
            if not member.isfile():
                raise StateArchiveError(f"archive member {member.name!r} is not a regular file")
            _validate_member_name(member.name)
            names.add(member.name)
        expected = expected_members()
        extra = sorted(names - expected)
        missing = sorted(expected - names)
        if extra:
            raise StateArchiveError(
                "archive contains unexpected members (tampered or foreign archive): "
                + ", ".join(extra)
            )
        if missing:
            raise StateArchiveError("archive is missing required members: " + ", ".join(missing))
        tar.extractall(dest, filter="data")
    manifest = read_manifest(dest)
    verify_entries(dest, manifest)
    return manifest


def verify_entries(stage_dir: Path, manifest: StateManifest) -> None:
    """Compare the manifest's recorded payload checksums against the extracted files."""
    expected = set(expected_members() - {MANIFEST_NAME})
    recorded = set(manifest.entries)
    if recorded != expected:
        extra = sorted(recorded - expected)
        missing = sorted(expected - recorded)
        detail = []
        if extra:
            detail.append("unexpected entries: " + ", ".join(extra))
        if missing:
            detail.append("missing entries: " + ", ".join(missing))
        raise StateArchiveError(
            "manifest entry list does not match the archive: " + "; ".join(detail)
        )
    for name in sorted(expected):
        path = stage_dir / name
        if not path.is_file():
            raise StateArchiveError(f"archive payload {name!r} is missing")
        actual = EntryChecksum(*sha256_file(path))
        if actual.sha256 != manifest.entries[name].sha256:
            raise StateArchiveError(f"checksum mismatch for {name!r}")
        if actual.size_bytes != manifest.entries[name].size_bytes:
            raise StateArchiveError(f"size mismatch for {name!r}")


def diff_fingerprint(
    expected: Sequence[TableFingerprint], actual: Sequence[TableFingerprint]
) -> list[str]:
    """Describe schema drift between the archived and the live database."""
    expected_tables = {table.table: dict(table.columns) for table in expected}
    actual_tables = {table.table: dict(table.columns) for table in actual}
    messages: list[str] = []
    for table in sorted(expected_tables):
        if table not in actual_tables:
            messages.append(f"table {table!r} is missing from the live database")
            continue
        expected_columns = expected_tables[table]
        actual_columns = actual_tables[table]
        for column in sorted(expected_columns):
            if column not in actual_columns:
                messages.append(f"column {table}.{column} is missing from the live database")
            elif expected_columns[column] != actual_columns[column]:
                messages.append(
                    f"column {table}.{column} changed type "
                    f"{actual_columns[column]!r} -> {expected_columns[column]!r}"
                )
        for column in sorted(set(actual_columns) - set(expected_columns)):
            messages.append(f"live database has extra column {table}.{column}")
    for table in sorted(set(actual_tables) - set(expected_tables)):
        messages.append(f"live database has extra table {table!r}")
    return messages


def compare_refs(expected: RepoMetadata, actual: RepoMetadata) -> list[str]:
    """Describe divergence between an archived repository and its live counterpart."""
    messages: list[str] = []
    expected_refs = {ref.name: ref.sha for ref in expected.refs}
    actual_refs = {ref.name: ref.sha for ref in actual.refs}
    for name in sorted(expected_refs):
        if name not in actual_refs:
            messages.append(f"{expected.full_name}: ref {name!r} is missing")
        elif actual_refs[name] != expected_refs[name]:
            messages.append(
                f"{expected.full_name}: ref {name!r} moved "
                f"{expected_refs[name][:12]} -> {actual_refs[name][:12]}"
            )
    for name in sorted(set(actual_refs) - set(expected_refs)):
        messages.append(f"{expected.full_name}: unexpected ref {name!r}")
    if expected.head_sha and actual.head_sha != expected.head_sha:
        messages.append(
            f"{expected.full_name}: head moved {expected.head_sha[:12]} -> {actual.head_sha[:12]}"
        )
    for label, archived, live in (
        ("archived", expected.archived, actual.archived),
        ("mirror", expected.mirror, actual.mirror),
        ("empty", expected.empty, actual.empty),
    ):
        if archived != live:
            messages.append(f"{expected.full_name}: {label} flag is {live}, expected {archived}")
    if expected.default_branch != actual.default_branch:
        messages.append(
            f"{expected.full_name}: default branch is {actual.default_branch!r}, "
            f"expected {expected.default_branch!r}"
        )
    return messages


# --------------------------------------------------------------------------------------
# Command execution seam
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class CommandResult:
    returncode: int
    stdout: bytes
    stderr: bytes

    def text(self) -> str:
        return self.stdout.decode("utf-8", errors="replace").strip()


class CommandRunner(Protocol):
    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | None = None,
        stdin_path: Path | None = None,
        stdout_path: Path | None = None,
        check: bool = True,
    ) -> CommandResult: ...


@dataclass(frozen=True, slots=True)
class SubprocessRunner:
    """Runs commands locally, isolating `docker compose` from `.env` interpolation."""

    compose_env_files: str = "/dev/null"

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | None = None,
        stdin_path: Path | None = None,
        stdout_path: Path | None = None,
        check: bool = True,
    ) -> CommandResult:
        env = dict(os.environ)
        if list(argv[:2]) == ["docker", "compose"]:
            env["COMPOSE_ENV_FILES"] = self.compose_env_files
        with contextlib.ExitStack() as stack:
            stdin_handle = (
                stack.enter_context(stdin_path.open("rb")) if stdin_path is not None else None
            )
            stdout_handle = None
            if stdout_path is not None:
                stdout_path.parent.mkdir(parents=True, exist_ok=True)
                stdout_handle = stack.enter_context(stdout_path.open("wb"))
            result = subprocess.run(
                list(argv),
                input=stdin if stdin_handle is None else None,
                stdin=stdin_handle,
                stdout=stdout_handle if stdout_handle is not None else subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=env,
                check=False,
            )
        stdout = b"" if stdout_path is not None else result.stdout
        if check and result.returncode != 0:
            raise CommandError(
                argv=argv,
                returncode=result.returncode,
                stderr=result.stderr.decode("utf-8", errors="replace"),
            )
        return CommandResult(returncode=result.returncode, stdout=stdout, stderr=result.stderr)


# --------------------------------------------------------------------------------------
# Compose topology discovery
# --------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class ComposeInvocation:
    project_dir: Path
    compose_files: tuple[Path, ...]
    project: str | None = None

    def argv(self, *args: str) -> list[str]:
        argv = ["docker", "compose"]
        if self.project:
            argv += ["-p", self.project]
        for compose_file in self.compose_files:
            argv += ["-f", str(compose_file)]
        argv += list(args)
        return argv


def compose_invocation(
    project_dir: Path, compose_files: Sequence[Path], project: str | None
) -> ComposeInvocation:
    """Build an invocation whose compose files are absolute so cwd does not matter."""
    base = project_dir.resolve()
    resolved = tuple(
        (base / compose_file).resolve()
        if not compose_file.is_absolute()
        else compose_file.resolve()
        for compose_file in compose_files
    )
    for compose_file in resolved:
        if not compose_file.is_file():
            raise StateArchiveError(f"compose file {compose_file} does not exist")
    return ComposeInvocation(project_dir=base, compose_files=resolved, project=project)


@dataclass(frozen=True, slots=True)
class Installation:
    project: str
    postgres_user: str
    postgres_db: str
    seamus_db: str
    volumes: dict[str, str]
    workspaces_volume: str
    gitea_admin_user: str
    gitea_admin_password: str


def parse_database_url_db(url: str) -> str | None:
    try:
        parts = urllib.parse.urlsplit(url)
    except ValueError:
        return None
    name = parts.path.lstrip("/").split("/")[0]
    return name or None


def _compose_config(runner: CommandRunner, invocation: ComposeInvocation) -> dict[str, JsonValue]:
    result = runner.run(invocation.argv("config", "--format", "json"))
    try:
        payload = cast(JsonValue, json.loads(result.stdout.decode("utf-8")))
    except (json.JSONDecodeError, UnicodeDecodeError) as error:
        raise StateArchiveError(
            f"could not parse `docker compose config` output: {error}"
        ) from error
    return _obj(payload, "compose config")


def _service_environment(services: Mapping[str, JsonValue], name: str) -> dict[str, str]:
    raw_service = services.get(name)
    if raw_service is None:
        return {}
    service = _obj(raw_service, f"services.{name}")
    raw_env = service.get("environment")
    if not isinstance(raw_env, dict):
        return {}
    env: dict[str, str] = {}
    for key, value in raw_env.items():
        if isinstance(value, str):
            env[key] = value
        elif value is not None and not isinstance(value, (dict, list)):
            env[key] = str(value)
    return env


def discover_installation(runner: CommandRunner, invocation: ComposeInvocation) -> Installation:
    config = _compose_config(runner, invocation)
    project = _str(_field(config, "name", "compose config"), "compose config.name")
    raw_services = _obj(_field(config, "services", "compose config"), "compose config.services")

    postgres_env = _service_environment(raw_services, "postgres")
    backend_env = _service_environment(raw_services, "backend")
    postgres_user = postgres_env.get("POSTGRES_USER", "gitea")
    postgres_db = postgres_env.get("POSTGRES_DB", "gitea")
    seamus_db = parse_database_url_db(backend_env.get("DATABASE_URL", "")) or "seamus"

    raw_volumes = config.get("volumes")
    volumes: dict[str, str] = {}
    if isinstance(raw_volumes, dict):
        for key, value in raw_volumes.items():
            declared: dict[str, JsonValue] | None = None
            if isinstance(value, dict):
                declared = value
            name = declared.get("name") if declared is not None else None
            volumes[key] = name if isinstance(name, str) and name else f"{project}_{key}"

    workspaces_volume = volumes.get("backend-workspaces", f"{project}_backend-workspaces")
    raw_backend = raw_services.get("backend")
    if isinstance(raw_backend, dict):
        raw_mounts = raw_backend.get("volumes")
        if isinstance(raw_mounts, list):
            for mount in raw_mounts:
                source: str | None = None
                target: str | None = None
                if isinstance(mount, dict):
                    raw_source = mount.get("source")
                    raw_target = mount.get("target")
                    source = raw_source if isinstance(raw_source, str) else None
                    target = raw_target if isinstance(raw_target, str) else None
                elif isinstance(mount, str):
                    parts = mount.split(":")
                    if len(parts) >= 2:
                        source, target = parts[0], parts[1]
                if target == "/app/workspaces":
                    workspaces_volume = volumes.get(source or "", source or workspaces_volume)

    return Installation(
        project=project,
        postgres_user=postgres_user,
        postgres_db=postgres_db,
        seamus_db=seamus_db,
        volumes=volumes,
        workspaces_volume=workspaces_volume,
        gitea_admin_user=backend_env.get("GITEA_ADMIN_USER", "seamus"),
        gitea_admin_password=backend_env.get("GITEA_ADMIN_PASSWORD", "seamus-password-123"),
    )


def discover_image_versions(runner: CommandRunner, invocation: ComposeInvocation) -> dict[str, str]:
    config = _compose_config(runner, invocation)
    raw_services = _obj(_field(config, "services", "compose config"), "compose config.services")
    versions: dict[str, str] = {}
    for name in sorted(raw_services):
        service = raw_services[name]
        if isinstance(service, dict):
            image = service.get("image")
            if isinstance(image, str) and image:
                versions[name] = image
    return versions


def published_port(
    runner: CommandRunner, invocation: ComposeInvocation, service: str, container_port: int
) -> int | None:
    result = runner.run(invocation.argv("port", service, str(container_port)), check=False)
    output = result.text()
    if not output:
        return None
    tail = output.splitlines()[0].rsplit(":", 1)[-1].strip()
    try:
        port = int(tail)
    except ValueError:
        return None
    return port if 0 < port < 65536 else None


def host_url(port: int) -> str:
    return f"http://127.0.0.1:{port}"


def running_services(runner: CommandRunner, invocation: ComposeInvocation) -> set[str]:
    result = runner.run(invocation.argv("ps", "--services"), check=False)
    return {line.strip() for line in result.text().splitlines() if line.strip()}


def _matches_id(cid: str, existing: Sequence[str]) -> bool:
    return any(other.startswith(cid) or cid.startswith(other) for other in existing)


def _mount_matches_volume(mounts_json: str, workspaces_volume: str) -> bool:
    try:
        mounts = json.loads(mounts_json)
    except json.JSONDecodeError:
        return False
    if not isinstance(mounts, list):
        return False
    volume_subpath = f"/{workspaces_volume}/_data"
    for mount in mounts:
        if not isinstance(mount, dict):
            continue
        name = mount.get("Name")
        source = mount.get("Source")
        if name == workspaces_volume:
            return True
        if isinstance(source, str) and (
            source.endswith(volume_subpath) or f"{volume_subpath}/" in source
        ):
            return True
    return False


def sandbox_container_ids(
    runner: CommandRunner, invocation: ComposeInvocation, workspaces_volume: str
) -> list[str]:
    """Every container mounting the shared workspaces volume except the backend itself."""
    backend_cid = (
        runner.run(invocation.argv("ps", "-q", "backend"), check=False).text().splitlines()
    )
    backend = [line.strip() for line in backend_cid if line.strip()]
    listing = runner.run(
        [
            "docker",
            "ps",
            "-q",
            "--filter",
            f"volume={workspaces_volume}",
        ],
        check=False,
    )
    ids: list[str] = []
    for raw in listing.text().splitlines():
        cid = raw.strip()
        if not cid or _matches_id(cid, backend) or _matches_id(cid, ids):
            continue
        ids.append(cid)

    # OpenSandbox bind-mounts subpaths of /var/lib/docker/volumes/<workspaces_volume>/_data,
    # which Docker's --filter volume= does not match; inspect labeled sandbox containers instead.
    labeled = runner.run(
        ["docker", "ps", "-q", "--filter", "label=opensandbox.io/id"],
        check=False,
    )
    candidates = [
        raw.strip()
        for raw in labeled.text().splitlines()
        if raw.strip()
        and not _matches_id(raw.strip(), backend)
        and not _matches_id(raw.strip(), ids)
    ]
    if candidates:
        inspected = runner.run(
            [
                "docker",
                "inspect",
                "--format",
                "{{.Id}}\t{{json .Mounts}}",
                *candidates,
            ],
            check=False,
        )
        for line in inspected.text().splitlines():
            cid, _, mounts_spec = line.partition("\t")
            cid = cid.strip()
            if not cid or _matches_id(cid, backend) or _matches_id(cid, ids):
                continue
            if _mount_matches_volume(mounts_spec, workspaces_volume):
                ids.append(cid)
    return ids


def wait_container_healthy(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    service: str,
    *,
    timeout: float = 120.0,
    interval: float = 0.5,
) -> str:
    deadline = time.monotonic() + timeout
    last_state = ""
    while time.monotonic() < deadline:
        ids = runner.run(invocation.argv("ps", "-q", service), check=False).text().splitlines()
        cid = ids[0].strip() if ids else ""
        if cid:
            inspect = runner.run(
                [
                    "docker",
                    "inspect",
                    "--format",
                    "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
                    cid,
                ],
                check=False,
            )
            last_state = inspect.text()
            if last_state == "healthy":
                return cid
        time.sleep(interval)
    raise CommandError(
        argv=invocation.argv("ps", "-q", service),
        returncode=-1,
        stderr=f"service {service} did not become healthy within {timeout:g}s "
        f"(last state: {last_state or 'unknown'})",
    )


def wait_http_ok(url: str, *, timeout: float = 120.0, interval: float = 0.5) -> None:
    deadline = time.monotonic() + timeout
    last_error = ""
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(url, timeout=4.0) as response:
                if 200 <= response.status < 300:
                    return
                last_error = f"HTTP {response.status}"
        except (urllib.error.URLError, OSError) as error:
            last_error = str(error)
        time.sleep(interval)
    raise StateArchiveError(f"timed out waiting for {url}: {last_error}")


# --------------------------------------------------------------------------------------
# Local Git repository helpers
# --------------------------------------------------------------------------------------


class _CommandRunnerGitClient(SubprocessGitClient):
    """``GitClient`` adapter delegating execution to an injected ``CommandRunner``."""

    def __init__(self, runner: CommandRunner) -> None:
        self._runner = runner

    def run(
        self,
        cwd: Path,
        args: Sequence[str],
        *,
        check: bool = True,
        env: Mapping[str, str] | None = None,
        auth: object = None,
        timeout: float | None = None,
        lock_repo: bool = False,
        max_retries: int = 0,
    ) -> GitResult:
        argv = ["git", "-C", str(cwd), *args]
        result = self._runner.run(argv, check=False)
        stdout = result.stdout.decode("utf-8", errors="replace")
        stderr = result.stderr.decode("utf-8", errors="replace")
        if check and result.returncode != 0:
            raise CommandError(argv=argv, returncode=result.returncode, stderr=stderr)
        return GitResult(returncode=result.returncode, stdout=stdout, stderr=stderr)


def _git_client(runner: CommandRunner) -> _CommandRunnerGitClient:
    return _CommandRunnerGitClient(runner)


def read_repo_state(runner: CommandRunner, repo_dir: Path) -> SeamusRepoState:
    git = _git_client(runner)
    commit = git.rev_parse(repo_dir, "HEAD")
    if commit is None:
        raise StateArchiveError(f"could not resolve HEAD commit in {repo_dir}")
    branch = git.current_branch(repo_dir, symbolic=True) or "HEAD"
    describe = git.describe(repo_dir, tags=True, always=True, dirty=True)
    status = git.status(repo_dir, porcelain=True)
    changed = tuple(line[3:] for line in status.splitlines() if line.strip())
    return SeamusRepoState(
        commit=commit,
        branch=branch,
        describe=describe,
        dirty=bool(changed),
        changed_paths=changed,
    )


def has_commit(runner: CommandRunner, repo_dir: Path, commit: str) -> bool:
    return _git_client(runner).cat_file_exists(repo_dir, f"{commit}^{{commit}}")


def checkout_commit(runner: CommandRunner, repo_dir: Path, commit: str) -> None:
    """Detach the Seamus clone at the archived commit, refusing to clobber local changes."""
    git = _git_client(runner)
    state = read_repo_state(runner, repo_dir)
    if state.dirty:
        raise StateArchiveError(
            "refusing to check out the archived commit: the Seamus clone has uncommitted "
            "changes (" + ", ".join(state.changed_paths) + "); commit or stash them first"
        )
    if not has_commit(runner, repo_dir, commit):
        try:
            git.fetch(repo_dir, all_remotes=True, tags=True)
        except GitError as exc:
            raise CommandError(
                argv=["git", "-C", str(repo_dir), "fetch", "--all", "--tags"],
                returncode=exc.returncode,
                stderr=exc.stderr,
            ) from exc
        if not has_commit(runner, repo_dir, commit):
            raise StateArchiveError(
                f"archived Seamus commit {commit} is not available in the local clone"
            )
    git.switch_detach(repo_dir, commit)


# --------------------------------------------------------------------------------------
# Gitea admin API
# --------------------------------------------------------------------------------------


class GiteaApi:
    """Minimal Gitea admin client used to capture and verify repository metadata."""

    def __init__(
        self,
        base_url: str,
        user: str,
        password: str,
        *,
        timeout: float = 30.0,
        page_size: int = 50,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.user = user
        self.password = password
        self.timeout = timeout
        self.page_size = page_size

    def _request(self, path: str) -> JsonValue:
        url = f"{self.base_url}{path}"
        request = urllib.request.Request(url, method="GET")
        credentials = f"{self.user}:{self.password}".encode()
        request.add_header("Authorization", "Basic " + _b64(credentials))
        request.add_header("Accept", "application/json")
        try:
            with urllib.request.urlopen(request, timeout=self.timeout) as response:
                raw = response.read().decode("utf-8")
        except urllib.error.HTTPError as error:
            detail = error.read().decode("utf-8", errors="replace")[:400]
            raise GiteaApiError(url=url, status=error.code, detail=detail) from error
        except urllib.error.URLError as error:
            raise GiteaApiError(url=url, status=None, detail=str(error.reason)) from error
        try:
            return cast(JsonValue, json.loads(raw))
        except json.JSONDecodeError as error:
            raise GiteaApiError(url=url, status=200, detail=f"invalid JSON: {error}") from error

    def _paged(self, path: str, *, key: str) -> list[JsonValue]:
        collected: list[JsonValue] = []
        page = 1
        separator = "&" if "?" in path else "?"
        while True:
            payload = self._request(f"{path}{separator}limit={self.page_size}&page={page}")
            batch = _list(payload, key)
            collected.extend(batch)
            if len(batch) < self.page_size:
                return collected
            page += 1

    def list_users(self) -> list[UserMetadata]:
        users: list[UserMetadata] = []
        for item in self._paged("/api/v1/admin/users", key="users"):
            payload = _obj(item, "user")
            users.append(
                UserMetadata(
                    login=_str(_field(payload, "login", "user"), "user.login"),
                    email=_opt_str(payload.get("email"), "user.email") or "",
                    is_admin=_bool(payload.get("is_admin", False), "user.is_admin"),
                    restricted=_bool(payload.get("restricted", False), "user.restricted"),
                    active=_bool(payload.get("active", True), "user.active"),
                )
            )
        return sorted(users, key=lambda user: user.login)

    def list_orgs(self) -> list[OrgMetadata]:
        try:
            items = self._paged("/api/v1/admin/orgs", key="orgs")
        except GiteaApiError as error:
            if error.status != 404:
                raise
            items = self._paged("/api/v1/orgs", key="orgs")
        orgs: list[OrgMetadata] = []
        for item in items:
            payload = _obj(item, "org")
            visibility = payload.get("visibility")
            raw_name = payload.get("username")
            if raw_name is None or raw_name == "":
                raw_name = _field(payload, "name", "org")
            orgs.append(
                OrgMetadata(
                    name=_str(raw_name, "org.username"),
                    visibility=visibility if isinstance(visibility, str) else "public",
                )
            )
        return sorted(orgs, key=lambda org: org.name)

    def _repo_refs(self, full_name: str) -> tuple[RepoRef, ...]:
        try:
            payload = self._request(f"/api/v1/repos/{full_name}/git/refs")
        except GiteaApiError as error:
            if error.status in (404, 409):
                return ()
            raise
        if payload is None:
            return ()
        refs: list[RepoRef] = []
        for item in _list(payload, "refs"):
            entry = _obj(item, "ref")
            object_payload = _obj(_field(entry, "object", "ref"), "ref.object")
            refs.append(
                RepoRef(
                    name=_str(_field(entry, "ref", "ref"), "ref.ref"),
                    sha=_str(_field(object_payload, "sha", "ref.object"), "ref.object.sha"),
                )
            )
        return tuple(sorted(refs, key=lambda ref: ref.name))

    def _repos(self, path: str, key: str) -> list[RepoMetadata]:
        repos: list[RepoMetadata] = []
        for item in self._paged(path, key=key):
            repos.append(self._repo_from_payload(_obj(item, key)))
        return sorted(repos, key=lambda repo: (repo.owner, repo.name))

    def _repo_from_payload(self, payload: Mapping[str, JsonValue]) -> RepoMetadata:
        owner_payload = payload.get("owner")
        owner = ""
        if isinstance(owner_payload, dict):
            login = owner_payload.get("login")
            owner = login if isinstance(login, str) else ""
        default_branch = payload.get("default_branch")
        default_branch_name = default_branch if isinstance(default_branch, str) else "main"
        name = _str(_field(payload, "name", "repo"), "repo.name")
        refs = self._repo_refs(f"{owner}/{name}")
        head_sha = ""
        for ref in refs:
            if ref.name == f"refs/heads/{default_branch_name}":
                head_sha = ref.sha
                break
        return RepoMetadata(
            owner=owner,
            name=name,
            private=_bool(payload.get("private", False), "repo.private"),
            archived=_bool(payload.get("archived", False), "repo.archived"),
            mirror=_bool(payload.get("mirror", False), "repo.mirror"),
            empty=_bool(payload.get("empty", False), "repo.empty"),
            default_branch=default_branch_name,
            head_sha=head_sha,
            refs=refs,
        )

    def list_repos(self) -> list[RepoMetadata]:
        deduped: dict[tuple[str, str], RepoMetadata] = {}
        page = 1
        while True:
            payload = self._request(
                f"/api/v1/repos/search?private=true&limit={self.page_size}&page={page}"
            )
            envelope = _obj(payload, "repos")
            batch = _list(_field(envelope, "data", "repos"), "repos.data")
            for item in batch:
                repo = self._repo_from_payload(_obj(item, "repos.data"))
                deduped[(repo.owner, repo.name)] = repo
            if len(batch) < self.page_size:
                break
            page += 1
        return sorted(deduped.values(), key=lambda repo: (repo.owner, repo.name))

    def verify_repo(self, repo: RepoMetadata) -> RepoMetadata:
        payload = self._request(f"/api/v1/repos/{repo.full_name}")
        return self._repo_from_payload(_obj(payload, "repo"))


def _b64(data: bytes) -> str:
    return base64.b64encode(data).decode("ascii")


# --------------------------------------------------------------------------------------
# SQL helpers (through `docker compose exec postgres`)
# --------------------------------------------------------------------------------------


def quote_ident(value: str) -> str:
    return '"' + value.replace('"', '""') + '"'


def _psql(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    user: str,
    database: str,
    *,
    sql: str | None = None,
    path: str = "-c",
    separator: str | None = None,
) -> CommandResult:
    argv = invocation.argv("exec", "-T", "postgres", "psql", "-U", user, "-d", database)
    argv.append("-v")
    argv.append("ON_ERROR_STOP=1")
    argv.append("-A")
    argv.append("-t")
    if separator is not None:
        argv += ["-F", separator]
    if sql is not None:
        argv.append(path)
        argv.append(sql)
    return runner.run(argv)


def dump_database(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    user: str,
    database: str,
    dest: Path,
) -> None:
    exclude_args = [f"--exclude-table=public.{table}" for table in EXCLUDED_VAULT_TABLES]
    runner.run(
        invocation.argv(
            "exec",
            "-T",
            "postgres",
            "pg_dump",
            "-U",
            user,
            "-Fc",
            "--no-owner",
            "--no-privileges",
            *exclude_args,
            database,
        ),
        stdout_path=dest,
    )


def restore_database(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    user: str,
    database: str,
    src: Path,
) -> None:
    runner.run(
        invocation.argv(
            "exec",
            "-T",
            "postgres",
            "pg_restore",
            "-U",
            user,
            "-d",
            database,
            "--no-owner",
            "--no-privileges",
            "--exit-on-error",
        ),
        stdin_path=src,
    )


def read_database_owner(
    runner: CommandRunner, invocation: ComposeInvocation, user: str, database: str
) -> str:
    result = runner.run(
        invocation.argv(
            "exec",
            "-T",
            "postgres",
            "psql",
            "-U",
            user,
            "-d",
            "postgres",
            "-A",
            "-t",
            "-c",
            "SELECT pg_get_userbyid(datdba) FROM pg_database "
            f"WHERE datname = {quote_literal(database)}",
        )
    )
    owner = result.text().strip()
    if not owner:
        raise StateArchiveError(f"could not determine the owner of database {database!r}")
    return owner


def quote_literal(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def reassign_ownership(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    user: str,
    database: str,
    restore_role: str,
    owner: str,
) -> None:
    """Hand restored public-schema objects from the connecting superuser to the database owner."""
    _ = restore_role
    owner_lit = quote_literal(owner)
    owner_ident = quote_ident(owner)
    excluded_sql = ", ".join(quote_literal(table) for table in EXCLUDED_VAULT_TABLES)
    sql = (
        "DO $$ DECLARE r RECORD; BEGIN "
        "FOR r IN ("
        "SELECT tablename FROM pg_tables "
        f"WHERE schemaname = 'public' AND tablename NOT IN ({excluded_sql})"
        ") LOOP "
        "EXECUTE 'ALTER TABLE public.' || quote_ident(r.tablename) "
        f"|| ' OWNER TO ' || quote_ident({owner_lit}); "
        "END LOOP; "
        "FOR r IN (SELECT sequencename FROM pg_sequences WHERE schemaname = 'public') LOOP "
        "EXECUTE 'ALTER SEQUENCE public.' || quote_ident(r.sequencename) "
        f"|| ' OWNER TO ' || quote_ident({owner_lit}); "
        "END LOOP; "
        "FOR r IN (SELECT viewname FROM pg_views WHERE schemaname = 'public') LOOP "
        "EXECUTE 'ALTER VIEW public.' || quote_ident(r.viewname) "
        f"|| ' OWNER TO ' || quote_ident({owner_lit}); "
        "END LOOP; "
        "FOR r IN (SELECT matviewname FROM pg_matviews WHERE schemaname = 'public') LOOP "
        "EXECUTE 'ALTER MATERIALIZED VIEW public.' || quote_ident(r.matviewname) "
        f"|| ' OWNER TO ' || quote_ident({owner_lit}); "
        "END LOOP; "
        "END $$; "
        f"ALTER SCHEMA public OWNER TO {owner_ident}; "
        f"GRANT ALL ON SCHEMA public TO {owner_ident};"
    )
    _psql(runner, invocation, user, database, sql=sql)


def drop_public_objects(
    runner: CommandRunner, invocation: ComposeInvocation, user: str, database: str
) -> None:
    _psql(runner, invocation, user, database, sql=DROP_PUBLIC_DDL)


def read_fingerprint(
    runner: CommandRunner, invocation: ComposeInvocation, user: str, database: str
) -> tuple[TableFingerprint, ...]:
    excluded_sql = ", ".join(quote_literal(table) for table in EXCLUDED_VAULT_TABLES)
    result = _psql(
        runner,
        invocation,
        user,
        database,
        sql=(
            "SELECT table_name, column_name, data_type FROM information_schema.columns "
            f"WHERE table_schema = 'public' AND table_name NOT IN ({excluded_sql}) "
            "ORDER BY table_name, ordinal_position"
        ),
        separator="|",
    )
    grouped: dict[str, list[tuple[str, str]]] = {}
    for line in result.text().splitlines():
        if not line:
            continue
        parts = line.split("|", 2)
        if len(parts) != 3:
            raise StateArchiveError(f"unexpected fingerprint row: {line!r}")
        grouped.setdefault(parts[0], []).append((parts[1], parts[2]))
    return tuple(
        TableFingerprint(table=table, columns=tuple(columns))
        for table, columns in sorted(grouped.items())
    )


def read_table_counts(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    user: str,
    database: str,
    tables: Sequence[str],
) -> dict[str, int]:
    if not tables:
        return {}
    select = " UNION ALL ".join(
        f"SELECT {quote_literal(table)}, count(*) FROM {quote_ident(table)}" for table in tables
    )
    result = _psql(runner, invocation, user, database, sql=select, separator="|")
    counts: dict[str, int] = {}
    for line in result.text().splitlines():
        if not line:
            continue
        table, _, raw_count = line.partition("|")
        try:
            counts[table] = int(raw_count)
        except ValueError as error:
            raise StateArchiveError(f"unexpected count row: {line!r}") from error
    return counts


def read_system_state(
    runner: CommandRunner, invocation: ComposeInvocation, user: str, database: str
) -> dict[str, JsonValue]:
    result = _psql(
        runner,
        invocation,
        user,
        database,
        sql="SELECT key, value_json::text FROM system_state",
        separator="\x1f",
    )
    state: dict[str, JsonValue] = {}
    for line in result.text().splitlines():
        if not line:
            continue
        key, _, raw_value = line.partition("\x1f")
        if not key:
            continue
        try:
            state[key] = cast(JsonValue, json.loads(raw_value))
        except json.JSONDecodeError as error:
            raise StateArchiveError(f"system_state[{key!r}] is not valid JSON: {error}") from error
    return state


# --------------------------------------------------------------------------------------
# Volume helpers
# --------------------------------------------------------------------------------------


def _volume_archive_script(includes: Sequence[str]) -> str:
    pattern = " ".join(includes)
    return (
        "set -e\n"
        "cd /data\n"
        ": > /tmp/seamus-includes\n"
        f'for p in {pattern}; do if [ -e "$p" ]; then printf \'%s\\n\' "$p" '
        ">> /tmp/seamus-includes; fi; done\n"
        "if [ -s /tmp/seamus-includes ]; then\n"
        "  tar -czf - -T /tmp/seamus-includes\n"
        "else\n"
        "  gzip -c /dev/null\n"
        "fi\n"
    )


def volume_archive_argv(volume: str, includes: Sequence[str], helper_image: str) -> list[str]:
    return [
        "docker",
        "run",
        "--rm",
        "-v",
        f"{volume}:/data:ro",
        helper_image,
        "sh",
        "-c",
        _volume_archive_script(includes),
    ]


def archive_volume(
    runner: CommandRunner,
    volume: str,
    includes: Sequence[str],
    dest: Path,
    *,
    helper_image: str = DEFAULT_HELPER_IMAGE,
) -> None:
    runner.run(volume_archive_argv(volume, includes, helper_image), stdout_path=dest)


def volume_restore_argv(volume: str, helper_image: str) -> list[str]:
    script = (
        "set -e\n"
        "cd /data\n"
        "rm -rf ./* ./.[!.]* ./..?*\n"
        "tar -xzf - -C /data\n"
        'uid_gid="1000:1000"\n'
        "if [ -e /data/git/repositories ]; then\n"
        "  uid_gid=\"$(stat -c '%u:%g' /data/git/repositories)\"\n"
        "fi\n"
        "mkdir -p /data/git /data/gitea\n"
        'chown "$uid_gid" /data/git /data/gitea\n'
    )
    return [
        "docker",
        "run",
        "--rm",
        "-i",
        "-v",
        f"{volume}:/data",
        helper_image,
        "sh",
        "-c",
        script,
    ]


def restore_volume(
    runner: CommandRunner,
    volume: str,
    src: Path,
    *,
    helper_image: str = DEFAULT_HELPER_IMAGE,
) -> None:
    runner.run(volume_restore_argv(volume, helper_image), stdin_path=src)
