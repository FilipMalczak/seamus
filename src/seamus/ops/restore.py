"""Restore a Seamus installation from a state archive."""

from __future__ import annotations

import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

from .state_archive import (
    DEFAULT_HELPER_IMAGE,
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    GITEA_VOLUME_KEY,
    SEAMUS_DUMP,
    CommandRunner,
    ComposeInvocation,
    GiteaApi,
    Installation,
    StateArchiveError,
    StateManifest,
    checkout_commit,
    compare_refs,
    compose_invocation,
    diff_fingerprint,
    discover_installation,
    drop_public_objects,
    host_url,
    published_port,
    read_database_owner,
    read_fingerprint,
    read_repo_state,
    read_system_state,
    read_table_counts,
    reassign_ownership,
    restore_database,
    restore_volume,
    running_services,
    sandbox_container_ids,
    unpack_archive,
    wait_container_healthy,
    wait_http_ok,
)

GitMismatch = Literal["warn", "checkout"]


class RestoreRefused(StateArchiveError):
    """The restore was refused before mutating anything."""

    def __init__(self, message: str, *, plan: str) -> None:
        self.plan = plan
        super().__init__(f"{message}\n\n{plan}")


@dataclass(frozen=True, slots=True)
class RestoreOptions:
    archive: Path
    project_dir: Path = Path(".")
    compose_files: tuple[Path, ...] = (Path("docker-compose.yml"),)
    project: str | None = None
    git_mismatch: GitMismatch = "warn"
    force: bool = False
    restart: bool = True
    helper_image: str = DEFAULT_HELPER_IMAGE


@dataclass(frozen=True, slots=True)
class RestoreReport:
    manifest: StateManifest
    hard_failures: tuple[str, ...]
    warnings: tuple[str, ...]

    @property
    def ok(self) -> bool:
        return not self.hard_failures


def destructive_plan(manifest: StateManifest) -> str:
    """Describe exactly what a restore overwrites, derived from the archive alone."""
    lines = [
        "This restore will:",
        "  - stop the backend, gitea, and any running sandbox containers",
    ]
    for dump in manifest.databases:
        lines.append(f"  - drop and replace database {dump.name!r}")
    for volume in manifest.volumes:
        lines.append(f"  - replace the contents of volume {volume.actual_name!r}")
    lines += [
        "  - restart gitea and the backend",
        "  - leave the openbao database, openbao-auth, ollama-data, seamus-workspaces, and",
        "    OpenSandbox volumes untouched, so vault secrets and sandbox state survive",
        "",
        "Archived project: " + manifest.compose_project,
        "Archived at: " + manifest.created_at,
        "Archive format version: " + str(manifest.format_version),
        "",
        "Re-run with --force to proceed.",
    ]
    return "\n".join(lines)


