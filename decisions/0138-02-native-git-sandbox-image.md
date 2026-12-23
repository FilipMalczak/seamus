# 0138-02. Native Git in the Sandbox Image

## Decision

Install the native `git` package in the bundled sandbox image for Git operations outside Seamus-managed directories. Keep `/opt/seamus/bin` first in `PATH` so the shim can route `/workspace`, `/artifacts`, and `/projects/<mount>` calls through authenticated harness RPC. The shim's native executable lookup must skip its own path to avoid recursion and must fail clearly rather than use RPC when native Git is unavailable.

## Rationale

The working-directory routing policy requires ordinary native Git behavior in agent-managed directories outside Seamus mounts while preserving harness governance for session workspaces, artifacts, and mounted repositories. The image therefore needs both implementations available, with deterministic precedence.

## Consequences

- `/opt/seamus/bin` precedes system directories in both the image PATH and the PATH supplied by `SeamusOpenSandboxBackend`.
- Native Git is available to the shim for unmanaged working directories; managed Git behavior remains mediated by the harness.
- This decision changes the sandbox image contract documented in [REQ-058](../knowledge/requirements.md#req-058-zero-secret-exposure-to-agent--governed-git-credentials) and [INV-071](../knowledge/invariants.md#inv-071-zero-secret-exposure-to-agent--governed-in-sandbox-git-shim).
