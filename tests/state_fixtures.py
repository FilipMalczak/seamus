"""Shared fakes for the state dump/restore tests.

The ops package talks to Docker, PostgreSQL, and Gitea through narrow seams
(`CommandRunner`, `GiteaApi`). These fakes exercise the whole pipeline without a
Docker daemon: every command is recorded, and canned stdout is replayed by
matching literal needles against the argv.
"""

from __future__ import annotations

import dataclasses
import json
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from seamus.ops.state_archive import (
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    MANIFEST_NAME,
    SEAMUS_DUMP,
    CommandResult,
    DatabaseDump,
    GiteaApi,
    OrgMetadata,
    RepoMetadata,
    RepoRef,
    SeamusRepoState,
    StateManifest,
    TableFingerprint,
    UserMetadata,
    VolumeDump,
    entry_checksums,
    manifest_to_json,
    pack_archive,
    utc_now_iso,
)


@dataclass
class Call:
    """One recorded invocation."""

    argv: tuple[str, ...]
    stdin: bytes | None = None
    stdin_path: Path | None = None
    stdout_path: Path | None = None

    @property
    def text(self) -> str:
        """The command line plus any redirected payload paths, for needle matching."""
        parts = list(self.argv)
        if self.stdout_path is not None:
            parts.append(f"stdout>{self.stdout_path}")
        if self.stdin_path is not None:
            parts.append(f"stdin<{self.stdin_path}")
        return " ".join(parts)

    def writes(self, payload: bytes) -> None:
        if self.stdout_path is not None:
            self.stdout_path.parent.mkdir(parents=True, exist_ok=True)
            self.stdout_path.write_bytes(payload)


@dataclass
class Responder:
    needles: tuple[str, ...]
    stdout: bytes
    returncode: int
    payload: bytes | None = None


@dataclass
class FakeCommandRunner:
    """A `CommandRunner` that records calls and replays canned responses."""

    calls: list[Call] = field(default_factory=list)
    responders: list[Responder] = field(default_factory=list)
    fail_unmatched: bool = True

    def respond(
        self,
        *needles: str,
        stdout: str | bytes = b"",
        returncode: int = 0,
    ) -> None:
        payload = stdout.encode() if isinstance(stdout, str) else stdout
        self.responders.append(Responder(needles, payload, returncode))

    def run(
        self,
        argv: Sequence[str],
        *,
        stdin: bytes | None = None,
        stdin_path: Path | None = None,
        stdout_path: Path | None = None,
        check: bool = True,
    ) -> CommandResult:
        call = Call(argv=tuple(argv), stdin=stdin, stdin_path=stdin_path, stdout_path=stdout_path)
        self.calls.append(call)
        command = call.text
        for responder in self.responders:
            if all(needle in command for needle in responder.needles):
                call.writes(responder.stdout)
                if check and responder.returncode != 0:
                    raise AssertionError(f"fake failure for {' '.join(call.argv)}")
                return CommandResult(
                    returncode=responder.returncode, stdout=responder.stdout, stderr=b""
                )
        if self.fail_unmatched:
            raise AssertionError(f"unexpected command: {' '.join(call.argv)}")
        return CommandResult(returncode=0, stdout=b"", stderr=b"")

    def matching(self, *needles: str) -> list[Call]:
        """Calls whose rendered command contains every needle, in execution order."""
        return [call for call in self.calls if all(needle in call.text for needle in needles)]

    def index_of(self, *needles: str) -> int:
        for index, call in enumerate(self.calls):
            if all(needle in call.text for needle in needles):
                return index
        raise AssertionError(f"no call matched {needles!r} in {[c.text for c in self.calls]}")


COMPOSE_CONFIG: dict[str, Any] = {
    "name": "seamus-test",
    "services": {
        "postgres": {
            "image": "postgres:16-alpine",
            "environment": {
                "POSTGRES_DB": "gitea",
                "POSTGRES_USER": "gitea",
                "POSTGRES_PASSWORD": "gitea",
            },
        },
        "gitea": {"image": "gitea/gitea:latest"},
        "backend": {
            "image": "seamus-backend:local",
            "environment": {
                "DATABASE_URL": "postgresql+psycopg://seamus:seamus@postgres:5432/seamus",
                "GITEA_ADMIN_USER": "seamus",
                "GITEA_ADMIN_PASSWORD": "seamus-password-123",
            },
            "volumes": [
                {"type": "volume", "source": "backend-workspaces", "target": "/app/workspaces"},
                {"type": "bind", "source": "/root", "target": "/root"},
            ],
        },
    },
    "volumes": {
        "postgres-data": {},
        "gitea-data": {},
        "backend-workspaces": {"name": "seamus-workspaces"},
        "ollama-data": {},
    },
}


