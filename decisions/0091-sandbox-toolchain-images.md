# 0091. Sandbox Toolchain Images: SDKMAN/pyenv/nvm, Checkpointed Manifests, and Harness-Driven Reconciliation

Date: 2026-12-04

## Status

Accepted

> Amends [0043-dedicated-developer-sandbox-image](./0043-dedicated-developer-sandbox-image.md): the package list and capability manifest described there are replaced by the managed toolchains below.

## Context

Decision [0043](./0043-dedicated-developer-sandbox-image.md) baked one unmanaged runtime per language into `opensandbox/Dockerfile.sandbox`: Ubuntu's `python3` (3.12.3), `nodejs` (18.19.1, EOL) and `npm` from apt, plus a static `uv`. Agents therefore could not choose a language version, could not install a second one without polluting the image, and had no reproducible record of which versions a session expected. Three concrete failures followed:

1. **No version selection.** A repository pinning Python 3.13 or Node 22 could not be served without rebuilding and redeploying the image.
2. **No reproducibility.** A sandbox recreated after a container loss silently reverted to whatever the image happened to contain; nothing recorded the versions the session had been using.
3. **No state to restore.** Only `/workspace` is Git-tracked (`INV-017`), so manager state inside `/opt/*` is container-ephemeral by design.

Three environment facts constrain any solution, verified in a throwaway Ubuntu 24.04 container:

- **The image entrypoint never runs.** `SandboxSync.create()` defaults to `["tail", "-f", "/dev/null"]`, so an in-image "install at container start" hook is impossible; reconciliation must be harness-driven.
- **The harness overrides `PATH` at creation.** `SeamusOpenSandboxBackend._ensure_sandbox()` passes an explicit `PATH`, so an image `ENV PATH` alone can never make manager binaries visible.
- **No native `git`.** `INV-071` and `tests/test_git_shim_and_push.py` require the literal absence of a `git` package; every manager must therefore install from an archive or a script, never a checkout.

## Decision

### 1. Three dedicated version managers, one runtime per language

SDKMAN manages Java, pyenv manages Python, nvm manages Node. The apt packages `python3`, `python3-minimal`, `python3-pip`, `python3-venv`, `nodejs` and `npm` are removed, so exactly one managed runtime per language can be selected and there is no second, unversioned `python3`/`node` shadowing the managed one. `uv`/`uvx` remain, copied from `ghcr.io/astral-sh/uv:latest`.

All three managers install without `git`:

- pyenv `2.6.30` from the GitHub release tarball, which bundles `plugins/python-build`.
- nvm `0.41.0` via its installer with `METHOD=script`, which fetches raw shell files instead of cloning.
- SDKMAN `5.24.0` from the broker CLI zip plus the state files (`var/candidates`, `var/platform`, `var/version`, `var/version_native`, `etc/config`) that `get.sdkman.io` would otherwise write.

Manager commands are reachable through `PATH` plus the `/usr/local/bin/{sdk,nvm,pyenv}` wrappers, because `execd` sessions are non-interactive and never source a profile. `sdk` runs with `set +u` around its init script (which reads unbound positional parameters) and nvm exports `NVM_SYMLINK_CURRENT=true` so `$NVM_DIR/current` tracks `nvm use`.

### 2. Prebuilt CPython registered into pyenv

A faithful `python-build` source build of CPython 3.13.13 costs **10 min 39 s** per cold image build (342 MB), while CI rebuilds the image from a cold cache on every run against a 25-minute restart-suite timeout. Instead, `uv python install --no-bin` fetches a prebuilt CPython in **1.4–5.7 s** (104 MB), which is then moved into `$PYENV_ROOT/versions/<version>` and registered with `pyenv rehash` + `pyenv global`. pyenv then treats it as a normal version: shims, `python -m venv`, `pip`, and `ssl`/`sqlite3`/`lzma`/`bz2`/`ctypes`/`readline`/`zlib` all work. Only `_gdbm` is missing (tracked in the backlog).

A plain directory move, not a symlink and not `uv python install -i <dir>`, is required: it makes `sys.prefix` follow the new location and gives `versions/<version>/bin/` real contents. The pyenv build dependencies stay installed (~19.7 MB) so an in-session `pyenv install <version>` can still compile from source.

### 3. The manifest is checkpoint-tracked; the image bakes defaults

`ToolchainManifest` (`java`, `python`, `node`) is added to `AgentConfig.toolchains`, so the desired set is checkpointed with the rest of the session config in `agent/config/config.json` and SQL, and survives both sandbox recreation and harness restart. Its field defaults mirror `opensandbox/toolchains.json` exactly, so `ToolchainManifest()` denotes precisely the image's baked set.

`opensandbox/toolchains.json` remains the image default set, consumed at build time. A bare `seamus-sandbox` is usable with zero configuration, and the common case needs no network. Manager versions are deliberately *not* part of the manifest: re-pinning a manager would imply reinstalling it, which reconciliation does not do.

### 4. One reconciler script for build and runtime

`opensandbox/seamus-toolchains.sh` is installed as `/usr/local/bin/seamus-toolchains` and runs both at image build time and at sandbox creation:

