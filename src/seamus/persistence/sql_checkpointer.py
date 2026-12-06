"""Async SQL-backed LangGraph checkpointer with content-addressed blobs and LRU cache."""

from __future__ import annotations

import asyncio
import concurrent.futures
import hashlib
import logging
from collections import OrderedDict
from collections.abc import AsyncIterator, Iterator, Mapping, Sequence
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from langchain_core.runnables import RunnableConfig
from langgraph.checkpoint.base import (
    BaseCheckpointSaver,
    ChannelVersions,
    Checkpoint,
    CheckpointMetadata,
    CheckpointTuple,
)
from langgraph.checkpoint.memory import MemorySaver
from sqlalchemy import and_, delete, func, select, update

from seamus.domain.resolution import parse_uuid
from seamus.persistence.db.engine import DatabaseManager, get_db_manager
from seamus.persistence.db.repository import _dialect_upsert
from seamus.persistence.db.tables import (
    lg_blob_data_table,
    lg_checkpoint_blobs_table,
    lg_checkpoint_writes_table,
    lg_checkpoints_table,
)

logger = logging.getLogger(__name__)


def _thread_id_variants(thread_id: str | UUID) -> set[str]:
    """Return canonical string and hex key variants for a thread identifier."""
    keys = {str(thread_id)}
    parsed = thread_id if isinstance(thread_id, UUID) else parse_uuid(str(thread_id))
    if parsed is not None:
        keys.add(str(parsed))
        keys.add(parsed.hex)
    return keys


def _run_coro_sync(coro: Any) -> Any:
    """Execute an async coroutine safely from synchronous code even inside a running loop."""
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)

    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(asyncio.run, coro).result()


