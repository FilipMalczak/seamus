# 0098: Whole-Installation State Dump & Restore

## Status

Accepted

## Context

Seamus state is spread across two PostgreSQL databases (`seamus` and `gitea`), the `${project}_gitea-data` volume (bare Git repositories, attachments, avatars, LFS objects), and the code checkout itself. Recreating a working installation by hand meant replaying schema migrations, re-seeding Gitea, and hoping repository refs matched the conversations still referenced by `sessions`/`attempts`.

There was no supported way to move an installation between hosts, take a snapshot before an invasive migration, or reset an environment to a known-good archive. Backups existed only as untested operator folklore.

Two constraints shaped the design:

1. The vault (`openbao` database and volume) is key material, not portable state. Copying it silently would move secrets across machines and make the archive a credential leak.
2. Workspace volumes (`seamus-workspaces`), `ollama-data`, OpenSandbox volumes, and `.env` are either reconstructible, host-specific, or deliberately secret. They are out of scope.

## Decision

1. Add a stdlib-only operator package `src/seamus/ops/` (`state_archive.py`, `dump.py`, `restore.py`) plus two CLIs, `scripts/dump_state.py` and `scripts/restore_state.py`, that produce and consume a single `.tar.gz` **state archive**.
2. Define the archive contents as: `manifest.json`, `dumps/gitea.pgdump`, `dumps/seamus.pgdump`, and `volumes/gitea-data.tar.gz` (only `git/repositories`, `gitea/attachments`, `gitea/avatars`, `gitea/lfs`; caches and logs are skipped). The manifest records the format name/version, archive timestamp, compose project, the Seamus clone commit/branch/describe/dirty set, discovered image versions, both database dumps, the volume dump, Gitea users/orgs/repos with ref shas, the Seamus schema fingerprint (table → column signature), per-table row counts, targeted `system_state` keys, per-entry SHA-256 checksums, warnings, and the explicit exclusion list.
3. Populate everything through injected seams rather than by importing the application: `CommandRunner` (implemented by `SubprocessRunner`) is the only process boundary, `GiteaApi` the only HTTP boundary, and an injectable `http_probe` covers health waiting. Both CLIs therefore run under a bare `python3` without FastAPI or any project dependency, and tests drive them with a fake runner instead of Docker.
4. Discover the installation from `docker compose ... config --format json` (`compose_invocation` → `discover_installation`) rather than from `docker-compose.yml` text: the project name, Postgres user/database names, admin credentials, published ports, and the real (possibly prefixed) volume names all come from resolved configuration. All compose invocations run with `COMPOSE_ENV_FILES=/dev/null` so an ambient `.env` cannot silently change what the CLI is operating on.
5. Dumping uses the minimal stop set: only `backend` and running `sandbox-*` containers are stopped (`gitea` optionally via `--stop-gitea`), then `pg_dump -Fc --no-owner --no-privileges` runs for `seamus` and `gitea`, the Gitea volume is streamed out through a `postgres:16-alpine` helper container (`--helper-image`), and stopped services are restarted and awaited for health unless `--no-restart` is given.
6. Restoring is destructive and therefore gated: the archive is unpacked and checksum-verified first, and without `--force` the restore prints a destructive plan derived from the manifest alone and exits 2 having touched nothing. With `--force` it drops and replaces every object in the `public` schema of both databases (the same `DROP` DDL `run.sh` uses, preserving `vault_kv_store`/`vault_ha_locks`), replays the dumps, reassigns ownership to the original role, replaces the Gitea volume contents, then verifies.
7. Verification is a first-class output, not a log line: the restore compares per-table row counts, the archived `system_state` entries, Gitea users/orgs/repositories and their ref shas, and backend `/health`, reporting each divergence in `RestoreReport.hard_failures` (exit 1). Recoverable mismatches — schema drift, a missing `.env`, a Seamus commit mismatch — are warnings only. `--git-mismatch checkout` optionally detaches the clone at the archived commit instead of warning.
8. Also archive and verify `system_state` deliberately: state such as `sql_backfill_status` must survive a restore so the backend does not re-run completed backfills against restored data.
9. Extend `tests/restart/driver.py` with a seventh scenario, `state-dump-restore-roundtrip`, that dumps the live isolated stack, asserts the `--force` refusal, restores, and asserts sessions, message bubbles, conversation text, and Gitea repository refs are byte-for-byte unchanged.

## Consequences

### Positive
- A whole installation moves, snapshots, and rolls back with two commands, and the archive is self-describing (versions, fingerprint, counts, checksums) rather than opaque tarballs.
- The restore refuses before mutating anything and proves the result afterwards, so a partial restore is loud instead of silent.
- Vault secrets, workspaces, model caches, and `.env` cannot leak into an archive by accident; the exclusion list is written into every manifest.
- Because the tooling is stdlib-only and dependency-injected, it runs on a host that cannot import Seamus and is fully unit-testable without Docker.

### Trade-offs
- Backup scope is deliberately partial: restoring an archive into a fresh host still requires the `.env`, the vault, and workspace volumes to be brought over separately, and the restore only warns about them.
- Restores are whole-installation and offline-ish: services stop, tables are dropped rather than merged, and there is no incremental or single-agent export.
- The Gitea volume is copied through a helper container, which needs the image to be pullable at dump and restore time.
- Schema drift is detected but not reconciled; restoring an archive from a newer schema into older code produces warnings and may still need migrations.
- The new CLI surface (both scripts and their flags) must be kept in sync with compose changes, and the round-trip scenario is only exercised by the Docker `--restart` suite.