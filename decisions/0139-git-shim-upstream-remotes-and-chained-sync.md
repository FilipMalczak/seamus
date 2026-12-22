# 0139: Git Shim Upstream Remote Inspection and Chained Pull/Push Sync

- **Status**: Accepted
- **Date**: 2026-12-22

## Context

Previously, the in-sandbox Git RPC shim (`src/seamus/harness/git_shim.py`) blocked `git remote get-url`, `git ls-remote`, `git fetch`, and `git pull`, always printed `origin` without URLs for `git remote`, blocked all `git config remote.*` reads, and routed `git push` only from the sandbox working copy to the Gitea session fork. Because `origin` in `.git/config` points to the internal Gitea session fork rather than the external upstream repository, agents could not inspect the true upstream remote or synchronize end-to-end between upstream, mirror, fork, and sandbox from a single `git` command.

## Decision

1. **Read-only remote inspection exposing the actual upstream**:
   - In `/projects/<mount_name>`, remote inspection commands (`git remote`, `git remote -v`/`--verbose`, `git remote get-url`, `git remote show`, `git ls-remote`, and read-only `git config --get remote.origin.url` / `git config -l` output) expose the sanitized actual upstream URL (`ExternalRepositoryConfig.url` with any embedded `user:pass@` stripped), never the internal Gitea session fork or mirror URLs.
   - `git remote` listing outputs only `origin` (never internal `seamus_upstream` or `seamus_mirror` remotes).
   - `git ls-remote` executes on the harness host against the actual upstream URL (using `ExternalRepositoryConfig.credential` when configured) when given `origin` or no remote, and also supports listing any arbitrary external repository URL unauthenticated (`GIT_TERMINAL_PROMPT=0`, blocking internal Gitea URLs), scrubbing all resolved secrets and internal URLs from `stdout` and `stderr`.
   - All remote-mutating subcommands (`git remote add|set-url|remove|rm|rename|set-head|set-branches|prune|update`, `git config` writes on `remote.*`, and `credential`/`http.extraheader`/`url.` config reads/writes) remain blocked.

2. **Single-command chained `git pull` / `git fetch` and `git push`**:
   - In `/projects/<mount_name>` with Gitea persistence enabled, `git pull` (and `git fetch`) chains sequentially under the repository lock: **Upstream → Mirror → Fork → Sandbox**.
   - In `/projects/<mount_name>` with Gitea persistence enabled, `git push` chains sequentially under the repository lock: **Sandbox → Fork → Mirror → Upstream** (using `ExternalRepositoryConfig.credential` for the upstream hop when configured).
   - When Gitea persistence is disabled, `git pull`/`git fetch`/`git push` synchronize directly between the sandbox and the configured upstream URL.
   - In `/workspace` and `/artifacts` (which have no external upstream), `git pull`/`git fetch`/`git push` continue to operate against the Gitea session repository (`origin`).

3. **Deferred higher configurability**:
   - Per-edge or asymmetric remote URL configurability (for example, configuring separate pull-from-upstream vs. push-to-Gitea-only URLs or per-session override policies) is deferred and recorded in [../knowledge/backlog.md](../knowledge/backlog.md).

## Consequences

- Agents can inspect upstream refs and remote metadata using standard `git` commands without ever seeing Gitea internal URLs or resolved credentials.
- Single `git pull` and `git push` commands keep all four layers (`Upstream ↔ Mirror ↔ Fork ↔ Sandbox`) consistent without requiring separate UI sync actions.
- System prompt disclosures (`src/seamus/harness/prompt.py`) and `describe_git_shim()` reflect the expanded read-only remote inspection and chained sync behavior.