- `ensure [--java V] [--python V] [--node V] [--no-install]` — per tool: if the version directory exists, select it as the manager default; if not, install it (`sdk install` / `nvm install` / `uv python install` into pyenv) and then select it. Presence is checked by **directory**, never by parsing `java -version`, because that prints `21.0.13.1` while the SDKMAN identifier is `21.0.13.1+2-tem`.
- `verify` — probe-only: run the resulting commands and compare, never install and never source a manager. A tool that is absent entirely reports `unavailable` instead of aborting the run.
- `describe [--json]` — emit the capability catalog (manager versions plus each tool's probed version and usage synopsis) read from `/etc/seamus-tool-catalog.json`.

Because the same script handles both paths, the image build gate and the runtime reconciliation cannot drift.

### 5. Harness-driven reconciliation before the agent gets control

`SeamusOpenSandboxBackend` accepts `toolchains` and, right after a successful create (and again after any recovery/recreate), runs `seamus-toolchains ensure` through `super().execute(...)`:

- `super().execute` rather than `self.execute`, because the latter wraps `run_with_recovery`, which re-enters `_ensure_sandbox` while the lifecycle lock is held.
- A `_reconciling_toolchains` guard breaks the remaining re-entry cycle through the `_sandbox` property.
- `_toolchains_reconciled` is set only after success, and reset in both `_reset_stale_sandbox` and `destroy()`, so a failed reconciliation gates the turn and retries next turn, and a deliberately destroyed container reconciles again when it is replaced.
- A generous `TOOLCHAIN_RECONCILE_TIMEOUT` (900 s) accommodates a genuine network install (Java ≈350 MB).
- Images without the reconciler are tolerated: a presence probe failing marks the session reconciled and logs at INFO, so custom `sandbox_image` values keep working.

`toolchains=None` means "image defaults, do not reconcile", preserving pre-manifest behaviour for legacy sessions and custom images.

### 6. `PATH` and `PYENV_VERSION` are supplied by the harness

A single `SANDBOX_PATH` constant in `src/seamus/harness/sandbox.py` is passed as the create-time `PATH` and mirrored verbatim by the image's `ENV PATH`, with manager directories ahead of `/usr/local/*`:

```text
/opt/seamus/bin:/opt/pyenv/shims:/opt/pyenv/bin:/opt/nvm/current/bin:/opt/sdkman/candidates/java/current/bin:/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin
```

A `/usr/local/bin` symlink farm was rejected: it would make symlinks authoritative instead of the managers, and would mask version switches.

`PYENV_VERSION` is also set at create time to the manifest's Python. Without it, pyenv shims honour a repository-local `.python-version`, and with apt Python removed a checkout pinning an uninstalled version makes `python3` exit 1 with no output.

### 7. The capability catalog is two-tiered and appears in the system prompt

`AgentConfig.toolchains` and the sandbox backend feed a `toolchain_catalog` prompt section so the agent discovers available commands and their versions without probing:

- **Tier 1 (declarative, zero I/O)**: built from the manifest and curated descriptions, so it is available before any container exists and is what the first prompt renders. Custom images get no section at all rather than unverifiable claims.
- **Tier 2 (probed)**: `seamus-toolchains describe --json`, cached after reconciliation; malformed or failed output silently keeps tier 1.
- The Git shim entry is generated from `_LOCAL_ALLOWED_VERBS`, so the prompt can neither advertise a verb the shim rejects nor omit one it accepts.
- `apply_catalog_caps` bounds the section (32 entries / 4096 chars) so adding sandbox tooling can never grow the system prompt without limit.

## Consequences

### Positive

- A session declares its Java, Python, and Node versions once; any container it runs in is reconciled to them before the first turn, including after a checkpoint restore into an empty sandbox.
- Python, Node, and Java versions are independently selectable, and adding a version needs no image rebuild (an in-session `install` still works, and reconciliation installs missing versions on demand).
- The image build is fast (~6 s of Python provisioning instead of ~10.6 min) and self-checking: the build runs the same `ensure`/`verify` gate the runtime uses, so drift between `toolchains.json` and the manager state fails the build.
- Manager state stays out of Git; only the small manifest is tracked, satisfying `INV-017` while keeping `/workspace` purely deliverable space.

### Trade-offs

- The image grows to ≈0.8–1.0 GB (Java 346 MB, Node 203 MB, Python 104 MB, plus base).
- The prebuilt CPython lacks `_gdbm`.
- A manifest naming a version the image lacks makes the first turn download several hundred megabytes, bounded by a 900 s timeout and surfaced as a hard failure rather than a silent mismatch.
- The image `ENV PATH` and `SANDBOX_PATH` are duplicated constants; `test_dockerfile_path_matches_harness_constant` asserts they stay identical, but they must still be edited together.
- Runtime installs performed by the agent beyond the manifest remain ephemeral, which keeps the existing backlog gap open.

## References

- [0043-dedicated-developer-sandbox-image.md](./0043-dedicated-developer-sandbox-image.md)
- [knowledge/requirements.md](../knowledge/requirements.md) (`REQ-062`)
- [knowledge/invariants.md](../knowledge/invariants.md) (`INV-076`)
- [knowledge/abstractions.md](../knowledge/abstractions.md) (`SeamusOpenSandboxBackend`, `ToolchainManifest`, `ToolchainCatalog`)
- [knowledge/backlog.md](../knowledge/backlog.md)
