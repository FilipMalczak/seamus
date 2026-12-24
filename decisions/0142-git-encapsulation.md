# 0142. Explicit Git Encapsulation

## Decision

Introduce a dedicated, standard-library-only `seamus.git` package (`src/seamus/git/`) that encapsulates all Git operations behind a `GitClient` `Protocol`, implemented by `NativeGitClient` (`pygit2` / `libgit2` primarily, with `dulwich` for transport/bundle gaps and `SubprocessGitClient` as a CLI pass-through fallback for unsupported sandbox flags).

The abstraction defines:

- **Typed results and errors**: `GitResult` (`returncode`, `stdout`, `stderr`, `ok`), `GitBytesResult` (`returncode`, `stdout: bytes`, `stderr`), and `GitError` (carrying `args`, `cwd`, `returncode`, `stdout`, `stderr`).
- **Ephemeral auth descriptors**: `GitHttpHeaderAuth`, `GitLoginPasswordAuth`, and `GitSshKeyAuth` (`GitAuth`), centralizing credential injection (`GIT_CONFIG_COUNT`/`http.extraHeader`, `GIT_SSH_COMMAND`/`SSH_ASKPASS`) and secret scrubbing.
- **Explicit semantic operations** covering every Git use case across Seamus:
  - Repository inspection and refs (`is_repo`, `rev_parse`, `current_branch`, `cat_file_exists`, `rev_list_count`, `merge_base`).
  - Status, diffs, logs, and descriptions (`status`, `diff_names`, `diff_stat`, `log_grep_hashes`, `describe`).
  - Configuration and remotes (`config_get`, `config_set`, `list_remotes`, `remote_add`, `remote_set_url`, `ls_remote`).
  - Lifecycle, branching, and syncing (`init`, `clone`, `checkout`, `switch_detach`, `fetch`, `pull`, `push`, `rebase_abort`).
  - Index, trees, commits, and bundles (`add`, `commit`, `archive_tree`, `read_tree`, `write_tree`, `bundle_create`).
- **Command pass-through** (`run`, `run_bytes`) for the sandbox Git RPC shim's whitelisted local commands and low-level invocations, with optional repository locking and stale-lock retry recovery.

All production Git subprocess call sites (`seamus.persistence.workspace`, `seamus.persistence.external_repo`, `seamus.persistence.outbox`, `seamus.harness.execution_context`, `seamus.harness.git_shim`, and `seamus.ops.state_archive` via a `CommandRunner`-backed adapter) are routed through `GitClient`.

## Rationale

- Seamus previously invoked `subprocess.run(["git", ...])` across six modules with duplicated lock-recovery, `GIT_TERMINAL_PROMPT=0`, and credential-scrubbing logic.
- Keeping `seamus.git` free of third-party dependencies allows `seamus.ops` (which must remain importable by a bare Python interpreter) to share the same `GitClient` contract.
- Delineating both semantic operations and the pass-through surface establishes a clean boundary for replacing `SubprocessGitClient` with a native (e.g. Rust / `libgit2`) implementation in the future without changing callers.

## Consequences

- No production module outside `src/seamus/git/` (and `seamus.ops.state_archive`'s `SubprocessRunner`) invokes `git` via `subprocess` directly.
- Future native Git implementations only need to satisfy `GitClient` (starting with high-frequency read/status/diff/tree operations while optionally delegating edge commands).
- `knowledge/backlog.md` is updated to reference `GitClient` as the replacement seam for the native Rust implementation item.

## Related

- [0067-stale-git-lock-recovery.md](./0067-stale-git-lock-recovery.md)
- [0083-git-index-lock-race-and-checkpointer-resilience.md](./0083-git-index-lock-race-and-checkpointer-resilience.md)
- [0139-git-shim-upstream-remotes-and-chained-sync.md](./0139-git-shim-upstream-remotes-and-chained-sync.md)
- [abstractions.md](../knowledge/abstractions.md)
- [backlog.md](../knowledge/backlog.md)
