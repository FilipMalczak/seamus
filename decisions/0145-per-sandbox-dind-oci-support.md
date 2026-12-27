# 0145. Per-Sandbox Docker-in-Docker (DinD) OCI Support

## Decision

Provide OCI image building and container execution inside agent sandboxes via standard `docker` CLI tooling (`docker`, `docker buildx`, `docker compose` v2) backed by an isolated, session-scoped Docker-in-Docker (`docker:dind`) sidecar per sandbox:

- **Sandbox CLI & Catalog**: Install `docker-ce-cli`, `docker-buildx-plugin`, and `docker-compose-plugin` in `opensandbox/Dockerfile.sandbox` (no `dockerd` inside the sandbox container), and expose `docker` in `opensandbox/tool-catalog.json` and `seamus.harness.toolchains` (`BUILTIN_TOOL_MANAGERS` / `BUILTIN_TOOL_DESCRIPTIONS`) so `<toolchain_catalog>` and the sandbox system prompt announce OCI capabilities.
- **Per-Sandbox DinD Sidecar (`seamus.harness.dind`)**: When `SeamusOpenSandboxBackend` provisions an OpenSandbox container and Docker socket access is enabled, launch a dedicated `docker:27-dind` sidecar container (`seamus-dind-<session_id_prefix>`) attached to the sandbox container's network namespace (`NetworkMode: container:<sandbox_docker_id>`), with `DOCKER_HOST=tcp://127.0.0.1:2375` injected into the sandbox environment.
- **Mount & Network Parity**: Mount the session's `/workspace`, `/artifacts` (read-only), and `/projects/<mount_name>` volumes into the DinD sidecar at the exact same paths as the sandbox container. Because the sidecar shares the sandbox's network namespace, `localhost` port bindings (`-p`), `docker compose`, and bind mounts (`-v /workspace/...`) behave identically to a sandbox-owned daemon without exposing ports on the Seamus host or sharing containers across sandboxes.
- **Session-Scoped Persistence & Branching**: Persist each session's `/var/lib/docker` state at `<workspace_root>/<agent_id>/<session_id>/docker_data` (outside `/workspace` so Git does not track binary image layers, and inside the session directory so `delete_session` cleans it up and restarts/hardware moves preserve images, containers, and volumes). On `branch_session` (and `fork_attempt`), snapshot/clone the parent session's `docker_data` directory (using `cp -a --reflink=auto` where supported, quiescing any active DinD sidecar briefly for filesystem consistency).

## Rationale

- Mounting the host `/var/run/docker.sock` directly into the sandbox would bind container ports on the Seamus host rather than sandbox `localhost`, resolve `-v` bind mounts against the host filesystem, and leak containers/images across agents.
- Running `dockerd` or rootless `podman` directly inside `seamus-sandbox` would require weakening `opensandbox/sandbox.toml` security settings (`drop_capabilities`, `no_new_privileges = true`) and wrapping OpenSandbox's `execd` PID-1 entrypoint.
- A DinD sidecar keeps `seamus-sandbox` unprivileged, preserves the `docker` CLI contract inside the sandbox, and provides a clean future migration path to per-sandbox KVM VMs.
- Snapshotting `/var/lib/docker` directly is simple and captures all images, container layers, and volumes immediately; registry-based deduplication and KVM isolation are deferred to `knowledge/backlog.md`.

## Alternatives & Tradeoffs (Value / Quality / Effort)

| Approach | Value Increment | Quality & Isolation | Effort | Verdict |
| :--- | :--- | :--- | :--- | :--- |
| **Direct host `/var/run/docker.sock` mount** | Low — breaks `-p` (`localhost`) and `-v /workspace` parity | Poor — leaks host ports, collides across agents, exposes host daemon | Low | **Rejected** — violates sandbox isolation and `compose` parity |
| **In-sandbox `dockerd` or rootless `podman`** | Medium — native `localhost` and mounts | Medium-Low — requires relaxing `opensandbox/sandbox.toml` (`SYS_ADMIN`, `NET_ADMIN`, `no_new_privileges=false`) and wrapping `execd` PID 1 | Low–Medium | **Rejected** — weakens sandbox containment |
| **Per-sandbox `docker:dind` sidecar** | **High** — full `docker`, `buildx`, `compose`, `localhost`, and `/workspace` parity today | Medium-High — `seamus-sandbox` stays unprivileged; only the sidecar is privileged and isolated to the sandbox netns | **Medium** | **Chosen** — best near-term value/effort ratio with clean upgrade path |
| **Per-sandbox KVM microVM (`qcow2`)** | Very High — native `dockerd` + instant CoW branching | Highest — hardware/kernel isolation per sandbox | High (1.5–3w; new OpenSandbox KVM runtime) | **Deferred** to `knowledge/backlog.md` |

### OCI State Persistence & Branching Tradeoffs

- **Session-scoped `docker_data/` directory + `cp -a --reflink=auto` (Chosen)**: Persists `/var/lib/docker` outside Git (`/workspace`) so restarts and hardware moves retain all images, container layers, and volumes without bloating Gitea Git history. On `branch_session`, quiescing the source sidecar and cloning `docker_data/` captures full OCI state, with zero-copy speed on CoW filesystems (Btrfs/XFS) and simple fallback elsewhere.
- **Gitea Container Registry + Generic Packages (Deferred)**: Storing only pushed images in Gitea's OCI registry and volumes as Generic Packages deduplicates common base layers (e.g., `postgres`, `python`) across sessions, at the cost of requiring explicit image/volume capture hooks and missing un-committed container layers. Tracked in `knowledge/backlog.md` as an intermediate optimization if storage becomes a bottleneck before KVM.

## Consequences

- `backend` requires `/var/run/docker.sock` in `docker-compose.yml` to manage per-sandbox DinD sidecars via the Docker Engine API (`httpx` over Unix domain socket).
- Two deferred items are tracked in `knowledge/backlog.md`:
  1. Migrating OCI state snapshotting to Gitea's Container Registry + Generic Packages (and/or Git-object-deduped storage) if `/var/lib/docker` storage/cloning becomes a bottleneck.
  2. Hardening sandboxes with per-sandbox KVM microVMs running dedicated `dockerd` instances with native `qcow2` CoW snapshots (which supersedes both DinD sidecars and registry-based snapshotting).

## Related

- [0091-sandbox-toolchain-images.md](./0091-sandbox-toolchain-images.md)
- [0096-prompt-overhaul-and-rw-mounts.md](./0096-prompt-overhaul-and-rw-mounts.md)
- [architecture.md](../knowledge/architecture.md)
- [backlog.md](../knowledge/backlog.md)
