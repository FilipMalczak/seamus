"""Domain model for external pull requests mirrored across upstream, mirror, fork, and clone."""

from __future__ import annotations

from collections.abc import Sequence
from datetime import datetime
from enum import StrEnum
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class PullRequestLayer(StrEnum):
    """Layers of the external repository topology a pull request can live on."""

    UPSTREAM = "upstream"
    MIRROR = "mirror"
    FORK = "fork"
    CLONE = "clone"


class PullRequestElementKind(StrEnum):
    """Kinds of logical pull request conversation elements."""

    DESCRIPTION = "description"
    COMMENT = "comment"
    THREAD = "thread"
    THREAD_MESSAGE = "thread_message"


LAYER_ORDER: tuple[PullRequestLayer, ...] = (
    PullRequestLayer.UPSTREAM,
    PullRequestLayer.MIRROR,
    PullRequestLayer.FORK,
    PullRequestLayer.CLONE,
)

PULL_REQUEST_EDGES: tuple[tuple[PullRequestLayer, PullRequestLayer], ...] = (
    (PullRequestLayer.UPSTREAM, PullRequestLayer.MIRROR),
    (PullRequestLayer.MIRROR, PullRequestLayer.FORK),
    (PullRequestLayer.FORK, PullRequestLayer.CLONE),
)


class PullRequestElement(BaseModel):
    """One logical conversation element as persisted for a single layer."""

    model_config = ConfigDict(frozen=True)

    lineage_id: str
    kind: PullRequestElementKind
    layer: PullRequestLayer
    external_id: str | None = None
    parent_lineage_id: str | None = None
    body: str = ""
    author: str = ""
    updated_at: datetime | None = None
    deleted: bool = False


class PullRequestEdgeStatus(BaseModel):
    """Directional element counters and push/pull availability for one layer edge."""

    model_config = ConfigDict(frozen=True)

    ahead: int | None = None
    behind: int | None = None
    can_push: bool = False
    can_pull: bool = False


class PullRequestPromptLayer(BaseModel):
    """One layer's pull request identity and element counters as exposed to the agent."""

    model_config = ConfigDict(frozen=True)

    layer: PullRequestLayer
    number: int | None = None
    url: str | None = None
    state: str | None = None
    head: str | None = None
    base: str | None = None
    ahead: int | None = None
    behind: int | None = None


class PullRequestPromptElement(BaseModel):
    """A clone-layer conversation element eligible for a later push to the fork."""

    model_config = ConfigDict(frozen=True)

    kind: PullRequestElementKind
    lineage_id: str
    author: str = ""
    body: str = ""
    updated_at: datetime | None = None
    parent_lineage_id: str | None = None


class PullRequestPromptRepo(BaseModel):
    """Pull request prompt payload for one mounted repository."""

    model_config = ConfigDict(frozen=True)

    mount_name: str
    repo_id: str
    layers: list[PullRequestPromptLayer] = Field(default_factory=list)
    edges: dict[str, PullRequestEdgeStatus] = Field(default_factory=dict)
    clone_elements: list[PullRequestPromptElement] = Field(default_factory=list)


class ExternalPullRequest(BaseModel):
    """A session's external pull request with per-layer forge identities."""

    model_config = ConfigDict(frozen=True)

    id: UUID
    session_id: UUID
    repo_id: str
    mount_name: str
    forge_kind: str
    head_branch: str
    base_branch: str
    state: str = "open"
    numbers: dict[str, int | None] = Field(default_factory=dict)
    urls: dict[str, str | None] = Field(default_factory=dict)
    head_refs: dict[str, str | None] = Field(default_factory=dict)
    created_at: datetime | None = None
    updated_at: datetime | None = None

    def number_at(self, layer: PullRequestLayer) -> int | None:
        """Return the forge pull request number present on one layer, if any."""
        return self.numbers.get(layer.value)

    def url_at(self, layer: PullRequestLayer) -> str | None:
        """Return the web URL of the pull request on one layer, if any."""
        return self.urls.get(layer.value)

    def head_ref_at(self, layer: PullRequestLayer) -> str | None:
        """Return the git head ref a forge expects when creating the PR on one layer."""
        return self.head_refs.get(layer.value)


def compute_edge_counts(
    left: Sequence[PullRequestElement],
    right: Sequence[PullRequestElement],
) -> tuple[int, int]:
    """Return `(ahead, behind)` element counts for the `left -> right` layer edge.

    `ahead` counts elements present only on the right (new comments, threads, messages).
    `behind` counts elements present only on the left plus every edit, because the agent is
    write-ahead only and can never produce a left-side element the right layer already lacks.
    Tombstoned elements are ignored on both sides.
    """
    left_active = {el.lineage_id: el for el in left if not el.deleted}
    right_active = {el.lineage_id: el for el in right if not el.deleted}

    ahead = sum(1 for lineage_id in right_active if lineage_id not in left_active)

    behind = 0
    for lineage_id, left_el in left_active.items():
        right_el = right_active.get(lineage_id)
        if right_el is None:
            behind += 1
        elif right_el.body != left_el.body or right_el.updated_at != left_el.updated_at:
            behind += 1
    return ahead, behind
