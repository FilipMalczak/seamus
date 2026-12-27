"""Per-sandbox Docker-in-Docker (DinD) sidecar lifecycle and persistent state management."""

from __future__ import annotations

import contextlib
import json
import logging
import os
import shutil
import subprocess
import time
from collections.abc import Callable
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path
from typing import Any
from urllib.parse import quote
from uuid import UUID

import httpx
from pydantic import BaseModel, Field

logger = logging.getLogger(__name__)

DEFAULT_DIND_IMAGE = "docker:27-dind"
DEFAULT_DOCKER_SOCKET = Path("/var/run/docker.sock")
DEFAULT_DIND_PORT = 2375
DEFAULT_DIND_READY_TIMEOUT = 20.0


class DindSettings(BaseModel):
    """Runtime settings for per-sandbox Docker-in-Docker sidecars."""

    enabled: bool = Field(
        default_factory=lambda: (
            os.getenv("SEAMUS_DIND_ENABLED", "true").lower() in ("true", "1", "yes")
        )
    )
    image: str = Field(default_factory=lambda: os.getenv("SEAMUS_DIND_IMAGE", DEFAULT_DIND_IMAGE))
    docker_socket: Path = Field(
        default_factory=lambda: Path(os.getenv("SEAMUS_DOCKER_SOCKET", str(DEFAULT_DOCKER_SOCKET)))
    )
    port: int = Field(
        default_factory=lambda: int(os.getenv("SEAMUS_DIND_PORT", str(DEFAULT_DIND_PORT)))
    )
    ready_timeout: float = Field(
        default_factory=lambda: float(
            os.getenv("SEAMUS_DIND_READY_TIMEOUT", str(DEFAULT_DIND_READY_TIMEOUT))
        )
    )


@lru_cache(maxsize=1)
def get_dind_settings() -> DindSettings:
    """Return cached singleton DinD settings."""
    return DindSettings()


@dataclass(frozen=True)
class DindMountSpec:
    """Mount specification mirrored from the sandbox container into its DinD sidecar."""

    target: str
    read_only: bool = False
    workspace_volume: str | None = None
    subpath: str | None = None
    host_path: Path | None = None

    def to_docker_mount(self) -> dict[str, Any]:
        """Serialize to a Docker Engine API HostConfig.Mounts entry."""
        if self.workspace_volume:
            mount: dict[str, Any] = {
                "Type": "volume",
                "Source": self.workspace_volume,
                "Target": self.target,
                "ReadOnly": self.read_only,
            }
            if self.subpath:
                mount["VolumeOptions"] = {"Subpath": self.subpath}
            return mount

        if self.host_path is None:
            msg = f"DindMountSpec for {self.target!r} requires workspace_volume or host_path"
            raise ValueError(msg)

        return {
            "Type": "bind",
            "Source": str(self.host_path.resolve()),
            "Target": self.target,
            "ReadOnly": self.read_only,
        }


def get_session_docker_data_dir(
    workspace_root: Path,
    agent_id: UUID,
    session_id: UUID,
) -> Path:
    """Return the persistent host directory backing `/var/lib/docker` for a session."""
    return workspace_root / str(agent_id) / str(session_id) / "docker_data"


class OciImageInfo(BaseModel):
    """Metadata for an OCI image present in a session's DinD daemon."""

    id: str
    repository: str
    tag: str
    size: str = ""
    created_since: str = ""


class OciContainerInfo(BaseModel):
    """Metadata for a container managed by a session's DinD daemon."""

    id: str
    name: str
    image: str
    state: str
    status: str = ""
    ports: str = ""
    created_at: str = ""
    command: str = ""


class OciInspectReport(BaseModel):
    """Inspector snapshot of a session's DinD daemon, images, containers, and persisted state."""

    dind_available: bool
    sidecar_name: str
    sidecar_running: bool
    has_persisted_state: bool
    persisted_bytes: int | None = None
    images: list[OciImageInfo] = Field(default_factory=list)
    containers: list[OciContainerInfo] = Field(default_factory=list)
    error: str | None = None


def _dir_size_bytes(path: Path) -> int:
    total = 0
    stack = [path]
    while stack:
        current = stack.pop()
        with contextlib.suppress(OSError):
            with os.scandir(current) as it:
                for entry in it:
                    if entry.is_symlink():
                        continue
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        with contextlib.suppress(OSError):
                            total += entry.stat(follow_symlinks=False).st_size
    return total


