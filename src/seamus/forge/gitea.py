"""Gitea-backed forge implementation reusing the pooled REST client."""

from __future__ import annotations

from typing import Any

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
from seamus.persistence.client import GiteaAPIError, GiteaClient


class GiteaForge(Forge):
    """Forge implementation for Gitea instances.

    Pull request conversation maps onto Gitea's issue/comment and review/comment endpoints,
    because Gitea models pull requests as issues carrying an optional review discussion.
    """

    kind = ForgeKind.GITEA
    capabilities = ForgeCapabilities(
        comments=True,
        review_threads=True,
        thread_replies=True,
        create_pull_request=True,
    )

    def __init__(self, client: GiteaClient) -> None:
        self._client = client

    def _call(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except GiteaAPIError as exc:
            message = str(exc)
            if "status=401" in message or "status=403" in message:
                raise ForgeAuthError(message) from exc
            if "status=404" in message:
                raise ForgeNotFound(message) from exc
            raise ForgeError(message) from exc

    @staticmethod
    def _pull_request_ref(data: dict[str, Any]) -> ForgePullRequestRef:
        raw_head = data.get("head")
        raw_base = data.get("base")
        head: dict[str, Any] = raw_head if isinstance(raw_head, dict) else {}
        base: dict[str, Any] = raw_base if isinstance(raw_base, dict) else {}
        return ForgePullRequestRef(
            number=int(data.get("number") or 0),
            url=str(data.get("html_url") or ""),
            state=str(data.get("state") or "open"),
            head=str(head.get("label") or head.get("ref") or ""),
            base=str(base.get("label") or base.get("ref") or ""),
            updated_at=parse_forge_timestamp(data.get("updated_at")),
        )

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
            external_url=(str(item["html_url"]) if isinstance(item.get("html_url"), str) else None),
        )

    def get_pull_request(self, repo: RepositoryRef, number: int) -> ForgePullRequestRef:
        data = self._call(self._client.get_pull_request, repo.name, number, owner=repo.owner)
        return self._pull_request_ref(data)

    def create_pull_request(
        self,
        repo: RepositoryRef,
        *,
        title: str,
        head: str,
        base: str,
        body: str = "",
    ) -> ForgePullRequestRef:
        data = self._call(
            self._client.create_pull_request,
            repo.name,
            title=title,
            head=head,
            base=base,
            body=body,
            owner=repo.owner,
        )
        return self._pull_request_ref(data)

    def find_pull_request(
        self,
        repo: RepositoryRef,
        *,
        branch: str,
        head_owner: str | None = None,
    ) -> ForgePullRequestRef | None:
        items = self._call(self._client.list_pull_requests, repo.name, owner=repo.owner)
        for item in items:
            head = item.get("head") if isinstance(item.get("head"), dict) else {}
            if str(head.get("ref") or "") != branch:
                continue
            return self._pull_request_ref(item)
        return None

    def get_description(self, repo: RepositoryRef, number: int) -> ForgeElement:
        data = self._call(self._client.get_pull_request, repo.name, number, owner=repo.owner)
        return self._element("description", data, "description")

    def list_comments(self, repo: RepositoryRef, number: int) -> list[ForgeElement]:
        items = self._call(self._client.list_issue_comments, repo.name, number, owner=repo.owner)
        return [self._element("comment", item, str(item.get("id"))) for item in items]

    def create_comment(self, repo: RepositoryRef, number: int, body: str) -> ForgeElement:
        item = self._call(
            self._client.create_issue_comment, repo.name, number, body, owner=repo.owner
        )
        return self._element("comment", item, str(item.get("id")))

    def list_threads(self, repo: RepositoryRef, number: int) -> list[ForgeThread]:
        reviews = self._call(self._client.list_reviews, repo.name, number, owner=repo.owner)
        threads: list[ForgeThread] = []
        for review in reviews:
            review_id = review.get("id")
            if review_id is None:
                continue
            comments = self._call(
                self._client.list_review_comments,
                repo.name,
                number,
                int(review_id),
                owner=repo.owner,
            )
            thread_id = str(review_id)
            messages = [
                self._element("thread_message", item, str(item.get("id"))).model_copy(
                    update={"parent_external_id": thread_id}
                )
                for item in comments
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
                        str(review["html_url"]) if isinstance(review.get("html_url"), str) else None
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
                "Gitea review threads require both a file path and a line number."
            )
        review = self._call(
            self._client.create_review,
            repo.name,
            number,
            body=body,
            comments=[{"body": body, "path": path, "new_position": line}],
            owner=repo.owner,
        )
        review_id = review.get("id")
        if review_id is None:
            raise ForgeError("Gitea did not return a review id when starting a thread.")
        thread_id = str(review_id)
        comments = self._call(
            self._client.list_review_comments,
            repo.name,
            number,
            int(review_id),
            owner=repo.owner,
        )
        messages = [
            self._element("thread_message", item, str(item.get("id"))).model_copy(
                update={"parent_external_id": thread_id}
            )
            for item in comments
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
        item = self._call(
            self._client.reply_review_comment,
            repo.name,
            number,
            int(thread_external_id),
            body,
            owner=repo.owner,
        )
        return self._element("thread_message", item, str(item.get("id"))).model_copy(
            update={"parent_external_id": thread_external_id}
        )
