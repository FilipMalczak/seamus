"""Tests for external forge abstractions, GitHub PR creation, and PR description daemon."""

from __future__ import annotations

import json
import subprocess
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import httpx
import pytest

from seamus.config.models import (
    AgentConfig,
    DaemonPrDescriptionConfig,
    ExternalRepositoryConfig,
    InferenceConfig,
    InferenceProvider,
)
from seamus.credentials.models import collect_credential_ids_from_config
from seamus.domain.artifacts import SUPERVISORY_MESSAGE_INDICATOR
from seamus.domain.entities import Session, Thread
from seamus.forges import ForgeAPIError, GitHubForge, detect_forge, get_forge_client
from seamus.harness.daemon_messages import build_daemon_answer_events
from seamus.harness.daemons.pr_description import (
    format_session_chat_history,
    generate_pr_title_and_description,
    parse_pr_title_and_description,
)
from seamus.harness.usage import UsageRecord, format_session_pr_usage_summary
from seamus.persistence.config import DatabaseSettings
from seamus.persistence.db.engine import DatabaseManager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.external_repo import ExternalRepositoryManager


class TestForgeDetectionAndUrlParsing:
    def test_detect_github_https_and_ssh_urls(self) -> None:
        for url in (
            "https://github.com/octocat/hello-world",
            "https://github.com/octocat/hello-world.git",
            "git@github.com:octocat/hello-world.git",
            "ssh://git@github.com/octocat/hello-world.git",
        ):
            detected = detect_forge(url)
            assert detected is not None, f"Expected GitHub detection for {url}"
            client, ref = detected
            assert client.forge_id == "github"
            assert ref.owner == "octocat"
            assert ref.repo == "hello-world"
            assert ref.web_url == "https://github.com/octocat/hello-world"

    def test_non_github_urls_return_none(self) -> None:
        assert detect_forge("https://gitlab.com/org/repo.git") is None
        assert detect_forge("https://gitea.example.com/org/repo.git") is None
        assert detect_forge("https://github.com/only-owner") is None
        assert get_forge_client("github") is not None
        assert get_forge_client("unknown") is None


class TestGitHubForgeClient:
    def test_create_get_and_list_pull_requests(self) -> None:
        captured: list[httpx.Request] = []

        def handler(request: httpx.Request) -> httpx.Response:
            captured.append(request)
            if request.method == "POST" and request.url.path == "/repos/octo/app/pulls":
                body = json.loads(request.content.decode())
                assert body["title"] == "Add feature"
                assert body["head"] == "feat/x"
                assert body["base"] == "main"
                return httpx.Response(
                    201,
                    json={
                        "number": 42,
                        "html_url": "https://github.com/octo/app/pull/42",
                        "title": "Add feature",
                        "body": "Details",
                        "state": "open",
                        "head": {"ref": "feat/x"},
                        "base": {"ref": "main"},
                    },
                )
            if request.method == "GET" and request.url.path == "/repos/octo/app/pulls/42":
                return httpx.Response(
                    200,
                    json={
                        "number": 42,
                        "html_url": "https://github.com/octo/app/pull/42",
                        "title": "Add feature",
                        "body": "Details",
                        "state": "closed",
                        "merged": True,
                        "head": {"ref": "feat/x"},
                        "base": {"ref": "main"},
                    },
                )
            if request.method == "PATCH" and request.url.path == "/repos/octo/app/pulls/42":
                body = json.loads(request.content.decode())
                assert body["state"] == "closed"
                return httpx.Response(
                    200,
                    json={
                        "number": 42,
                        "html_url": "https://github.com/octo/app/pull/42",
                        "title": "Add feature",
                        "body": "Details",
                        "state": "closed",
                        "head": {"ref": "feat/x"},
                        "base": {"ref": "main"},
                    },
                )
            if request.method == "GET" and request.url.path == "/repos/octo/app/pulls":
                return httpx.Response(
                    200,
                    json=[
                        {
                            "number": 42,
                            "html_url": "https://github.com/octo/app/pull/42",
                            "title": "Add feature",
                            "body": "Details",
                            "state": "open",
                            "head": {"ref": "feat/x"},
                            "base": {"ref": "main"},
                        }
                    ],
                )
            return httpx.Response(404, json={"message": "Not Found"})

        forge = GitHubForge(transport=httpx.MockTransport(handler))
        ref = forge.parse_repo_url("https://github.com/octo/app.git")
        assert ref is not None

        created = forge.create_pull_request(
            ref,
            title="Add feature",
            body="Details",
            head="feat/x",
            base="main",
            token="ghp_secret",
        )
        assert created.number == 42
        assert created.state == "open"
        assert captured[0].headers["Authorization"] == "Bearer ghp_secret"

        fetched = forge.get_pull_request(ref, 42, token="ghp_secret")
        assert fetched is not None
        assert fetched.state == "merged"

        missing = forge.get_pull_request(ref, 999, token="ghp_secret")
        assert missing is None

        listed = forge.list_pull_requests(ref, head="feat/x", token="ghp_secret")
        assert len(listed) == 1
        assert listed[0].number == 42

        closed = forge.close_pull_request(ref, 42, token="ghp_secret")
        assert closed.state == "closed"

    def test_error_response_raises_forge_api_error(self) -> None:
        def handler(request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                422,
                json={
                    "message": "Validation Failed",
                    "errors": [{"message": "A pull request already exists"}],
                },
            )

        forge = GitHubForge(transport=httpx.MockTransport(handler))
        ref = forge.parse_repo_url("https://github.com/octo/app.git")
        assert ref is not None

        with pytest.raises(ForgeAPIError, match="A pull request already exists") as exc_info:
            forge.create_pull_request(
                ref,
                title="Add feature",
                body="",
                head="feat/x",
                base="main",
                token="ghp_secret",
            )
        assert exc_info.value.status_code == 422


