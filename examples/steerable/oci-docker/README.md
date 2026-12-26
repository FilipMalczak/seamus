# OCI / Docker Showcase — Steerable Queue

A ready-to-import `steerable` provider queue that exercises per-sandbox OCI image building, container execution, `localhost` port forwarding, `/workspace` bind mounts, and `docker compose` v2 inside an isolated session-scoped DinD sidecar ([0145](../../../decisions/0145-per-sandbox-dind-oci-support.md)).

## Prerequisites

- The `seamus-sandbox:latest` image must be built from [opensandbox/Dockerfile.sandbox](../../../opensandbox/Dockerfile.sandbox) (for example via `./run.sh -r`).
- `SEAMUS_DIND_ENABLED=true` (the default in [docker-compose.yml](../../../docker-compose.yml)) with `/var/run/docker.sock` mounted into `backend`.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and select `01-build-and-run.json`. Use **replace** when replaying.
4. Send any prompt (for example, `"Run OCI demo"`).

## What the Queue Exercises

1. **Daemon & CLI availability**: Runs `docker version`, `docker compose version`, and `docker info` against `DOCKER_HOST=tcp://127.0.0.1:2375`.
2. **Image build**: Writes a Python HTTP server, `Dockerfile`, and `compose.yaml` under `/workspace/oci-demo/`, then builds `seamus-oci-demo:local`.
3. **`localhost` port-binding parity**: Runs `docker run -d --rm -p 18080:8080 seamus-oci-demo:local` and curls `http://127.0.0.1:18080` from inside the sandbox, proving ports bind to the sandbox's network namespace rather than leaking onto the Seamus host.
4. **`docker compose` & bind-mount parity**: Runs `docker compose up -d` with `./mounted-msg:/data:ro` and curls `http://127.0.0.1:18081` to verify that relative `/workspace` bind mounts resolve identically inside the DinD sidecar.
5. **Persistence & branching**: Tears down the Compose stack while leaving `seamus-oci-demo:local` in the session's persistent `docker_data/` directory. Restarting the sandbox or branching the session preserves the built image.

## Caveats

- **Requires live Docker + OpenSandbox**: Unlike pure-filesystem steerable demos, `execute` calls `docker` against a real `docker:27-dind` sidecar. The first run pulls `docker:27-dind` and `python:3.12-alpine` if not yet cached.
- **Port collisions within the same session**: Ports `18080` and `18081` are local to the sandbox's own network namespace; another session running the same queue concurrently will not collide.
