# Route sandbox Git by working directory

## Decision

The sandbox Git shim is a router. Git commands whose effective working directory is under `/workspace`, `/artifacts`, or `/projects/<mount>` use authenticated harness RPC and remain subject to the managed Git policy. Commands in other directories use native Git when available; the router does not fall back to RPC when native Git is missing. Native executable lookup excludes the shim directory to prevent recursion.

The harness maps `/artifacts` to the session artifact directory and applies resolved-path containment checks for each managed mount. Git `-C` options are applied before selecting the route. Managed working directories cannot escape their boundary through `-C`, `--git-dir`, or `--work-tree` options.

## Rationale

Harness RPC provides session authentication, secret-safe authentication, and managed repository policy where Seamus owns the workspace. Outside these mounts, ordinary sandbox Git use should remain possible and should use the image's native client rather than broadening the authenticated RPC boundary.

## Consequences

- Native Git may be provided by a custom sandbox image and may be absent from the bundled image.
- Prompt and tool descriptions scope RPC restrictions to managed directories.
- Secret protection and push/config/remote restrictions remain requirements of managed RPC Git.

## Provenance

Implements [REQ-058](../knowledge/requirements.md#req-058-zero-secret-exposure-to-agent--governed-git-credentials) and [INV-071](../knowledge/invariants.md#inv-071-zero-secret-exposure-to-agent--governed-in-sandbox-git-shim).