class TestConfigAndCredentials:
    def test_external_repo_forge_credential_collected_and_validated(self) -> None:
        with pytest.raises(ValueError, match="credential references"):
            ExternalRepositoryConfig(
                url="https://github.com/octo/app.git",
                forge_credential="${secret(gh)}",
            )

        cfg = AgentConfig(
            inference=InferenceConfig(credential="openrouter"),
            model_name="openai/gpt-4o",
            repositories=[
                ExternalRepositoryConfig(
                    url="https://github.com/octo/app.git",
                    credential="git_ssh",
                    forge_credential="gh_token",
                )
            ],
        )
        refs = collect_credential_ids_from_config(cfg)
        assert "git_ssh" in refs
        assert "gh_token" in refs
        assert cfg.daemons.pr_description.enabled is True
        assert cfg.close_prs_on_archive is True

        overridden = cfg.copy_with_overrides(
            AgentConfig(
                inference=InferenceConfig(credential="openrouter"),
                model_name="openai/gpt-4o",
                close_prs_on_archive=False,
            )
        )
        assert overridden.close_prs_on_archive is False
        inherited = cfg.copy_with_overrides(
            AgentConfig(
                inference=InferenceConfig(credential="openrouter"),
                model_name="openai/gpt-4o",
            )
        )
        assert inherited.close_prs_on_archive is True

    def test_pr_description_daemon_config_validation(self) -> None:
        with pytest.raises(ValueError, match="pr_description.model"):
            DaemonPrDescriptionConfig(enabled=True, model="")