def restore_state(
    runner: CommandRunner,
    options: RestoreOptions,
    *,
    gitea: GiteaApi | None = None,
    http_probe: Callable[[str], None] | None = None,
    progress: Callable[[str], None] | None = None,
) -> RestoreReport:
    """Apply `options.archive` to the compose installation, verifying the result.

    The archive is unpacked and checksum-verified first. Unless `options.force` is set, the
    function refuses before touching the installation, after printing the destructive plan.
    Hard divergence (table counts, system state, repository refs) is reported, not hidden.
    """
    report = progress or (lambda _msg: None)
    stage = Path(tempfile.mkdtemp(prefix="seamus-state-restore-"))
    try:
        report(f"unpacking and verifying {options.archive}")
        manifest = _unpack(options.archive, stage)
        if not options.force:
            raise RestoreRefused(
                "refusing to restore without --force",
                plan=destructive_plan(manifest),
            )

        report("discovering installation")
        invocation = compose_invocation(options.project_dir, options.compose_files, options.project)
        installation = discover_installation(runner, invocation)

        warnings: list[str] = []
        hard_failures: list[str] = []

        _align_git_clone(runner, options, manifest, warnings)
        _warn_about_env(options.project_dir, warnings)

        report("starting postgres")
        runner.run(invocation.argv("up", "-d", "postgres"))
        wait_container_healthy(runner, invocation, "postgres")
        _warn_about_schema_drift(runner, invocation, installation, manifest, warnings)

        report("stopping services")
        _stop_services(runner, invocation, installation)
        _restore_databases(runner, invocation, installation, stage, report)
        gitea_volume = _gitea_volume_name(installation)
        report(f"restoring volume {gitea_volume!r}")
        restore_volume(
            runner,
            gitea_volume,
            stage / GITEA_VOLUME_ARCHIVE,
            helper_image=options.helper_image,
        )
        report("verifying database state")
        _verify_database_state(runner, invocation, installation, manifest, hard_failures)

        if options.restart:
            report("starting gitea")
            runner.run(invocation.argv("up", "-d", "gitea"))
            wait_container_healthy(runner, invocation, "gitea")
            report("verifying gitea metadata")
            _verify_gitea(runner, invocation, installation, manifest, gitea, hard_failures)
            report("starting backend")
            runner.run(invocation.argv("up", "-d", "backend"))
            wait_container_healthy(runner, invocation, "backend")
            report("verifying backend health")
            _verify_backend_health(runner, invocation, http_probe or wait_http_ok, hard_failures)
        else:
            warnings.append(
                "gitea and backend were not started (--no-restart); repository refs and "
                "backend health were not verified"
            )

        return RestoreReport(
            manifest=manifest,
            hard_failures=tuple(hard_failures),
            warnings=tuple(warnings),
        )
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def _unpack(archive: Path, stage: Path) -> StateManifest:
    try:
        return unpack_archive(archive, stage)
    except StateArchiveError as error:
        raise RestoreRefused(
            f"cannot restore from {archive}: {error}",
            plan="The archive was not applied; nothing was changed.",
        ) from error


def _align_git_clone(
    runner: CommandRunner,
    options: RestoreOptions,
    manifest: StateManifest,
    warnings: list[str],
) -> None:
    expected = manifest.seamus_repo
    state = read_repo_state(runner, options.project_dir)
    if state.commit == expected.commit:
        return
    if options.git_mismatch == "warn":
        warnings.append(
            f"Seamus clone is at {state.commit[:12]} but the archive was created at "
            f"{expected.commit[:12]} ({expected.describe}); the restored state may expect "
            "different code"
        )
        return
    try:
        checkout_commit(runner, options.project_dir, expected.commit)
    except StateArchiveError as error:
        raise RestoreRefused(
            "cannot check out the archived Seamus commit",
            plan=str(error),
        ) from error
    warnings.append(f"checked the Seamus clone out at {expected.commit[:12]} ({expected.describe})")


def _warn_about_env(project_dir: Path, warnings: list[str]) -> None:
    if not (project_dir / ".env").is_file():
        warnings.append(
            "no .env file in the project directory; configuration is not part of the archive "
            "and must be recreated separately"
        )


def _warn_about_schema_drift(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    installation: Installation,
    manifest: StateManifest,
    warnings: list[str],
) -> None:
    try:
        actual = read_fingerprint(
            runner, invocation, installation.postgres_user, installation.seamus_db
        )
    except StateArchiveError as error:
        warnings.append(
            f"could not read the live database schema fingerprint ({error}); "
            "skipping drift detection"
        )
        return
    if not actual:
        warnings.append(
            f"database {installation.seamus_db!r} has no tables yet; skipping schema "
            "drift detection"
        )
        return
    drifts = diff_fingerprint(manifest.fingerprint, actual)
    warnings.extend(f"schema drift: {message}" for message in drifts)


def _stop_services(
    runner: CommandRunner, invocation: ComposeInvocation, installation: Installation
) -> None:
    active = running_services(runner, invocation)
    for service in ("backend", "gitea"):
        if service in active:
            runner.run(invocation.argv("stop", service))
    for container_id in sandbox_container_ids(runner, invocation, installation.workspaces_volume):
        runner.run(["docker", "rm", "-f", container_id])