def compose_config_json(**overrides: Any) -> str:
    """The compose config payload, with optional top-level overrides."""
    payload = json.loads(json.dumps(COMPOSE_CONFIG))
    payload.update(overrides)
    return json.dumps(payload)


def users() -> list[UserMetadata]:
    return [UserMetadata("seamus", "seamus@seamus.local", True, False, True)]


def orgs() -> list[OrgMetadata]:
    return [OrgMetadata("agent-abc123", "limited")]


def repos() -> list[RepoMetadata]:
    return [
        RepoMetadata(
            owner="agent-abc123",
            name="session-1",
            private=True,
            archived=False,
            mirror=False,
            empty=False,
            default_branch="main",
            head_sha="a" * 40,
            refs=(RepoRef("refs/heads/main", "a" * 40),),
        )
    ]


class FakeGiteaApi(GiteaApi):
    """A `GiteaApi` whose metadata is injected instead of fetched."""

    def __init__(  # noqa: D107 - signature mirrors GiteaApi without network defaults
        self,
        *,
        user_list: list[UserMetadata] | None = None,
        org_list: list[OrgMetadata] | None = None,
        repo_list: list[RepoMetadata] | None = None,
    ) -> None:
        self._user_list = user_list if user_list is not None else users()
        self._org_list = org_list if org_list is not None else orgs()
        self._repo_list = repo_list if repo_list is not None else repos()
        self.verified: list[str] = []

    def list_users(self) -> list[UserMetadata]:
        return list(self._user_list)

    def list_orgs(self) -> list[OrgMetadata]:
        return list(self._org_list)

    def list_repos(self) -> list[RepoMetadata]:
        return list(self._repo_list)

    def verify_repo(self, repo: RepoMetadata) -> RepoMetadata:
        self.verified.append(repo.full_name)
        for candidate in self._repo_list:
            if candidate.full_name == repo.full_name:
                return candidate
        raise AssertionError(f"unknown repo {repo.full_name}")


def state_archive(tmp_path: Path, **manifest_overrides: Any) -> Path:
    """Build a real, checksum-valid state archive for restore tests."""
    stage = tmp_path / "stage"
    for name in (SEAMUS_DUMP, GITEA_DUMP):
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(name.encode())
    volume_path = stage / GITEA_VOLUME_ARCHIVE
    volume_path.parent.mkdir(parents=True, exist_ok=True)
    volume_path.write_bytes(b"volume")
    entries = entry_checksums(stage)

    manifest = dataclasses.replace(
        StateManifest(
            created_at=utc_now_iso(),
            compose_project="seamus-test",
            seamus_repo=SeamusRepoState(
                commit="e" * 40, branch="main", describe="e" * 40, dirty=False
            ),
            versions={"backend": "seamus-backend:local"},
            databases=(
                DatabaseDump(
                    name="seamus",
                    archive=SEAMUS_DUMP,
                    sha256=entries[SEAMUS_DUMP].sha256,
                    size_bytes=entries[SEAMUS_DUMP].size_bytes,
                ),
                DatabaseDump(
                    name="gitea",
                    archive=GITEA_DUMP,
                    sha256=entries[GITEA_DUMP].sha256,
                    size_bytes=entries[GITEA_DUMP].size_bytes,
                ),
            ),
            volumes=(
                VolumeDump(
                    key="gitea-data",
                    actual_name="seamus-test_gitea-data",
                    archive=GITEA_VOLUME_ARCHIVE,
                    includes=("git/repositories",),
                    sha256=entries[GITEA_VOLUME_ARCHIVE].sha256,
                    size_bytes=entries[GITEA_VOLUME_ARCHIVE].size_bytes,
                ),
            ),
            repos=tuple(repos()),
            users=tuple(users()),
            orgs=tuple(orgs()),
            fingerprint=(TableFingerprint(table="agents", columns=(("id", "uuid"),)),),
            counts={"agents": 1, "sessions": 2},
            system_state={"sql_backfill_status": {"completed": True, "schema_version": 3}},
            entries=entries,
            warnings=(),
            excluded=("openbao database",),
        ),
        **manifest_overrides,
    )
    (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
    archive = tmp_path / "state.tar.gz"
    pack_archive(stage, archive)
    return archive
