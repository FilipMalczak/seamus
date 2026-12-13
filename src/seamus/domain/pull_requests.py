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


def _supersedes(left: PullRequestElement, right: PullRequestElement) -> bool:
    """Return True when `left` carries newer content than `right` for the same lineage."""
    if left.updated_at is not None and right.updated_at is not None:
        return left.updated_at > right.updated_at
    if left.updated_at is not None:
        return True
    if right.updated_at is not None:
        return False
    return left.body != right.body


def compute_edge_counts(
    left: Sequence[PullRequestElement],
    right: Sequence[PullRequestElement],
) -> tuple[int, int]:
    """Return `(ahead, behind)` element counts for the `left -> right` layer edge.

    `ahead` counts elements present only on the right plus right-side edits. `behind` counts
    elements present only on the left plus left-side edits, so a pull reconciles everything the
    right layer lacks. Tombstoned elements are ignored on both sides.
    """
    left_active = {el.lineage_id: el for el in left if not el.deleted}
    right_active = {el.lineage_id: el for el in right if not el.deleted}

    ahead = 0
    behind = 0
    for lineage_id, right_el in right_active.items():
        left_el = left_active.get(lineage_id)
        if left_el is None:
            ahead += 1
            continue
        if _supersedes(right_el, left_el):
            ahead += 1
        elif _supersedes(left_el, right_el):
            behind += 1
        elif left_el.body != right_el.body:
            # Equal timestamps with divergent bodies cannot be ordered; surface it as a pull
            # so the newer conversation is never silently dropped.
            behind += 1

    behind += sum(1 for lineage_id in left_active if lineage_id not in right_active)
    return ahead, behind
