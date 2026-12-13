"""Synchronous external pull request manager over the upstream/mirror/fork/clone topology."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any, cast
from urllib.parse import urlparse
from uuid import UUID, uuid4

from pydantic import BaseModel, Field

from seamus.config.models import ExternalRepositoryConfig
from seamus.credentials import (
    ApiTokenCredential,
    CredentialResolutionError,
    get_credential_resolver,
    get_credential_store,
)
from seamus.domain.entities import Session
from seamus.domain.pull_requests import (
    LAYER_ORDER,
    PULL_REQUEST_EDGES,
    ExternalPullRequest,
    PullRequestEdgeStatus,
    PullRequestElement,
    PullRequestElementKind,
    PullRequestLayer,
    PullRequestPromptElement,
    PullRequestPromptLayer,
    PullRequestPromptRepo,
    compute_edge_counts,
)
from seamus.forge import (
    Forge,
    ForgeCapabilityError,
    ForgeElement,
    ForgeError,
    ForgeNotFound,
    ForgePullRequestRef,
    ForgeThread,
    RepositoryRef,
    get_forge,
    resolve_forge_for_url,
)
from seamus.forge.base import ForgeKind
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.external_repo import (
    MIRRORS_ORG_NAME,
    ExternalRepositoryManager,
    get_external_repo_manager,
)

logger = logging.getLogger(__name__)

EDGE_ORDER: tuple[str, ...] = ("upstream_mirror", "mirror_fork", "fork_clone")

_PROMPT_CLONE_ELEMENT_CAP = 40
_WRITABLE_KINDS = frozenset(
    {
        PullRequestElementKind.COMMENT,
        PullRequestElementKind.THREAD,
        PullRequestElementKind.THREAD_MESSAGE,
    }
)


class PullRequestLayerView(BaseModel):
    """Per-layer pull request identity plus element counters from its left neighbor."""

    layer: str
    repo: str | None = None
    number: int | None = None
    url: str | None = None
    state: str | None = None
    head: str | None = None
    base: str | None = None
    ahead: int | None = None
    behind: int | None = None


class PullRequestEdgeView(BaseModel):
    """Per-edge element counters and push/pull availability."""

    edge: str
    left: str
    right: str
    ahead: int | None = None
    behind: int | None = None
    can_push: bool = False
    can_pull: bool = False


class PullRequestView(BaseModel):
    """Complete external pull request view used by the REST API, UI, and prompt snapshot."""

    id: UUID | None = None
    state: str | None = None
    head_branch: str | None = None
    base_branch: str | None = None
    available: bool = False
    layers: list[PullRequestLayerView] = Field(default_factory=list)
    edges: list[PullRequestEdgeView] = Field(default_factory=list)


class PullRequestSyncResult(BaseModel):
    """Outcome of a sync or edge operation, including non-fatal per-layer failures."""

    view: PullRequestView
    message: str = ""
    errors: dict[str, str] = Field(default_factory=dict)


@dataclass(frozen=True)
class _LayerTarget:
    layer: PullRequestLayer
    forge_kind: str
    forge: Forge
    repo: RepositoryRef
    number: int | None


def repo_ref_from_url(url: str) -> RepositoryRef | None:
    """Return `owner/name` parsed from an HTTPS or scp-style Git URL."""
    trimmed = url.strip()
    if not trimmed:
        return None
    parsed = urlparse(trimmed)
    path = ""
    if parsed.scheme and parsed.netloc:
        path = parsed.path
    elif "@" in trimmed and ":" in trimmed:
        path = trimmed.split(":", 1)[1]
    cleaned = path.strip("/")
    if cleaned.endswith(".git"):
        cleaned = cleaned[:-4]
    parts = [p for p in cleaned.split("/") if p]
    if len(parts) < 2:
        return None
    return RepositoryRef(owner=parts[-2], name=parts[-1])


class ExternalPullRequestManager:
    """Create, synchronize, and reconcile external pull requests across repository layers."""

    def __init__(
        self,
        external_repo_manager: ExternalRepositoryManager | None = None,
        *,
        repository: SqlPersistenceRepository | None = None,
        gitea_forge: Forge | None = None,
    ) -> None:
        self.ext_mgr = external_repo_manager or get_external_repo_manager()
        self._repository = repository
        self._gitea = gitea_forge
        self._forge_cache: dict[tuple[str, str | None], Forge] = {}

    @property
    def gitea_forge(self) -> Forge:
        if self._gitea is None:
            self._gitea = get_forge(ForgeKind.GITEA)
        return self._gitea

    @property
    def repository(self) -> SqlPersistenceRepository:
        if self._repository is None:
            self._repository = SqlPersistenceRepository()
        return self._repository

    # ------------------------------------------------------------------
    # Credentials and layer resolution
    # ------------------------------------------------------------------

    def _api_token(self, repo_cfg: ExternalRepositoryConfig) -> tuple[str | None, str | None]:
        """Return `(token, username)` when the repository credential is an API token."""
        if not repo_cfg.credential:
            return None, None
        cred = get_credential_store().get(repo_cfg.credential)
        if not isinstance(cred, ApiTokenCredential) or cred.archived:
            return None, None
        try:
            resolved, _ = get_credential_resolver().resolve_git_credential_sync(repo_cfg.credential)
        except CredentialResolutionError:
            return None, None
        return resolved.get("token"), resolved.get("username")

    def _cached_forge(self, url: str, token: str | None, username: str | None) -> Forge:
        """Resolve and cache the external forge for an upstream URL.

        `GitHubForge` owns a pooled HTTP client, so rebuilding it per operation would
        churn sockets on every sync.
        """
        key = (url, token)
        forge = self._forge_cache.get(key)
        if forge is None:
            forge = resolve_forge_for_url(url, token=token, username=username)
            self._forge_cache[key] = forge
        return forge

    def _layer_targets(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        numbers: dict[str, int | None],
    ) -> dict[PullRequestLayer, _LayerTarget]:
        """Map each materialized layer to its forge, repository coordinates, and PR number."""
        targets: dict[PullRequestLayer, _LayerTarget] = {}
        gitea_forge = self.gitea_forge
        mirror_name = self.ext_mgr.get_mirror_repo_name(repo_cfg.url)
        fork_name = self.ext_mgr.get_session_fork_repo_name(repo_cfg.url, session.id)
        agent_org = f"agent-{session.agent_id.hex}"

        token, username = self._api_token(repo_cfg)
        upstream_ref = repo_ref_from_url(repo_cfg.url)
        if upstream_ref is not None:
            try:
                upstream_forge: Forge | None = self._cached_forge(repo_cfg.url, token, username)
            except ForgeError:
                upstream_forge = None
            if upstream_forge is not None:
                targets[PullRequestLayer.UPSTREAM] = _LayerTarget(
                    layer=PullRequestLayer.UPSTREAM,
                    forge_kind=upstream_forge.kind.value,
                    forge=upstream_forge,
                    repo=upstream_ref,
                    number=numbers.get(PullRequestLayer.UPSTREAM.value),
                )

        # Mirror and fork are distinct repositories on the same Gitea instance, so each owns its
        # own pull request; neither can address the other's PR index.
        targets[PullRequestLayer.MIRROR] = _LayerTarget(
            layer=PullRequestLayer.MIRROR,
            forge_kind=ForgeKind.GITEA.value,
            forge=gitea_forge,
            repo=RepositoryRef(owner=MIRRORS_ORG_NAME, name=mirror_name),
            number=numbers.get(PullRequestLayer.MIRROR.value),
        )
        targets[PullRequestLayer.FORK] = _LayerTarget(
            layer=PullRequestLayer.FORK,
            forge_kind=ForgeKind.GITEA.value,
            forge=gitea_forge,
            repo=RepositoryRef(owner=agent_org, name=fork_name),
            number=numbers.get(PullRequestLayer.FORK.value),
        )
        return targets

    @staticmethod
    def _write_target(
        targets: dict[PullRequestLayer, _LayerTarget], layer: PullRequestLayer
    ) -> _LayerTarget | None:
        """Return the forge target that owns the conversation object for `layer`.

        Each layer's pull request lives in that layer's own repository, so an element written to a
        layer must be created on that layer's forge and repository, never on a neighbor's.
        """
        return targets.get(layer)

    # ------------------------------------------------------------------
    # Persistence helpers
    # ------------------------------------------------------------------

    def _load_rows(self, pr_id: UUID) -> list[dict[str, Any]]:
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        return cast(list[dict[str, Any]], _run_coro_sync(self.repository.list_pr_elements(pr_id)))

    def _load_pr_row(self, session_id: UUID, repo_id: str) -> dict[str, Any] | None:
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        return cast(
            dict[str, Any] | None,
            _run_coro_sync(self.repository.get_external_pr(session_id, repo_id)),
        )

    def _persist_pr(self, record: ExternalPullRequest) -> None:
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        async def _run() -> None:
            async with self.repository.db.transaction() as conn:
                await self.repository.upsert_external_pr(
                    conn,
                    pr_id=record.id,
                    session_id=record.session_id,
                    repo_id=record.repo_id,
                    mount_name=record.mount_name,
                    forge_kind=record.forge_kind,
                    head_branch=record.head_branch,
                    base_branch=record.base_branch,
                    state=record.state,
                    numbers_json=dict(record.numbers),
                    urls_json=dict(record.urls),
                    head_refs_json=dict(record.head_refs),
                    created_at=record.created_at or datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )

        _run_coro_sync(_run())

    def _persist_elements(self, pr_id: UUID, elements: list[dict[str, Any]]) -> None:
        if not elements:
            return
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        async def _run() -> None:
            async with self.repository.db.transaction() as conn:
                await self.repository.upsert_pr_elements(conn, pr_id, elements)

        _run_coro_sync(_run())

    def _tombstone(self, pr_id: UUID, layer: PullRequestLayer, lineage_ids: list[str]) -> None:
        if not lineage_ids:
            return
        from seamus.persistence.sql_checkpointer import _run_coro_sync

        async def _run() -> None:
            async with self.repository.db.transaction() as conn:
                await self.repository.mark_pr_elements_deleted(
                    conn, pr_id, layer.value, lineage_ids
                )

        _run_coro_sync(_run())

    @staticmethod
    def _record_from_row(row: dict[str, Any]) -> ExternalPullRequest:
        return ExternalPullRequest(
            id=row["id"] if isinstance(row["id"], UUID) else UUID(str(row["id"])),
            session_id=(
                row["session_id"]
                if isinstance(row["session_id"], UUID)
                else UUID(str(row["session_id"]))
            ),
            repo_id=str(row["repo_id"]),
            mount_name=str(row["mount_name"]),
            forge_kind=str(row["forge_kind"]),
            head_branch=str(row["head_branch"]),
            base_branch=str(row["base_branch"]),
            state=str(row["state"]),
            numbers={str(k): v for k, v in (row.get("numbers_json") or {}).items()},
            urls={str(k): v for k, v in (row.get("urls_json") or {}).items()},
            head_refs={str(k): v for k, v in (row.get("head_refs_json") or {}).items()},
            created_at=row.get("created_at"),
            updated_at=row.get("updated_at"),
        )

    @staticmethod
    def _element_from_row(row: dict[str, Any]) -> PullRequestElement:
        return PullRequestElement(
            lineage_id=str(row["lineage_id"]),
            kind=PullRequestElementKind(str(row["kind"])),
            layer=PullRequestLayer(str(row["layer"])),
            external_id=(str(row["external_id"]) if row.get("external_id") is not None else None),
            parent_lineage_id=(
                str(row["parent_lineage_id"]) if row.get("parent_lineage_id") is not None else None
            ),
            body=str(row.get("body") or ""),
            author=str(row.get("author") or ""),
            updated_at=row.get("updated_at"),
            deleted=bool(row.get("deleted", False)),
        )

    # ------------------------------------------------------------------
    # Forge reads
    # ------------------------------------------------------------------

    @staticmethod
    def _remote_elements(
        forge: Forge, repo: RepositoryRef, number: int
    ) -> tuple[list[ForgeElement], list[ForgeThread]]:
        """Fetch description/comments/threads, honoring each forge's capabilities."""
        elements: list[ForgeElement] = [forge.get_description(repo, number)]
        threads: list[ForgeThread] = []
        if forge.capabilities.comments:
            try:
                elements.extend(forge.list_comments(repo, number))
            except ForgeCapabilityError:
                logger.debug("%s forge lacks comment listing", forge.kind.value)
        if forge.capabilities.review_threads:
            try:
                threads = forge.list_threads(repo, number)
            except ForgeCapabilityError:
                logger.debug("%s forge lacks review threads", forge.kind.value)
        return elements, threads

    def _flatten_remote(self, forge: Forge, repo: RepositoryRef, number: int) -> dict[str, Any]:
        """Return `{external_key: ForgeElement}` plus the PR ref under the `""` key."""
        pr_ref = forge.get_pull_request(repo, number)
        elements, threads = self._remote_elements(forge, repo, number)
        flattened: dict[str, Any] = {"": pr_ref}
        for element in elements:
            flattened[f"{element.kind}:{element.external_id}"] = element
        for thread in threads:
            flattened[f"{PullRequestElementKind.THREAD.value}:{thread.external_id}"] = ForgeElement(
                kind=PullRequestElementKind.THREAD.value,
                external_id=thread.external_id,
                body=thread.body,
                author=thread.author,
                updated_at=thread.updated_at,
                external_url=thread.external_url,
            )
            for message in thread.messages:
                flattened[
                    f"{PullRequestElementKind.THREAD_MESSAGE.value}:{message.external_id}"
                ] = message.model_copy(update={"parent_external_id": thread.external_id})
        return flattened

    # ------------------------------------------------------------------
    # Layer merge
    # ------------------------------------------------------------------

    def _merge_layer(
        self,
        pr: ExternalPullRequest,
        layer: PullRequestLayer,
        forge_kind: str,
        remote: dict[str, Any],
    ) -> None:
        """Upsert one layer's remote elements, reusing that layer's existing lineages."""
        rows = self._load_rows(pr.id)

        # Lineages are layer-scoped: the same comment is a different forge object in every
        # repository, and the copy step is what links the two.
        lineage_by_external: dict[tuple[str, str], str] = {}
        for row in rows:
            if str(row["layer"]) == layer.value and row.get("external_id") is not None:
                lineage_by_external[(str(row["kind"]), str(row["external_id"]))] = str(
                    row["lineage_id"]
                )

        layer_rows: list[dict[str, Any]] = []
        for key, element in remote.items():
            if key == "":
                continue
            kind = str(element.kind)
            external_id = str(element.external_id)
            lineage = lineage_by_external.get((kind, external_id)) or f"{forge_kind}:{key}"
            parent_lineage: str | None = None
            if kind == PullRequestElementKind.THREAD_MESSAGE.value and element.parent_external_id:
                parent_lineage = lineage_by_external.get(
                    (PullRequestElementKind.THREAD.value, str(element.parent_external_id))
                ) or (
                    f"{forge_kind}:{PullRequestElementKind.THREAD.value}:"
                    f"{element.parent_external_id}"
                )
            layer_rows.append(
                {
                    "layer": layer.value,
                    "kind": kind,
                    "lineage_id": lineage,
                    "external_id": external_id,
                    "parent_lineage_id": parent_lineage,
                    "body": element.body,
                    "author": element.author,
                    "updated_at": element.updated_at,
                    "deleted": False,
                }
            )

        self._persist_elements(pr.id, layer_rows)

        seen = {row["lineage_id"] for row in layer_rows}
        vanished = [
            str(row["lineage_id"])
            for row in rows
            if str(row["layer"]) == layer.value
            and str(row["kind"]) != PullRequestElementKind.DESCRIPTION.value
            and str(row["lineage_id"]) not in seen
            and not bool(row.get("deleted", False))
        ]
        self._tombstone(pr.id, layer, vanished)

    # ------------------------------------------------------------------
    # Public reads
    # ------------------------------------------------------------------

    def get_pull_request(
        self, session: Session, repo_cfg: ExternalRepositoryConfig
    ) -> ExternalPullRequest | None:
        """Return the newest stored pull request for a session repository."""
        row = self._load_pr_row(session.id, repo_cfg.id)
        return self._record_from_row(row) if row is not None else None

    def build_view(
        self, session: Session, repo_cfg: ExternalRepositoryConfig
    ) -> PullRequestView | None:
        """Return per-layer identity and per-edge counters using database state only."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            return None
        rows = self._load_rows(record.id)
        elements_by_layer: dict[str, list[PullRequestElement]] = {
            layer.value: [] for layer in LAYER_ORDER
        }
        for row in rows:
            element = self._element_from_row(row)
            elements_by_layer.setdefault(element.layer.value, []).append(element)

        targets = self._layer_targets(session, repo_cfg, record.numbers)
        layer_views: dict[str, PullRequestLayerView] = {}
        for layer in LAYER_ORDER:
            number = record.number_at(layer)
            target = targets.get(layer)
            layer_views[layer.value] = PullRequestLayerView(
                layer=layer.value,
                repo=target.repo.slug if target is not None else None,
                number=number,
                url=record.url_at(layer),
                state=record.state if number is not None else None,
                head=record.head_ref_at(layer),
                base=record.base_branch if number is not None else None,
            )

        edges: list[PullRequestEdgeView] = []
        for left, right in PULL_REQUEST_EDGES:
            ahead, behind = compute_edge_counts(
                elements_by_layer.get(left.value, []), elements_by_layer.get(right.value, [])
            )
            can_push, can_pull = self._edge_capabilities(record, left, right)
            edges.append(
                PullRequestEdgeView(
                    edge=f"{left.value}_{right.value}",
                    left=left.value,
                    right=right.value,
                    ahead=ahead,
                    behind=behind,
                    can_push=can_push,
                    can_pull=can_pull,
                )
            )
            # A layer's counters describe the edge arriving from its left neighbor.
            layer_views[right.value] = layer_views[right.value].model_copy(
                update={"ahead": ahead, "behind": behind}
            )

        return PullRequestView(
            id=record.id,
            state=record.state,
            head_branch=record.head_branch,
            base_branch=record.base_branch,
            available=True,
            layers=[layer_views[layer.value] for layer in LAYER_ORDER],
            edges=edges,
        )

    @staticmethod
    def _edge_capabilities(
        record: ExternalPullRequest,
        left: PullRequestLayer,
        right: PullRequestLayer,
    ) -> tuple[bool, bool]:
        """Return `(can_push, can_pull)` from the pull requests that actually exist.

        Every layer owns a separate pull request in its own repository, so a direction is only
        available when the repository it writes into already has one.
        """
        if right is PullRequestLayer.CLONE:
            # The clone layer has no forge object: both directions write into the sandbox copy.
            has_fork = record.number_at(left) is not None
            return has_fork, has_fork
        return (
            record.number_at(right) is not None,
            record.number_at(left) is not None,
        )

    # ------------------------------------------------------------------
    # Create
    # ------------------------------------------------------------------

    def create_pull_request(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        *,
        commit_uncommitted: bool = False,
    ) -> PullRequestSyncResult:
        """Create one pull request per repository layer, each feature branch -> base branch.

        Every layer owns a pull request *in its own repository*: the session fork and the mirror
        are distinct repositories, so a PR in one is not a PR in the other. Sync then copies the
        conversation between those PRs instead of pretending they are one object.
        """
        if not self.ext_mgr.settings.enabled:
            raise ValueError("Gitea persistence is disabled; cannot create pull requests.")

        mount_name = self._mount_name(session, repo_cfg)
        existing = self.get_pull_request(session, repo_cfg)
        if existing is not None and existing.state == "open" and self._has_all_layer_prs(existing):
            return PullRequestSyncResult(
                view=self.build_view(session, repo_cfg) or PullRequestView(),
                message="Pull request already exists.",
            )

        base_branch = repo_cfg.branch
        head_branch = self._current_branch(session, repo_cfg, mount_name) or base_branch
        if commit_uncommitted:
            try:
                self.ext_mgr.commit_all(session.agent_id, session.id, mount_name, "Seamus: PR prep")
            except ValueError as exc:
                if "No uncommitted changes" not in str(exc):
                    raise

        # Publish the feature branch along the chain, otherwise a layer's PR would compare the
        # base branch against itself and Gitea would reject it as having no changes.
        self._sync_branches(session, repo_cfg, mount_name, "fork_clone", "push", head_branch)
        mirror_name = self.ext_mgr.ensure_mirror_in_gitea(repo_cfg)
        fork_name = self.ext_mgr.ensure_session_fork_in_gitea(
            session.agent_id, session.id, repo_cfg
        )
        self._sync_branches(session, repo_cfg, mount_name, "mirror_fork", "push", head_branch)

        errors: dict[str, str] = {}
        try:
            self._sync_branches(
                session, repo_cfg, mount_name, "upstream_mirror", "push", head_branch
            )
        except (ValueError, RuntimeError) as exc:
            # Publishing to the origin forge needs push rights; the other layers still work.
            errors[PullRequestLayer.UPSTREAM.value] = str(exc)

        agent_org = f"agent-{session.agent_id.hex}"
        targets: dict[PullRequestLayer, tuple[Forge, RepositoryRef]] = {
            PullRequestLayer.FORK: (
                self.gitea_forge,
                RepositoryRef(owner=agent_org, name=fork_name),
            ),
            PullRequestLayer.MIRROR: (
                self.gitea_forge,
                RepositoryRef(owner=MIRRORS_ORG_NAME, name=mirror_name),
            ),
        }
        token, username = self._api_token(repo_cfg)
        upstream_ref = repo_ref_from_url(repo_cfg.url)
        if upstream_ref is not None:
            try:
                targets[PullRequestLayer.UPSTREAM] = (
                    self._cached_forge(repo_cfg.url, token, username),
                    upstream_ref,
                )
            except ForgeError as exc:
                errors[PullRequestLayer.UPSTREAM.value] = str(exc)

        title = f"{head_branch} -> {base_branch}"
        numbers: dict[str, int | None] = {layer.value: None for layer in LAYER_ORDER}
        urls: dict[str, str | None] = {layer.value: None for layer in LAYER_ORDER}
        head_refs: dict[str, str | None] = {layer.value: None for layer in LAYER_ORDER}
        state = "open"
        for layer, (forge, repo_ref) in targets.items():
            ref: ForgePullRequestRef | None
            try:
                ref = forge.create_pull_request(
                    repo_ref, title=title, head=head_branch, base=base_branch, body=""
                )
            except ForgeError as exc:
                # An existing pull request on the origin forge is the normal case there, so fall
                # back to adopting it instead of reporting the layer as failed.
                errors[layer.value] = str(exc)
                try:
                    ref = forge.find_pull_request(repo_ref, branch=head_branch)
                except ForgeError:
                    ref = None
                if ref is None:
                    continue
                errors.pop(layer.value, None)
            numbers[layer.value] = ref.number
            urls[layer.value] = ref.url
            head_refs[layer.value] = head_branch
            if layer is PullRequestLayer.FORK:
                state = ref.state or "open"

        # The sandbox is not a repository on the forge; its branch name is recorded for clarity.
        head_refs[PullRequestLayer.CLONE.value] = head_branch
        if numbers[PullRequestLayer.FORK.value] is None:
            raise RuntimeError(
                "Could not create the pull request in the session fork: "
                + "; ".join(f"{k}: {v}" for k, v in errors.items() or {"fork": "unknown"}.items())
            )

        record = ExternalPullRequest(
            # Reuse a previous closed or partial record so one session repository keeps exactly one
            # pull request row, with every layer's identity reconciled in place.
            id=existing.id if existing is not None else uuid4(),
            session_id=session.id,
            repo_id=repo_cfg.id,
            mount_name=mount_name,
            forge_kind=ForgeKind.GITEA.value,
            head_branch=head_branch,
            base_branch=base_branch,
            state=state,
            numbers=numbers,
            urls=urls,
            head_refs=head_refs,
            created_at=existing.created_at if existing is not None else datetime.now(UTC),
            updated_at=datetime.now(UTC),
        )
        self._persist_pr(record)
        created = [layer for layer in LAYER_ORDER if numbers[layer.value] is not None]
        return PullRequestSyncResult(
            view=self.build_view(session, repo_cfg) or PullRequestView(),
            message="Created pull request"
            + ("s" if len(created) > 1 else "")
            + " on "
            + ", ".join(layer.value for layer in created)
            + f" ({head_branch} -> {base_branch}).",
            errors=errors,
        )

    # ------------------------------------------------------------------
    # Sync
    # ------------------------------------------------------------------

    def sync(self, session: Session, repo_cfg: ExternalRepositoryConfig) -> PullRequestSyncResult:
        """Refresh every layer's pull request conversation from its forge."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            raise ValueError("No external pull request exists for this repository.")
        return self._sync_record(session, repo_cfg, record)

    def _sync_record(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        record: ExternalPullRequest,
    ) -> PullRequestSyncResult:
        targets = self._layer_targets(session, repo_cfg, record.numbers)
        numbers = dict(record.numbers)
        urls = dict(record.urls)
        errors: dict[str, str] = {}
        state = record.state

        for layer in LAYER_ORDER:
            if layer is PullRequestLayer.CLONE or numbers.get(layer.value) is not None:
                continue
            warning = self._discover_layer_pr(record, targets, layer, numbers, urls)
            if warning is not None:
                errors[layer.value] = warning

        for layer in LAYER_ORDER:
            if layer is PullRequestLayer.CLONE:
                continue
            target = targets.get(layer)
            number = numbers.get(layer.value)
            if target is None or number is None:
                continue
            try:
                remote = self._flatten_remote(target.forge, target.repo, number)
            except ForgeNotFound:
                # A number recorded for the wrong repository (or a deleted pull request) must not
                # wedge the layer forever: forget it, then try to re-adopt a live PR below.
                numbers[layer.value] = None
                urls[layer.value] = None
                warning = self._discover_layer_pr(record, targets, layer, numbers, urls)
                if warning is not None:
                    errors[layer.value] = warning
                elif numbers[layer.value] is None:
                    errors[layer.value] = (
                        f"No pull request found on {layer.value} for '{record.head_branch}'."
                    )
                else:
                    number = numbers[layer.value]
                    assert number is not None
                    remote = self._flatten_remote(target.forge, target.repo, number)
            except Exception as exc:  # forge failures degrade per layer, never abort the sync
                errors[layer.value] = str(exc)
                continue
            self._merge_layer(record, layer, target.forge_kind, remote)
            ref = remote.get("")
            if ref is not None:
                urls[layer.value] = ref.url or urls.get(layer.value)
                if ref.state and ref.state != "open":
                    state = "closed"

        merged = record.model_copy(
            update={
                "numbers": numbers,
                "urls": urls,
                "state": state,
                "updated_at": datetime.now(UTC),
            }
        )
        self._persist_pr(merged)
        return PullRequestSyncResult(
            view=self.build_view(session, repo_cfg) or PullRequestView(),
            message="Synchronized pull request.",
            errors=errors,
        )

    def _discover_layer_pr(
        self,
        record: ExternalPullRequest,
        targets: dict[PullRequestLayer, _LayerTarget],
        layer: PullRequestLayer,
        numbers: dict[str, int | None],
        urls: dict[str, str | None],
    ) -> str | None:
        """Adopt an existing pull request found on `layer`'s forge for the head branch.

        Creating a pull request is impossible when the layer already has one — typically the origin
        repository, where a contributor opened the PR by hand — so discovery is the only way that
        layer can enter the model. A missing match is not an error: the layer simply has none yet.
        """
        target = targets.get(layer)
        if target is None:
            return None
        try:
            found = target.forge.find_pull_request(target.repo, branch=record.head_branch)
        except ForgeError as exc:
            return str(exc)
        if found is None:
            return None
        numbers[layer.value] = found.number
        urls[layer.value] = found.url
        return None

    # ------------------------------------------------------------------
    # Explicit per-edge push/pull
    # ------------------------------------------------------------------

    def sync_edge(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        edge: str,
        direction: str,
    ) -> PullRequestSyncResult:
        """Copy conversation elements between two layers, then sync head and base branches."""
        if edge not in EDGE_ORDER:
            raise ValueError(f"Unsupported pull request edge: '{edge}'")
        if direction not in ("push", "pull"):
            raise ValueError(f"Unsupported sync direction: '{direction}'")
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            raise ValueError("No external pull request exists for this repository.")

        left_name, right_name = edge.split("_", 1)
        left = PullRequestLayer(left_name)
        right = PullRequestLayer(right_name)
        source, target = (right, left) if direction == "push" else (left, right)

        self._sync_record(session, repo_cfg, record)
        targets = self._layer_targets(session, repo_cfg, record.numbers)
        self._copy_elements(record, targets, source, target)
        warnings = self._sync_branches(
            session, repo_cfg, self._mount_name(session, repo_cfg), edge, direction, None
        )
        message = f"{direction.capitalize()}ed pull request elements on {edge}."
        return PullRequestSyncResult(
            view=self.build_view(session, repo_cfg) or PullRequestView(),
            message=f"{message} {warnings}".strip(),
        )

    def _copy_elements(
        self,
        record: ExternalPullRequest,
        targets: dict[PullRequestLayer, _LayerTarget],
        source: PullRequestLayer,
        target: PullRequestLayer,
    ) -> None:
        rows = self._load_rows(record.id)
        source_els = [
            self._element_from_row(r)
            for r in rows
            if str(r["layer"]) == source.value and not bool(r.get("deleted", False))
        ]
        target_els = {
            el.lineage_id: el
            for el in (self._element_from_row(r) for r in rows)
            if el.layer is target
        }
        external_by_lineage: dict[str, str | None] = {
            el.lineage_id: el.external_id
            for el in (self._element_from_row(r) for r in rows)
            if el.layer is source and el.external_id is not None
        }

        # Threads must exist before their replies; comments are independent.
        ordered = sorted(
            (el for el in source_els if el.kind in _WRITABLE_KINDS),
            key=lambda el: 0 if el.kind is PullRequestElementKind.THREAD else 1,
        )
        if not ordered:
            return

        write_target = self._write_target(targets, target)

        for element in ordered:
            existing = target_els.get(element.lineage_id)
            if existing is not None and not existing.deleted:
                if existing.body == element.body:
                    continue
                if (
                    existing.updated_at is not None
                    and element.updated_at is not None
                    and element.updated_at <= existing.updated_at
                ):
                    continue

            if target is PullRequestLayer.CLONE:
                self._persist_elements(
                    record.id, [self._row_for(element, PullRequestLayer.CLONE, None)]
                )
                continue

            if write_target is None or write_target.number is None:
                raise ValueError(f"Layer '{target.value}' has no pull request to write to.")
            created = self._create_element(
                write_target, write_target.number, element, external_by_lineage
            )
            external_by_lineage[element.lineage_id] = created.external_id
            self._persist_elements(record.id, [self._row_for(element, target, created.external_id)])

    def _create_element(
        self,
        target: _LayerTarget,
        number: int,
        element: PullRequestElement,
        external_by_lineage: dict[str, str | None],
    ) -> ForgeElement:
        forge = target.forge
        if element.kind is PullRequestElementKind.COMMENT:
            return forge.create_comment(target.repo, number, element.body)
        if element.kind is PullRequestElementKind.THREAD:
            try:
                thread = forge.create_thread(target.repo, number, body=element.body)
            except ForgeCapabilityError as exc:
                raise ValueError(str(exc)) from exc
            return ForgeElement(
                kind=PullRequestElementKind.THREAD.value,
                external_id=thread.external_id,
                body=thread.body,
                author=thread.author,
                updated_at=thread.updated_at,
            )
        if element.kind is PullRequestElementKind.THREAD_MESSAGE:
            parent_external = (
                external_by_lineage.get(element.parent_lineage_id)
                if element.parent_lineage_id
                else None
            )
            if not parent_external:
                raise ValueError(
                    "Cannot reply to a thread message whose parent thread is missing on the "
                    "source layer."
                )
            try:
                return forge.reply_to_thread(
                    target.repo, number, str(parent_external), element.body
                )
            except ForgeCapabilityError as exc:
                raise ValueError(str(exc)) from exc
        raise ValueError(
            f"Pull request element kind '{element.kind.value}' cannot be created on a forge."
        )

    @staticmethod
    def _row_for(
        element: PullRequestElement,
        layer: PullRequestLayer,
        external_id: str | None,
    ) -> dict[str, Any]:
        return {
            "layer": layer.value,
            "kind": element.kind.value,
            "lineage_id": element.lineage_id,
            "external_id": external_id,
            "parent_lineage_id": element.parent_lineage_id,
            "body": element.body,
            "author": element.author,
            "updated_at": element.updated_at,
            "deleted": False,
        }

    def _sync_branches(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        mount_name: str,
        edge: str,
        direction: str,
        branch_override: str | None,
    ) -> str:
        """Sync the PR head and base branches across the same edge (head failures abort)."""
        matrix_edge = {
            "upstream_mirror": "upstream_mirror",
            "mirror_fork": "mirror_fork",
            "fork_clone": "fork_sandbox",
        }[edge]
        head = branch_override or repo_cfg.branch
        base = repo_cfg.branch
        outputs: list[str] = []
        warnings: list[str] = []
        attempts: list[tuple[str, bool]] = [(head, True)]
        if base != head:
            attempts.append((base, False))
        for branch, required in attempts:
            try:
                outputs.append(
                    self.ext_mgr.sync_matrix_edge(
                        session.agent_id,
                        session.id,
                        repo_cfg,
                        mount_name,
                        edge=matrix_edge,
                        direction=direction,
                        branch=branch,
                    )
                )
            except ValueError:
                if required:
                    raise
                warnings.append(f"{branch}: {direction} unavailable")
            except RuntimeError as exc:
                if required:
                    raise
                warnings.append(f"{branch}: {exc}")
        return " ".join(outputs + warnings)

    @staticmethod
    def _has_all_layer_prs(record: ExternalPullRequest) -> bool:
        """Return whether every forge layer already owns a pull request.

        A record created before each layer owned its own PR can be missing the fork or mirror
        entry, so creation must stay available to repair it instead of reporting a false conflict.
        """
        # Upstream is discovered rather than created (the contributor usually opened that PR), so
        # it must not keep creation available forever.
        return all(
            record.number_at(layer) is not None
            for layer in (PullRequestLayer.FORK, PullRequestLayer.MIRROR)
        )

    def _current_branch(
        self, session: Session, repo_cfg: ExternalRepositoryConfig, mount_name: str
    ) -> str | None:
        """Return the branch checked out in the sandbox working copy, if it exists."""
        workdir = self.ext_mgr.get_working_copy_path(session.agent_id, session.id, mount_name)
        if not (workdir / ".git").exists():
            return None
        proc = self.ext_mgr._run_git(workdir, ["symbolic-ref", "--short", "HEAD"], check=False)
        if proc.returncode != 0:
            return None
        branch = proc.stdout.strip()
        return branch or None

    @staticmethod
    def _mount_name(session: Session, repo_cfg: ExternalRepositoryConfig) -> str:
        from seamus.persistence.external_repo import calculate_mount_paths

        mounts = calculate_mount_paths(session.config.repositories)
        return mounts.get(repo_cfg.id, repo_cfg.id)

    # ------------------------------------------------------------------
    # Agent tools (clone-layer write-ahead)
    # ------------------------------------------------------------------

    def add_comment(self, session: Session, repo_cfg: ExternalRepositoryConfig, body: str) -> str:
        """Record a pull-request-level comment on the virtual clone layer."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            raise ValueError(self._missing_pr_message(repo_cfg))
        element = PullRequestElement(
            lineage_id=f"agent:{uuid4().hex}",
            kind=PullRequestElementKind.COMMENT,
            layer=PullRequestLayer.CLONE,
            body=body,
            author="seamus",
            updated_at=datetime.now(UTC),
        )
        self._persist_elements(record.id, [self._row_for(element, PullRequestLayer.CLONE, None)])
        return f"Recorded comment on clone layer for '{record.mount_name}'."

    def reply_to_thread(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        thread_lineage_id: str,
        body: str,
    ) -> str:
        """Append a message to an existing thread on the clone layer."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            raise ValueError(self._missing_pr_message(repo_cfg))
        parent: PullRequestElement | None = None
        for row in self._load_rows(record.id):
            element = self._element_from_row(row)
            if element.kind is PullRequestElementKind.THREAD and (
                element.lineage_id == thread_lineage_id or element.external_id == thread_lineage_id
            ):
                parent = element
                break
        if parent is None:
            raise ValueError(f"Unknown pull request thread '{thread_lineage_id}'.")
        element = PullRequestElement(
            lineage_id=f"agent:{uuid4().hex}",
            kind=PullRequestElementKind.THREAD_MESSAGE,
            layer=PullRequestLayer.CLONE,
            parent_lineage_id=parent.lineage_id,
            body=body,
            author="seamus",
            updated_at=datetime.now(UTC),
        )
        self._persist_elements(record.id, [self._row_for(element, PullRequestLayer.CLONE, None)])
        return f"Recorded thread reply on clone layer for '{record.mount_name}'."

    def start_thread(
        self,
        session: Session,
        repo_cfg: ExternalRepositoryConfig,
        *,
        body: str,
        path: str,
        line: int,
    ) -> str:
        """Start a review thread on the clone layer, anchored to a file location."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            raise ValueError(self._missing_pr_message(repo_cfg))
        element = PullRequestElement(
            lineage_id=f"agent:{uuid4().hex}",
            kind=PullRequestElementKind.THREAD,
            layer=PullRequestLayer.CLONE,
            body=f"{body}\n\n(at {path}:{line})",
            author="seamus",
            updated_at=datetime.now(UTC),
        )
        self._persist_elements(record.id, [self._row_for(element, PullRequestLayer.CLONE, None)])
        return f"Started review thread on clone layer for '{record.mount_name}'."

    def list_elements(self, session: Session, repo_cfg: ExternalRepositoryConfig) -> str:
        """Render a compact text listing of the stored pull request conversation."""
        record = self.get_pull_request(session, repo_cfg)
        if record is None:
            return self._missing_pr_message(repo_cfg)
        view = self.build_view(session, repo_cfg)
        lines = [
            f"Pull request #{record.number_at(PullRequestLayer.MIRROR)} "
            f"({record.state}) head={record.head_branch} base={record.base_branch}"
        ]
        if view is not None:
            for edge in view.edges:
                lines.append(
                    f"edge {edge.edge}: ahead={edge.ahead} behind={edge.behind} "
                    f"push={'yes' if edge.can_push else 'no'} "
                    f"pull={'yes' if edge.can_pull else 'no'}"
                )
            for layer in view.layers:
                lines.append(
                    f"layer {layer.layer}: number={layer.number} state={layer.state} "
                    f"url={layer.url}"
                )
        for row in self._load_rows(record.id):
            element = self._element_from_row(row)
            if element.deleted:
                continue
            body = element.body.replace("\n", " ").strip()
            lines.append(
                f"[{element.layer.value}/{element.kind.value}] {element.lineage_id}: {body[:200]}"
            )
        return "\n".join(lines)

    @staticmethod
    def _missing_pr_message(repo_cfg: ExternalRepositoryConfig) -> str:
        return (
            f"No external pull request exists for mounted repository '{repo_cfg.id}'. "
            "Create one from the Pull Requests card in the GIT details tab first."
        )

    # ------------------------------------------------------------------
    # Prompt snapshot
    # ------------------------------------------------------------------

    def build_prompt_snapshot(self, session: Session) -> list[PullRequestPromptRepo]:
        """Return a DB-only pull request snapshot for every repo that has an external PR."""
        snapshot: list[PullRequestPromptRepo] = []
        for repo_cfg in session.config.repositories:
            record = self.get_pull_request(session, repo_cfg)
            if record is None:
                continue
            view = self.build_view(session, repo_cfg)
            if view is None:
                continue
            clone_elements = [
                self._element_from_row(r)
                for r in self._load_rows(record.id)
                if str(r["layer"]) == PullRequestLayer.CLONE.value
                and not bool(r.get("deleted", False))
            ]
            clone_elements.sort(
                key=lambda el: el.updated_at or datetime.min.replace(tzinfo=UTC), reverse=True
            )
            snapshot.append(
                PullRequestPromptRepo(
                    mount_name=record.mount_name,
                    repo_id=record.repo_id,
                    layers=[
                        PullRequestPromptLayer(
                            layer=PullRequestLayer(layer.layer),
                            number=layer.number,
                            url=layer.url,
                            state=layer.state,
                            head=layer.head,
                            base=layer.base,
                            ahead=layer.ahead,
                            behind=layer.behind,
                        )
                        for layer in view.layers
                    ],
                    edges={
                        edge.edge: PullRequestEdgeStatus(
                            ahead=edge.ahead,
                            behind=edge.behind,
                            can_push=edge.can_push,
                            can_pull=edge.can_pull,
                        )
                        for edge in view.edges
                    },
                    clone_elements=[
                        PullRequestPromptElement(
                            kind=el.kind,
                            lineage_id=el.lineage_id,
                            author=el.author,
                            body=el.body,
                            updated_at=el.updated_at,
                            parent_lineage_id=el.parent_lineage_id,
                        )
                        for el in clone_elements[:_PROMPT_CLONE_ELEMENT_CAP]
                    ],
                )
            )
        return snapshot


_GLOBAL_EXTERNAL_PR_MANAGER: ExternalPullRequestManager | None = None


def get_external_pr_manager() -> ExternalPullRequestManager:
    """Return the global singleton ExternalPullRequestManager instance."""
    global _GLOBAL_EXTERNAL_PR_MANAGER
    if _GLOBAL_EXTERNAL_PR_MANAGER is None:
        _GLOBAL_EXTERNAL_PR_MANAGER = ExternalPullRequestManager()
    return _GLOBAL_EXTERNAL_PR_MANAGER


def reset_external_pr_manager(
    manager: ExternalPullRequestManager | None = None,
) -> ExternalPullRequestManager:
    """Reset the global singleton instance (useful in tests)."""
    global _GLOBAL_EXTERNAL_PR_MANAGER
    _GLOBAL_EXTERNAL_PR_MANAGER = manager
    return get_external_pr_manager()