class TestPrDescriptionDaemon:
    def test_format_session_chat_history_filters_non_chat_events(self) -> None:
        agent_id = uuid4()
        session_id = uuid4()
        thread_id = uuid4()
        events = [
            {"type": "USER_MESSAGE", "content": "Please fix the login bug."},
            {
                "type": "USER_MESSAGE",
                "content": f"{SUPERVISORY_MESSAGE_INDICATOR} Stay focused on login.",
            },
            {"type": "REASONING_START", "messageId": "r1"},
            {"type": "REASONING_CONTENT", "delta": "Internal chain of thought"},
            {"type": "TOOL_CALL_START", "toolCallName": "read_file"},
            {"type": "TOOL_CALL_RESULT", "content": "secret tool output"},
            *build_daemon_answer_events(
                kind="naming",
                text="fix-login-bug",
                model="test",
            ),
            {"type": "TEXT_MESSAGE_START", "role": "assistant"},
            {"type": "TEXT_MESSAGE_CONTENT", "delta": "I fixed the login validation."},
            {"type": "TEXT_MESSAGE_END"},
        ]
        thread = Thread(id=thread_id, session_id=session_id, events=events)
        session = Session(
            id=session_id,
            agent_id=agent_id,
            config=AgentConfig(
                inference=InferenceConfig(provider=InferenceProvider.STEERABLE),
                model_name="steerable",
            ),
            threads={thread_id: thread},
        )

        transcript = format_session_chat_history(session)
        assert "Please fix the login bug." in transcript
        assert "I fixed the login validation." in transcript
        assert "Stay focused on login" not in transcript
        assert "Internal chain of thought" not in transcript
        assert "secret tool output" not in transcript
        assert "fix-login-bug" not in transcript

    def test_parse_pr_title_and_description_formats(self) -> None:
        title, desc = parse_pr_title_and_description(
            '```json\n{"title": "Fix login check", "description": "Updates validator."}\n```',
            fallback_title="Fallback",
        )
        assert title == "Fix login check"
        assert desc == "Updates validator."

        title2, desc2 = parse_pr_title_and_description(
            "TITLE: Refactor parser\nDESCRIPTION:\n- Simplified regex\n- Added tests",
            fallback_title="Fallback",
        )
        assert title2 == "Refactor parser"
        assert "- Simplified regex" in desc2

    @pytest.mark.asyncio
    async def test_generate_pr_title_and_description_invokes_daemon(self) -> None:
        session = Session(
            agent_id=uuid4(),
            config=AgentConfig(
                inference=InferenceConfig(provider=InferenceProvider.STEERABLE),
                model_name="steerable",
            ),
        )
        with patch(
            "seamus.harness.daemons.pr_description.invoke_daemon",
            return_value=(
                '{"title": "Add forge PRs", "description": "Implements GitHub PRs."}',
                None,
            ),
        ) as mock_invoke:
            title, desc = await generate_pr_title_and_description(
                session=session,
                diff_text="diff --git a/a.py b/a.py",
                from_branch="feat/forge",
                to_branch="main",
                repo_name="seamus",
            )
        assert title == "Add forge PRs"
        assert desc == "Implements GitHub PRs."
        assert mock_invoke.called

    @pytest.mark.asyncio
    async def test_generate_pr_description_emits_bubble_and_records_usage(self) -> None:
        session = Session(
            agent_id=uuid4(),
            config=AgentConfig(
                inference=InferenceConfig(provider=InferenceProvider.STEERABLE),
                model_name="steerable",
            ),
        )
        fake_runner = MagicMock()
        fake_sink = MagicMock()
        fake_runner.make_daemon_usage_sink.return_value = fake_sink
        fake_runner.build_openrouter_context.return_value = MagicMock()
        fake_runner._emit_daemon_answer = AsyncMock()
        fake_runner.flush_usage = AsyncMock()

        with patch(
            "seamus.harness.daemons.pr_description.invoke_daemon",
            return_value=('{"title": "PR Title", "description": "PR Desc"}', "some reasoning"),
        ):
            title, desc = await generate_pr_title_and_description(
                session=session,
                diff_text="diff --git a/a.py b/a.py",
                from_branch="feat/forge",
                to_branch="main",
                repo_name="seamus",
                runner=fake_runner,
            )
        assert title == "PR Title"
        assert desc == "PR Desc"
        fake_runner.make_daemon_usage_sink.assert_called_once()
        fake_runner._emit_daemon_answer.assert_awaited_once()
        assert fake_runner._emit_daemon_answer.call_args.kwargs["daemon_kind"] == "pr_description"
        fake_runner.flush_usage.assert_awaited_once()


