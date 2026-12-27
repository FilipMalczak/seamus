"""Tests for per-sandbox DinD sidecar lifecycle, mounts, and session docker_data cloning."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from seamus.harness.dind import (
    DindMountSpec,
    DindSettings,
    DindSidecarManager,
    clone_session_docker_data,
    get_session_docker_data_dir,
)
from seamus.harness.sandbox import SandboxSettings, SeamusOpenSandboxBackend
from seamus.harness.toolchains import BUILTIN_TOOL_DESCRIPTIONS, BUILTIN_TOOL_MANAGERS


def test_dind_mount_spec_volume_subpath() -> None:
    spec = DindMountSpec(
        target="/var/lib/docker",
        read_only=False,
        workspace_volume="seamus-workspaces",
        subpath="agent-1/sess-1/docker_data",
    )
    assert spec.to_docker_mount() == {
        "Type": "volume",
        "Source": "seamus-workspaces",
        "Target": "/var/lib/docker",
        "ReadOnly": False,
        "VolumeOptions": {"Subpath": "agent-1/sess-1/docker_data"},
    }


def test_dind_mount_spec_bind_host_path(tmp_path: Path) -> None:
    target_dir = tmp_path / "data"
    target_dir.mkdir()
    spec = DindMountSpec(target="/workspace", read_only=True, host_path=target_dir)
    assert spec.to_docker_mount() == {
        "Type": "bind",
        "Source": str(target_dir.resolve()),
        "Target": "/workspace",
        "ReadOnly": True,
    }


def test_dind_mount_spec_requires_source() -> None:
    spec = DindMountSpec(target="/workspace")
    with pytest.raises(ValueError, match="requires workspace_volume or host_path"):
        spec.to_docker_mount()


def test_find_sandbox_container_id_matches_labels_and_skips_dind() -> None:
    session_id = uuid4()
    containers = [
        {
            "Id": "dind-123",
            "Names": [f"/seamus-dind-{session_id.hex[:12]}"],
            "Labels": {"seamus.dind": "true", "seamus.session_id": str(session_id)},
        },
        {
            "Id": "sbx-docker-456",
            "Names": ["/sandbox-sbx-1"],
            "Labels": {"opensandbox.io/id": "sbx-1", "seamus.session_id": str(session_id)},
        },
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/containers/json"
        return httpx.Response(200, json=containers)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://docker")
    mgr = DindSidecarManager(settings=DindSettings(enabled=True), client=client)
    assert mgr.find_sandbox_container_id("sbx-1", session_id) == "sbx-docker-456"
    assert mgr.find_sandbox_container_id(None, session_id) == "sbx-docker-456"
    assert mgr.find_sandbox_container_id("missing", uuid4()) is None


def test_ensure_sidecar_pulls_creates_and_starts() -> None:
    agent_id = uuid4()
    session_id = uuid4()
    calls: list[tuple[str, str, dict[str, Any] | None]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        calls.append((request.method, request.url.path, body))
        if request.method == "DELETE":
            return httpx.Response(404)
        if request.method == "GET" and request.url.path.startswith("/images/"):
            return httpx.Response(404)
        if request.method == "POST" and request.url.path == "/images/create":
            return httpx.Response(200, text="{}")
        if request.method == "POST" and request.url.path == "/containers/create":
            assert request.url.params["name"] == DindSidecarManager.container_name(session_id)
            assert body is not None
            assert body["HostConfig"]["Privileged"] is True
            assert body["HostConfig"]["NetworkMode"] == "container:sbx-docker-999"
            assert body["Env"] == ["DOCKER_TLS_CERTDIR="]
            assert "--host=tcp://127.0.0.1:2375" in body["Cmd"]
            assert body["Labels"]["seamus.dind"] == "true"
            return httpx.Response(201, json={"Id": "dind-new-id"})
        if request.method == "POST" and request.url.path == "/containers/dind-new-id/start":
            return httpx.Response(204)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://docker")
    mgr = DindSidecarManager(
        settings=DindSettings(enabled=True, image="docker:27-dind", port=2375),
        client=client,
    )
    mounts = [
        DindMountSpec(
            target="/var/lib/docker",
            workspace_volume="seamus-workspaces",
            subpath=f"{agent_id}/{session_id}/docker_data",
        )
    ]
    cid = mgr.ensure_sidecar(
        agent_id=agent_id,
        session_id=session_id,
        sandbox_docker_id="sbx-docker-999",
        mounts=mounts,
    )
    assert cid == "dind-new-id"
    assert [c[1] for c in calls] == [
        f"/containers/{DindSidecarManager.container_name(session_id)}",
        "/images/docker:27-dind/json",
        "/images/create",
        "/containers/create",
        "/containers/dind-new-id/start",
    ]


def test_destroy_sidecar_handles_204_and_404() -> None:
    session_id = uuid4()
    statuses = iter([204, 404])

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "DELETE"
        return httpx.Response(next(statuses))

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://docker")
    mgr = DindSidecarManager(settings=DindSettings(enabled=True), client=client)
    mgr.destroy_sidecar(session_id)
    mgr.destroy_sidecar(session_id)


def test_wait_until_ready_polls_and_times_out() -> None:
    mgr = DindSidecarManager(settings=DindSettings(enabled=True, ready_timeout=0.05))
    attempts = 0

    def succeed_on_second(_cmd: str) -> tuple[int, str]:
        nonlocal attempts
        attempts += 1
        return (0, "") if attempts >= 2 else (1, "")

    with patch("seamus.harness.dind.time.sleep", return_value=None):
        assert mgr.wait_until_ready(succeed_on_second, timeout=1.0) is True
        assert attempts == 2

        assert mgr.wait_until_ready(lambda _cmd: (1, "down"), timeout=0.0) is False


def test_clone_session_docker_data_copies_and_quiesces_source(tmp_path: Path) -> None:
    agent_id = uuid4()
    src_session = uuid4()
    dst_session = uuid4()

    assert clone_session_docker_data(tmp_path, agent_id, src_session, dst_session) is False

    src_dir = get_session_docker_data_dir(tmp_path, agent_id, src_session)
    (src_dir / "overlay2").mkdir(parents=True)
    (src_dir / "overlay2" / "layer.tar").write_bytes(b"layer-data")

    mock_mgr = MagicMock(spec=DindSidecarManager)
    mock_mgr.is_available.return_value = True

    assert (
        clone_session_docker_data(
            tmp_path,
            agent_id,
            src_session,
            dst_session,
            dind_manager=mock_mgr,
        )
        is True
    )
    mock_mgr.destroy_sidecar.assert_called_once_with(src_session)
    dst_file = (
        get_session_docker_data_dir(tmp_path, agent_id, dst_session) / "overlay2" / "layer.tar"
    )
    assert dst_file.read_bytes() == b"layer-data"


def test_docker_cli_registered_in_toolchain_catalog() -> None:
    assert BUILTIN_TOOL_MANAGERS["docker"] == "apt"
    assert "docker" in BUILTIN_TOOL_DESCRIPTIONS
    catalog_path = Path(__file__).resolve().parent.parent / "opensandbox" / "tool-catalog.json"
    data = json.loads(catalog_path.read_text(encoding="utf-8"))
    names = {item["name"] for item in data["tools"]}
    assert "docker" in names


def test_sandbox_injects_docker_host_when_dind_available(tmp_path: Path) -> None:
    agent_id = uuid4()
    session_id = uuid4()
    data_dir = tmp_path / str(agent_id) / str(session_id) / "data"
    data_dir.mkdir(parents=True)

    backend = SeamusOpenSandboxBackend(
        agent_id=agent_id,
        session_id=session_id,
        data_dir=data_dir,
        workspace_root=tmp_path,
        settings=SandboxSettings(domain="localhost:8080", api_key_file=tmp_path / "api_key"),
    )

    mock_sandbox = MagicMock()
    mock_sandbox.id = "sbx-abc"
    mock_sandbox.commands.run.return_value = MagicMock(exit_code=0, error=None)

    with (
        patch("seamus.harness.dind.DindSidecarManager.is_available", return_value=True),
        patch(
            "seamus.harness.dind.DindSidecarManager.find_sandbox_container_id",
            return_value="docker-sbx-abc",
        ),
        patch("seamus.harness.dind.DindSidecarManager.ensure_sidecar") as mock_ensure,
        patch(
            "seamus.harness.sandbox.SandboxSync.create", return_value=mock_sandbox
        ) as mock_create,
        patch.object(backend, "_reconcile_toolchains"),
    ):
        backend._ensure_sandbox()

    create_env = mock_create.call_args.kwargs["env"]
    assert create_env["DOCKER_HOST"] == "tcp://127.0.0.1:2375"
    mock_ensure.assert_called_once()


def test_inspect_session_oci_stopped_with_persisted_state(tmp_path: Path) -> None:
    agent_id = uuid4()
    session_id = uuid4()
    docker_dir = get_session_docker_data_dir(tmp_path, agent_id, session_id)
    docker_dir.mkdir(parents=True)
    (docker_dir / "state.bin").write_bytes(b"12345")

    def handler(request: httpx.Request) -> httpx.Response:
        assert (
            request.url.path == f"/containers/{DindSidecarManager.container_name(session_id)}/json"
        )
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://docker")
    mgr = DindSidecarManager(settings=DindSettings(enabled=True), client=client)
    report = mgr.inspect_session_oci(tmp_path, agent_id, session_id)

    assert report.dind_available is True
    assert report.sidecar_running is False
    assert report.has_persisted_state is True
    assert report.persisted_bytes == 5
    assert report.images == []
    assert report.containers == []


def test_inspect_session_oci_running_parses_images_and_containers(tmp_path: Path) -> None:
    agent_id = uuid4()
    session_id = uuid4()
    sidecar_name = DindSidecarManager.container_name(session_id)

    exec_output = "\n".join(
        [
            json.dumps(
                {
                    "ID": "sha256:abc123def456",
                    "Repository": "seamus-oci-demo",
                    "Tag": "local",
                    "Size": "52.4MB",
                    "CreatedSince": "2 minutes ago",
                }
            ),
            "---SEAMUS-OCI-SPLIT---",
            json.dumps(
                {
                    "ID": "999888777666",
                    "Names": "oci-demo-web",
                    "Image": "seamus-oci-demo:local",
                    "State": "running",
                    "Status": "Up 1 minute",
                    "Ports": "0.0.0.0:18080->8080/tcp",
                    "CreatedAt": "2026-12-26 23:00:00 +0000 UTC",
                    "Command": '"python3 /app/server.py"',
                }
            ),
        ]
    )

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == f"/containers/{sidecar_name}/json":
            return httpx.Response(200, json={"State": {"Running": True}})
        if request.method == "POST" and request.url.path == f"/containers/{sidecar_name}/exec":
            return httpx.Response(201, json={"Id": "exec-1"})
        if request.method == "POST" and request.url.path == "/exec/exec-1/start":
            return httpx.Response(200, text=exec_output)
        raise AssertionError(f"Unexpected request: {request.method} {request.url}")

    client = httpx.Client(transport=httpx.MockTransport(handler), base_url="http://docker")
    mgr = DindSidecarManager(settings=DindSettings(enabled=True), client=client)
    report = mgr.inspect_session_oci(tmp_path, agent_id, session_id)

    assert report.sidecar_running is True
    assert len(report.images) == 1
    assert report.images[0].repository == "seamus-oci-demo"
    assert report.images[0].tag == "local"
    assert len(report.containers) == 1
    assert report.containers[0].name == "oci-demo-web"
    assert report.containers[0].state == "running"
    assert "18080->8080/tcp" in report.containers[0].ports
