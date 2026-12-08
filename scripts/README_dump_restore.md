> Not really a README - Ive asked Seamus how to use these.

Everything below was verified against the implementation in this repo (`dcfaf15`, branch `0098-state-dump-and-restore`).

## Prerequisites

| Requirement | Why |
|---|---|
| **Python ≥ 3.12** (`python3 --version`) | `seamus.ops` uses the PEP 695 `type` statement; `pyproject.toml` sets `requires-python = ">=3.12"`. No `uv`/venv and no installed deps needed — the scripts prepend `src/` to `sys.path` and import only the stdlib. |
| **Docker daemon + Compose v2** (`docker info`, `docker compose version`) | Installation is discovered via `docker compose config --format json`; all work runs through `docker compose exec`, `docker run`, `docker rm`. |
| **A running Seamus stack** (`postgres` and `gitea` healthy) for **dump** | The dump reads live databases and the Gitea API. |
| **A started stack** for **restore** | The tool runs `up -d postgres` itself, but Gitea/DB bootstrap (`seamus-db-init`, `openbao-db-init`, admin user) comes from a normal `./run.sh`. On a brand-new host, run `./run.sh` once first. |
| **Same Compose project** | `COMPOSE_PROJECT_NAME` must resolve to the installation you mean (default: sanitized directory name). Override with `--project`. |
| **Free disk ≈ 2× (both DBs + `gitea-data`)** | The archive is uncompressed-content `pg_dump -Fc` (already compressed) plus a gzipped volume tar. |
| **Repo root as cwd** (or `--project-dir`) | `docker-compose.yml` (and any `--compose-file`) resolve relative to `--project-dir`, default `.`. |

One deliberate behavior to know: the tool sets `COMPOSE_ENV_FILES=/dev/null` for every `docker compose` call, exactly like `run.sh`. Ambient `.env` files therefore **never** re-interpolate `${POSTGRES_USER}` etc. — discovery reflects the real Compose defaults, not your `.env`.

## Dump

```bash
cd /path/to/seamus

python3 scripts/dump_state.py \
  --output "/var/backups/seamus-state-$(date -u +%Y%m%dT%H%M%SZ).tar.gz"
```

Default output if you omit `--output` is `./seamus-state-<project>-<UTC stamp>.tar.gz`.

Variants:

```bash
# Fully quiescent copy (also stops Gitea; slower, ~zero write risk)
python3 scripts/dump_state.py --stop-gitea --output /var/backups/state.tar.gz

# Non-default project / overlay compose files, and never touch the running stack again
python3 scripts/dump_state.py \
  --project seamus-restart-test-1234 \
  --compose-file docker-compose.yml \
  --compose-file tests/restart/docker-compose.restart.yml \
  --no-restart \
  --output /var/backups/state.tar.gz
```

What it does to your stack: stops **only** `backend`, `docker rm -f`'s running `sandbox-*` containers, then restarts and health-checks them (unless `--no-restart`). **In-flight agent turns are interrupted.**

Inspecting what you got (no Python needed):

```bash
tar -tzf state.tar.gz                      # 4 members
tar -xOzf state.tar.gz manifest.json | python3 -m json.tool | less
```

The manifest is your provenance record: commit, image versions, Gitea users/orgs/repos with ref SHAs, schema fingerprint, per-table counts, `system_state`, per-member checksums, and the explicit exclusion list.

## Restore

```bash
cd /path/to/seamus

# 1) Dry run: exit code 2, prints exactly what would be destroyed. Mutates nothing.
python3 scripts/restore_state.py /var/backups/state.tar.gz

# 2) Actually apply it.
python3 scripts/restore_state.py /var/backups/state.tar.gz --force
```

Exit codes: `0` success (warnings may still be printed on stderr), `2` refused (`--force` missing, or archive unreadable/tampered), `1` failure **or** post-restore verification hard failure.

Useful variants:

```bash
# Same project name (required whenever COMPOSE_PROJECT_NAME differs from the archive's)
python3 scripts/restore_state.py state.tar.gz --force --project seamus-restart-test-1234

# Different checkout than the one that produced the archive
python3 scripts/restore_state.py state.tar.gz --force \
  --project-dir /srv/seamus-0098 \
  --git-mismatch checkout      # detach the clone at the archived commit instead of warning

# Debugging: leave Gitea/backend down and skip ref + health verification
python3 scripts/restore_state.py state.tar.gz --force --no-restart
```

Restore drops and replaces every object in the `public` schema of **both** `seamus` and `gitea`, replaces the `*_gitea-data` volume contents, restores original object ownership, and then verifies row counts, `system_state` values, Gitea users/orgs/repos + ref SHAs, and backend `/health`. `vault_kv_store`/`vault_ha_locks` are explicitly preserved, so **your vault secrets survive**.

### Restore onto a fresh host

```bash
git clone <repo> seamus && cd seamus
./run.sh                                   # creates DBs, volumes, Gitea admin
cp /backups/.env .env                      # NOT in the archive — recreate or copy it by hand
python3 scripts/restore_state.py /backups/state.tar.gz --force
```

## Caveats worth remembering

- **`.env` is never archived.** Expect a warning on restore; supply the file yourself.
- Also out of scope by design: the OpenBao database/volume, `seamus-workspaces`, `ollama-data`, OpenSandbox volumes. They **survive** a restore rather than being reset — so a restored workspace volume may reference sessions that no longer exist.
- The Gitea volume is tarred through `--helper-image` (default `postgres:16-alpine`), which must be pullable at dump **and** restore time.
- Schema drift is detected but not reconciled: restoring a newer-schema archive into older code warns and may need migrations.
- Only the `gitea-data` subtree `git/repositories`, `gitea/attachments`, `gitea/avatars`, `gitea/lfs` is captured — caches and logs are skipped.

## Where to find this in the future

| Location | Contents |
|---|---|
| `python3 scripts/dump_state.py --help` / `... restore_state.py --help` | Authoritative flag list + the exclusion note |
| `FEATURES.md` § **16. Installation State Dump & Restore** (line 374) and `#### State Archive Scripts` flag table (line 414) | User-facing capability overview + all flags and exit codes |
| `decisions/0098-state-dump-and-restore.md` | Why: archive scope, exclusions, drop/replace semantics, `--force`, `--git-mismatch`, minimal stop set, non-goals |
| `knowledge/requirements.md` **REQ-065** | The contract in one paragraph |
| `knowledge/invariants.md` **INV-080** | The five non-negotiables: exact 4-member scope, checksums, zero-mutation `--force` refusal, vault preservation, verification |
| `knowledge/vocabulary.md` → *State Archive*, *State Manifest*, *Restore Verification* | Terminology |
| `knowledge/architecture.md` component **20** and `knowledge/abstractions.md` → *State Archive Subsystem* | Module map and public API |
| `knowledge/conventions.md` → Container Orchestration bullet | The stdlib-only / `CommandRunner` / `COMPOSE_ENV_FILES=/dev/null` rules |
| `knowledge/backlog.md` → **Deferred** | Vault/workspace inclusion, incremental exports (what is *not* supported yet) |
| `src/seamus/ops/{state_archive,dump,restore}.py` | Implementation |
| `tests/restart/driver.py` scenario `state-dump-restore-roundtrip` | Live end-to-end example; run via `./test.sh --restart` |