class TestMountedRepoPrPersistenceAndManager:
    @pytest.mark.asyncio
    async def test_sql_persistence_mounted_repo_pr_roundtrip(self, tmp_path: Path) -> None:
        db = DatabaseManager(
            DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'pr.db'}")
        )
        await db.init_schema()
        repo = SqlPersistenceRepository(db)

        agent_id = uuid4()
        session_id = uuid4()
        now = datetime.now(UTC)
        cfg_json = AgentConfig(
            inference=InferenceConfig(provider=InferenceProvider.STEERABLE),
            model_name="steerable",
        ).model_dump(mode="json")

        async with db.transaction() as conn:
            await repo.upsert_agent(
                conn,
                agent_id=agent_id,
                custom_name="test-agent",
                generated_name="test-agent",
                config_json=cfg_json,
                archived=False,
                created_at=now,
                updated_at=now,
            )
            await repo.upsert_session(
                conn,
                session_id=session_id,
                agent_id=agent_id,
                custom_name=None,
                daemon_name=None,
                config_json=cfg_json,
                status="active",
                active_plan_id=None,
                provenance_json=None,
                lineage_json=[],
                total_exchange_count=0,
                archived=False,
                created_at=now,
                touched_at=now,
            )

        saved = await repo.upsert_mounted_repo_pr(
            session_id=session_id,
            repo_id="repo1",
            forge_id="github",
            pr_number=17,
            pr_url="https://github.com/octo/app/pull/17",
            title="Add feature",
            body="Body",
            head_branch="feat/x",
            base_branch="main",
            state="open",
            gitea_pr_number=3,
            gitea_pr_url="http://gitea.local/agent/fork/pulls/3",
        )
        assert saved["number"] == 17
        assert saved["gitea_pr_number"] == 3

        loaded = await repo.get_mounted_repo_pr(session_id, "repo1")
        assert loaded is not None
        assert loaded["url"] == "https://github.com/octo/app/pull/17"

        await repo.update_mounted_repo_pr_state(session_id, "repo1", "merged")
        updated = await repo.get_mounted_repo_pr(session_id, "repo1")
        assert updated is not None
        assert updated["state"] == "merged"
        await db.close()

    def test_create_forge_pull_request_pairs_gitea_pr(self, tmp_path: Path) -> None:
        agent_id = uuid4()
        session_id = uuid4()
        repo_cfg = ExternalRepositoryConfig(
            id="r1",
            url="https://github.com/octo/app.git",
            branch="main",
            forge_credential="gh_tok",
        )

        mock_gitea = MagicMock()
        mock_gitea.get_repo.return_value = {"name": "fork"}
        mock_gitea.create_pull_request.return_value = {
            "number": 5,
            "html_url": "http://gitea.local/agent/fork/pulls/5",
        }
        settings = MagicMock()
        settings.enabled = True
        settings.gitea_external_url = "http://gitea.local"

        mgr = ExternalRepositoryManager(
            workspace_root=tmp_path,
            client=mock_gitea,
            settings=settings,
        )
        working_copy = mgr.get_working_copy_path(agent_id, session_id, "app")
        (working_copy / ".git").mkdir(parents=True)
        subprocess.run(
            ["git", "init", "-b", "main"], cwd=working_copy, check=True, capture_output=True
        )

        fake_forge = MagicMock()
        fake_forge.create_pull_request.return_value = MagicMock(
            forge_id="github",
            number=99,
            url="https://github.com/octo/app/pull/99",
            title="PR title",
            body="PR body",
            head="feat/a",
            base="main",
            state="open",
        )
        fake_ref = MagicMock()

        with (
            patch("seamus.forges.detect_forge", return_value=(fake_forge, fake_ref)),
            patch.object(mgr, "_resolve_forge_token", return_value="ghp_123"),
            patch.object(mgr, "_ref_exists", return_value=False),
        ):
            result = mgr.create_forge_pull_request(
                agent_id,
                session_id,
                repo_cfg,
                "app",
                from_branch="feat/a",
                to_branch="main",
                title="PR title",
                body="PR body",
            )

        assert result["number"] == 99
        assert result["gitea_pr_number"] == 5
        assert result["gitea_pr_url"] == "http://gitea.local/agent/fork/pulls/5"
        mock_gitea.create_pull_request.assert_called_once()

    def test_reconcile_forge_pr_closes_and_recreates_gitea_twin(self, tmp_path: Path) -> None:
        agent_id = uuid4()
        session_id = uuid4()
        repo_cfg = ExternalRepositoryConfig(
            id="r1",
            url="https://github.com/octo/app.git",
            branch="main",
            forge_credential="gh_tok",
        )
        mock_gitea = MagicMock()
        settings = MagicMock()
        settings.enabled = True
        settings.gitea_external_url = "http://gitea.local"
        mgr = ExternalRepositoryManager(
            workspace_root=tmp_path,
            client=mock_gitea,
            settings=settings,
        )

        pr_record = {
            "number": 99,
            "title": "PR title",
            "body": "PR body",
            "head_branch": "feat/a",
            "base_branch": "main",
            "state": "open",
            "gitea_pr_number": 5,
            "gitea_pr_url": "http://gitea.local/agent/fork/pulls/5",
        }

        # Case 1: GH PR closed, Gitea twin open -> auto-closes Gitea twin
        fake_forge = MagicMock()
        fake_forge.get_pull_request.return_value = MagicMock(state="closed")
        mock_gitea.get_pull_request.return_value = {"number": 5, "state": "open"}
        with (
            patch("seamus.forges.detect_forge", return_value=(fake_forge, MagicMock())),
            patch.object(mgr, "_resolve_forge_token", return_value="ghp_123"),
        ):
            res = mgr.reconcile_forge_pr(agent_id, session_id, repo_cfg, "app", pr_record)
        assert res["state"] == "closed"
        mock_gitea.close_pull_request.assert_called_once()

        # Case 2: GH PR closed, Gitea twin already closed -> does NOT call close_pull_request
        mock_gitea.reset_mock()
        mock_gitea.get_pull_request.return_value = {"number": 5, "state": "closed"}
        with (
            patch("seamus.forges.detect_forge", return_value=(fake_forge, MagicMock())),
            patch.object(mgr, "_resolve_forge_token", return_value="ghp_123"),
        ):
            res2 = mgr.reconcile_forge_pr(agent_id, session_id, repo_cfg, "app", pr_record)
        assert res2["state"] == "closed"
        mock_gitea.close_pull_request.assert_not_called()

        # Case 3: GH PR open, Gitea twin closed -> creates new Gitea twin
        mock_gitea.reset_mock()
        fake_forge.get_pull_request.return_value = MagicMock(
            state="open", title="PR title", body=""
        )
        mock_gitea.get_pull_request.return_value = {"number": 5, "state": "closed"}
        mock_gitea.get_repo.return_value = {"name": "fork"}
        mock_gitea.create_pull_request.return_value = {
            "number": 6,
            "html_url": "http://gitea.local/agent/fork/pulls/6",
        }
        with (
            patch("seamus.forges.detect_forge", return_value=(fake_forge, MagicMock())),
            patch.object(mgr, "_resolve_forge_token", return_value="ghp_123"),
        ):
            res3 = mgr.reconcile_forge_pr(agent_id, session_id, repo_cfg, "app", pr_record)
        assert res3["state"] == "open"
        assert res3["gitea_pr_number"] == 6
        assert res3["gitea_pr_url"] == "http://gitea.local/agent/fork/pulls/6"
        mock_gitea.create_pull_request.assert_called_once()

    def test_close_forge_pull_request_closes_both_prs(self, tmp_path: Path) -> None:
        agent_id = uuid4()
        session_id = uuid4()
        repo_cfg = ExternalRepositoryConfig(
            id="r1",
            url="https://github.com/octo/app.git",
            branch="main",
            forge_credential="gh_tok",
        )
        mock_gitea = MagicMock()
        mock_gitea.get_pull_request.return_value = {"number": 5, "state": "open"}
        settings = MagicMock()
        settings.enabled = True
        mgr = ExternalRepositoryManager(
            workspace_root=tmp_path,
            client=mock_gitea,
            settings=settings,
        )
        fake_forge = MagicMock()
        fake_forge.close_pull_request.return_value = MagicMock(state="closed")
        with (
            patch("seamus.forges.detect_forge", return_value=(fake_forge, MagicMock())),
            patch.object(mgr, "_resolve_forge_token", return_value="ghp_123"),
        ):
            state = mgr.close_forge_pull_request(
                agent_id,
                session_id,
                repo_cfg,
                {"number": 99, "gitea_pr_number": 5},
            )
        assert state == "closed"
        fake_forge.close_pull_request.assert_called_once()
        mock_gitea.close_pull_request.assert_called_once()


