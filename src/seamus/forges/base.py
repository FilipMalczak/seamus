"""Abstract interfaces and domain models for external Git forge integrations."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import ClassVar

from pydantic import BaseModel


class ForgeRepoRef(BaseModel):
    """Parsed reference to a repository hosted on an external Git forge."""

    forge_id: str
    owner: str
    repo: str
    host: str
    api_base_url: str
    web_url: str


class ForgePullRequest(BaseModel):
    """Normalized Pull Request representation returned by a forge client."""

    forge_id: str
    number: int
    url: str
    title: str
    body: str = ""
    head: str
    base: str
    state: str = "open"


class ForgeAPIError(RuntimeError):
    """Error raised when an external forge API request fails."""

    def __init__(
        self,
        message: str,
        *,
        forge_id: str,
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.forge_id = forge_id
        self.status_code = status_code


class ForgeClient(ABC):
    """Provider-agnostic interface for external Git forge APIs (e.g. GitHub, GitLab)."""

    forge_id: ClassVar[str]
    display_name: ClassVar[str]
    required_credential_type: ClassVar[str] = "api_token"

    @abstractmethod
    def parse_repo_url(self, url: str) -> ForgeRepoRef | None:
        """Return a ``ForgeRepoRef`` if ``url`` targets this forge, otherwise ``None``."""

    @abstractmethod
    def create_pull_request(
        self,
        repo_ref: ForgeRepoRef,
        *,
        title: str,
        body: str,
        head: str,
        base: str,
        token: str,
        draft: bool = False,
    ) -> ForgePullRequest:
        """Create a Pull Request on the forge and return its normalized representation."""

    @abstractmethod
    def get_pull_request(
        self,
        repo_ref: ForgeRepoRef,
        number: int,
        *,
        token: str,
    ) -> ForgePullRequest | None:
        """Fetch a single Pull Request by number, or ``None`` if not found."""

    @abstractmethod
    def list_pull_requests(
        self,
        repo_ref: ForgeRepoRef,
        *,
        state: str = "open",
        head: str | None = None,
        base: str | None = None,
        token: str,
    ) -> list[ForgePullRequest]:
        """List Pull Requests on the forge matching the given filters."""

    @abstractmethod
    def close_pull_request(
        self,
        repo_ref: ForgeRepoRef,
        number: int,
        *,
        token: str,
    ) -> ForgePullRequest:
        """Close an open Pull Request on the forge and return its updated representation."""
