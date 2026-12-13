"""Forge-neutral pull request contracts shared by every external host implementation."""

from __future__ import annotations

from abc import ABC, abstractmethod
from datetime import UTC, datetime
from enum import StrEnum

from pydantic import BaseModel, ConfigDict


class ForgeKind(StrEnum):
    """Identifiers of the forge implementations understood by the registry."""

    GITHUB = "github"
    GITEA = "gitea"


class ForgeError(RuntimeError):
    """Raised when an operation against an external forge fails."""


class ForgeAuthError(ForgeError):
    """Raised when the forge rejects the supplied credentials."""


class ForgeNotFound(ForgeError):
    """Raised when a repository, pull request, or element does not exist on the forge."""


class ForgeCapabilityError(ForgeError):
    """Raised when the forge cannot express the requested pull request operation."""


class ForgeCapabilities(BaseModel):
    """Feature flags describing what one forge implementation can do with PR conversation."""

    model_config = ConfigDict(frozen=True)

    comments: bool = True
    review_threads: bool = False
    thread_replies: bool = False
    create_pull_request: bool = True


class RepositoryRef(BaseModel):
    """Owner/name pair identifying a repository on a forge."""

    model_config = ConfigDict(frozen=True)

    owner: str
    name: str

    @property
    def slug(self) -> str:
        """Return the `owner/name` slug used in forge API paths."""
        return f"{self.owner}/{self.name}"


class ForgePullRequestRef(BaseModel):
    """Forge-side identity and branch state of one pull request."""

    model_config = ConfigDict(frozen=True)

    number: int
    url: str
    state: str
    head: str
    base: str
    updated_at: datetime | None = None


class ForgeElement(BaseModel):
    """One conversation element retrieved from a forge (description, comment, or message)."""

    model_config = ConfigDict(frozen=True)

    kind: str
    external_id: str
    body: str
    author: str
    updated_at: datetime | None = None
    external_url: str | None = None
    parent_external_id: str | None = None


class ForgeThread(BaseModel):
    """A review thread root together with its ordered messages."""

    model_config = ConfigDict(frozen=True)

    external_id: str
    body: str
    author: str
    updated_at: datetime | None = None
    external_url: str | None = None
    messages: list[ForgeElement] = []


class Forge(ABC):
    """Host-agnostic pull request conversation boundary."""

    kind: ForgeKind
    capabilities: ForgeCapabilities

    @abstractmethod
    def get_pull_request(self, repo: RepositoryRef, number: int) -> ForgePullRequestRef:
        """Return the current state of a pull request."""

    @abstractmethod
    def create_pull_request(
        self,
        repo: RepositoryRef,
        *,
        title: str,
        head: str,
        base: str,
        body: str = "",
    ) -> ForgePullRequestRef:
        """Open a pull request and return its forge identity."""

    @abstractmethod
    def get_description(self, repo: RepositoryRef, number: int) -> ForgeElement:
        """Return the pull request body as a `description` element."""

    def find_pull_request(
        self,
        repo: RepositoryRef,
        *,
        branch: str,
        head_owner: str | None = None,
    ) -> ForgePullRequestRef | None:
        """Return a matching pull request by head branch, or None when absent.

        Forges that cannot enumerate pull requests simply report no match; callers treat the
        result as best-effort discovery, never as an authorization to create one.
        """
        del repo, branch, head_owner
        return None

    @abstractmethod
    def list_comments(self, repo: RepositoryRef, number: int) -> list[ForgeElement]:
        """Return pull-request-level comments in creation order."""

    @abstractmethod
    def create_comment(self, repo: RepositoryRef, number: int, body: str) -> ForgeElement:
        """Append a pull-request-level comment."""

    def list_threads(self, repo: RepositoryRef, number: int) -> list[ForgeThread]:
        """Return review threads with their messages, newest last."""
        raise ForgeCapabilityError(f"{self.kind.value} forge does not expose review threads.")

    def create_thread(
        self,
        repo: RepositoryRef,
        number: int,
        *,
        body: str,
        path: str | None = None,
        line: int | None = None,
    ) -> ForgeThread:
        """Start a review thread, optionally anchored to a file location."""
        raise ForgeCapabilityError(f"{self.kind.value} forge cannot start review threads.")

    def reply_to_thread(
        self,
        repo: RepositoryRef,
        number: int,
        thread_external_id: str,
        body: str,
    ) -> ForgeElement:
        """Append a message to an existing review thread."""
        raise ForgeCapabilityError(f"{self.kind.value} forge cannot reply to review threads.")


def parse_forge_timestamp(value: object) -> datetime | None:
    """Parse an ISO-8601 forge timestamp into an aware UTC datetime when possible."""
    if not isinstance(value, str) or not value.strip():
        return None
    raw = value.strip()
    if raw.endswith("Z"):
        raw = f"{raw[:-1]}+00:00"
    try:
        parsed = datetime.fromisoformat(raw)
    except ValueError:
        return None
    if parsed.tzinfo is None:
        return parsed.replace(tzinfo=UTC)
    return parsed.astimezone(UTC)
