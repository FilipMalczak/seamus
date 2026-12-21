"""GitHub REST API implementation of :class:`~seamus.forges.base.ForgeClient`."""

from __future__ import annotations

import re
from typing import Any, ClassVar
from urllib.parse import urlparse

import httpx

from seamus.forges.base import (
    ForgeAPIError,
    ForgeClient,
    ForgePullRequest,
    ForgeRepoRef,
)

_GITHUB_HOST = "github.com"
_GITHUB_API_BASE = "https://api.github.com"
_SCP_GITHUB_RE = re.compile(r"^(?:[^@]+@)?github\.com:(?P<path>.+?)/?$", re.IGNORECASE)


def _extract_github_error(response: httpx.Response) -> str:
    """Extract a concise human-readable error message from a GitHub API error response."""
    try:
        payload = response.json()
    except Exception:
        return response.text.strip() or f"HTTP {response.status_code}"

    if not isinstance(payload, dict):
        return f"HTTP {response.status_code}"

    parts: list[str] = []
    msg = payload.get("message")
    if isinstance(msg, str) and msg.strip():
        parts.append(msg.strip())

    errors = payload.get("errors")
    if isinstance(errors, list):
        for err in errors:
            if isinstance(err, dict):
                err_msg = err.get("message")
                if isinstance(err_msg, str) and err_msg.strip():
                    parts.append(err_msg.strip())
            elif isinstance(err, str) and err.strip():
                parts.append(err.strip())

    return ": ".join(parts) if parts else f"HTTP {response.status_code}"


def _parse_github_pr(data: dict[str, Any]) -> ForgePullRequest:
    """Convert a GitHub REST PR JSON object into ``ForgePullRequest``."""
    raw_state = str(data.get("state") or "open").lower()
    if data.get("merged") or data.get("merged_at"):
        state = "merged"
    else:
        state = raw_state

    head_ref = ""
    head_obj = data.get("head")
    if isinstance(head_obj, dict):
        head_ref = str(head_obj.get("ref") or "")

    base_ref = ""
    base_obj = data.get("base")
    if isinstance(base_obj, dict):
        base_ref = str(base_obj.get("ref") or "")

    return ForgePullRequest(
        forge_id="github",
        number=int(data["number"]),
        url=str(data.get("html_url") or data.get("url") or ""),
        title=str(data.get("title") or ""),
        body=str(data.get("body") or ""),
        head=head_ref,
        base=base_ref,
        state=state,
    )