class DindSidecarManager:
    """Manages per-sandbox `docker:dind` sidecar containers over the host Docker socket."""

    def __init__(
        self,
        settings: DindSettings | None = None,
        client: httpx.Client | None = None,
    ) -> None:
        self.settings = settings or get_dind_settings()
        self._injected_client = client

    def is_available(self) -> bool:
        """Return True when DinD is enabled and the host Docker socket is reachable."""
        if not self.settings.enabled:
            return False
        if self._injected_client is not None:
            return True
        return self.settings.docker_socket.exists()

    @staticmethod
    def container_name(session_id: UUID) -> str:
        """Return the deterministic Docker container name for a session's DinD sidecar."""
        return f"seamus-dind-{session_id.hex[:12]}"

    @contextlib.contextmanager
    def _client(self) -> Any:
        if self._injected_client is not None:
            yield self._injected_client
            return
        transport = httpx.HTTPTransport(uds=str(self.settings.docker_socket))
        with httpx.Client(transport=transport, base_url="http://docker", timeout=120.0) as client:
            yield client

    def find_sandbox_container_id(
        self,
        sandbox_id: str | None,
        session_id: UUID,
    ) -> str | None:
        """Locate the running Docker container ID for the given OpenSandbox instance."""
        with self._client() as client:
            resp = client.get("/containers/json")
            resp.raise_for_status()
            containers = resp.json()

        if not isinstance(containers, list):
            return None

        session_str = str(session_id)
        for item in containers:
            if not isinstance(item, dict):
                continue
            labels = item.get("Labels") or {}
            if labels.get("seamus.dind") == "true":
                continue
            if sandbox_id and labels.get("opensandbox.io/id") == sandbox_id:
                return str(item["Id"])
            names = item.get("Names") or []
            if sandbox_id and any(
                name in (f"/{sandbox_id}", f"/sandbox-{sandbox_id}") for name in names
            ):
                return str(item["Id"])

        for item in containers:
            if not isinstance(item, dict):
                continue
            labels = item.get("Labels") or {}
            if labels.get("seamus.dind") == "true":
                continue
            if labels.get("seamus.session_id") == session_str:
                return str(item["Id"])

        return None

    def _ensure_image(self, client: httpx.Client) -> None:
        image_ref = self.settings.image
        check = client.get(f"/images/{quote(image_ref, safe='')}/json")
        if check.status_code == 200:
            return
        logger.info("Pulling DinD sidecar image %s", image_ref)
        pull = client.post(
            "/images/create",
            params={"fromImage": image_ref},
            timeout=300.0,
        )
        pull.raise_for_status()

    def ensure_sidecar(
        self,
        *,
        agent_id: UUID,
        session_id: UUID,
        sandbox_docker_id: str,
        mounts: list[DindMountSpec],
    ) -> str:
        """Create and start a DinD sidecar attached to `sandbox_docker_id`'s network namespace."""
        name = self.container_name(session_id)
        with self._client() as client:
            # Always replace an existing sidecar so it attaches to the active sandbox netns.
            client.delete(f"/containers/{name}", params={"force": "true"})
            self._ensure_image(client)

            payload: dict[str, Any] = {
                "Image": self.settings.image,
                "Env": ["DOCKER_TLS_CERTDIR="],
                "Cmd": [
                    "dockerd",
                    f"--host=tcp://127.0.0.1:{self.settings.port}",
                    "--host=unix:///var/run/docker.sock",
                ],
                "Labels": {
                    "seamus.dind": "true",
                    "seamus.agent_id": str(agent_id),
                    "seamus.session_id": str(session_id),
                    "seamus.sandbox_docker_id": sandbox_docker_id,
                },
                "HostConfig": {
                    "Privileged": True,
                    "NetworkMode": f"container:{sandbox_docker_id}",
                    "Mounts": [m.to_docker_mount() for m in mounts],
                },
            }
            create_resp = client.post(
                "/containers/create",
                params={"name": name},
                json=payload,
            )
            create_resp.raise_for_status()
            container_id = str(create_resp.json()["Id"])

            start_resp = client.post(f"/containers/{container_id}/start")
            start_resp.raise_for_status()
            logger.info(
                "Started DinD sidecar %s (%s) attached to sandbox %s",
                name,
                container_id[:12],
                sandbox_docker_id[:12],
            )
            return container_id

    def destroy_sidecar(self, session_id: UUID) -> None:
        """Force-remove the session's DinD sidecar container if present."""
        if not self.is_available():
            return
        name = self.container_name(session_id)
        with contextlib.suppress(Exception), self._client() as client:
            resp = client.delete(f"/containers/{name}", params={"force": "true"})
            if resp.status_code not in (204, 404):
                logger.warning(
                    "Unexpected status %s deleting DinD sidecar %s",
                    resp.status_code,
                    name,
                )

    def wait_until_ready(
        self,
        probe_fn: Callable[[str], tuple[int, str]],
        *,
        timeout: float | None = None,
    ) -> bool:
        """Poll `docker info` inside the sandbox until the DinD daemon responds or times out."""
        deadline = time.monotonic() + (
            timeout if timeout is not None else self.settings.ready_timeout
        )
        while time.monotonic() < deadline:
            try:
                exit_code, _ = probe_fn("docker info >/dev/null 2>&1")
                if exit_code == 0:
                    return True
            except Exception:
                pass
            time.sleep(0.5)
        return False

    def inspect_session_oci(
        self,
        workspace_root: Path,
        agent_id: UUID,
        session_id: UUID,
    ) -> OciInspectReport:
        """Query images and containers from the session's running DinD sidecar."""
        name = self.container_name(session_id)
        docker_data_dir = get_session_docker_data_dir(workspace_root, agent_id, session_id)
        has_persisted = docker_data_dir.is_dir() and any(docker_data_dir.iterdir())
        persisted_bytes = _dir_size_bytes(docker_data_dir) if has_persisted else None

        if not self.is_available():
            return OciInspectReport(
                dind_available=False,
                sidecar_name=name,
                sidecar_running=False,
                has_persisted_state=has_persisted,
                persisted_bytes=persisted_bytes,
            )

        try:
            with self._client() as client:
                inspect_resp = client.get(f"/containers/{name}/json")
                if inspect_resp.status_code == 404:
                    return OciInspectReport(
                        dind_available=True,
                        sidecar_name=name,
                        sidecar_running=False,
                        has_persisted_state=has_persisted,
                        persisted_bytes=persisted_bytes,
                    )
                inspect_resp.raise_for_status()
                state = inspect_resp.json().get("State") or {}
                if not state.get("Running"):
                    return OciInspectReport(
                        dind_available=True,
                        sidecar_name=name,
                        sidecar_running=False,
                        has_persisted_state=has_persisted,
                        persisted_bytes=persisted_bytes,
                    )

                marker = "---SEAMUS-OCI-SPLIT---"
                cmd = (
                    "docker images --no-trunc --format '{{json .}}' "
                    f"&& echo '{marker}' "
                    "&& docker ps -a --no-trunc --format '{{json .}}'"
                )
                exec_create = client.post(
                    f"/containers/{name}/exec",
                    json={
                        "AttachStdout": True,
                        "AttachStderr": True,
                        "Tty": True,
                        "Cmd": ["sh", "-c", cmd],
                    },
                )
                exec_create.raise_for_status()
                exec_id = str(exec_create.json()["Id"])

                exec_start = client.post(
                    f"/exec/{exec_id}/start",
                    json={"Detach": False, "Tty": True},
                    timeout=15.0,
                )
                exec_start.raise_for_status()
                raw_output = exec_start.text
        except Exception as exc:
            logger.debug("Failed to inspect OCI state for session %s", session_id, exc_info=True)
            return OciInspectReport(
                dind_available=True,
                sidecar_name=name,
                sidecar_running=False,
                has_persisted_state=has_persisted,
                persisted_bytes=persisted_bytes,
                error=str(exc),
            )

        images_raw, _, containers_raw = raw_output.partition(marker)
        images: list[OciImageInfo] = []
        for line in images_raw.splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            with contextlib.suppress(ValueError):
                item = json.loads(stripped)
                if isinstance(item, dict):
                    images.append(
                        OciImageInfo(
                            id=str(item.get("ID", "")),
                            repository=str(item.get("Repository", "<none>")),
                            tag=str(item.get("Tag", "<none>")),
                            size=str(item.get("Size", "")),
                            created_since=str(item.get("CreatedSince", "")),
                        )
                    )

        containers: list[OciContainerInfo] = []
        for line in containers_raw.splitlines():
            stripped = line.strip()
            if not stripped.startswith("{"):
                continue
            with contextlib.suppress(ValueError):
                item = json.loads(stripped)
                if isinstance(item, dict):
                    containers.append(
                        OciContainerInfo(
                            id=str(item.get("ID", "")),
                            name=str(item.get("Names", "")),
                            image=str(item.get("Image", "")),
                            state=str(item.get("State", "unknown")),
                            status=str(item.get("Status", "")),
                            ports=str(item.get("Ports", "")),
                            created_at=str(item.get("CreatedAt", "")),
                            command=str(item.get("Command", "")),
                        )
                    )

        return OciInspectReport(
            dind_available=True,
            sidecar_name=name,
            sidecar_running=True,
            has_persisted_state=has_persisted,
            persisted_bytes=persisted_bytes,
            images=images,
            containers=containers,
        )


