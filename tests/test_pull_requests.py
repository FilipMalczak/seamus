"""Tests for external pull request layering, element counters, and the sync manager."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

import pytest

from seamus.config.models import AgentConfig, ExternalRepositoryConfig, InferenceConfig
from seamus.domain.entities import Session
from seamus.domain.pull_requests import (
    ExternalPullRequest,
    PullRequestElement,
    PullRequestElementKind,
    PullRequestLayer,
    compute_edge_counts,
)
from seamus.forge.base import (
    Forge,
    ForgeCapabilities,
    ForgeElement,
    ForgeKind,
    ForgeNotFound,
    ForgePullRequestRef,
    ForgeThread,
    RepositoryRef,
)
from seamus.harness.store import HarnessStore, reset_harness_store
from seamus.persistence.config import (
    DatabaseSettings,
    PersistenceSettings,
    get_persistence_settings,
)
from seamus.persistence.db.engine import DatabaseManager, reset_db_manager
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.external_pr import (
    ExternalPullRequestManager,
    repo_ref_from_url,
    reset_external_pr_manager,
)
from seamus.persistence.external_repo import (
    ExternalRepositoryManager,
    reset_external_repo_manager,
)


class FakeForge(Forge):
    """In-memory forge used to exercise layer merge and edge copy semantics."""

    kind = ForgeKind.GITHUB
    capabilities = ForgeCapabilities(
        comments=True, review_threads=True, thread_replies=True, create_pull_request=True
    )

    def __init__(self, *, kind: ForgeKind = ForgeKind.GITHUB) -> None:
        self.kind = kind
        self.pull_requests: dict[int, ForgePullRequestRef] = {}
        self.descriptions: dict[int, ForgeElement] = {}
        self.comments: dict[int, list[ForgeElement]] = {}
        self.threads: dict[int, list[ForgeThread]] = {}
        self._next_id = 1
        self.created_pull_requests: list[dict[str, Any]] = []

    def _new_id(self) -> str:
        value = f"fake-{self._next_id}"
        self._next_id += 1
        return value

    def seed_pull_request(self, number: int = 1, *, body: str = "PR body") -> int:
        self.pull_requests[number] = ForgePullRequestRef(
            number=number,
            url=f"https://example.test/pr/{number}",
            state="open",
            head="feature",
            base="main",
            updated_at=datetime.now(UTC),
        )
        self.descriptions[number] = ForgeElement(
            kind="description",
            external_id="description",
            body=body,
            author="author",
            updated_at=datetime(2024, 1, 1, tzinfo=UTC),
        )
        self.comments[number] = []
        self.threads[number] = []
        return number

    def add_comment(self, number: int, body: str) -> ForgeElement:
        element = ForgeElement(
            kind="comment",
            external_id=self._new_id(),
            body=body,
            author="reviewer",
            updated_at=datetime.now(UTC),
        )
        self.comments[number].append(element)
        return element

    def add_thread(self, number: int, body: str, *, messages: int = 0) -> ForgeThread:
        thread_id = self._new_id()
        thread = ForgeThread(
            external_id=thread_id,
            body=body,
            author="reviewer",
            updated_at=datetime.now(UTC),
            messages=[
                ForgeElement(
                    kind="thread_message",
                    external_id=self._new_id(),
                    body=f"{body} reply {i}",
                    author="reviewer",
                    updated_at=datetime.now(UTC),
                    parent_external_id=thread_id,
                )
                for i in range(messages)
            ],
        )
        self.threads[number].append(thread)
        return thread

    def get_pull_request(self, repo: RepositoryRef, number: int) -> ForgePullRequestRef:
        del repo
        ref = self.pull_requests.get(number)
        if ref is None:
            raise ForgeNotFound(f"pull request #{number} not found")
        return ref

    def find_pull_request(
        self, repo: RepositoryRef, *, branch: str, head_owner: str | None = None
    ) -> ForgePullRequestRef | None:
        del repo, head_owner
        for ref in self.pull_requests.values():
            if ref.head == branch:
                return ref
        return None

    def create_pull_request(
        self, repo: RepositoryRef, *, title: str, head: str, base: str, body: str = ""
    ) -> ForgePullRequestRef:
        number = len(self.pull_requests) + 1
        ref = ForgePullRequestRef(
            number=number,
            url=f"https://example.test/{repo.slug}/pull/{number}",
            state="open",
            head=head,
            base=base,
            updated_at=datetime.now(UTC),
        )
        self.pull_requests[number] = ref
        self.descriptions[number] = ForgeElement(
            kind="description",
            external_id="description",
            body=body,
            author="author",
            updated_at=datetime.now(UTC),
        )
        self.comments[number] = []
        self.threads[number] = []
        self.created_pull_requests.append(
            {"repo": repo.slug, "title": title, "head": head, "base": base}
        )
        return ref

    def get_description(self, repo: RepositoryRef, number: int) -> ForgeElement:
        del repo
        return self.descriptions[number]

    def list_comments(self, repo: RepositoryRef, number: int) -> list[ForgeElement]:
        del repo
        return list(self.comments[number])

    def create_comment(self, repo: RepositoryRef, number: int, body: str) -> ForgeElement:
        del repo
        return self.add_comment(number, body)

    def list_threads(self, repo: RepositoryRef, number: int) -> list[ForgeThread]:
        del repo
        return list(self.threads[number])

    def create_thread(
        self,
        repo: RepositoryRef,
        number: int,
        *,
        body: str,
        path: str | None = None,
        line: int | None = None,
    ) -> ForgeThread:
        del repo, path, line
        return self.add_thread(number, body)

    def reply_to_thread(
        self, repo: RepositoryRef, number: int, thread_external_id: str, body: str
    ) -> ForgeElement:
        del repo
        for thread in self.threads[number]:
            if thread.external_id == thread_external_id:
                message = ForgeElement(
                    kind="thread_message",
                    external_id=self._new_id(),
                    body=body,
                    author="author",
                    updated_at=datetime.now(UTC),
                    parent_external_id=thread_external_id,
                )
                thread.messages.append(message)
                return message
        raise AssertionError(f"unknown thread {thread_external_id}")


class FakeExternalRepoManager(ExternalRepositoryManager):
    """External repo manager that records branch syncs instead of running git."""

    def __init__(self, workspace_root: Any) -> None:
        super().__init__(workspace_root=workspace_root, settings=PersistenceSettings(enabled=True))
        self.branch_syncs: list[tuple[str, str, str]] = []

    def get_mirror_repo_name(self, url: str) -> str:  # type: ignore[override]
        del url
        return "mirror-repo"

    def get_session_fork_repo_name(self, url: str, session_id: Any) -> str:  # type: ignore[override]
        del url, session_id
        return "fork-repo"

    def ensure_mirror_in_gitea(self, repo_config: ExternalRepositoryConfig) -> str:
        del repo_config
        return "mirror-repo"

    def ensure_session_fork_in_gitea(
        self,
        agent_id: Any,
        session_id: Any,
        repo_config: ExternalRepositoryConfig,
        parent_session_id: Any = None,
    ) -> str:
        del agent_id, session_id, repo_config, parent_session_id
        return "fork-repo"

    def sync_matrix_edge(
        self,
        agent_id: Any,
        session_id: Any,
        repo_config: ExternalRepositoryConfig,
        mount_name: str,
        *,
        edge: str,
        direction: str,
        branch: str,
        force: bool = False,
    ) -> str:
        del agent_id, session_id, repo_config, mount_name, force
        self.branch_syncs.append((edge, direction, branch))
        return f"synced {branch}"

    def commit_all(self, agent_id: Any, session_id: Any, mount_name: str, message: str) -> str:
        del agent_id, session_id, mount_name, message
        return "Committed 1 file"

    def push_to_gitea(
        self, agent_id: Any, session_id: Any, mount_name: str, *, branches: Any = None, **_: Any
    ) -> str:
        del agent_id, session_id, mount_name, branches
        return "pushed"


@pytest.fixture()
def repository(tmp_path: Any) -> Iterator[SqlPersistenceRepository]:
    db = DatabaseManager(DatabaseSettings(database_url=f"sqlite+aiosqlite:///{tmp_path}/pr.db"))
    from seamus.persistence.sql_checkpointer import _run_coro_sync

    _run_coro_sync(db.init_schema())
    try:
        yield SqlPersistenceRepository(db)
    finally:
        _run_coro_sync(db.close())


@pytest.fixture()
def session(tmp_path: Any) -> Iterator[Session]:
    store = HarnessStore()
    config = AgentConfig(
        model_name="gpt-4o",
        inference=InferenceConfig(credential="test-key"),
        repositories=[
            ExternalRepositoryConfig(id="repo1", url="https://github.com/acme/widgets.git")
        ],
    )
    agent = store.create_agent(config=config, name="pr-agent")
    created = store.create_session(agent_identifier=str(agent.id), name="pr-session")
    yield created
    reset_harness_store(None)
    reset_external_repo_manager(None)
    reset_external_pr_manager(None)
    reset_db_manager(None)
    get_persistence_settings.cache_clear()


def _element(
    lineage: str,
    layer: PullRequestLayer,
    *,
    kind: PullRequestElementKind = PullRequestElementKind.COMMENT,
    body: str = "text",
    day: int = 1,
    deleted: bool = False,
) -> PullRequestElement:
    return PullRequestElement(
        lineage_id=lineage,
        kind=kind,
        layer=layer,
        body=body,
        updated_at=datetime(2024, 1, day, tzinfo=UTC),
        deleted=deleted,
    )


def test_compute_edge_counts_right_only_elements_are_ahead() -> None:
    left = [_element("a", PullRequestLayer.MIRROR)]
    right = [
        _element("a", PullRequestLayer.FORK),
        _element("b", PullRequestLayer.FORK),
    ]
    assert compute_edge_counts(left, right) == (1, 0)


def test_compute_edge_counts_left_only_and_edits_are_behind() -> None:
    left = [
        _element("a", PullRequestLayer.MIRROR, body="old"),
        _element("gone", PullRequestLayer.MIRROR),
    ]
    right = [
        _element("a", PullRequestLayer.FORK, body="new", day=5),
    ]
    assert compute_edge_counts(left, right) == (0, 2)


def test_compute_edge_counts_ignores_tombstones() -> None:
    left = [_element("a", PullRequestLayer.MIRROR)]
    right = [_element("a", PullRequestLayer.FORK, deleted=True)]
    assert compute_edge_counts(left, right) == (0, 1)


def test_repo_ref_from_url_variants() -> None:
    assert repo_ref_from_url("https://github.com/acme/widgets.git") == RepositoryRef(
        owner="acme", name="widgets"
    )
    assert repo_ref_from_url("git@github.com:acme/widgets.git") == RepositoryRef(
        owner="acme", name="widgets"
    )
    assert repo_ref_from_url("not a url") is None


def _ext(manager: ExternalPullRequestManager) -> FakeExternalRepoManager:
    assert isinstance(manager.ext_mgr, FakeExternalRepoManager)
    return manager.ext_mgr


def _manager(
    repository: SqlPersistenceRepository,
    tmp_path: Any,
    *,
    mirror_forge: FakeForge,
    fork_forge: FakeForge,
) -> ExternalPullRequestManager:
    ext = FakeExternalRepoManager(tmp_path)
    manager = ExternalPullRequestManager(ext, repository=repository, gitea_forge=fork_forge)
    manager._forge_cache[("https://github.com/acme/widgets.git", None)] = mirror_forge
    return manager


def test_sync_keeps_each_layers_pull_request_and_elements_separate(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    """Mirror and fork are different repositories, so their PRs and elements stay distinct."""
    forge = FakeForge(kind=ForgeKind.GITEA)
    forge.seed_pull_request(7)
    forge.add_comment(7, "reviewer note")
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    record = ExternalPullRequest(
        id=uuid4(),
        session_id=session.id,
        repo_id="repo1",
        mount_name="widgets",
        forge_kind=ForgeKind.GITEA.value,
        head_branch="main",
        base_branch="main",
        numbers={"mirror": 7},
        urls={"mirror": "https://example.test/pr/7"},
        head_refs={"mirror": "main"},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    manager._persist_pr(record)

    result = manager.sync(session, session.config.repositories[0])
    rows = manager._load_rows(record.id)
    mirror_rows = [r for r in rows if r["layer"] == PullRequestLayer.MIRROR.value]
    fork_rows = [r for r in rows if r["layer"] == PullRequestLayer.FORK.value]

    assert result.errors == {}
    # Only the mirror owns a pull request, so only the mirror gains elements.
    assert {r["body"] for r in mirror_rows} >= {"reviewer note"}
    assert fork_rows == []
    assert result.view is not None
    assert result.view.layers[1].number == 7
    assert result.view.layers[2].number is None


def test_create_pull_request_opens_one_pr_per_layer(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    forge = FakeForge(kind=ForgeKind.GITEA)
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    result = manager.create_pull_request(session, session.config.repositories[0])

    # Each layer owns a pull request inside its own repository: no cross-fork head is needed,
    # because the fork's PR lives in the fork repository. `_manager` wires the upstream URL to the
    # mirror fake, so the upstream layer creates its own PR in its own repository too.
    agent_org = f"agent-{session.agent_id.hex}"
    assert forge.created_pull_requests == [
        {"repo": f"{agent_org}/fork-repo", "title": "main -> main", "head": "main", "base": "main"},
        {"repo": "mirrors/mirror-repo", "title": "main -> main", "head": "main", "base": "main"},
        {"repo": "acme/widgets", "title": "main -> main", "head": "main", "base": "main"},
    ]
    assert result.view is not None
    assert result.view.layers[2].number is not None
    assert result.view.layers[1].number is not None
    assert forge.created_pull_requests[0] != forge.created_pull_requests[1]
    assert _ext(manager).branch_syncs == [
        ("fork_sandbox", "push", "main"),
        ("mirror_fork", "push", "main"),
        ("upstream_mirror", "push", "main"),
    ]


def test_sync_replaces_a_number_recorded_for_the_wrong_repository(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    """A fork number pointing at the mirror's PR must be dropped and re-adopted, not fatal."""
    forge = FakeForge(kind=ForgeKind.GITEA)
    forge.seed_pull_request(9)
    forge.pull_requests[9] = forge.pull_requests[9].model_copy(update={"head": "main"})
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    record = ExternalPullRequest(
        id=uuid4(),
        session_id=session.id,
        repo_id="repo1",
        mount_name="widgets",
        forge_kind=ForgeKind.GITEA.value,
        head_branch="main",
        base_branch="master",
        numbers={"mirror": 9, "fork": 1},
        urls={"mirror": "https://example.test/pr/9"},
        head_refs={"mirror": "main", "fork": "main"},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    manager._persist_pr(record)

    result = manager.sync(session, session.config.repositories[0])

    assert "status=404" not in str(result.errors.get("fork", ""))
    assert result.view is not None
    assert result.view.layers[2].number == 9


def test_sync_edge_pushes_clone_comment_to_fork(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    forge = FakeForge(kind=ForgeKind.GITEA)
    forge.seed_pull_request(3)
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    record = ExternalPullRequest(
        id=uuid4(),
        session_id=session.id,
        repo_id="repo1",
        mount_name="widgets",
        forge_kind=ForgeKind.GITEA.value,
        head_branch="main",
        base_branch="main",
        numbers={"mirror": 3, "fork": 3},
        urls={"mirror": "https://example.test/pr/3", "fork": "https://example.test/pr/3"},
        head_refs={"mirror": "agent:fork-repo:main", "fork": "main"},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    manager._persist_pr(record)
    manager.add_comment(session, session.config.repositories[0], "agent findings")

    result = manager.sync_edge(session, session.config.repositories[0], "fork_clone", "push")

    assert [c.body for c in forge.comments[3]] == ["agent findings"]
    assert ("fork_sandbox", "push", "main") in _ext(manager).branch_syncs
    assert result.view is not None
    clone_edge = next(e for e in result.view.edges if e.edge == "fork_clone")
    assert clone_edge.ahead == 0


def test_prompt_snapshot_caps_clone_elements(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    forge = FakeForge(kind=ForgeKind.GITEA)
    forge.seed_pull_request(2)
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    record = ExternalPullRequest(
        id=uuid4(),
        session_id=session.id,
        repo_id="repo1",
        mount_name="widgets",
        forge_kind=ForgeKind.GITEA.value,
        head_branch="main",
        base_branch="main",
        numbers={"mirror": 2, "fork": 2},
        urls={"mirror": "https://example.test/pr/2", "fork": "https://example.test/pr/2"},
        head_refs={"mirror": "agent:fork-repo:main", "fork": "main"},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    manager._persist_pr(record)
    for i in range(50):
        manager.add_comment(session, session.config.repositories[0], f"note {i}")

    snapshot = manager.build_prompt_snapshot(session)

    assert len(snapshot) == 1
    assert len(snapshot[0].clone_elements) == 40
    assert snapshot[0].mount_name == "widgets"
    assert "fork_clone" in snapshot[0].edges


def test_thread_reply_requires_known_parent(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    forge = FakeForge(kind=ForgeKind.GITEA)
    forge.seed_pull_request(1)
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)

    record = ExternalPullRequest(
        id=uuid4(),
        session_id=session.id,
        repo_id="repo1",
        mount_name="widgets",
        forge_kind=ForgeKind.GITEA.value,
        head_branch="main",
        base_branch="main",
        numbers={"mirror": 1, "fork": 1},
        urls={"mirror": "https://example.test/pr/1", "fork": "https://example.test/pr/1"},
        head_refs={"mirror": "agent:fork-repo:main", "fork": "main"},
        created_at=datetime.now(UTC),
        updated_at=datetime.now(UTC),
    )
    manager._persist_pr(record)

    with pytest.raises(ValueError, match="Unknown pull request thread"):
        manager.reply_to_thread(session, session.config.repositories[0], "missing", "hi")


def test_sync_edge_rejects_unknown_edge(
    repository: SqlPersistenceRepository, session: Session, tmp_path: Any
) -> None:
    forge = FakeForge(kind=ForgeKind.GITEA)
    manager = _manager(repository, tmp_path, mirror_forge=forge, fork_forge=forge)
    with pytest.raises(ValueError, match="Unsupported pull request edge"):
        manager.sync_edge(session, session.config.repositories[0], "bogus_edge", "push")