class GitHubForge(ForgeClient):
    """GitHub REST API v3 forge client."""

    forge_id: ClassVar[str] = "github"
    display_name: ClassVar[str] = "GitHub"
    required_credential_type: ClassVar[str] = "api_token"

    def __init__(
        self,
        *,
        timeout: float = 20.0,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._timeout = timeout
        self._transport = transport

    def _headers(self, token: str) -> dict[str, str]:
        return {
            "Authorization": f"Bearer {token.strip()}",
            "Accept": "application/vnd.github+json",
            "X-GitHub-Api-Version": "2022-11-28",
            "User-Agent": "seamus",
        }

    def _client(self) -> httpx.Client:
        return httpx.Client(timeout=self._timeout, transport=self._transport)

    def parse_repo_url(self, url: str) -> ForgeRepoRef | None:
        trimmed = url.strip()
        if not trimmed:
            return None

        path_part: str | None = None
        scp_match = _SCP_GITHUB_RE.match(trimmed)
        if scp_match:
            path_part = scp_match.group("path")
        else:
            parsed = urlparse(trimmed)
            host = (parsed.hostname or "").lower()
            if host != _GITHUB_HOST:
                return None
            path_part = parsed.path.strip("/")

        if not path_part:
            return None
        if path_part.endswith(".git"):
            path_part = path_part[:-4]
        segments = [seg for seg in path_part.split("/") if seg]
        if len(segments) != 2:
            return None
        owner, repo = segments
        return ForgeRepoRef(
            forge_id=self.forge_id,
            owner=owner,
            repo=repo,
            host=_GITHUB_HOST,
            api_base_url=_GITHUB_API_BASE,
            web_url=f"https://github.com/{owner}/{repo}",
        )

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
        url = f"{repo_ref.api_base_url}/repos/{repo_ref.owner}/{repo_ref.repo}/pulls"
        payload = {
            "title": title,
            "body": body,
            "head": head,
            "base": base,
            "draft": draft,
        }
        try:
            with self._client() as client:
                res = client.post(url, headers=self._headers(token), json=payload)
        except httpx.HTTPError as exc:
            raise ForgeAPIError(
                f"GitHub API request failed: {exc}",
                forge_id=self.forge_id,
            ) from exc

        if res.status_code not in (200, 201):
            detail = _extract_github_error(res)
            raise ForgeAPIError(
                f"GitHub PR creation failed ({res.status_code}): {detail}",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )

        data = res.json()
        if not isinstance(data, dict) or "number" not in data:
            raise ForgeAPIError(
                "GitHub API returned an unexpected pull request payload.",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )
        return _parse_github_pr(data)

    def get_pull_request(
        self,
        repo_ref: ForgeRepoRef,
        number: int,
        *,
        token: str,
    ) -> ForgePullRequest | None:
        url = f"{repo_ref.api_base_url}/repos/{repo_ref.owner}/{repo_ref.repo}/pulls/{number}"
        try:
            with self._client() as client:
                res = client.get(url, headers=self._headers(token))
        except httpx.HTTPError as exc:
            raise ForgeAPIError(
                f"GitHub API request failed: {exc}",
                forge_id=self.forge_id,
            ) from exc

        if res.status_code == 404:
            return None
        if res.status_code != 200:
            detail = _extract_github_error(res)
            raise ForgeAPIError(
                f"GitHub PR lookup failed ({res.status_code}): {detail}",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )

        data = res.json()
        if not isinstance(data, dict) or "number" not in data:
            return None
        return _parse_github_pr(data)

    def list_pull_requests(
        self,
        repo_ref: ForgeRepoRef,
        *,
        state: str = "open",
        head: str | None = None,
        base: str | None = None,
        token: str,
    ) -> list[ForgePullRequest]:
        url = f"{repo_ref.api_base_url}/repos/{repo_ref.owner}/{repo_ref.repo}/pulls"
        params: dict[str, Any] = {"state": state, "per_page": 50}
        if head:
            params["head"] = head if ":" in head else f"{repo_ref.owner}:{head}"
        if base:
            params["base"] = base
        try:
            with self._client() as client:
                res = client.get(url, headers=self._headers(token), params=params)
        except httpx.HTTPError as exc:
            raise ForgeAPIError(
                f"GitHub API request failed: {exc}",
                forge_id=self.forge_id,
            ) from exc

        if res.status_code != 200:
            detail = _extract_github_error(res)
            raise ForgeAPIError(
                f"GitHub PR listing failed ({res.status_code}): {detail}",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )

        data = res.json()
        if not isinstance(data, list):
            return []
        return [
            _parse_github_pr(item) for item in data if isinstance(item, dict) and "number" in item
        ]

    def close_pull_request(
        self,
        repo_ref: ForgeRepoRef,
        number: int,
        *,
        token: str,
    ) -> ForgePullRequest:
        url = f"{repo_ref.api_base_url}/repos/{repo_ref.owner}/{repo_ref.repo}/pulls/{number}"
        try:
            with self._client() as client:
                res = client.patch(url, headers=self._headers(token), json={"state": "closed"})
        except httpx.HTTPError as exc:
            raise ForgeAPIError(
                f"GitHub API request failed: {exc}",
                forge_id=self.forge_id,
            ) from exc

        if res.status_code != 200:
            detail = _extract_github_error(res)
            raise ForgeAPIError(
                f"GitHub PR close failed ({res.status_code}): {detail}",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )

        data = res.json()
        if not isinstance(data, dict) or "number" not in data:
            raise ForgeAPIError(
                "GitHub API returned an unexpected pull request payload.",
                forge_id=self.forge_id,
                status_code=res.status_code,
            )
        return _parse_github_pr(data)
