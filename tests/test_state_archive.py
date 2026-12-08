"""Tests for the state archive primitives (manifest, packing, discovery, SQL argv)."""

from __future__ import annotations

import dataclasses
import email.message
import io
import json
import subprocess
import tarfile
import urllib.error
import urllib.request
from collections.abc import Sequence
from pathlib import Path

import pytest

from seamus.ops.state_archive import (
    GITEA_DUMP,
    GITEA_VOLUME_ARCHIVE,
    MANIFEST_NAME,
    SEAMUS_DUMP,
    CommandError,
    ComposeInvocation,
    DatabaseDump,
    EntryChecksum,
    GiteaApi,
    RepoMetadata,
    RepoRef,
    SeamusRepoState,
    StateArchiveError,
    StateManifest,
    SubprocessRunner,
    TableFingerprint,
    VolumeDump,
    archive_volume,
    checkout_commit,
    compare_refs,
    compose_invocation,
    diff_fingerprint,
    discover_image_versions,
    discover_installation,
    drop_public_objects,
    dump_database,
    entry_checksums,
    expected_members,
    has_commit,
    manifest_from_json,
    manifest_to_json,
    pack_archive,
    parse_database_url_db,
    published_port,
    read_repo_state,
    read_table_counts,
    reassign_ownership,
    restore_database,
    sandbox_container_ids,
    unpack_archive,
    verify_entries,
    volume_archive_argv,
    volume_restore_argv,
)
from tests.state_fixtures import (
    FakeCommandRunner,
    compose_config_json,
    orgs,
    repos,
    users,
)


def _manifest(entries: dict[str, EntryChecksum] | None = None) -> StateManifest:
    return StateManifest(
        created_at="2026-01-02T03:04:05Z",
        compose_project="seamus-test",
        seamus_repo=SeamusRepoState(commit="f" * 40, branch="main", describe="f" * 40, dirty=False),
        versions={"backend": "seamus-backend:local"},
        databases=(
            DatabaseDump(name="seamus", archive=SEAMUS_DUMP, sha256="1", size_bytes=10),
            DatabaseDump(name="gitea", archive=GITEA_DUMP, sha256="2", size_bytes=20),
        ),
        volumes=(
            VolumeDump(
                key="gitea-data",
                actual_name="seamus-test_gitea-data",
                archive=GITEA_VOLUME_ARCHIVE,
                includes=("git/repositories",),
                sha256="3",
                size_bytes=30,
            ),
        ),
        repos=tuple(repos()),
        users=tuple(users()),
        orgs=tuple(orgs()),
        fingerprint=(TableFingerprint(table="agents", columns=(("id", "uuid"),)),),
        counts={"agents": 1},
        system_state={"sql_backfill_status": {"completed": True, "schema_version": 3}},
        entries=entries if entries is not None else {},
        warnings=("a warning",),
        excluded=("openbao database",),
    )


def _stage(tmp_path: Path) -> Path:
    stage = tmp_path / "stage"
    for name, payload in (
        (SEAMUS_DUMP, b"seamus-dump"),
        (GITEA_DUMP, b"gitea-dump"),
        (GITEA_VOLUME_ARCHIVE, b"volume-tar"),
    ):
        path = stage / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(payload)
    return stage


class TestManifest:
    def test_round_trip_preserves_every_field(self) -> None:
        manifest = _manifest({"x": EntryChecksum(sha256="a", size_bytes=1)})
        restored = manifest_from_json(manifest_to_json(manifest))
        assert restored == manifest

    def test_rejects_a_foreign_format(self) -> None:
        payload = json.loads(manifest_to_json(_manifest()))
        payload["format"] = "something-else"
        with pytest.raises(StateArchiveError, match="not a Seamus state archive"):
            manifest_from_json(json.dumps(payload))

    def test_rejects_an_unknown_format_version(self) -> None:
        payload = json.loads(manifest_to_json(_manifest()))
        payload["format_version"] = 99
        with pytest.raises(StateArchiveError, match="unsupported state archive format"):
            manifest_from_json(json.dumps(payload))

    def test_reports_invalid_json(self) -> None:
        with pytest.raises(StateArchiveError, match="not valid JSON"):
            manifest_from_json("{")

    def test_reports_missing_required_fields(self) -> None:
        payload = json.loads(manifest_to_json(_manifest()))
        del payload["counts"]
        with pytest.raises(StateArchiveError, match="missing required field 'counts'"):
            manifest_from_json(json.dumps(payload))


