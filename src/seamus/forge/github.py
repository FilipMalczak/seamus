"""GitHub REST-backed forge implementation with pooled HTTP and transient retries."""

from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from seamus.forge.base import (
    Forge,
    ForgeAuthError,
    ForgeCapabilities,
    ForgeCapabilityError,
    ForgeElement,
    ForgeError,
    ForgeKind,
    ForgeNotFound,
    ForgePullRequestRef,
    ForgeThread,
    RepositoryRef,
    parse_forge_timestamp,
)

logger = logging.getLogger(__name__)

_TRANSIENT_STATUS_CODES = frozenset({502, 503, 504})


class GitHubForge(Forge):
    """Forge implementation for GitHub.com and GitHub Enterprise style REST APIs."""

    kind = ForgeKind.GITHUB
    capabilities = ForgeCapabilities(
        comments=True,
        review_threads=True,
        thread_replies=True,
        create_pull_request=True,
    )

    def __init__(
        self,
        token: str,
        *,
        base_url: str = "https://api.github.com",
        max_retries: int = 3,
        retry_backoff: float = 0.25,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self._max_retries = max_retries
        self._retry_backoff = retry_backoff
        self._client = httpx.Client(
            base_url=self.base_url,
            headers={
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
                "X-GitHub-Api-Version": "2022-11-28",
            },
            limits=httpx.Limits(max_connections=20, max_keepalive_connections=10),
        )

    def close(self) -> None:
        """Close the underlying pooled HTTP client."""
        self._client.close()

    def _request(self, method: str, path: str, **kwargs: Any) -> Any:
        last_exc: httpx.HTTPError | None = None
        for attempt in range(self._max_retries + 1):
            try:
                res = self._client.request(method, path, timeout=15.0, **kwargs)
            except httpx.HTTPError as exc:
                last_exc = exc
                if attempt < self._max_retries:
                    time.sleep(self._retry_backoff * (2**attempt))
                    continue
                raise ForgeError(f"GitHub request failed: {exc}") from exc
            if res.status_code in _TRANSIENT_STATUS_CODES and attempt < self._max_retries:
                time.sleep(self._retry_backoff * (2**attempt))
                continue
            return self._handle(res, method, path)
        assert last_exc is not None  # pragma: no cover - loop always raises or returns
        raise ForgeError(f"GitHub request failed: {last_exc}")

    @staticmethod
    def _handle(res: httpx.Response, method: str, path: str) -> Any:
        if res.status_code in (401, 403):
            raise ForgeAuthError(
                f"GitHub rejected {method} {path}: status={res.status_code} body={res.text}"
            )
        if res.status_code == 404:
            raise ForgeNotFound(f"GitHub resource not found for {method} {path}")
        if res.status_code >= 400:
            raise ForgeError(
                f"GitHub {method} {path} failed: status={res.status_code} body={res.text}"
            )
        if res.status_code == 204 or not res.content:
            return None
        return res.json()

    @staticmethod
    def _author(item: dict[str, Any]) -> str:
        user = item.get("user")
        if isinstance(user, dict):
            return str(user.get("login") or "")
        return ""

    def _element(self, kind: str, item: dict[str, Any], external_id: str) -> ForgeElement:
        return ForgeElement(
            kind=kind,
            external_id=external_id,
            body=str(item.get("body") or ""),
            author=self._author(item),
            updated_at=parse_forge_timestamp(item.get("updated_at") or item.get("created_at")),
            external_url=(
                str(item["html_url"]) if isinstance(item.get("html_url"), str) else None
            ),
        )

    def get_pull_request(self, repo: RepositoryRef, number: int) -> ForgePullRequestRef:
        data = self._request("GET", f"/repos/{repo.slug}/pulls/{number}")
        head = data.get("head") if isinstance(data.get("head"), dict) else {}
        base = data.get("base") if isinstance(data.get("base"), dict) else {}
        return ForgePullRequestRef(
            number=int(data.get("number") or number),
            url=str(data.get("html_url") or ""),
            state=str(data.get("state") or "open"),
            head=str(head.get("label") or head.get("ref") or ""),
            base=str(base.get("label") or base.get("ref") or ""),
            updated_at=parse_forge_timestamp(data.get("updated_at")),
        )

    def create_pull_request(
        self,
        repo: RepositoryRef,
        *,
        title: str,
        head: str,
        base: str,
        body: str = "",
    ) -> ForgePullRequestRef:
        data = self._request(
            "POST",
            f"/repos/{repo.slug}/pulls",
            json={"title": title, "head": head, "base": base, "body": body},
        )
        head_info = data.get("head") if isinstance(data.get("head"), dict) else {}
        base_info = data.get("base") if isinstance(data.get("base"), dict) else {}
        return ForgePullRequestRef(
            number=int(data.get("number") or 0),
            url=str(data.get("html_url") or ""),
            state=str(data.get("state") or "open"),
            head=str(head_info.get("label") or head_info.get("ref") or head),
            base=str(base_info.get("label") or base_info.get("ref") or base),
            updated_at=parse_forge_timestamp(data.get("updated_at")),
        )

    def get_description(self, repo: RepositoryRef, number: int) -> ForgeElement:
        data = self._request("GET", f"/repos/{repo.slug}/pulls/{number}")
        return self._element("description", data, "description")

    def list_comments(self, repo: RepositoryRef, number: int) -> list[ForgeElement]:
        items = self._request(
            "GET",
            f"/repos/{repo.slug}/issues/{number}/comments",
            params={"per_page": 100},
        )
        return [self._element("comment", item, str(item.get("id"))) for item in items or []]

    def create_comment(self, repo: RepositoryRef, number: int, body: str) -> ForgeElement:
        item = self._request(
            "POST", f"/repos/{repo.slug}/issues/{number}/comments", json={"body": body}
        )
        return self._element("comment", item, str(item.get("id")))

    def list_threads(self, repo: RepositoryRef, number: int) -> list[ForgeThread]:
        reviews = self._request(
            "GET", f"/repos/{repo.slug}/pulls/{number}/reviews", params={"per_page": 100}
        )
        comments = self._request(
            "GET", f"/repos/{repo.slug}/pulls/{number}/comments", params={"per_page": 100}
        )
        grouped: dict[str, list[dict[str, Any]]] = {}
        for comment in comments or []:
            review_id = comment.get("pull_request_review_id")
            if review_id is None:
                continue
            grouped.setdefault(str(review_id), []).append(comment)

        threads: list[ForgeThread] = []
        for review in reviews or []:
            thread_id = str(review.get("id"))
            messages = [
                self._element("thread_message", item, str(item.get("id"))).model_copy(
                    update={"parent_external_id": thread_id}
                )
                for item in sorted(
                    grouped.get(thread_id, []),
                    key=lambda c: (str(c.get("created_at") or ""), int(c.get("id") or 0)),
                )
            ]
            threads.append(
                ForgeThread(
                    external_id=thread_id,
                    body=str(review.get("body") or ""),
                    author=self._author(review),
                    updated_at=parse_forge_timestamp(
                        review.get("submitted_at") or review.get("updated_at")
                    ),
                    external_url=(
                        str(review["html_url"])
                        if isinstance(review.get("html_url"), str)
                        else None
                    ),
                    messages=messages,
                )
            )
        return threads

    def create_thread(
        self,
        repo: RepositoryRef,
        number: int,
        *,
        body: str,
        path: str | None = None,
        line: int | None = None,
    ) -> ForgeThread:
        if not path or line is None:
            raise ForgeCapabilityError(
                "GitHub review threads require both a file path and a line number."
            )
        review = self._request(
            "POST",
            f"/repos/{repo.slug}/pulls/{number}/reviews",
            json={
                "body": body,
                "event": "COMMENT",
                "comments": [{"body": body, "path": path, "line": line, "side": "RIGHT"}],
            },
        )
        thread_id = str(review.get("id"))
        messages = [
            self._element("thread_message", item, str(item.get("id"))).model_copy(
                update={"parent_external_id": thread_id}
            )
            for item in self._request(
                "GET", f"/repos/{repo.slug}/pulls/{number}/comments", params={"per_page": 100}
            )
            or []
            if str(item.get("pull_request_review_id")) == thread_id
        ]
        return ForgeThread(
            external_id=thread_id,
            body=str(review.get("body") or body),
            author=self._author(review),
            updated_at=parse_forge_timestamp(review.get("submitted_at")),
            messages=messages,
        )

    def reply_to_thread(
        self,
        repo: RepositoryRef,
        number: int,
        thread_external_id: str,
        body: str,
    ) -> ForgeElement:
        message = self._request(
            "GET",
            f"/repos/{repo.slug}/pulls/{number}/comments",
            params={"per_page": 100},
        )
        target = next(
            (
                item
                for item in message or []
                if str(item.get("pull_request_review_id")) == thread_external_id
            ),
            None,
        )
        if target is None:
            raise ForgeCapabilityError(
                "GitHub can only reply to a thread that already has an inline comment."
            )
        item = self._request(
            "POST",
            f"/repos/{repo.slug}/pulls/{number}/comments/{target.get('id')}/replies",
            json={"body": body},
        )
        return self._element("thread_message", item, str(item.get("id"))).model_copy(
            update={"parent_external_id": thread_external_id}
        )
