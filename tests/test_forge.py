"""Tests for the forge registry, capability gating, and Gitea/GitHub request shapes."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from seamus.forge import (
    ForgeAuthError,
    ForgeCapabilities,
    ForgeCapabilityError,
    ForgeKind,
    ForgeThread,
    GitHubForge,
    RepositoryRef,
    get_forge,
    register_forge_kind,
    reset_forge_registry,
    resolve_forge_for_url,
)
from seamus.forge.base import Forge, parse_forge_timestamp
from seamus.forge.gitea import GiteaForge
from seamus.persistence.client import GiteaClient


class _Recorder:
    """Minimal synchronous HTTP transport recording requests and returning canned JSON."""

    def __init__(self, responses: list[tuple[int, Any]]) -> None:
        self.requests: list[httpx.Request] = []
        self._responses = list(responses)

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status, payload = self._responses.pop(0)
        if isinstance(payload, str):
            return httpx.Response(status, text=payload)
        return httpx.Response(status, json=payload)


def _github(responses: list[tuple[int, Any]]) -> tuple[GitHubForge, _Recorder]:
    forge = GitHubForge("token-123")
    recorder = _Recorder(responses)
    forge._client.close()
    forge._client = httpx.Client(
        base_url=forge.base_url,
        transport=httpx.MockTransport(recorder),
        headers={
            "Authorization": "Bearer token-123",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
        },
    )
    return forge, recorder


@pytest.fixture(autouse=True)
def _reset_registry() -> None:
    reset_forge_registry()
    yield
    reset_forge_registry()


def test_registry_resolves_github_and_gitea_hosts() -> None:
    github = resolve_forge_for_url("https://github.com/acme/widgets.git", token="t")
    assert github.kind is ForgeKind.GITHUB
    assert isinstance(github, GitHubForge)

    gitea = resolve_forge_for_url("http://localhost:3001/mirrors/widgets.git")
    assert gitea.kind is ForgeKind.GITEA
    assert isinstance(gitea, GiteaForge)

    explicit = resolve_forge_for_url(
        "https://git.example.test/acme/widgets.git", kind=ForgeKind.GITEA
    )
    assert explicit.kind is ForgeKind.GITEA


def test_registry_rejects_unknown_hosts() -> None:
    with pytest.raises(ForgeCapabilityError):
        resolve_forge_for_url("https://git.example.test/acme/widgets.git")


def test_registry_accepts_custom_factories() -> None:
    class _Stub(Forge):
        kind = ForgeKind.GITHUB
        capabilities = ForgeCapabilities()

        def get_pull_request(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def create_pull_request(self, repo: RepositoryRef, **kwargs: Any) -> Any:
            raise NotImplementedError

        def get_description(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def list_comments(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def create_comment(self, repo: RepositoryRef, number: int, body: str) -> Any:
            raise NotImplementedError

    def _factory(**_: Any) -> Forge:
        return _Stub()

    register_forge_kind(ForgeKind.GITHUB, _factory)
    assert isinstance(get_forge(ForgeKind.GITHUB), _Stub)


def test_parse_forge_timestamp_normalizes_to_utc() -> None:
    assert parse_forge_timestamp("2024-05-01T10:00:00Z").isoformat() == (  # type: ignore[union-attr]
        "2024-05-01T10:00:00+00:00"
    )
    assert parse_forge_timestamp("not a date") is None
    assert parse_forge_timestamp(None) is None


def test_github_get_pull_request_and_comments_shapes() -> None:
    forge, recorder = _github(
        [
            (
                200,
                {
                    "number": 5,
                    "html_url": "https://github.com/acme/widgets/pull/5",
                    "state": "open",
                    "head": {"label": "acme:feature"},
                    "base": {"label": "acme:main"},
                    "updated_at": "2024-05-01T10:00:00Z",
                },
            ),
            (200, []),
            (
                201,
                {
                    "id": 99,
                    "body": "hello",
                    "user": {"login": "octocat"},
                    "created_at": "2024-05-02T10:00:00Z",
                    "html_url": "https://github.com/acme/widgets/pull/5#c99",
                },
            ),
        ]
    )
    repo = RepositoryRef(owner="acme", name="widgets")
    ref = forge.get_pull_request(repo, 5)
    assert ref.number == 5
    assert ref.head == "acme:feature"
    assert ref.url.endswith("/pull/5")

    forge.list_comments(repo, 5)
    created = forge.create_comment(repo, 5, "hello")
    assert created.external_id == "99"
    assert created.author == "octocat"
    assert [r.method for r in recorder.requests] == ["GET", "GET", "POST"]
    assert recorder.requests[2].url.path == "/repos/acme/widgets/issues/5/comments"


def test_github_threads_group_inline_comments_by_review() -> None:
    forge, _ = _github(
        [
            (
                200,
                [
                    {
                        "id": 11,
                        "body": "please rename",
                        "user": {"login": "reviewer"},
                        "submitted_at": "2024-05-03T10:00:00Z",
                    }
                ],
            ),
            (
                200,
                [
                    {
                        "id": 21,
                        "body": "inline reply",
                        "user": {"login": "reviewer"},
                        "pull_request_review_id": 11,
                        "created_at": "2024-05-03T11:00:00Z",
                    }
                ],
            ),
        ]
    )
    threads = forge.list_threads(RepositoryRef(owner="acme", name="widgets"), 5)
    assert len(threads) == 1
    assert threads[0].external_id == "11"
    assert threads[0].messages[0].parent_external_id == "11"
    assert threads[0].messages[0].body == "inline reply"


def test_github_capability_errors_on_api_rejection() -> None:
    forge, _ = _github([(403, {"message": "forbidden"})])
    with pytest.raises(ForgeAuthError):
        forge.get_pull_request(RepositoryRef(owner="acme", name="widgets"), 5)


def test_base_forge_thread_methods_raise_capability_errors() -> None:
    class _CommentsOnly(Forge):
        kind = ForgeKind.GITHUB
        capabilities = ForgeCapabilities(comments=True)

        def get_pull_request(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def create_pull_request(self, repo: RepositoryRef, **kwargs: Any) -> Any:
            raise NotImplementedError

        def get_description(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def list_comments(self, repo: RepositoryRef, number: int) -> Any:
            raise NotImplementedError

        def create_comment(self, repo: RepositoryRef, number: int, body: str) -> Any:
            raise NotImplementedError

    forge = _CommentsOnly()
    repo = RepositoryRef(owner="acme", name="widgets")
    with pytest.raises(ForgeCapabilityError):
        forge.list_threads(repo, 1)
    with pytest.raises(ForgeCapabilityError):
        forge.create_thread(repo, 1, body="x")
    with pytest.raises(ForgeCapabilityError):
        forge.reply_to_thread(repo, 1, "thread", "x")
    assert forge.find_pull_request(repo, branch="main") is None


def test_gitea_forge_maps_pull_requests_and_issue_comments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    client = GiteaClient()
    calls: list[tuple[str, Any, Any]] = []

    def _get_pull_request(repo_name: str, index: int, owner: str | None = None) -> dict[str, Any]:
        calls.append(("get_pull_request", repo_name, owner))
        return {
            "number": index,
            "html_url": "http://localhost:3001/mirrors/widgets/pulls/3",
            "state": "open",
            "head": {"label": "agent:fork:main"},
            "base": {"label": "main"},
            "updated_at": "2024-05-01T10:00:00Z",
        }

    def _list_issue_comments(
        repo_name: str, index: int, owner: str | None = None
    ) -> list[dict[str, Any]]:
        calls.append(("list_issue_comments", index, owner))
        return [{"id": 7, "body": "note", "user": {"login": "seamus"}}]

    monkeypatch.setattr(client, "get_pull_request", _get_pull_request)
    monkeypatch.setattr(client, "list_issue_comments", _list_issue_comments)
    forge = GiteaForge(client)
    repo = RepositoryRef(owner="mirrors", name="widgets")

    ref = forge.get_pull_request(repo, 3)
    assert ref.number == 3
    comments = forge.list_comments(repo, 3)
    assert comments[0].external_id == "7"
    assert comments[0].kind == "comment"
    assert calls == [
        ("get_pull_request", "widgets", "mirrors"),
        ("list_issue_comments", 3, "mirrors"),
    ]


def test_gitea_thread_creation_requires_anchor() -> None:
    forge = GiteaForge(GiteaClient())
    with pytest.raises(ForgeCapabilityError):
        forge.create_thread(RepositoryRef(owner="mirrors", name="widgets"), 3, body="x")
    assert isinstance(ForgeThread(external_id="1", body="", author=""), ForgeThread)