class TestArchivePacking:
    def test_pack_then_unpack_round_trips(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = dataclasses.replace(_manifest(), entries=entry_checksums(stage))
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        archive = tmp_path / "state.tar.gz"

        pack_archive(stage, archive)
        unpacked = unpack_archive(archive, tmp_path / "out")

        assert unpacked == manifest
        assert (tmp_path / "out" / SEAMUS_DUMP).read_bytes() == b"seamus-dump"

    def test_pack_writes_only_the_expected_members(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = dataclasses.replace(_manifest(), entries=entry_checksums(stage))
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        archive = tmp_path / "state.tar.gz"

        pack_archive(stage, archive)
        with tarfile.open(archive, "r:gz") as tar:
            assert {member.name for member in tar.getmembers()} == set(expected_members())

    def test_pack_requires_a_manifest(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        with pytest.raises(StateArchiveError, match="cannot pack archive"):
            pack_archive(stage, tmp_path / "state.tar.gz")

    def test_unpack_rejects_tampered_payloads(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = dataclasses.replace(_manifest(), entries=entry_checksums(stage))
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        archive = tmp_path / "state.tar.gz"
        pack_archive(stage, archive)

        tampered = tmp_path / "tampered"
        tampered.mkdir()
        with tarfile.open(archive, "r:gz") as tar:
            tar.extractall(tampered, filter="data")
        (tampered / SEAMUS_DUMP).write_bytes(b"seamus-dump-tampered")
        with tarfile.open(archive, "w:gz") as tar:
            for name in sorted(expected_members()):
                tar.add(tampered / name, arcname=name)

        with pytest.raises(StateArchiveError, match="checksum mismatch"):
            unpack_archive(archive, tmp_path / "out")

    def test_unpack_rejects_extra_members(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = dataclasses.replace(_manifest(), entries=entry_checksums(stage))
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        extra = stage / "dumps" / "extra.pgdump"
        extra.write_bytes(b"unexpected")

        archive = tmp_path / "state.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            for name in (*sorted(expected_members()), "dumps/extra.pgdump"):
                tar.add(stage / name, arcname=name)

        with pytest.raises(StateArchiveError, match="unexpected members"):
            unpack_archive(archive, tmp_path / "out")

    def test_unpack_rejects_missing_members(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = dataclasses.replace(_manifest(), entries=entry_checksums(stage))
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        archive = tmp_path / "state.tar.gz"
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(stage / MANIFEST_NAME, arcname=MANIFEST_NAME)

        with pytest.raises(StateArchiveError, match="missing required members"):
            unpack_archive(archive, tmp_path / "out")

    def test_unpack_rejects_path_traversal(self, tmp_path: Path) -> None:
        archive = tmp_path / "state.tar.gz"
        outside = tmp_path / "outside.txt"
        outside.write_bytes(b"nope")
        with tarfile.open(archive, "w:gz") as tar:
            tar.add(outside, arcname="../outside.txt")

        with pytest.raises(StateArchiveError, match="unsafe member name"):
            unpack_archive(archive, tmp_path / "out")

    def test_verify_detects_a_missing_entry_record(self, tmp_path: Path) -> None:
        stage = _stage(tmp_path)
        manifest = _manifest({})
        (stage / MANIFEST_NAME).write_text(manifest_to_json(manifest), encoding="utf-8")
        with pytest.raises(StateArchiveError, match="manifest entry list"):
            verify_entries(stage, manifest)


class TestFingerprintAndRefs:
    def test_fingerprint_diff_reports_missing_table_and_extra_column(self) -> None:
        expected = [
            TableFingerprint("agents", (("id", "uuid"), ("name", "text"))),
            TableFingerprint("sessions", (("id", "uuid"),)),
        ]
        actual = [
            TableFingerprint("agents", (("id", "uuid"), ("legacy", "text"))),
            TableFingerprint("tg_state", (("id", "uuid"),)),
        ]
        messages = diff_fingerprint(expected, actual)
        assert "table 'sessions' is missing from the live database" in messages
        assert "column agents.name is missing from the live database" in messages
        assert "live database has extra column agents.legacy" in messages
        assert "live database has extra table 'tg_state'" in messages

    def test_fingerprint_diff_reports_type_changes(self) -> None:
        expected = [TableFingerprint("agents", (("id", "uuid"),))]
        actual = [TableFingerprint("agents", (("id", "text"),))]
        assert diff_fingerprint(expected, actual) == [
            "column agents.id changed type 'text' -> 'uuid'"
        ]

    def test_matching_fingerprints_produce_no_messages(self) -> None:
        table = TableFingerprint("agents", (("id", "uuid"),))
        assert diff_fingerprint([table], [table]) == []

    def test_compare_refs_reports_moved_missing_and_extra_refs(self) -> None:
        expected = RepoMetadata(
            owner="o",
            name="r",
            private=False,
            archived=False,
            mirror=False,
            empty=False,
            default_branch="main",
            head_sha="a" * 40,
            refs=(
                RepoRef("refs/heads/main", "a" * 40),
                RepoRef("refs/heads/gone", "b" * 40),
            ),
        )
        actual = RepoMetadata(
            owner="o",
            name="r",
            private=False,
            archived=False,
            mirror=False,
            empty=False,
            default_branch="main",
            head_sha="c" * 40,
            refs=(
                RepoRef("refs/heads/main", "c" * 40),
                RepoRef("refs/heads/extra", "d" * 40),
            ),
        )
        messages = compare_refs(expected, actual)
        assert any("ref 'refs/heads/main' moved" in message for message in messages)
        assert any("ref 'refs/heads/gone' is missing" in message for message in messages)
        assert any("unexpected ref 'refs/heads/extra'" in message for message in messages)
        assert any("head moved" in message for message in messages)

    def test_compare_refs_reports_flag_and_branch_drift(self) -> None:
        expected = RepoMetadata("o", "r", False, False, False, False, "main", "", ())
        actual = RepoMetadata("o", "r", True, True, True, False, "master", "", ())
        messages = compare_refs(expected, actual)
        assert "o/r: archived flag is True, expected False" in messages
        assert "o/r: mirror flag is True, expected False" in messages
        assert "o/r: default branch is 'master', expected 'main'" in messages


class TestRepositoryState:
    def _runner(self, *, commit: str, branch: str, status: str = "") -> FakeCommandRunner:
        runner = FakeCommandRunner()
        runner.respond("rev-parse", "HEAD", stdout=commit)
        runner.respond("symbolic-ref", stdout=branch)
        runner.respond("describe", stdout=commit)
        runner.respond("status", "--porcelain", stdout=status)
        return runner

    def test_read_repo_state_reports_clean_head(self) -> None:
        runner = self._runner(commit="a" * 40, branch="main")
        state = read_repo_state(runner, Path("/repo"))
        assert state.commit == "a" * 40
        assert state.branch == "main"
        assert state.describe == "a" * 40
        assert state.dirty is False
        assert state.changed_paths == ()

    def test_read_repo_state_reports_changed_paths(self) -> None:
        runner = self._runner(commit="a" * 40, branch="main", status=" M src/app.py\n?? notes.md")
        state = read_repo_state(runner, Path("/repo"))
        assert state.dirty is True
        assert state.changed_paths == ("src/app.py", "notes.md")

    def test_read_repo_state_reports_a_detached_head(self) -> None:
        runner = FakeCommandRunner()
        runner.respond("rev-parse", "HEAD", stdout="b" * 40)
        runner.respond("symbolic-ref", returncode=1)
        runner.respond("describe", stdout="b" * 40)
        runner.respond("status", "--porcelain", stdout="")
        assert read_repo_state(runner, Path("/repo")).branch == "HEAD"

    def test_checkout_commit_detaches_at_the_archived_commit(self) -> None:
        runner = self._runner(commit="c" * 40, branch="main")
        runner.respond("cat-file", returncode=0)
        runner.respond("switch", stdout=b"")

        checkout_commit(runner, Path("/repo"), "c" * 40)

        switch = runner.matching("switch")[-1]
        assert switch.argv[-3:] == ("switch", "--detach", "c" * 40)
        assert not runner.matching("fetch")

    def test_checkout_commit_refuses_a_dirty_tree(self) -> None:
        runner = self._runner(commit="c" * 40, branch="main", status=" M dirty.txt")

        with pytest.raises(StateArchiveError, match="uncommitted changes"):
            checkout_commit(runner, Path("/repo"), "c" * 40)

        assert not runner.matching("switch")
        assert not runner.matching("fetch")

    def test_checkout_commit_fetches_an_unknown_commit_then_fails_cleanly(self) -> None:
        runner = self._runner(commit="c" * 40, branch="main")
        runner.respond("cat-file", returncode=1)
        runner.respond("fetch", stdout=b"")

        with pytest.raises(StateArchiveError, match="not available in the local clone"):
            checkout_commit(runner, Path("/repo"), "0" * 40)

        assert runner.matching("fetch")
        assert not runner.matching("switch")

    def test_has_commit_reflects_git_cat_file(self) -> None:
        runner = FakeCommandRunner()
        runner.respond("cat-file", returncode=0)
        assert has_commit(runner, Path("/repo"), "c" * 40) is True

        missing = FakeCommandRunner()
        missing.respond("cat-file", returncode=1)
        assert has_commit(missing, Path("/repo"), "0" * 40) is False


class TestComposeDiscovery:
    def _invocation(self, tmp_path: Path) -> ComposeInvocation:
        (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        return compose_invocation(tmp_path, (Path("docker-compose.yml"),), None)

    def test_discovery_derives_volume_names_and_databases(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("compose", "config", stdout=compose_config_json())
        installation = discover_installation(runner, self._invocation(tmp_path))

        assert installation.project == "seamus-test"
        assert installation.postgres_user == "gitea"
        assert installation.postgres_db == "gitea"
        assert installation.seamus_db == "seamus"
        assert installation.volumes["gitea-data"] == "seamus-test_gitea-data"
        assert installation.volumes["postgres-data"] == "seamus-test_postgres-data"
        assert installation.volumes["backend-workspaces"] == "seamus-workspaces"
        assert installation.workspaces_volume == "seamus-workspaces"
        assert installation.gitea_admin_user == "seamus"

    def test_discovery_honours_an_explicit_volume_name(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond(
            "compose",
            "config",
            stdout=compose_config_json(volumes={"gitea-data": {"name": "custom-gitea"}}),
        )
        installation = discover_installation(runner, self._invocation(tmp_path))
        assert installation.volumes["gitea-data"] == "custom-gitea"

    def test_discovery_falls_back_to_the_default_seamus_database(self, tmp_path: Path) -> None:
        payload = json.loads(compose_config_json())
        payload["services"]["backend"]["environment"].pop("DATABASE_URL")
        runner = FakeCommandRunner()
        runner.respond("compose", "config", stdout=json.dumps(payload))
        installation = discover_installation(runner, self._invocation(tmp_path))
        assert installation.seamus_db == "seamus"

    def test_discovery_rejects_unparseable_output(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("compose", "config", stdout="not json")
        with pytest.raises(StateArchiveError, match="could not parse"):
            discover_installation(runner, self._invocation(tmp_path))

    def test_image_versions_include_only_services_with_an_image(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("compose", "config", stdout=compose_config_json())
        versions = discover_image_versions(runner, self._invocation(tmp_path))
        assert versions == {
            "backend": "seamus-backend:local",
            "gitea": "gitea/gitea:latest",
            "postgres": "postgres:16-alpine",
        }

    def test_compose_invocation_rejects_a_missing_file(self, tmp_path: Path) -> None:
        with pytest.raises(StateArchiveError, match="does not exist"):
            compose_invocation(tmp_path, (Path("nope.yml"),), None)

    def test_compose_invocation_puts_project_and_files_first(self, tmp_path: Path) -> None:
        (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        invocation = compose_invocation(tmp_path, (Path("docker-compose.yml"),), "proj")
        assert invocation.argv("ps") == [
            "docker",
            "compose",
            "-p",
            "proj",
            "-f",
            str(tmp_path / "docker-compose.yml"),
            "ps",
        ]

    @pytest.mark.parametrize(
        ("url", "expected"),
        [
            ("postgresql+psycopg://seamus:seamus@postgres:5432/seamus", "seamus"),
            ("postgresql://u:p@h:5432/other_db", "other_db"),
            ("", None),
            ("postgresql://u:p@h:5432/", None),
        ],
    )
    def test_parse_database_url_db(self, url: str, expected: str | None) -> None:
        assert parse_database_url_db(url) == expected

    def test_published_port_parses_the_host_port(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("port", "backend", stdout="0.0.0.0:49153\n")
        assert published_port(runner, self._invocation(tmp_path), "backend", 8000) == 49153

    def test_published_port_returns_none_when_unpublished(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("port", "backend", stdout="")
        assert published_port(runner, self._invocation(tmp_path), "backend", 8000) is None

    def test_sandbox_containers_exclude_the_backend(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("ps", "-q", "backend", stdout="abcdef123\n")
        runner.respond("docker", "ps", "-q", "--filter", "volume=", stdout="abcdef123999\nffff\n")
        runner.respond("docker", "ps", "-q", "--filter", "label=opensandbox.io/id", stdout="")
        ids = sandbox_container_ids(runner, self._invocation(tmp_path), "seamus-workspaces")
        assert ids == ["ffff"]

    def test_sandbox_containers_match_opensandbox_bind_mounts(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("ps", "-q", "backend", stdout="abcdef123\n")
        runner.respond("docker", "ps", "-q", "--filter", "volume=", stdout="")
        runner.respond(
            "docker",
            "ps",
            "-q",
            "--filter",
            "label=opensandbox.io/id",
            stdout="abcdef123\nsbx-live\nsbx-other\n",
        )
        runner.respond(
            "docker",
            "inspect",
            stdout=(
                'sbx-live-full\t[{"Type":"bind","Source":"/var/lib/docker/volumes/seamus-workspaces/_data/a/b/data"}]\n'
                'sbx-other-full\t[{"Type":"bind","Source":"/var/lib/docker/volumes/other-workspaces/_data/c/d/data"}]\n'
            ),
        )
        ids = sandbox_container_ids(runner, self._invocation(tmp_path), "seamus-workspaces")
        assert ids == ["sbx-live-full"]
        inspect_call = runner.matching("docker", "inspect")[0]
        assert "sbx-live" in inspect_call.argv
        assert "sbx-other" in inspect_call.argv
        assert "abcdef123" not in inspect_call.argv


class TestSqlHelpers:
    def _invocation(self, tmp_path: Path) -> ComposeInvocation:
        (tmp_path / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
        return compose_invocation(tmp_path, (Path("docker-compose.yml"),), None)

    def test_dump_database_uses_a_custom_format_copy(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        dest = tmp_path / "seamus.pgdump"
        runner.respond("pg_dump")
        dump_database(runner, self._invocation(tmp_path), "gitea", "seamus", dest)
        call = runner.calls[-1]
        assert call.argv[-1] == "seamus"
        for flag in (
            "-Fc",
            "--no-owner",
            "--no-privileges",
            "--exclude-table=public.vault_kv_store",
            "--exclude-table=public.vault_ha_locks",
        ):
            assert flag in call.argv
        assert call.stdout_path == dest

    def test_restore_database_streams_the_archive_on_stdin(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        src = tmp_path / "seamus.pgdump"
        src.write_bytes(b"dump")
        runner.respond("pg_restore")
        restore_database(runner, self._invocation(tmp_path), "gitea", "seamus", src)
        call = runner.calls[-1]
        assert "pg_restore" in call.argv
        assert call.argv[call.argv.index("-d") + 1] == "seamus"
        assert call.stdin_path == src
        assert "--exit-on-error" in call.argv

    def test_drop_public_objects_preserves_vault_tables(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("psql", "ON_ERROR_STOP=1", stdout="")
        drop_public_objects(runner, self._invocation(tmp_path), "gitea", "seamus")
        sql = runner.calls[-1].argv[-1]
        assert "DROP TABLE IF EXISTS public." in sql
        assert "vault_kv_store" in sql
        assert "vault_ha_locks" in sql

    def test_reassign_ownership_targets_the_real_database_owner(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("psql", stdout="")
        reassign_ownership(runner, self._invocation(tmp_path), "gitea", "seamus", "gitea", "seamus")
        sql = runner.calls[-1].argv[-1]
        assert "REASSIGN OWNED" not in sql
        assert "ALTER TABLE public." in sql
        assert "ALTER SEQUENCE public." in sql
        assert "vault_kv_store" in sql
        assert "quote_ident('seamus')" in sql
        assert 'ALTER SCHEMA public OWNER TO "seamus"' in sql

    def test_table_counts_generate_one_union_query(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        runner.respond("psql", stdout="agents|3\nsessions|2\n")
        counts = read_table_counts(
            runner, self._invocation(tmp_path), "gitea", "seamus", ("agents", "sessions")
        )
        assert counts == {"agents": 3, "sessions": 2}
        sql = runner.calls[-1].argv[-1]
        assert "UNION ALL" in sql
        assert 'FROM "agents"' in sql

    def test_table_counts_skip_an_empty_table_list(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        assert read_table_counts(runner, self._invocation(tmp_path), "gitea", "seamus", ()) == {}
        assert runner.calls == []


class TestVolumeHelpers:
    def test_archive_argv_uses_the_include_list_not_excludes(self) -> None:
        argv = volume_archive_argv("vol", ("git/repositories", "gitea/lfs"), "helper:1")
        assert argv[:5] == ["docker", "run", "--rm", "-v", "vol:/data:ro"]
        script = argv[-1]
        assert "--exclude" not in script
        assert "git/repositories" in script
        assert "tar -czf -" in script

    def test_restore_argv_wipes_then_extracts(self) -> None:
        argv = volume_restore_argv("vol", "helper:1")
        assert "-i" in argv
        script = argv[-1]
        assert script.index("rm -rf") < script.index("tar -xzf")
        assert script.index("tar -xzf") < script.index("chown")
        assert "tar -xzf - -C /data" in script
        assert "/data/git /data/gitea" in script

    def test_archive_volume_writes_to_the_destination(self, tmp_path: Path) -> None:
        runner = FakeCommandRunner()
        dest = tmp_path / "vol.tar.gz"
        runner.respond("docker", "run")
        archive_volume(runner, "vol", ("git/repositories",), dest, helper_image="helper:1")
        call = runner.calls[-1]
        assert call.stdout_path == dest
        assert "helper:1" in call.argv


class TestSubprocessRunner:
    def test_command_error_carries_argv_and_stderr(self) -> None:
        runner = SubprocessRunner()
        with pytest.raises(CommandError) as excinfo:
            runner.run(["sh", "-c", "echo boom >&2; exit 3"])
        assert excinfo.value.returncode == 3
        assert excinfo.value.argv == ("sh", "-c", "echo boom >&2; exit 3")
        assert "boom" in excinfo.value.stderr

    def test_stdout_path_captures_bytes_and_stdin_path_streams_them(self, tmp_path: Path) -> None:
        source = tmp_path / "in"
        source.write_bytes(b"payload")
        dest = tmp_path / "out"

        SubprocessRunner().run(["cat"], stdin_path=source, stdout_path=dest)

        assert dest.read_bytes() == b"payload"

    def test_compose_commands_force_an_empty_env_file_set(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, object] = {}

        def fake_run(argv: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            seen["argv"] = list(argv)
            seen["env"] = kwargs["env"]
            return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

        monkeypatch.delenv("COMPOSE_ENV_FILES", raising=False)
        monkeypatch.setattr(subprocess, "run", fake_run)

        SubprocessRunner().run(["docker", "compose", "ps"])

        env = seen["env"]
        assert isinstance(env, dict)
        assert env["COMPOSE_ENV_FILES"] == "/dev/null"

    def test_non_compose_commands_keep_the_ambient_environment(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        seen: dict[str, object] = {}

        def fake_run(argv: Sequence[str], **kwargs: object) -> subprocess.CompletedProcess[bytes]:
            seen["env"] = kwargs["env"]
            return subprocess.CompletedProcess(argv, 0, stdout=b"", stderr=b"")

        monkeypatch.setenv("COMPOSE_ENV_FILES", "/custom")
        monkeypatch.setattr(subprocess, "run", fake_run)

        SubprocessRunner().run(["git", "status"])

        env = seen["env"]
        assert isinstance(env, dict)
        assert env["COMPOSE_ENV_FILES"] == "/custom"

    def test_failures_are_returned_when_check_is_disabled(self) -> None:
        result = SubprocessRunner().run(["sh", "-c", "echo boom >&2; exit 3"], check=False)
        assert result.returncode == 3
        assert result.text() == ""


class _FakeHttpResponse:
    def __init__(self, payload: object) -> None:
        self._body = json.dumps(payload).encode("utf-8")

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> _FakeHttpResponse:
        return self

    def __exit__(self, *args: object) -> None:
        return None


class TestGiteaApi:
    def test_list_repos_paginates_search_deduplicates_and_fetches_refs(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        calls: list[str] = []

        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHttpResponse:
            path = req.full_url.removeprefix("http://gitea:3000")
            calls.append(path)
            if path == "/api/v1/repos/search?private=true&limit=2&page=1":
                return _FakeHttpResponse(
                    {
                        "ok": True,
                        "data": [
                            {
                                "name": "session-1",
                                "owner": {"login": "agent-b"},
                                "private": True,
                                "archived": False,
                                "mirror": False,
                                "empty": False,
                                "default_branch": "main",
                            },
                            {
                                "name": "agent",
                                "owner": {"login": "agent-a"},
                                "private": True,
                                "archived": False,
                                "mirror": False,
                                "empty": False,
                                "default_branch": "main",
                            },
                        ],
                    }
                )
            if path == "/api/v1/repos/search?private=true&limit=2&page=2":
                return _FakeHttpResponse(
                    {
                        "ok": True,
                        "data": [
                            {
                                "name": "agent",
                                "owner": {"login": "agent-a"},
                                "private": True,
                                "archived": False,
                                "mirror": False,
                                "empty": False,
                                "default_branch": "main",
                            }
                        ],
                    }
                )
            if path == "/api/v1/repos/agent-a/agent/git/refs":
                return _FakeHttpResponse([{"ref": "refs/heads/main", "object": {"sha": "a" * 40}}])
            if path == "/api/v1/repos/agent-b/session-1/git/refs":
                return _FakeHttpResponse([{"ref": "refs/heads/main", "object": {"sha": "b" * 40}}])
            raise AssertionError(f"unexpected URL: {req.full_url}")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        api = GiteaApi("http://gitea:3000", "seamus", "pw", page_size=2)

        repos = api.list_repos()

        assert [(repo.owner, repo.name) for repo in repos] == [
            ("agent-a", "agent"),
            ("agent-b", "session-1"),
        ]
        assert repos[0].head_sha == "a" * 40
        assert repos[1].head_sha == "b" * 40
        assert calls.count("/api/v1/repos/search?private=true&limit=2&page=1") == 1
        assert calls.count("/api/v1/repos/search?private=true&limit=2&page=2") == 1

    def test_list_orgs_supports_name_fallback_and_public_orgs_endpoint(
        self, monkeypatch: pytest.MonkeyPatch
    ) -> None:
        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHttpResponse:
            path = req.full_url.removeprefix("http://gitea:3000")
            if path.startswith("/api/v1/admin/orgs"):
                raise urllib.error.HTTPError(
                    req.full_url,
                    404,
                    "Not Found",
                    email.message.Message(),
                    io.BytesIO(b"not found"),
                )
            if path.startswith("/api/v1/orgs"):
                return _FakeHttpResponse(
                    [
                        {"username": "agent-1", "visibility": "public"},
                        {"name": "mirrors", "visibility": "limited"},
                    ]
                )
            raise AssertionError(f"unexpected URL: {req.full_url}")

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        orgs = GiteaApi("http://gitea:3000", "seamus", "pw").list_orgs()
        assert [(org.name, org.visibility) for org in orgs] == [
            ("agent-1", "public"),
            ("mirrors", "limited"),
        ]

    @pytest.mark.parametrize("status", [404, 409])
    def test_repo_refs_treats_404_and_409_as_empty(
        self, monkeypatch: pytest.MonkeyPatch, status: int
    ) -> None:
        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHttpResponse:
            raise urllib.error.HTTPError(
                req.full_url, status, "err", email.message.Message(), io.BytesIO(b"empty")
            )

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert GiteaApi("http://gitea:3000", "seamus", "pw")._repo_refs("o/r") == ()

    def test_repo_refs_treats_json_null_as_empty(self, monkeypatch: pytest.MonkeyPatch) -> None:
        def fake_urlopen(req: urllib.request.Request, timeout: float = 0) -> _FakeHttpResponse:
            return _FakeHttpResponse(None)

        monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
        assert GiteaApi("http://gitea:3000", "seamus", "pw")._repo_refs("o/r") == ()