class TestSessionPrUsageSummary:
    def test_format_session_pr_usage_summary_hierarchy_and_order(self) -> None:
        rows: list[dict[str, Any]] = [
            {
                "thread_id": "t1",
                "role": "agent",
                "daemon_kind": None,
                "model": "openai/gpt-oss-120b",
                "input_tokens": 1000,
                "cached_input_tokens": 500,
                "output_tokens": 200,
                "cost_usd": Decimal("0.0100"),
                "thread_mode": "plan",
                "thread_phase": "discuss",
            },
            {
                "thread_id": "t1",
                "role": "daemon",
                "daemon_kind": "naming",
                "model": "openai/gpt-oss-20b",
                "input_tokens": 100,
                "cached_input_tokens": 0,
                "output_tokens": 20,
                "cost_usd": Decimal("0.0005"),
                "thread_mode": "plan",
                "thread_phase": "discuss",
            },
            {
                "thread_id": "t2",
                "role": "agent",
                "daemon_kind": None,
                "model": "anthropic/claude-3.7",
                "input_tokens": 2000,
                "cached_input_tokens": 1000,
                "output_tokens": 300,
                "cost_usd": Decimal("0.0200"),
                "thread_mode": "plan",
                "thread_phase": "execute",
            },
        ]
        summary = format_session_pr_usage_summary(rows)
        assert summary.startswith(
            "<details><summary>Costs</summary><p>\n\n```text\n"
            "Total: $0.0305 / input: 3100t (cached: 1500t), output: 520t"
        )
        assert summary.endswith("\n```\n\n</p></details>")
        assert "\n  - agent: $0.0300 / input: 3000t (cached: 1500t), output: 500t" in summary
        assert (
            "\n    > openai/gpt-oss-120b: $0.0100 / input: 1000t (cached: 500t), output: 200t"
            in summary
        )
        assert "\n  - naming daemon: $0.0005 / input: 100t (cached: 0t), output: 20t" in summary
        assert "\n  * plan/discuss: $0.0105 / input: 1100t (cached: 500t), output: 220t" in summary
        assert "\n    - agent: $0.0100 / input: 1000t (cached: 500t), output: 200t" in summary
        assert (
            "\n      > openai/gpt-oss-120b: $0.0100 / input: 1000t (cached: 500t), output: 200t"
            in summary
        )
        assert summary.index("* plan/discuss:") < summary.index("* plan/execute:")

    @pytest.mark.asyncio
    async def test_get_session_usage_rows_joins_thread_mode_and_phase(self, tmp_path: Path) -> None:
        db = DatabaseManager(
            DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path / 'usage_rows.db'}")
        )
        await db.init_schema()
        repo = SqlPersistenceRepository(db)

        agent_id = uuid4()
        session_id = uuid4()
        thread_id = uuid4()
        now = datetime.now(UTC)
        cfg_json = AgentConfig(
            inference=InferenceConfig(provider=InferenceProvider.STEERABLE),
            model_name="steerable",
        ).model_dump(mode="json")

        async with db.transaction() as conn:
            await repo.upsert_agent(
                conn,
                agent_id=agent_id,
                custom_name="u-agent",
                generated_name="u-agent",
                config_json=cfg_json,
                archived=False,
                created_at=now,
                updated_at=now,
            )
            await repo.upsert_session(
                conn,
                session_id=session_id,
                agent_id=agent_id,
                custom_name=None,
                daemon_name=None,
                config_json=cfg_json,
                status="active",
                active_plan_id=None,
                provenance_json=None,
                lineage_json=[],
                total_exchange_count=0,
                archived=False,
                created_at=now,
                touched_at=now,
            )
            await repo.upsert_thread(
                conn,
                thread_id=thread_id,
                session_id=session_id,
                attempt_id=None,
                custom_name=None,
                daemon_name=None,
                is_open=True,
                status="awaiting_user",
                mode="plan",
                phase="make",
                exchange_count=1,
                active_skills_json=[],
                todos_json=[],
                created_at=now,
                touched_at=now,
            )

        async with db.transaction() as conn:
            await repo.append_llm_usage_batch(
                conn,
                records=[
                    UsageRecord(
                        agent_id=agent_id,
                        session_id=session_id,
                        attempt_id=uuid4(),
                        thread_id=thread_id,
                        role="agent",
                        model="openai/gpt-oss-120b",
                        provider="openrouter",
                        input_tokens=500,
                        output_tokens=100,
                        cached_input_tokens=250,
                        cost_usd=Decimal("0.0050"),
                        cost_source="provider",
                        usage_source="stream",
                    ),
                    UsageRecord(
                        agent_id=agent_id,
                        session_id=session_id,
                        attempt_id=uuid4(),
                        thread_id=thread_id,
                        role="agent",
                        model="anthropic/claude-sonnet-4",
                        provider_format="openrouter",
                        input_tokens=300,
                        output_tokens=60,
                        cached_input_tokens=100,
                        cost_usd=Decimal("0.0030"),
                        cost_source="provider",
                        usage_source="stream",
                    ),
                ],
            )
        rows = await repo.get_session_usage_rows(session_id)
        assert len(rows) == 2
        assert rows[0]["thread_mode"] == "plan"
        assert rows[0]["thread_phase"] == "make"
        summary = format_session_pr_usage_summary(rows)
        assert summary.startswith(
            "<details><summary>Costs</summary><p>\n\n```text\n"
            "Total: $0.0080 / input: 800t (cached: 350t), output: 160t"
        )
        assert "  * plan/make: $0.0080 / input: 800t (cached: 350t), output: 160t" in summary
        await db.close()
