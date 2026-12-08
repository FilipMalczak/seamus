"""Capture a whole Seamus installation into a single portable state archive."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

from .state_archive import (
    DEFAULT_HELPER_IMAGE,
    EXCLUDED_SURFACES,
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    GITEA_VOLUME_INCLUDES,
    GITEA_VOLUME_KEY,
    MANIFEST_NAME,
    SEAMUS_DUMP,
    CommandRunner,
    ComposeInvocation,
    DatabaseDump,
    GiteaApi,
    Installation,
    OrgMetadata,
    RepoMetadata,
    SeamusRepoState,
    StateArchiveError,
    StateManifest,
    UserMetadata,
    VolumeDump,
    archive_volume,
    compose_invocation,
    discover_image_versions,
    discover_installation,
    dump_database,
    entry_checksums,
    host_url,
    pack_archive,
    published_port,
    read_fingerprint,
    read_repo_state,
    read_system_state,
    read_table_counts,
    running_services,
    sandbox_container_ids,
    utc_now_iso,
    wait_container_healthy,
    wait_http_ok,
    write_manifest,
)

SEAMUS_TABLES = (
    "agents",
    "sessions",
    "attempts",
    "threads",
    "thread_events",
    "thread_external_checkpoints",
    "lg_checkpoints",
    "lg_checkpoint_writes",
    "lg_checkpoint_blobs",
    "lg_blob_data",
    "git_sync_state",
    "git_outbox",
    "diff_cache",
    "llm_usage",
    "system_state",
)


@dataclass(frozen=True, slots=True)
class DumpOptions:
    output: Path
    project_dir: Path = Path(".")
    compose_files: tuple[Path, ...] = (Path("docker-compose.yml"),)
    project: str | None = None
    stop_gitea: bool = False
    restart: bool = True
    helper_image: str = DEFAULT_HELPER_IMAGE


@dataclass(frozen=True, slots=True)
class DumpResult:
    archive: Path
    manifest: StateManifest


def dump_state(
    runner: CommandRunner,
    options: DumpOptions,
    *,
    gitea: GiteaApi | None = None,
    http_probe: Callable[[str], None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> DumpResult:
    """Dump both databases and the Gitea data volume into `options.output`.

    Only the `backend` service and running `sandbox-*` containers stop for the copy; everything
    else keeps running unless `options.stop_gitea` is set. Services stopped here are restarted
    (and waited for) unless `options.restart` is false.
    """
    report = progress or (lambda _msg: None)
    report("discovering installation")
    invocation = compose_invocation(options.project_dir, options.compose_files, options.project)
    installation = discover_installation(runner, invocation)
    warnings: list[str] = []

    repo_state = read_repo_state(runner, invocation.project_dir)
    if repo_state.dirty:
        warnings.append(
            "Seamus clone has uncommitted changes; the archive records commit "
            f"{repo_state.commit[:12]} but those changes are not included "
            f"({', '.join(repo_state.changed_paths)})"
        )

    versions = discover_image_versions(runner, invocation)
    backend_port = published_port(runner, invocation, "backend", 8000)
    gitea_port = published_port(runner, invocation, "gitea", 3000)
    api = gitea or _gitea_client(installation, gitea_port)

    report("querying Gitea metadata")
    users = api.list_users()
    orgs = api.list_orgs()
    repos = api.list_repos()

    active = running_services(runner, invocation)
    stopped: list[str] = []
    if "backend" in active:
        report("stopping backend")
        runner.run(invocation.argv("stop", "backend"))
        stopped.append("backend")
    sandbox_ids = sandbox_container_ids(runner, invocation, installation.workspaces_volume)
    if sandbox_ids:
        report(f"removing {len(sandbox_ids)} running sandbox container(s)")
    for container_id in sandbox_ids:
        runner.run(["docker", "rm", "-f", container_id])
    if sandbox_ids:
        warnings.append(f"removed {len(sandbox_ids)} running sandbox container(s)")
    if options.stop_gitea and "gitea" in active:
        report("stopping gitea")
        runner.run(invocation.argv("stop", "gitea"))
        stopped.append("gitea")
        warnings.append(
            "Gitea was stopped during the dump; its repositories were captured before the stop"
        )

    stage = Path(tempfile.mkdtemp(prefix="seamus-state-dump-"))
    try:
        capture_succeeded = False
        try:
            manifest = _capture(
                runner,
                invocation,
                installation,
                options,
                stage=stage,
                repo_state=repo_state,
                versions=versions,
                users=users,
                orgs=orgs,
                repos=repos,
                warnings=warnings,
                report=report,
            )
            capture_succeeded = True
        finally:
            if options.restart and stopped:
                report(f"restarting services: {', '.join(reversed(stopped))}")
                try:
                    _restart(runner, invocation, stopped, backend_port, http_probe or wait_http_ok)
                except Exception as restart_error:
                    if capture_succeeded:
                        raise
                    report(f"warning: failed to restart services after dump error: {restart_error}")
        report(f"packing archive {options.output}")
        pack_archive(stage, options.output)
    finally:
        shutil.rmtree(stage, ignore_errors=True)
    return DumpResult(archive=options.output, manifest=manifest)


def _gitea_client(installation: Installation, gitea_port: int | None) -> GiteaApi:
    if gitea_port is None:
        raise StateArchiveError(
            "could not determine the published Gitea port; pass --compose-file so the port "
            "mapping is visible"
        )
    return GiteaApi(
        host_url(gitea_port),
        installation.gitea_admin_user,
        installation.gitea_admin_password,
    )


def _capture(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    installation: Installation,
    options: DumpOptions,
    *,
    stage: Path,
    repo_state: SeamusRepoState,
    versions: dict[str, str],
    users: Sequence[UserMetadata],
    orgs: Sequence[OrgMetadata],
    repos: Sequence[RepoMetadata],
    warnings: list[str],
    report: Callable[[str], None],
) -> StateManifest:
    user = installation.postgres_user
    report(f"dumping database {installation.seamus_db!r}")
    dump_database(runner, invocation, user, installation.seamus_db, stage / SEAMUS_DUMP)
    fingerprint = read_fingerprint(runner, invocation, user, installation.seamus_db)
    tables = tuple(table.table for table in fingerprint)
    counts = read_table_counts(runner, invocation, user, installation.seamus_db, tables)
    system_state = read_system_state(runner, invocation, user, installation.seamus_db)
    report(f"dumping database {installation.postgres_db!r}")
    dump_database(runner, invocation, user, installation.postgres_db, stage / GITEA_DUMP)

    gitea_volume = installation.volumes.get(
        GITEA_VOLUME_KEY, f"{installation.project}_{GITEA_VOLUME_KEY}"
    )
    report(f"archiving volume {gitea_volume!r}")
    archive_volume(
        runner,
        gitea_volume,
        GITEA_VOLUME_INCLUDES,
        stage / GITEA_VOLUME_ARCHIVE,
        helper_image=options.helper_image,
    )

    entries = entry_checksums(stage)
    seamus_checksum = entries[SEAMUS_DUMP]
    gitea_checksum = entries[GITEA_DUMP]
    volume_checksum = entries[GITEA_VOLUME_ARCHIVE]
    manifest = StateManifest(
        created_at=utc_now_iso(),
        compose_project=installation.project,
        seamus_repo=repo_state,
        databases=(
            DatabaseDump(
                name=installation.seamus_db,
                archive=SEAMUS_DUMP,
                sha256=seamus_checksum.sha256,
                size_bytes=seamus_checksum.size_bytes,
            ),
            DatabaseDump(
                name=installation.postgres_db,
                archive=GITEA_DUMP,
                sha256=gitea_checksum.sha256,
                size_bytes=gitea_checksum.size_bytes,
            ),
        ),
        volumes=(
            VolumeDump(
                key=GITEA_VOLUME_KEY,
                actual_name=gitea_volume,
                archive=GITEA_VOLUME_ARCHIVE,
                includes=GITEA_VOLUME_INCLUDES,
                sha256=volume_checksum.sha256,
                size_bytes=volume_checksum.size_bytes,
            ),
        ),
        repos=tuple(repos),
        users=tuple(users),
        orgs=tuple(orgs),
        fingerprint=fingerprint,
        counts=counts,
        system_state=system_state,
        entries=entries,
        versions=versions,
        warnings=tuple(warnings),
        excluded=EXCLUDED_SURFACES,
    )
    write_manifest(manifest, stage / MANIFEST_NAME)
    return manifest


def _restart(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    stopped: Sequence[str],
    backend_port: int | None,
    probe: Callable[[str], None],
) -> None:
    for service in reversed(stopped):
        runner.run(invocation.argv("up", "-d", "--no-deps", service))
        wait_container_healthy(runner, invocation, service)
    if "backend" in stopped and backend_port is not None:
        probe(f"{host_url(backend_port)}/health")


def default_output(project: str | None) -> Path:
    stamp = utc_now_iso().replace("-", "").replace(":", "")
    label = project or "seamus"
    return Path(f"seamus-state-{label}-{stamp}.tar.gz")