class AsyncSqlCheckpointSaver(BaseCheckpointSaver[str]):
    """Incremental async SQL checkpointer backed by a bounded LRU MemorySaver cache.

    - Writes only the newly created checkpoint, write, and blob rows per superstep (O(1)).
    - Deduplicates binary channel blobs into content-addressed ``lg_blob_data`` keyed by
      SHA-256 so Attempt forks and Session branches copy zero binary payload bytes.
    - Lazily hydrates threads on first access and evicts cold threads beyond
      ``max_cached_threads`` to keep steady-state RAM flat.
    """

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
        max_cached_threads: int = 8,
    ) -> None:
        super().__init__()
        self.db = db or get_db_manager()
        self._cache = MemorySaver(serde=self.serde)
        self.max_cached_threads = max(1, max_cached_threads)
        self._cached_threads: OrderedDict[str, None] = OrderedDict()

    @property
    def storage(self) -> Any:
        return self._cache.storage

    @property
    def writes(self) -> Any:
        return self._cache.writes

    @property
    def blobs(self) -> Any:
        return self._cache.blobs

    def get_delta_channel_history(self, *args: Any, **kwargs: Any) -> Any:
        if hasattr(self._cache, "get_delta_channel_history"):
            return self._cache.get_delta_channel_history(*args, **kwargs)
        return {}

    def _canonical_cache_key(self, thread_id: str | UUID) -> str:
        parsed = thread_id if isinstance(thread_id, UUID) else parse_uuid(str(thread_id))
        return parsed.hex if parsed is not None else str(thread_id)

    def _touch_cached_thread(self, thread_id: str | UUID) -> None:
        canon = self._canonical_cache_key(thread_id)
        self._cached_threads[canon] = None
        self._cached_threads.move_to_end(canon)
        while len(self._cached_threads) > self.max_cached_threads:
            oldest, _ = self._cached_threads.popitem(last=False)
            if oldest != canon:
                self.evict_thread_from_cache(oldest)

    def evict_thread_from_cache(self, thread_id: str | UUID) -> None:
        """Remove a thread's checkpoints, writes, and blobs from the in-memory LRU cache."""
        variants = _thread_id_variants(thread_id)
        canon = self._canonical_cache_key(thread_id)
        self._cached_threads.pop(canon, None)
        for k in variants:
            self._cache.storage.pop(k, None)
        for w_key in [k for k in self._cache.writes if k[0] in variants]:
            self._cache.writes.pop(w_key, None)
        for b_key in [k for k in self._cache.blobs if k[0] in variants]:
            self._cache.blobs.pop(b_key, None)

    def is_thread_cached(self, thread_id: str | UUID) -> bool:
        canon = self._canonical_cache_key(thread_id)
        if canon in self._cached_threads:
            return True
        variants = _thread_id_variants(thread_id)
        return any(
            bool(cps) for k in variants for cps in dict.get(self._cache.storage, k, {}).values()
        )

    async def load_thread_from_sql(self, thread_id: str | UUID) -> int:
        """Hydrate MemorySaver hot cache from SQL for a given thread_id."""
        t_keys = _thread_id_variants(thread_id)

        loaded = 0
        async with self.db.connection() as conn:
            cp_rows = await conn.execute(
                select(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id.in_(t_keys))
            )
            for row in cp_rows:
                r = row._mapping
                canon_tid = self._canonical_cache_key(r["thread_id"])
                self._cache.storage[canon_tid][r["checkpoint_ns"]][r["checkpoint_id"]] = (
                    (r["checkpoint_type"], bytes(r["checkpoint_blob"])),
                    (r["metadata_type"], bytes(r["metadata_blob"])),
                    r["parent_checkpoint_id"],
                )
                loaded += 1

            w_rows = await conn.execute(
                select(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id.in_(t_keys)
                )
            )
            for row in w_rows:
                r = row._mapping
                canon_tid = self._canonical_cache_key(r["thread_id"])
                w_key = (canon_tid, r["checkpoint_ns"], r["checkpoint_id"])
                self._cache.writes[w_key][(r["task_id"], int(r["idx"]))] = (
                    r["task_id"],
                    r["channel"],
                    (r["val_type"], bytes(r["val_blob"])),
                    r["task_path"],
                )

            b_join = lg_checkpoint_blobs_table.outerjoin(
                lg_blob_data_table,
                lg_checkpoint_blobs_table.c.blob_hash == lg_blob_data_table.c.blob_hash,
            )
            b_rows = await conn.execute(
                select(
                    lg_checkpoint_blobs_table.c.thread_id,
                    lg_checkpoint_blobs_table.c.checkpoint_ns,
                    lg_checkpoint_blobs_table.c.channel,
                    lg_checkpoint_blobs_table.c.version,
                    lg_checkpoint_blobs_table.c.blob_type,
                    lg_checkpoint_blobs_table.c.blob_hash,
                    lg_checkpoint_blobs_table.c.blob_data.label("inline_data"),
                    lg_blob_data_table.c.blob_data.label("dedup_data"),
                )
                .select_from(b_join)
                .where(lg_checkpoint_blobs_table.c.thread_id.in_(t_keys))
            )
            for row in b_rows:
                r = row._mapping
                raw_bytes = (
                    r["dedup_data"]
                    if r["blob_hash"] and r["dedup_data"] is not None
                    else r["inline_data"]
                )
                if raw_bytes is None:
                    continue
                canon_tid = self._canonical_cache_key(r["thread_id"])
                b_key = (canon_tid, r["checkpoint_ns"], r["channel"], r["version"])
                blob_entry = (r["blob_type"], bytes(raw_bytes))
                self._cache.blobs[b_key] = blob_entry
                if str(r["version"]).isdigit():
                    self._cache.blobs[
                        (canon_tid, r["checkpoint_ns"], r["channel"], int(r["version"]))
                    ] = blob_entry

        if loaded > 0:
            self._touch_cached_thread(thread_id)
        return loaded

    def load_thread_from_sql_sync(self, thread_id: str | UUID) -> int:
        """Synchronously hydrate MemorySaver hot cache from SQL for a given thread_id."""
        return int(_run_coro_sync(self.load_thread_from_sql(thread_id)))

    async def count_thread_checkpoints_sql(self, thread_id: str | UUID) -> int:
        """Return total checkpoint rows stored in SQL for ``thread_id``."""
        t_keys = _thread_id_variants(thread_id)
        async with self.db.connection() as conn:
            res = await conn.execute(
                select(func.count())
                .select_from(lg_checkpoints_table)
                .where(lg_checkpoints_table.c.thread_id.in_(t_keys))
            )
            return int(res.scalar_one())

    def count_thread_checkpoints_sql_sync(self, thread_id: str | UUID) -> int:
        return int(_run_coro_sync(self.count_thread_checkpoints_sql(thread_id)))

    def _resolve_cache_config(self, config: RunnableConfig) -> RunnableConfig:
        configurable = config.get("configurable")
        if not isinstance(configurable, Mapping) or not configurable.get("thread_id"):
            return config
        t_id = str(configurable["thread_id"])
        if t_id in self._cache.storage:
            return config
        canon = self._canonical_cache_key(t_id)
        if canon in self._cache.storage:
            return {**config, "configurable": {**configurable, "thread_id": canon}}
        parsed = parse_uuid(t_id)
        if parsed is not None and str(parsed) in self._cache.storage:
            return {**config, "configurable": {**configurable, "thread_id": str(parsed)}}
        return config

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        res = self._cache.get_tuple(self._resolve_cache_config(config))
        if res is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id:
                self._touch_cached_thread(t_id)
            return res
        t_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            self.load_thread_from_sql_sync(t_id)
            return self._cache.get_tuple(self._resolve_cache_config(config))
        return None

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        res = self._cache.get_tuple(self._resolve_cache_config(config))
        if res is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id:
                self._touch_cached_thread(t_id)
            return res
        t_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            await self.load_thread_from_sql(t_id)
            return self._cache.get_tuple(self._resolve_cache_config(config))
        return None

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        if config is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id and not self.is_thread_cached(t_id):
                self.load_thread_from_sql_sync(t_id)
            config = self._resolve_cache_config(config)
        return self._cache.list(config, filter=filter, before=before, limit=limit)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
        if config is not None:
            t_id = str((config.get("configurable") or {}).get("thread_id") or "")
            if t_id and not self.is_thread_cached(t_id):
                await self.load_thread_from_sql(t_id)
            config = self._resolve_cache_config(config)
        for item in self._cache.list(config, filter=filter, before=before, limit=limit):
            yield item

    def put(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        res = self._cache.put(config, checkpoint, metadata, new_versions)
        t_id = str((res.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            self._touch_cached_thread(t_id)
        _run_coro_sync(self._persist_put_sql(res, config, checkpoint, new_versions))
        return res

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        res = self._cache.put(config, checkpoint, metadata, new_versions)
        t_id = str((res.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            self._touch_cached_thread(t_id)
        await self._persist_put_sql(res, config, checkpoint, new_versions)
        return res

    async def _persist_put_sql(
        self,
        res_config: RunnableConfig,
        orig_config: RunnableConfig,
        checkpoint: Checkpoint,
        new_versions: ChannelVersions,
        *,
        git_commit_sha: str | None = None,
    ) -> None:
        cfg = res_config.get("configurable") or {}
        thread_id = str(cfg.get("thread_id") or "")
        checkpoint_ns = str(cfg.get("checkpoint_ns") or "")
        checkpoint_id = str(cfg.get("checkpoint_id") or checkpoint.get("id") or "")
        if not thread_id or not checkpoint_id:
            return

        stored = self._cache.storage.get(thread_id, {}).get(checkpoint_ns, {}).get(checkpoint_id)
        if stored is None:
            return
        cp_tb, meta_tb, parent_id = stored

        now = datetime.now(UTC)
        async with self.db.transaction() as conn:
            is_sqlite = conn.dialect.name == "sqlite"
            cp_stmt = _dialect_upsert(conn, lg_checkpoints_table).values(
                thread_id=thread_id,
                checkpoint_ns=checkpoint_ns,
                checkpoint_id=checkpoint_id,
                parent_checkpoint_id=parent_id,
                checkpoint_type=cp_tb[0],
                checkpoint_blob=cp_tb[1],
                metadata_type=meta_tb[0],
                metadata_blob=meta_tb[1],
                git_commit_sha=git_commit_sha,
                created_at=now,
            )
            cp_stmt = cp_stmt.on_conflict_do_update(
                index_elements=[
                    lg_checkpoints_table.c.thread_id,
                    lg_checkpoints_table.c.checkpoint_ns,
                    lg_checkpoints_table.c.checkpoint_id,
                ],
                set_={
                    "checkpoint_type": cp_stmt.excluded.checkpoint_type,
                    "checkpoint_blob": cp_stmt.excluded.checkpoint_blob,
                    "metadata_type": cp_stmt.excluded.metadata_type,
                    "metadata_blob": cp_stmt.excluded.metadata_blob,
                    "git_commit_sha": func.coalesce(
                        cp_stmt.excluded.git_commit_sha,
                        lg_checkpoints_table.c.git_commit_sha,
                    ),
                },
            )
            await conn.execute(cp_stmt)

            for ch, ver in new_versions.items():
                blob_val = self._cache.blobs.get(
                    (thread_id, checkpoint_ns, ch, ver)
                ) or self._cache.blobs.get((thread_id, checkpoint_ns, str(ch), str(ver)))
                if blob_val is None:
                    continue
                blob_type, blob_bytes = blob_val[0], bytes(blob_val[1])
                blob_hash = hashlib.sha256(blob_bytes).hexdigest()

                data_stmt = _dialect_upsert(conn, lg_blob_data_table).values(
                    blob_hash=blob_hash,
                    blob_type=blob_type,
                    blob_data=blob_bytes,
                )
                data_stmt = data_stmt.on_conflict_do_nothing(
                    index_elements=[lg_blob_data_table.c.blob_hash]
                )
                await conn.execute(data_stmt)

                b_stmt = _dialect_upsert(conn, lg_checkpoint_blobs_table).values(
                    thread_id=thread_id,
                    checkpoint_ns=checkpoint_ns,
                    channel=str(ch),
                    version=str(ver),
                    blob_type=blob_type,
                    blob_hash=blob_hash,
                    blob_data=b"" if is_sqlite else None,
                )
                b_stmt = b_stmt.on_conflict_do_nothing()
                await conn.execute(b_stmt)

    async def update_checkpoint_git_sha(
        self,
        thread_id: str | UUID,
        checkpoint_id: str,
        git_commit_sha: str,
    ) -> None:
        """Attach a workspace ``git_commit_sha`` to an existing checkpoint row."""
        t_keys = _thread_id_variants(thread_id)
        async with self.db.transaction() as conn:
            await conn.execute(
                update(lg_checkpoints_table)
                .where(
                    and_(
                        lg_checkpoints_table.c.thread_id.in_(t_keys),
                        lg_checkpoints_table.c.checkpoint_id == checkpoint_id,
                    )
                )
                .values(git_commit_sha=git_commit_sha)
            )

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._cache.put_writes(config, writes, task_id, task_path=task_path)
        _run_coro_sync(self._persist_writes_sql(config, task_id))

    async def aput_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._cache.put_writes(config, writes, task_id, task_path=task_path)
        await self._persist_writes_sql(config, task_id)

    async def _persist_writes_sql(self, config: RunnableConfig, task_id: str) -> None:
        cfg = config.get("configurable") or {}
        thread_id = str(cfg.get("thread_id") or "")
        checkpoint_ns = str(cfg.get("checkpoint_ns") or "")
        checkpoint_id = str(cfg.get("checkpoint_id") or "")
        if not thread_id or not checkpoint_id:
            return

        w_dict = self._cache.writes.get((thread_id, checkpoint_ns, checkpoint_id), {})
        rows = [
            {
                "thread_id": thread_id,
                "checkpoint_ns": checkpoint_ns,
                "checkpoint_id": checkpoint_id,
                "task_id": tid,
                "idx": int(idx),
                "channel": ch,
                "val_type": val_tb[0],
                "val_blob": val_tb[1],
                "task_path": path,
            }
            for (tid, idx), (_t, ch, val_tb, path) in list(w_dict.items())
            if tid == task_id
        ]
        if not rows:
            return

        async with self.db.transaction() as conn:
            for row in rows:
                stmt = _dialect_upsert(conn, lg_checkpoint_writes_table).values(**row)
                stmt = stmt.on_conflict_do_nothing()
                await conn.execute(stmt)

    async def delete_thread_sql(self, thread_id: str | UUID) -> None:
        """Delete all SQL checkpoint state for a thread and sweep unreferenced blobs."""
        t_keys = _thread_id_variants(thread_id)
        async with self.db.transaction() as conn:
            await conn.execute(
                delete(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id.in_(t_keys))
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id.in_(t_keys)
                )
            )
            await conn.execute(
                delete(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id.in_(t_keys)
                )
            )
            referenced = select(lg_checkpoint_blobs_table.c.blob_hash).where(
                lg_checkpoint_blobs_table.c.blob_hash.is_not(None)
            )
            await conn.execute(
                delete(lg_blob_data_table).where(lg_blob_data_table.c.blob_hash.notin_(referenced))
            )

    async def copy_and_rewind_thread_sql(
        self,
        source_thread_id: str | UUID,
        target_thread_id: str | UUID,
        *,
        keep_checkpoint_ids: set[str] | None = None,
        head_checkpoint_id: str | None = None,
    ) -> None:
        """Copy ancestor checkpoints & zero-copy ``blob_hash`` refs from source to target in SQL.

        When ``keep_checkpoint_ids`` is provided, only checkpoints in that set and writes for
        strict ancestors (excluding ``head_checkpoint_id``) are copied. Binary payloads in
        ``lg_blob_data`` are never duplicated.
        """
        src_keys = _thread_id_variants(source_thread_id)
        tgt_keys = _thread_id_variants(target_thread_id)
        tgt_parsed = (
            target_thread_id
            if isinstance(target_thread_id, UUID)
            else parse_uuid(str(target_thread_id))
        )
        canonical_tgt = tgt_parsed.hex if tgt_parsed is not None else str(target_thread_id)
        now = datetime.now(UTC)

        async with self.db.transaction() as conn:
            is_sqlite = conn.dialect.name == "sqlite"
            await conn.execute(
                delete(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id.in_(tgt_keys))
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id.in_(tgt_keys)
                )
            )
            await conn.execute(
                delete(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id.in_(tgt_keys)
                )
            )

            if keep_checkpoint_ids is not None and not keep_checkpoint_ids:
                return

            cp_query = select(lg_checkpoints_table).where(
                lg_checkpoints_table.c.thread_id.in_(src_keys)
            )
            if keep_checkpoint_ids is not None:
                cp_query = cp_query.where(
                    and_(
                        lg_checkpoints_table.c.checkpoint_ns == "",
                        lg_checkpoints_table.c.checkpoint_id.in_(keep_checkpoint_ids),
                    )
                )
            cp_rows = (await conn.execute(cp_query)).all()
            seen_cp: set[tuple[str, str]] = set()
            cp_values: list[dict[str, Any]] = []
            for r in cp_rows:
                m = r._mapping
                key = (m["checkpoint_ns"], m["checkpoint_id"])
                if key in seen_cp:
                    continue
                seen_cp.add(key)
                cp_values.append(
                    {
                        "thread_id": canonical_tgt,
                        "checkpoint_ns": m["checkpoint_ns"],
                        "checkpoint_id": m["checkpoint_id"],
                        "parent_checkpoint_id": m["parent_checkpoint_id"],
                        "checkpoint_type": m["checkpoint_type"],
                        "checkpoint_blob": m["checkpoint_blob"],
                        "metadata_type": m["metadata_type"],
                        "metadata_blob": m["metadata_blob"],
                        "git_commit_sha": m["git_commit_sha"],
                        "created_at": now,
                    }
                )
            if cp_values:
                await conn.execute(lg_checkpoints_table.insert(), cp_values)

            w_query = select(lg_checkpoint_writes_table).where(
                lg_checkpoint_writes_table.c.thread_id.in_(src_keys)
            )
            if keep_checkpoint_ids is not None:
                strict_ancestors = (
                    keep_checkpoint_ids - {head_checkpoint_id}
                    if head_checkpoint_id
                    else keep_checkpoint_ids
                )
                if strict_ancestors:
                    w_query = w_query.where(
                        and_(
                            lg_checkpoint_writes_table.c.checkpoint_ns == "",
                            lg_checkpoint_writes_table.c.checkpoint_id.in_(strict_ancestors),
                        )
                    )
                else:
                    w_query = None  # type: ignore[assignment]
            if w_query is not None:
                w_rows = (await conn.execute(w_query)).all()
                seen_w: set[tuple[str, str, str, int]] = set()
                w_values: list[dict[str, Any]] = []
                for r in w_rows:
                    m = r._mapping
                    wkey = (m["checkpoint_ns"], m["checkpoint_id"], m["task_id"], int(m["idx"]))
                    if wkey in seen_w:
                        continue
                    seen_w.add(wkey)
                    w_values.append(
                        {
                            "thread_id": canonical_tgt,
                            "checkpoint_ns": m["checkpoint_ns"],
                            "checkpoint_id": m["checkpoint_id"],
                            "task_id": m["task_id"],
                            "idx": m["idx"],
                            "channel": m["channel"],
                            "val_type": m["val_type"],
                            "val_blob": m["val_blob"],
                            "task_path": m["task_path"],
                        }
                    )
                if w_values:
                    await conn.execute(lg_checkpoint_writes_table.insert(), w_values)

            b_rows = (
                await conn.execute(
                    select(lg_checkpoint_blobs_table).where(
                        lg_checkpoint_blobs_table.c.thread_id.in_(src_keys)
                    )
                )
            ).all()
            seen_b: set[tuple[str, str, str]] = set()
            b_values: list[dict[str, Any]] = []
            for r in b_rows:
                m = r._mapping
                bkey = (m["checkpoint_ns"], m["channel"], m["version"])
                if bkey in seen_b:
                    continue
                seen_b.add(bkey)
                b_hash = m.get("blob_hash")
                if not b_hash and m.get("blob_data") is not None:
                    raw = bytes(m["blob_data"])
                    b_hash = hashlib.sha256(raw).hexdigest()
                    data_stmt = _dialect_upsert(conn, lg_blob_data_table).values(
                        blob_hash=b_hash,
                        blob_type=m["blob_type"],
                        blob_data=raw,
                    )
                    await conn.execute(
                        data_stmt.on_conflict_do_nothing(
                            index_elements=[lg_blob_data_table.c.blob_hash]
                        )
                    )
                b_values.append(
                    {
                        "thread_id": canonical_tgt,
                        "checkpoint_ns": m["checkpoint_ns"],
                        "channel": m["channel"],
                        "version": m["version"],
                        "blob_type": m["blob_type"],
                        "blob_hash": b_hash,
                        "blob_data": b"" if is_sqlite else None,
                    }
                )
            if b_values:
                await conn.execute(lg_checkpoint_blobs_table.insert(), b_values)

    async def copy_thread_sql(self, source_thread_id: str, target_thread_id: str) -> None:
        """Copy all checkpoints, writes, and content-addressed blob refs from source to target."""
        await self.copy_and_rewind_thread_sql(source_thread_id, target_thread_id)

    def copy_and_rewind_thread_sql_sync(
        self,
        source_thread_id: str | UUID,
        target_thread_id: str | UUID,
        *,
        keep_checkpoint_ids: set[str] | None = None,
        head_checkpoint_id: str | None = None,
    ) -> None:
        _run_coro_sync(
            self.copy_and_rewind_thread_sql(
                source_thread_id,
                target_thread_id,
                keep_checkpoint_ids=keep_checkpoint_ids,
                head_checkpoint_id=head_checkpoint_id,
            )
        )

    async def prune_checkpoints_sql(
        self,
        thread_id: str | UUID,
        keep_checkpoint_ids: set[str],
        *,
        head_checkpoint_id: str | None = None,
    ) -> None:
        """Delete checkpoints and writes outside keep_checkpoint_ids (used by branch rewind)."""
        t_keys = _thread_id_variants(thread_id)
        async with self.db.transaction() as conn:
            if not keep_checkpoint_ids:
                await conn.execute(
                    delete(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id.in_(t_keys))
                )
                await conn.execute(
                    delete(lg_checkpoint_writes_table).where(
                        lg_checkpoint_writes_table.c.thread_id.in_(t_keys)
                    )
                )
                await conn.execute(
                    delete(lg_checkpoint_blobs_table).where(
                        lg_checkpoint_blobs_table.c.thread_id.in_(t_keys)
                    )
                )
                return
            await conn.execute(
                delete(lg_checkpoints_table).where(
                    and_(
                        lg_checkpoints_table.c.thread_id.in_(t_keys),
                        (lg_checkpoints_table.c.checkpoint_ns != "")
                        | lg_checkpoints_table.c.checkpoint_id.notin_(keep_checkpoint_ids),
                    )
                )
            )
            strict_ancestors = (
                keep_checkpoint_ids - {head_checkpoint_id}
                if head_checkpoint_id
                else keep_checkpoint_ids
            )
            if strict_ancestors:
                await conn.execute(
                    delete(lg_checkpoint_writes_table).where(
                        and_(
                            lg_checkpoint_writes_table.c.thread_id.in_(t_keys),
                            (lg_checkpoint_writes_table.c.checkpoint_ns != "")
                            | lg_checkpoint_writes_table.c.checkpoint_id.notin_(strict_ancestors),
                        )
                    )
                )
            else:
                await conn.execute(
                    delete(lg_checkpoint_writes_table).where(
                        lg_checkpoint_writes_table.c.thread_id.in_(t_keys)
                    )
                )

    def prune_checkpoints_sql_sync(
        self,
        thread_id: str | UUID,
        keep_checkpoint_ids: set[str],
        *,
        head_checkpoint_id: str | None = None,
    ) -> None:
        _run_coro_sync(
            self.prune_checkpoints_sql(
                thread_id,
                keep_checkpoint_ids,
                head_checkpoint_id=head_checkpoint_id,
            )
        )
