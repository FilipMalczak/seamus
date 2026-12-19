# Route Sandbox Git by Working Directory

## Decision

Route Git calls by their effective working directory. Calls made in `/workspace`, `/artifacts`, or `/projects/<mount>` use the authenticated Seamus harness RPC and its existing managed-Git policy. `/artifacts` maps to the session artifact directory with resolved-path containment checks, like the other managed roots. Calls elsewhere use a native Git executable discovered on the sandbox `PATH`, excluding the Seamus shim itself; if none is available, fail clearly rather than sending an unmanaged request through RPC.

Resolve leading `-C` options before classifying the effective directory. Managed calls reject `--git-dir` and `--work-tree` so those options cannot redirect RPC operations outside the managed root. An unmanaged cwd cannot use those path options to target a managed repository. Native Git receives the original arguments when routing unmanaged calls.

## Rationale

The harness should govern operations on mounted/session data without hijacking normal Git use in transient sandbox directories. Native dispatch outside managed mounts preserves expected command behavior, while path classification, containment, and rejecting cross-boundary repository options retain the managed data security boundary.

## Consequences

- Sandbox image installation policy is unchanged; a missing native Git executable for unmanaged directories is an explicit error.
- The prompt describes shim restrictions only for managed roots and distinguishes native Git use elsewhere.
- Managed `/artifacts` Git commands are routed through RPC, though the sandbox artifact mount remains read-only.

## Related

- [0078-credentials-layer.md](./0078-credentials-layer.md)
- [REQ-058](../knowledge/requirements.md#req-058-zero-secret-exposure-to-agent--governed-git-credentials)
- [INV-071](../knowledge/invariants.md#inv-071-zero-secret-exposure-to-agent--governed-in-sandbox-git-shim)