def _restore_databases(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    installation: Installation,
    stage: Path,
    report: Callable[[str], None],
) -> None:
    user = installation.postgres_user
    databases = (
        (installation.postgres_db, GITEA_DUMP),
        (installation.seamus_db, SEAMUS_DUMP),
    )
    owners = {
        database: read_database_owner(runner, invocation, user, database)
        for database, _archive in databases
    }
    for database, archive in databases:
        report(f"restoring database {database!r}")
        drop_public_objects(runner, invocation, user, database)
        restore_database(runner, invocation, user, database, stage / archive)
    for database, _archive in databases:
        report(f"reassigning database ownership for {database!r}")
        reassign_ownership(runner, invocation, user, database, user, owners[database])


def _verify_database_state(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    installation: Installation,
    manifest: StateManifest,
    hard_failures: list[str],
) -> None:
    user = installation.postgres_user
    counts = read_table_counts(
        runner, invocation, user, installation.seamus_db, tuple(manifest.counts)
    )
    for table, expected_rows in sorted(manifest.counts.items()):
        actual = counts.get(table)
        if actual is None:
            hard_failures.append(f"table {table!r} is missing after the restore")
        elif actual != expected_rows:
            hard_failures.append(
                f"table {table!r} has {actual} rows after the restore, expected {expected_rows}"
            )

    state = read_system_state(runner, invocation, user, installation.seamus_db)
    for key, expected_value in sorted(manifest.system_state.items()):
        if key not in state:
            hard_failures.append(f"system_state key {key!r} is missing after the restore")
        elif state[key] != expected_value:
            hard_failures.append(
                f"system_state key {key!r} differs after the restore: "
                f"{state[key]!r} != {expected_value!r}"
            )


def _verify_gitea(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    installation: Installation,
    manifest: StateManifest,
    gitea: GiteaApi | None,
    hard_failures: list[str],
) -> None:
    port = published_port(runner, invocation, "gitea", 3000)
    if gitea is None:
        if port is None:
            hard_failures.append(
                "could not determine the published Gitea port; users, organizations, and "
                "repositories were not verified"
            )
            return
        gitea = GiteaApi(
            host_url(port),
            installation.gitea_admin_user,
            installation.gitea_admin_password,
        )

    actual_users = {user.login for user in gitea.list_users()}
    expected_users = {user.login for user in manifest.users}
    for login in sorted(expected_users - actual_users):
        hard_failures.append(f"Gitea user {login!r} is missing after the restore")
    for login in sorted(actual_users - expected_users):
        hard_failures.append(f"Gitea has unexpected user {login!r} after the restore")

    actual_orgs = {org.name for org in gitea.list_orgs()}
    expected_orgs = {org.name for org in manifest.orgs}
    for name in sorted(expected_orgs - actual_orgs):
        hard_failures.append(f"Gitea organization {name!r} is missing after the restore")
    for name in sorted(actual_orgs - expected_orgs):
        hard_failures.append(f"Gitea has unexpected organization {name!r} after the restore")

    actual_repos = {repo.full_name: repo for repo in gitea.list_repos()}
    expected_repos = {repo.full_name: repo for repo in manifest.repos}
    for full_name in sorted(expected_repos):
        if full_name not in actual_repos:
            hard_failures.append(f"repository {full_name!r} is missing after the restore")
            continue
        live = gitea.verify_repo(actual_repos[full_name])
        hard_failures.extend(compare_refs(expected_repos[full_name], live))
    for full_name in sorted(set(actual_repos) - set(expected_repos)):
        hard_failures.append(f"Gitea has unexpected repository {full_name!r} after the restore")


def _verify_backend_health(
    runner: CommandRunner,
    invocation: ComposeInvocation,
    probe: Callable[[str], None],
    hard_failures: list[str],
) -> None:
    port = published_port(runner, invocation, "backend", 8000)
    if port is None:
        hard_failures.append(
            "could not determine the published backend port; /health was not verified"
        )
        return
    try:
        probe(f"{host_url(port)}/health")
    except StateArchiveError as error:
        hard_failures.append(f"backend health check failed: {error}")


def _gitea_volume_name(installation: Installation) -> str:
    return installation.volumes.get(GITEA_VOLUME_KEY, f"{installation.project}_{GITEA_VOLUME_KEY}")