def clone_session_docker_data(
    workspace_root: Path,
    agent_id: UUID,
    source_session_id: UUID,
    target_session_id: UUID,
    *,
    dind_manager: DindSidecarManager | None = None,
) -> bool:
    """Snapshot/clone `source_session_id`'s `/var/lib/docker` state into `target_session_id`.

    Quiesces any running DinD sidecar for `source_session_id` before copying so `overlay2` and
    `containerd` metadata remain consistent. Uses `cp -a --reflink=auto` when available for
    CoW efficiency, falling back to `shutil.copytree`.
    """
    source_dir = get_session_docker_data_dir(workspace_root, agent_id, source_session_id)
    if not source_dir.is_dir():
        return False
    if not any(source_dir.iterdir()):
        return False

    mgr = dind_manager or DindSidecarManager()
    if mgr.is_available():
        mgr.destroy_sidecar(source_session_id)

    target_dir = get_session_docker_data_dir(workspace_root, agent_id, target_session_id)
    target_dir.mkdir(parents=True, exist_ok=True)

    cp_bin = shutil.which("cp")
    if cp_bin:
        proc = subprocess.run(
            [cp_bin, "-a", "--reflink=auto", f"{source_dir}/.", str(target_dir)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode == 0:
            return True
        logger.warning(
            "cp --reflink=auto failed cloning docker_data (%s); falling back to copytree",
            proc.stderr.strip(),
        )

    shutil.copytree(source_dir, target_dir, dirs_exist_ok=True, symlinks=True)
    return True
