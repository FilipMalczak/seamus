"""Tests for dump orchestration: capture, counts, service restart, and archive packing."""

from __future__ import annotations

from pathlib import Path

import pytest

from seamus.ops.dump import DumpOptions, dump_state
from seamus.ops.state_archive import (
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    SEAMUS_DUMP,
    StateArchiveError,
    unpack_archive,
)
from tests.state_fixtures import (
    FakeCommandRunner,
    FakeGiteaApi,
    compose_config_json,
)


def _noop_probe(url: str) -> None:
    assert url.endswith("/health")


def _project(tmp_path: Path) -> Path:
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    return tmp_path


def _options(tmp_path: Path, output: Path, **overrides: object) -> DumpOptions:
    defaults: dict[str, object] = {
        "output": output,
        "project_dir": _project(tmp_path),
        "compose_files": (Path("docker-compose.yml"),),
    }
    defaults.update(overrides)
    return DumpOptions(**defaults)  # type: ignore[arg-type]


def _runner(*, status: str = "") -> FakeCommandRunner:
    runner = FakeCommandRunner()
    runner.respond("compose", "config", stdout=compose_config_json())
    runner.respond("rev-parse", "HEAD", stdout="e" * 40)
    runner.respond("symbolic-ref", stdout="main")
    runner.respond("describe", stdout="e" * 40)
    runner.respond("status", "--porcelain", stdout=status)
    runner.respond("port", "backend", stdout="0.0.0.0:8000\n")
    runner.respond("port", "gitea", stdout="0.0.0.0:3001\n")
    runner.respond("ps", "--services", stdout="postgres\nbackend\ngitea\n")
    runner.respond("ps", "-q", "backend", stdout="abc123\n")
    runner.respond("ps", "-q", "gitea", stdout="ghi789\n")
    runner.respond("docker", "ps", "-q", "--filter", "volume=", stdout="abc123\ndef456\n")
    runner.respond("docker", "ps", "-q", "--filter", "label=opensandbox.io/id", stdout="")
    runner.respond("inspect", stdout="healthy\n")
    runner.respond("pg_dump", stdout=b"pg-custom-dump")
    runner.respond(
        "information_schema.columns",
        stdout="agents|id|uuid\nllm_usage|id|bigint\nsessions|id|uuid\n",
    )
    runner.respond("count(*)", stdout="agents|1\nllm_usage|4\nsessions|2\n")
    runner.respond(
        "system_state",
        stdout='sql_backfill_status\x1f{"completed": true, "schema_version": 3}\n',
    )
    runner.respond("docker", "run", stdout=b"gitea-volume-tar")
    runner.respond("docker", "rm", "-f", stdout=b"")
    runner.respond("stop", stdout=b"")
    runner.respond("up", "-d", stdout=b"")
    return runner


class TestDumpState:
    def test_dumps_databases_volume_dynamic_counts_and_packs_valid_archive(
        self, tmp_path: Path
    ) -> None:
        runner = _runner()
        output = tmp_path / "out" / "state.tar.gz"
        messages: list[str] = []

        result = dump_state(
            runner,
            _options(tmp_path, output),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
            progress=messages.append,
        )

        assert result.archive == output
        assert output.is_file()
        manifest = unpack_archive(output, tmp_path / "unpacked")
        assert manifest == result.manifest
        assert manifest.counts == {"agents": 1, "llm_usage": 4, "sessions": 2}
        assert manifest.system_state == {
            "sql_backfill_status": {"completed": True, "schema_version": 3}
        }
        assert (tmp_path / "unpacked" / SEAMUS_DUMP).read_bytes() == b"pg-custom-dump"
        assert (tmp_path / "unpacked" / GITEA_DUMP).read_bytes() == b"pg-custom-dump"
        assert (tmp_path / "unpacked" / GITEA_VOLUME_ARCHIVE).read_bytes() == b"gitea-volume-tar"

        count_sql = runner.matching("count(*)")[0].argv[-1]
        assert 'FROM "llm_usage"' in count_sql
        up_calls = [call.argv for call in runner.matching("up", "-d")]
        assert len(up_calls) == 1
        assert "--no-deps" in up_calls[0]
        assert up_calls[0][-1] == "backend"
        assert any("removed 1 running sandbox container(s)" in w for w in manifest.warnings)
        assert messages

    def test_stop_gitea_restarts_gitea_before_backend(self, tmp_path: Path) -> None:
        runner = _runner()
        output = tmp_path / "state.tar.gz"

        result = dump_state(
            runner,
            _options(tmp_path, output, stop_gitea=True),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        stopped = [
            call.argv[-1]
            for call in runner.calls
            if len(call.argv) >= 2 and call.argv[-2] == "stop"
        ]
        started = [
            call.argv[-1] for call in runner.calls if "up" in call.argv and "-d" in call.argv
        ]
        assert stopped == ["backend", "gitea"]
        assert started == ["gitea", "backend"]
        assert any("Gitea was stopped" in w for w in result.manifest.warnings)

    def test_no_restart_leaves_stopped_services_down(self, tmp_path: Path) -> None:
        runner = _runner()
        output = tmp_path / "state.tar.gz"

        dump_state(
            runner,
            _options(tmp_path, output, restart=False),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        assert any(len(call.argv) >= 2 and call.argv[-2] == "stop" for call in runner.calls)
        assert not any("up" in call.argv and "-d" in call.argv for call in runner.calls)

    def test_capture_failure_still_restarts_stopped_services(self, tmp_path: Path) -> None:
        runner = _runner()
        for index, responder in enumerate(runner.responders):
            if "docker" in responder.needles and "run" in responder.needles:
                runner.responders[index] = type(responder)(("docker", "run"), b"", returncode=1)
                break
        output = tmp_path / "state.tar.gz"

        with pytest.raises(AssertionError, match="fake failure"):
            dump_state(
                runner,
                _options(tmp_path, output),
                gitea=FakeGiteaApi(),
                http_probe=_noop_probe,
            )

        started = [call.argv[-1] for call in runner.matching("up", "-d")]
        assert started == ["backend"]
        assert not output.exists()

    def test_dirty_clone_records_warning(self, tmp_path: Path) -> None:
        runner = _runner(status=" M README.md")
        output = tmp_path / "state.tar.gz"

        result = dump_state(
            runner,
            _options(tmp_path, output),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        assert result.manifest.seamus_repo.dirty is True
        assert any("uncommitted changes" in w for w in result.manifest.warnings)

    def test_missing_gitea_port_fails_cleanly(self, tmp_path: Path) -> None:
        runner = _runner()
        for index, responder in enumerate(runner.responders):
            if responder.needles == ("port", "gitea"):
                runner.responders[index] = type(responder)(("port", "gitea"), b"", returncode=0)
                break

        with pytest.raises(StateArchiveError, match="published Gitea port"):
            dump_state(runner, _options(tmp_path, tmp_path / "state.tar.gz"))
