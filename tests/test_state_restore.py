"""Tests for restore orchestration: refusal, ordering, verification, and git handling."""

from __future__ import annotations

from pathlib import Path

import pytest

from seamus.ops.restore import (
    RestoreOptions,
    RestoreRefused,
    destructive_plan,
    restore_state,
)
from seamus.ops.state_archive import (
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    SEAMUS_DUMP,
    unpack_archive,
)
from tests.state_fixtures import (
    FakeCommandRunner,
    FakeGiteaApi,
    Responder,
    compose_config_json,
    repos,
    state_archive,
)


def _noop_probe(url: str) -> None:
    assert url.endswith("/health")


def _project(tmp_path: Path) -> Path:
    (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    return tmp_path


def _options(tmp_path: Path, archive: Path, **overrides: object) -> RestoreOptions:
    defaults: dict[str, object] = {
        "archive": archive,
        "project_dir": _project(tmp_path),
        "compose_files": (Path("docker-compose.yml"),),
        "force": True,
    }
    defaults.update(overrides)
    return RestoreOptions(**defaults)  # type: ignore[arg-type]


def _runner(counts: dict[str, int] | None = None) -> FakeCommandRunner:
    """A runner whose canned output describes a healthy installation."""
    counts = counts or {"agents": 1, "sessions": 2}
    runner = FakeCommandRunner()
    runner.respond(" config --format json", stdout=compose_config_json())
    runner.respond(" ps --services", stdout="postgres\nbackend\ngitea\n")
    runner.respond(" ps -q postgres", stdout="pg123\n")
    runner.respond(" ps -q gitea", stdout="gt123\n")
    runner.respond(" ps -q backend", stdout="abc123\n")
    runner.respond("docker ps -q --filter volume=", stdout="abc123\ndef456\n")
    runner.respond("docker ps -q --filter label=opensandbox.io/id", stdout="")
    runner.respond("docker inspect", stdout="healthy\n")
    runner.respond(" up -d", stdout=b"")
    runner.respond(" port gitea", stdout="0.0.0.0:3001\n")
    runner.respond(" port backend", stdout="0.0.0.0:8000\n")
    runner.respond("docker run", stdout=b"")
    runner.respond(" stop ", stdout=b"")
    runner.respond("docker rm -f", stdout=b"")
    runner.respond(" fetch --all", stdout=b"")
    runner.respond(" switch --detach", stdout=b"")
    runner.respond(" cat-file -e", returncode=0)
    runner.respond(" rev-parse HEAD", stdout="e" * 40)
    runner.respond(" symbolic-ref --short", stdout="main")
    runner.respond(" describe --tags", stdout="e" * 40)
    runner.respond(" status --porcelain", stdout="")
    runner.respond("pg_restore", stdout=b"")
    runner.respond("ALTER SCHEMA public OWNER TO", stdout=b"")
    runner.respond("DROP TABLE", stdout=b"")
    runner.respond("pg_get_userbyid", stdout="gitea\n")
    runner.respond("information_schema.columns", stdout="agents|id|uuid\n")
    runner.respond(
        "count(*)", stdout="\n".join(f"{table}|{count}" for table, count in counts.items())
    )
    runner.respond(
        "system_state",
        stdout='sql_backfill_status\x1f{"completed": true, "schema_version": 3}\n',
    )
    return runner


def _override(runner: FakeCommandRunner, needle: str, responder: Responder) -> None:
    """Replace the first canned response matching `needle` with `responder`."""
    for index, existing in enumerate(runner.responders):
        if any(needle in existing_needle for existing_needle in existing.needles):
            runner.responders[index] = responder
            return
    raise AssertionError(f"no canned response matched {needle!r}")


class TestForceGuard:
    def test_refuses_without_force_before_any_command(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        with pytest.raises(RestoreRefused, match="--force") as excinfo:
            restore_state(runner, _options(tmp_path, archive, force=False))

        assert runner.calls == []
        assert "stop the backend" in excinfo.value.plan

    def test_refusal_plan_names_both_databases_and_the_volume(self, tmp_path: Path) -> None:
        manifest = unpack_archive(state_archive(tmp_path), tmp_path / "out")

        plan = destructive_plan(manifest)

        assert "'seamus'" in plan
        assert "'gitea'" in plan
        assert "seamus-test_gitea-data" in plan
        assert "openbao database" in plan
        assert "Re-run with --force" in plan

    def test_refuses_a_tampered_archive_without_touching_the_installation(
        self, tmp_path: Path
    ) -> None:
        archive = state_archive(tmp_path)
        data = bytearray(archive.read_bytes())
        data[-40:] = b"0" * 40
        archive.write_bytes(bytes(data))
        runner = _runner()

        with pytest.raises(RestoreRefused, match="cannot restore"):
            restore_state(runner, _options(tmp_path, archive))

        assert runner.calls == []

    def test_refuses_a_missing_archive(self, tmp_path: Path) -> None:
        with pytest.raises(RestoreRefused, match="does not exist"):
            restore_state(_runner(), _options(tmp_path, tmp_path / "nope.tar.gz"))


class TestRestoreOrdering:
    def test_dumps_are_applied_in_the_documented_order(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        order = [
            (" up -d postgres",),
            ("information_schema.columns",),
            (" ps --services",),
            (" stop backend",),
            (" stop gitea",),
            (GITEA_DUMP,),
            (SEAMUS_DUMP,),
            ("ALTER SCHEMA public OWNER TO", "seamus"),
            (GITEA_VOLUME_ARCHIVE,),
            ("count(*)",),
            (" up -d gitea",),
            (" up -d backend",),
        ]
        indexes = [runner.index_of(*needles) for needles in order]
        assert indexes == sorted(indexes)
        assert report.hard_failures == ()
        assert report.ok is True

    def test_sandbox_containers_are_removed_but_the_backend_is_not(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        removals = [call.argv for call in runner.calls if call.argv[:3] == ("docker", "rm", "-f")]
        assert removals == [("docker", "rm", "-f", "def456")]

    def test_ownership_is_reassigned_to_the_real_database_owner(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        reassign = runner.matching("ALTER SCHEMA public OWNER TO")
        assert len(reassign) == 2
        assert all('ALTER SCHEMA public OWNER TO "gitea"' in call.text for call in reassign)

    def test_postgres_starts_before_schema_drift_check_and_reports_progress(
        self, tmp_path: Path
    ) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()
        messages: list[str] = []

        restore_state(
            runner,
            _options(tmp_path, archive),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
            progress=messages.append,
        )

        assert runner.index_of(" up -d postgres") < runner.index_of("information_schema.columns")
        assert any("starting postgres" in m for m in messages)
        assert any("verifying backend health" in m for m in messages)

    def test_no_restart_skips_gitea_and_backend_startup(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        report = restore_state(
            runner,
            _options(tmp_path, archive, restart=False),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        started = [call.argv[-1] for call in runner.calls if call.argv[-3:-1] == ("up", "-d")]
        assert started == ["postgres"]
        assert any("--no-restart" in warning for warning in report.warnings)

    def test_helper_image_override_is_propagated_to_the_volume_restore(
        self, tmp_path: Path
    ) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        restore_state(
            runner,
            _options(tmp_path, archive, helper_image="custom:1"),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        volume_calls = [call for call in runner.matching("docker run") if "custom:1" in call.argv]
        assert volume_calls


class TestVerification:
    def test_count_mismatch_is_a_hard_failure(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner(counts={"agents": 7, "sessions": 2})

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("'agents' has 7 rows" in failure for failure in report.hard_failures)
        assert report.ok is False

    def test_missing_table_is_a_hard_failure(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner(counts={"sessions": 2})

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("'agents' is missing" in failure for failure in report.hard_failures)

    def test_system_state_drift_is_a_hard_failure(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()
        _override(
            runner,
            "system_state",
            Responder(("system_state",), b'sql_backfill_status\x1f{"completed": false}\n', 0),
        )

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("sql_backfill_status" in failure for failure in report.hard_failures)

    def test_ref_divergence_is_a_hard_failure(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()
        archived = repos()[0]
        drifted = type(archived)(
            owner=archived.owner,
            name=archived.name,
            private=archived.private,
            archived=archived.archived,
            mirror=archived.mirror,
            empty=archived.empty,
            default_branch=archived.default_branch,
            head_sha="b" * 40,
            refs=(type(archived.refs[0])("refs/heads/main", "b" * 40),),
        )

        report = restore_state(
            runner,
            _options(tmp_path, archive),
            gitea=FakeGiteaApi(repo_list=[drifted]),
            http_probe=_noop_probe,
        )

        assert any("head moved" in failure for failure in report.hard_failures)
        assert any("ref 'refs/heads/main' moved" in failure for failure in report.hard_failures)

    def test_missing_repository_and_user_are_hard_failures(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        report = restore_state(
            runner,
            _options(tmp_path, archive),
            gitea=FakeGiteaApi(user_list=[], repo_list=[]),
            http_probe=_noop_probe,
        )

        assert any("user 'seamus' is missing" in failure for failure in report.hard_failures)
        assert any(
            "repository 'agent-abc123/session-1' is missing" in failure
            for failure in report.hard_failures
        )

    def test_schema_drift_is_only_a_warning(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()
        _override(
            runner,
            "information_schema.columns",
            Responder(("information_schema.columns",), b"agents|id|uuid\nagents|extra|text\n", 0),
        )

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("schema drift" in warning for warning in report.warnings)
        assert report.hard_failures == ()

    def test_missing_env_file_is_only_a_warning(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = _runner()

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("no .env file" in warning for warning in report.warnings)
        assert report.hard_failures == ()

    def test_present_env_file_produces_no_warning(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        (_project(tmp_path) / ".env").write_text("HOST=0.0.0.0\n", encoding="utf-8")
        runner = _runner()

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert not any(".env" in warning for warning in report.warnings)


class TestGitMismatch:
    def _mismatched_runner(self) -> FakeCommandRunner:
        runner = _runner()
        _override(runner, "rev-parse", Responder((" rev-parse HEAD",), b"0" * 40 + b"\n", 0))
        return runner

    def test_warn_only_records_a_warning(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = self._mismatched_runner()

        report = restore_state(
            runner, _options(tmp_path, archive), gitea=FakeGiteaApi(), http_probe=_noop_probe
        )

        assert any("Seamus clone is at 000000000000" in warning for warning in report.warnings)
        assert not runner.matching(" switch ")

    def test_checkout_detaches_the_clone_at_the_archived_commit(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = self._mismatched_runner()

        report = restore_state(
            runner,
            _options(tmp_path, archive, git_mismatch="checkout"),
            gitea=FakeGiteaApi(),
            http_probe=_noop_probe,
        )

        switch = runner.matching(" switch --detach")[-1]
        assert switch.argv[-1] == "e" * 40
        assert any("checked the Seamus clone out" in warning for warning in report.warnings)

    def test_checkout_refuses_a_dirty_clone(self, tmp_path: Path) -> None:
        archive = state_archive(tmp_path)
        runner = self._mismatched_runner()
        _override(runner, "status", Responder((" status --porcelain",), b" M src/app.py\n", 0))

        with pytest.raises(RestoreRefused, match="uncommitted changes"):
            restore_state(
                runner,
                _options(tmp_path, archive, git_mismatch="checkout"),
                gitea=FakeGiteaApi(),
                http_probe=_noop_probe,
            )

        assert not runner.matching(" switch ")
        assert not runner.matching("pg_restore")
