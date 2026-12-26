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
