"""Async transactional outbox worker and Git-to-SQL reconciler."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import subprocess
import tempfile
from collections.abc import Awaitable, Callable
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import UUID

if TYPE_CHECKING:
    from sqlalchemy.ext.asyncio import AsyncConnection

from seamus.persistence.config import DatabaseSettings, get_database_settings
from seamus.persistence.db.repository import SqlPersistenceRepository
from seamus.persistence.git_lock import clean_stale_locks, get_repo_lock

logger = logging.getLogger(__name__)


class OutboxOpType(StrEnum):
    """Supported transactional outbox operations targeting Git / Gitea."""

    COMMIT_CONFIG = "COMMIT_CONFIG"
    COMMIT_AGENT_CONFIG = "COMMIT_AGENT_CONFIG"
    COMMIT_SESSION_CONFIG = "COMMIT_SESSION_CONFIG"
    COMMIT_STATE_SNAPSHOT = "COMMIT_STATE_SNAPSHOT"
    PUSH_BRANCH = "PUSH_BRANCH"
    PUSH_REF = "PUSH_REF"
    OPEN_SYNC_PR = "OPEN_SYNC_PR"
    MERGE_SYNC_PR = "MERGE_SYNC_PR"
    CLOSE_SYNC_PR = "CLOSE_SYNC_PR"
    DELETE_AGENT_GITEA = "DELETE_AGENT_GITEA"
    DELETE_SESSION_GITEA = "DELETE_SESSION_GITEA"
    ARCHIVE_AGENT_GITEA = "ARCHIVE_AGENT_GITEA"
    ARCHIVE_SESSION_GITEA = "ARCHIVE_SESSION_GITEA"


def create_delta_bundle(
    repo_dir: Path,
    remote_head_sha: str | None,
    *,
    max_bytes: int = 50 * 1024 * 1024,
) -> bytes | None:
    """Create a compact git bundle of unpushed commits for SQL WAL recovery."""
    if not (repo_dir / ".git").exists():
        return None
    rev_spec = f"{remote_head_sha}..HEAD" if remote_head_sha else "HEAD"
    try:
        count_res = subprocess.run(
            ["git", "rev-list", "--count", rev_spec],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            check=False,
        )
        if count_res.returncode != 0 or int(count_res.stdout.strip() or "0") == 0:
            return None

        with tempfile.NamedTemporaryFile(suffix=".bundle", delete=True) as tmp:
            tmp_path = Path(tmp.name)
            res = subprocess.run(
                ["git", "bundle", "create", str(tmp_path), rev_spec],
                cwd=repo_dir,
                capture_output=True,
                text=True,
                check=False,
            )
            if res.returncode != 0 or not tmp_path.exists():
                return None
            if tmp_path.stat().st_size > max_bytes:
                logger.warning(
                    "Skipping unpushed_bundle WAL for %s (size %d > %d)",
                    repo_dir,
                    tmp_path.stat().st_size,
                    max_bytes,
                )
                return None
            return tmp_path.read_bytes()
    except Exception:
        logger.debug("Failed creating delta bundle for %s", repo_dir, exc_info=True)
        return None


def apply_bundle_if_needed(repo_dir: Path, bundle_bytes: bytes) -> bool:
    """Restore unpushed commits from a SQL WAL bundle into a local repo."""
    if not (repo_dir / ".git").exists() or not bundle_bytes:
        return False
    try:
        with get_repo_lock(repo_dir):
            clean_stale_locks(repo_dir)
            with tempfile.NamedTemporaryFile(suffix=".bundle", delete=True) as tmp:
                tmp_path = Path(tmp.name)
                tmp_path.write_bytes(bundle_bytes)
                res = subprocess.run(
                    ["git", "pull", "--rebase", str(tmp_path), "HEAD"],
                    cwd=repo_dir,
                    capture_output=True,
                    text=True,
                    check=False,
                )
                return res.returncode == 0
    except Exception:
        logger.exception("Failed applying WAL bundle to %s", repo_dir)
        return False


def find_commit_by_op_key(repo_dir: Path, idempotency_key: str) -> str | None:
    """Return existing commit SHA if Seamus-Op trailer was already committed locally."""
    if not (repo_dir / ".git").exists():
        return None
    res = subprocess.run(
        ["git", "log", "-n", "25", "--grep", f"Seamus-Op: {idempotency_key}", "--format=%H"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    if res.returncode == 0 and res.stdout.strip():
        return res.stdout.strip().splitlines()[0].strip()
    return None


def get_local_head_sha(repo_dir: Path) -> str | None:
    """Return current HEAD commit SHA of a local git repository."""
    if not (repo_dir / ".git").exists():
        return None
    res = subprocess.run(
        ["git", "rev-parse", "HEAD"],
        cwd=repo_dir,
        capture_output=True,
        text=True,
        check=False,
    )
    return res.stdout.strip() if res.returncode == 0 and res.stdout.strip() else None


class GitOutboxWorker:
    """Background asyncio worker draining git_outbox per repo with coalescing."""

    def __init__(
        self,
        repo: SqlPersistenceRepository,
        executor: Callable[[dict[str, Any]], Awaitable[str | None]],
        settings: DatabaseSettings | None = None,
    ) -> None:
        self.repo = repo
        self.executor = executor
        self.settings = settings or get_database_settings()
        self._repo_locks: dict[str, asyncio.Lock] = {}
        self._task: asyncio.Task[None] | None = None
        self._wake_event = asyncio.Event()
        self._stopped = False

    def _get_lock(self, repo_key: str) -> asyncio.Lock:
        lock = self._repo_locks.get(repo_key)
        if lock is None:
            lock = asyncio.Lock()
            self._repo_locks[repo_key] = lock
        return lock

    def notify(self) -> None:
        """Wake the worker immediately after enqueuing a job."""
        self._wake_event.set()

    async def start(self) -> None:
        """Reset crashed IN_PROGRESS jobs and start the background loop."""
        self._stopped = False
        await self.repo.reset_stale_in_progress_jobs()
        if self._task is None or self._task.done():
            self._task = asyncio.create_task(self._run_loop())

    async def stop(self) -> None:
        """Stop the background worker cleanly."""
        self._stopped = True
        self._wake_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task
        self._task = None

    async def _run_loop(self) -> None:
        interval = max(0.05, self.settings.outbox_poll_interval_ms / 1000.0)
        while not self._stopped:
            try:
                processed = await self.drain_once()
                if processed > 0:
                    continue
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception("GitOutboxWorker iteration failed")

            self._wake_event.clear()
            with contextlib.suppress(TimeoutError):
                await asyncio.wait_for(self._wake_event.wait(), timeout=interval)

    async def drain_once(self, limit: int = 50) -> int:
        """Claim and execute due outbox jobs, serializing per repo_key."""
        jobs = await self.repo.fetch_due_outbox_jobs(limit=limit)
        if not jobs:
            return 0

        by_repo: dict[str, list[dict[str, Any]]] = {}
        for job in jobs:
            by_repo.setdefault(str(job["repo_key"]), []).append(job)

        async def _process_repo(repo_key: str, repo_jobs: list[dict[str, Any]]) -> int:
            count = 0
            async with self._get_lock(repo_key):
                for idx, job in enumerate(repo_jobs):
                    job_id = int(job["id"])
                    # Coalesce consecutive PUSH_BRANCH jobs for the same repo.
                    if job["op_type"] == OutboxOpType.PUSH_BRANCH and any(
                        later["op_type"] == OutboxOpType.PUSH_BRANCH
                        for later in repo_jobs[idx + 1 :]
                    ):
                        if await self.repo.mark_outbox_in_progress(job_id):
                            await self.repo.mark_outbox_completed(job_id)
                            count += 1
                        continue

                    if not await self.repo.mark_outbox_in_progress(job_id):
                        continue
                    try:
                        sha = await self.executor(job)
                        clear_bundle = job["op_type"] == OutboxOpType.PUSH_BRANCH
                        await self.repo.mark_outbox_completed(
                            job_id,
                            resulting_sha=sha,
                            clear_bundle=clear_bundle,
                        )
                        if clear_bundle:
                            await self.repo.clear_bundles_for_repo(repo_key)
                        count += 1
                    except Exception as exc:
                        logger.warning(
                            "Outbox job %s (%s for %s) failed; scheduling retry: %s",
                            job_id,
                            job["op_type"],
                            repo_key,
                            exc,
                        )
                        await self.repo.mark_outbox_retry(
                            job_id,
                            attempts=int(job.get("attempts") or 0),
                            error_message=str(exc),
                        )
                        break
            return count

        counts = await asyncio.gather(*(_process_repo(k, v) for k, v in by_repo.items()))
        return sum(counts)

    async def flush_session(self, session_id: UUID, *, timeout_s: float = 30.0) -> None:
        """Wait until all git_outbox jobs for session_id are drained and SQL/Git are aligned."""
        if not await self.repo.has_pending_for_session(session_id):
            return

        await self.repo.make_session_outbox_due_now(session_id)
        self.notify()

        loop = asyncio.get_running_loop()
        deadline = loop.time() + max(0.1, timeout_s)
        while await self.repo.has_pending_for_session(session_id):
            if loop.time() >= deadline:
                msg = (
                    f"Timed out waiting for git_outbox to drain for session {session_id} "
                    f"after {timeout_s}s"
                )
                raise TimeoutError(msg)
            await self.repo.make_session_outbox_due_now(session_id)
            await self.drain_once()
            if await self.repo.has_pending_for_session(session_id):
                await asyncio.sleep(0.05)


class GitReconciler:
    """Detects external commits in Gitea and reconciles them into local Git & SQL."""

    def __init__(self, repo: SqlPersistenceRepository) -> None:
        self.repo = repo

    @staticmethod
    def _ls_remote_main(repo_dir: Path) -> str | None:
        if not (repo_dir / ".git").exists():
            return None
        res = subprocess.run(
            ["git", "ls-remote", "origin", "refs/heads/main"],
            cwd=repo_dir,
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if res.returncode != 0 or not res.stdout.strip():
            return None
        return res.stdout.strip().split()[0]

    async def reconcile_session_if_diverged(
        self,
        *,
        session_id: UUID,
        repo_dir: Path,
        on_external_config: Callable[[dict[str, Any]], Awaitable[None]] | None = None,
    ) -> bool:
        """Check if Gitea has commits unseen by SQL; pull and reconcile if so."""
        repo_key = f"session:{session_id}"
        sync_state = await self.repo.get_sync_state(repo_key)
        known_remote = sync_state.get("remote_head_sha") if sync_state else None

        remote_sha = await asyncio.to_thread(self._ls_remote_main, repo_dir)
        if not remote_sha or remote_sha == known_remote:
            return False

        def _pull_and_inspect() -> tuple[str | None, list[str]]:
            with get_repo_lock(repo_dir):
                clean_stale_locks(repo_dir)
                old_head = get_local_head_sha(repo_dir)
                subprocess.run(
                    ["git", "pull", "--rebase", "--autostash", "origin", "main"],
                    cwd=repo_dir,
                    capture_output=True,
                    text=True,
                    check=True,
                )
                new_head = get_local_head_sha(repo_dir)
                changed: list[str] = []
                if old_head and new_head and old_head != new_head:
                    diff_res = subprocess.run(
                        ["git", "diff", "--name-only", f"{old_head}..{new_head}"],
                        cwd=repo_dir,
                        capture_output=True,
                        text=True,
                        check=False,
                    )
                    changed = [
                        line.strip() for line in diff_res.stdout.splitlines() if line.strip()
                    ]
                return new_head, changed

        try:
            new_head, changed_files = await asyncio.to_thread(_pull_and_inspect)
        except Exception:
            logger.warning("GitReconciler failed pulling %s", repo_dir, exc_info=True)
            return False

        async with self.repo.db.transaction() as conn:
            await self.repo.upsert_sync_state(
                conn,
                repo_key=repo_key,
                repo_path=str(repo_dir),
                local_head_sha=new_head,
                remote_head_sha=remote_sha,
            )

        if "agent/config/config.json" in changed_files and on_external_config is not None:
            has_pending_cfg = await self.repo.has_pending_op(repo_key, OutboxOpType.COMMIT_CONFIG)
            if not has_pending_cfg:
                cfg_path = repo_dir / "agent" / "config" / "config.json"
                if cfg_path.exists():
                    import json

                    with contextlib.suppress(Exception):
                        payload = json.loads(cfg_path.read_text(encoding="utf-8"))
                        if isinstance(payload, dict):
                            await on_external_config(payload)
        return True


async def default_outbox_executor(job: dict[str, Any]) -> str | None:
    """Execute a git_outbox job against GitWorkspaceManager and update git_sync_state."""
    from seamus.persistence.workspace import get_workspace_manager

    ws_mgr = get_workspace_manager()
    if not ws_mgr.settings.enabled:
        return None

    op_type = str(job["op_type"])
    repo_key = str(job["repo_key"])
    payload: dict[str, Any] = dict(job.get("payload_json") or {})
    idempotency_key = str(job["idempotency_key"])
    repo = SqlPersistenceRepository()

    def _run_sync() -> tuple[str | None, str | None]:
        agent_id_raw = payload.get("agent_id")
        session_id_raw = payload.get("session_id")
        thread_id_raw = payload.get("thread_id")
        agent_id = UUID(agent_id_raw) if agent_id_raw else None
        session_id = UUID(session_id_raw) if session_id_raw else None
        thread_id = UUID(thread_id_raw) if thread_id_raw else None

        if op_type == OutboxOpType.COMMIT_AGENT_CONFIG and agent_id:
            from seamus.harness.store import get_harness_store

            agent = get_harness_store()._agents.get(agent_id)
            if agent is not None:
                ws_mgr.commit_agent_config(agent)
                agent_dir = ws_mgr.get_agent_workspace_path(agent_id)
                local_sha = get_local_head_sha(agent_dir)
                return local_sha, local_sha
            return None, None

        if op_type == OutboxOpType.COMMIT_SESSION_CONFIG and agent_id and session_id:
            from seamus.harness.store import get_harness_store

            agent = get_harness_store()._agents.get(agent_id)
            session = agent.sessions.get(session_id) if agent is not None else None
            if session is not None:
                ws_mgr.commit_session_config(session)
                session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
                local_sha = get_local_head_sha(session_dir)
                return local_sha, local_sha
            return None, None

        if op_type == OutboxOpType.CLOSE_SYNC_PR and agent_id and session_id:
            from seamus.harness.store import get_harness_store

            agent = get_harness_store()._agents.get(agent_id)
            session = agent.sessions.get(session_id) if agent is not None else None
            if agent is not None and session is not None:
                ws_mgr.close_sync_pr(session, agent)
            return None, None

        if op_type == OutboxOpType.OPEN_SYNC_PR and agent_id and session_id:
            from seamus.harness.store import get_harness_store

            agent = get_harness_store()._agents.get(agent_id)
            session = agent.sessions.get(session_id) if agent is not None else None
            if agent is not None and session is not None:
                session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
                if (session_dir / ".git").exists():
                    with get_repo_lock(session_dir):
                        ws_mgr._push_branch_best_effort(session_dir, "main", set_upstream=True)
                pr = ws_mgr.open_sync_pr(session, agent)
                if pr is None:
                    raise RuntimeError(f"Failed to open Sync PR for session {session_id}")
            return None, None

        if op_type == OutboxOpType.COMMIT_STATE_SNAPSHOT and agent_id and session_id and thread_id:
            session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
            existing_sha = find_commit_by_op_key(session_dir, idempotency_key)
            if existing_sha:
                return existing_sha, None
            ws_mgr.commit_checkpoint_changes(agent_id, session_id, thread_id)
            local_sha = get_local_head_sha(session_dir)
            return local_sha, local_sha

        if op_type == OutboxOpType.PUSH_BRANCH and agent_id and session_id:
            session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
            if (session_dir / ".git").exists():
                with get_repo_lock(session_dir):
                    ws_mgr._push_branch_best_effort(session_dir, "main")
                local_sha = get_local_head_sha(session_dir)
                return local_sha, local_sha
            return None, None

        if op_type == OutboxOpType.PUSH_REF and agent_id and session_id:
            ref_name = str(payload.get("ref_name") or "").strip()
            session_dir = ws_mgr.get_session_workspace_path(agent_id, session_id)
            if ref_name and (session_dir / ".git").exists():
                with get_repo_lock(session_dir):
                    ws_mgr._push_branch_best_effort(session_dir, f"{ref_name}:{ref_name}")
            return None, None

        if op_type == OutboxOpType.ARCHIVE_AGENT_GITEA and agent_id:
            import shutil

            org_name = ws_mgr.get_agent_org_name(agent_id)
            archived_org_name = f"archived-{org_name}"
            client = ws_mgr.client
            if ws_mgr.settings.enabled:
                if not client.is_healthy():
                    raise RuntimeError(f"Gitea unavailable while archiving org {org_name}")
                client.rename_org(org_name, archived_org_name)
            agent_dir = ws_mgr.workspace_root / str(agent_id)
            if agent_dir.exists():
                shutil.rmtree(agent_dir, ignore_errors=True)
            return None, None

        if op_type == OutboxOpType.ARCHIVE_SESSION_GITEA and agent_id and session_id:
            import shutil

            org_name = ws_mgr.get_agent_org_name(agent_id)
            session_repo = ws_mgr.get_session_repo_name(session_id)
            session_hash = session_id.hex[:8]
            client = ws_mgr.client
            if ws_mgr.settings.enabled:
                if not client.is_healthy():
                    raise RuntimeError(
                        f"Gitea unavailable while archiving session {org_name}/{session_repo}"
                    )
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name.startswith("project-") and r_name.endswith(f"-{session_hash}"):
                        client.archive_repo(r_name, owner=org_name)
                client.archive_repo(session_repo, owner=org_name)
            ws_path = ws_mgr.get_session_workspace_path(agent_id, session_id)
            if ws_path.exists():
                shutil.rmtree(ws_path, ignore_errors=True)
            return None, None

        if op_type == OutboxOpType.DELETE_AGENT_GITEA and agent_id:
            import shutil

            org_name = ws_mgr.get_agent_org_name(agent_id)
            client = ws_mgr.client
            if ws_mgr.settings.enabled:
                if not client.is_healthy():
                    raise RuntimeError(f"Gitea unavailable while deleting org {org_name}")
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name:
                        client.delete_repo(r_name, owner=org_name)
                client.delete_org(org_name)
            agent_dir = ws_mgr.workspace_root / str(agent_id)
            if agent_dir.exists():
                shutil.rmtree(agent_dir, ignore_errors=True)
            return None, None

        if op_type == OutboxOpType.DELETE_SESSION_GITEA and agent_id and session_id:
            import shutil

            org_name = ws_mgr.get_agent_org_name(agent_id)
            session_repo = ws_mgr.get_session_repo_name(session_id)
            session_hash = session_id.hex[:8]
            client = ws_mgr.client
            if ws_mgr.settings.enabled:
                if not client.is_healthy():
                    raise RuntimeError(
                        f"Gitea unavailable while deleting session {org_name}/{session_repo}"
                    )
                repos = client.list_org_repos(org_name)
                for r in repos:
                    r_name = r.get("name", "")
                    if r_name.startswith("project-") and r_name.endswith(f"-{session_hash}"):
                        client.delete_repo(r_name, owner=org_name)
                client.delete_repo(session_repo, owner=org_name)
            ws_path = ws_mgr.get_session_workspace_path(agent_id, session_id)
            if ws_path.exists():
                shutil.rmtree(ws_path, ignore_errors=True)
            return None, None

        return None, None

    local_sha, remote_sha = await asyncio.to_thread(_run_sync)
    if local_sha or remote_sha:
        repo_path = str(payload.get("repo_path") or "")
        async with repo.db.transaction() as conn:
            await repo.upsert_sync_state(
                conn,
                repo_key=repo_key,
                repo_path=repo_path,
                local_head_sha=local_sha,
                remote_head_sha=remote_sha,
                dirty_local=False if remote_sha else None,
            )
    return local_sha or remote_sha


_GLOBAL_OUTBOX_WORKER: GitOutboxWorker | None = None


def get_outbox_worker() -> GitOutboxWorker:
    """Return the global singleton GitOutboxWorker."""
    global _GLOBAL_OUTBOX_WORKER
    if _GLOBAL_OUTBOX_WORKER is None:
        _GLOBAL_OUTBOX_WORKER = GitOutboxWorker(
            repo=SqlPersistenceRepository(),
            executor=default_outbox_executor,
        )
    return _GLOBAL_OUTBOX_WORKER


def reset_outbox_worker(worker: GitOutboxWorker | None = None) -> None:
    """Reset or override the global GitOutboxWorker singleton."""
    global _GLOBAL_OUTBOX_WORKER
    _GLOBAL_OUTBOX_WORKER = worker


async def enqueue_session_branch_push(
    repo: SqlPersistenceRepository,
    *,
    agent_id: UUID,
    session_id: UUID,
    session_dir: Path,
    commit_sha: str,
    conn: AsyncConnection | None = None,
) -> None:
    """Enqueue a non-blocking PUSH_BRANCH outbox job for a local commit."""
    payload = {
        "agent_id": str(agent_id),
        "session_id": str(session_id),
        "repo_path": str(session_dir),
    }
    repo_key = f"session:{session_id}"
    idempotency_key = f"push:{session_id}:{commit_sha}"
    if conn is not None:
        await repo.enqueue_outbox_job(
            conn,
            repo_key=repo_key,
            session_id=session_id,
            op_type=OutboxOpType.PUSH_BRANCH,
            idempotency_key=idempotency_key,
            payload_json=payload,
        )
        return

    async with repo.db.transaction() as tx_conn:
        await repo.enqueue_outbox_job(
            tx_conn,
            repo_key=repo_key,
            session_id=session_id,
            op_type=OutboxOpType.PUSH_BRANCH,
            idempotency_key=idempotency_key,
            payload_json=payload,
        )
