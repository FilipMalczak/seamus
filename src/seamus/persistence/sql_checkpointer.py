"""Async SQL-backed LangGraph checkpointer with hot MemorySaver cache."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator, Iterator, Sequence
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
from sqlalchemy import and_, delete, select

from seamus.persistence.db.engine import DatabaseManager, get_db_manager
from seamus.persistence.db.repository import _dialect_upsert
from seamus.persistence.db.tables import (
    lg_checkpoint_blobs_table,
    lg_checkpoint_writes_table,
    lg_checkpoints_table,
)

logger = logging.getLogger(__name__)


class AsyncSqlCheckpointSaver(BaseCheckpointSaver[str]):
    """Incremental async SQL checkpointer backed by MemorySaver hot cache.

    Every ``aput`` and ``aput_writes`` writes only the newly created checkpoint,
    write, and blob rows to PostgreSQL/SQLite (O(1) per superstep) instead of
    rewriting a monolithic ``checkpoints.json`` file.
    """

    def __init__(
        self,
        *,
        db: DatabaseManager | None = None,
    ) -> None:
        super().__init__()
        self.db = db or get_db_manager()
        self._cache = MemorySaver(serde=self.serde)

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

    async def load_thread_from_sql(self, thread_id: str | UUID) -> int:
        """Hydrate MemorySaver hot cache from SQL for a given thread_id."""
        t_keys = {str(thread_id)}
        if isinstance(thread_id, UUID):
            t_keys.add(thread_id.hex)

        loaded = 0
        async with self.db.connection() as conn:
            cp_rows = await conn.execute(
                select(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id.in_(t_keys))
            )
            for row in cp_rows:
                r = row._mapping
                self._cache.storage[r["thread_id"]][r["checkpoint_ns"]][r["checkpoint_id"]] = (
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
                w_key = (r["thread_id"], r["checkpoint_ns"], r["checkpoint_id"])
                self._cache.writes[w_key][(r["task_id"], int(r["idx"]))] = (
                    r["task_id"],
                    r["channel"],
                    (r["val_type"], bytes(r["val_blob"])),
                    r["task_path"],
                )

            b_rows = await conn.execute(
                select(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id.in_(t_keys)
                )
            )
            for row in b_rows:
                r = row._mapping
                b_key = (r["thread_id"], r["checkpoint_ns"], r["channel"], r["version"])
                self._cache.blobs[b_key] = (r["blob_type"], bytes(r["blob_data"]))
        return loaded

    def load_thread_from_sql_sync(self, thread_id: str | UUID) -> int:
        """Synchronously hydrate MemorySaver hot cache from SQL for a given thread_id."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:
            return asyncio.run(self.load_thread_from_sql(thread_id))

        import concurrent.futures

        with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
            return pool.submit(asyncio.run, self.load_thread_from_sql(thread_id)).result()

    def get_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        return self._cache.get_tuple(config)

    async def aget_tuple(self, config: RunnableConfig) -> CheckpointTuple | None:
        res = self._cache.get_tuple(config)
        if res is not None:
            return res
        t_id = str((config.get("configurable") or {}).get("thread_id") or "")
        if t_id:
            await self.load_thread_from_sql(t_id)
            return self._cache.get_tuple(config)
        return None

    def list(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> Iterator[CheckpointTuple]:
        return self._cache.list(config, filter=filter, before=before, limit=limit)

    async def alist(
        self,
        config: RunnableConfig | None,
        *,
        filter: dict[str, Any] | None = None,
        before: RunnableConfig | None = None,
        limit: int | None = None,
    ) -> AsyncIterator[CheckpointTuple]:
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
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._persist_put_sql(res, config, checkpoint, new_versions))
        except RuntimeError:
            asyncio.run(self._persist_put_sql(res, config, checkpoint, new_versions))
        return res

    async def aput(
        self,
        config: RunnableConfig,
        checkpoint: Checkpoint,
        metadata: CheckpointMetadata,
        new_versions: ChannelVersions,
    ) -> RunnableConfig:
        res = self._cache.put(config, checkpoint, metadata, new_versions)
        await self._persist_put_sql(res, config, checkpoint, new_versions)
        return res

    async def _persist_put_sql(
        self,
        res_config: RunnableConfig,
        orig_config: RunnableConfig,
        checkpoint: Checkpoint,
        new_versions: ChannelVersions,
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
            cp_stmt = _dialect_upsert(conn, lg_checkpoints_table).values(
                thread_id=thread_id,
                checkpoint_ns=checkpoint_ns,
                checkpoint_id=checkpoint_id,
                parent_checkpoint_id=parent_id,
                checkpoint_type=cp_tb[0],
                checkpoint_blob=cp_tb[1],
                metadata_type=meta_tb[0],
                metadata_blob=meta_tb[1],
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
                },
            )
            await conn.execute(cp_stmt)

            for ch, ver in new_versions.items():
                b_key = (thread_id, checkpoint_ns, str(ch), str(ver))
                blob_val = self._cache.blobs.get(b_key)
                if blob_val is None:
                    continue
                b_stmt = _dialect_upsert(conn, lg_checkpoint_blobs_table).values(
                    thread_id=thread_id,
                    checkpoint_ns=checkpoint_ns,
                    channel=str(ch),
                    version=str(ver),
                    blob_type=blob_val[0],
                    blob_data=blob_val[1],
                )
                b_stmt = b_stmt.on_conflict_do_nothing()
                await conn.execute(b_stmt)

    def put_writes(
        self,
        config: RunnableConfig,
        writes: Sequence[tuple[str, Any]],
        task_id: str,
        task_path: str = "",
    ) -> None:
        self._cache.put_writes(config, writes, task_id, task_path=task_path)
        try:
            loop = asyncio.get_running_loop()
            loop.create_task(self._persist_writes_sql(config, task_id))
        except RuntimeError:
            asyncio.run(self._persist_writes_sql(config, task_id))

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

    async def delete_thread_sql(self, thread_id: str) -> None:
        """Delete all SQL checkpoint state for a thread."""
        async with self.db.transaction() as conn:
            await conn.execute(
                delete(lg_checkpoints_table).where(lg_checkpoints_table.c.thread_id == thread_id)
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id == thread_id
                )
            )
            await conn.execute(
                delete(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id == thread_id
                )
            )

    async def copy_thread_sql(self, source_thread_id: str, target_thread_id: str) -> None:
        """Copy all checkpoints, writes, and blobs from source thread to target thread in SQL."""
        now = datetime.now(UTC)
        async with self.db.transaction() as conn:
            await conn.execute(
                delete(lg_checkpoints_table).where(
                    lg_checkpoints_table.c.thread_id == target_thread_id
                )
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    lg_checkpoint_writes_table.c.thread_id == target_thread_id
                )
            )
            await conn.execute(
                delete(lg_checkpoint_blobs_table).where(
                    lg_checkpoint_blobs_table.c.thread_id == target_thread_id
                )
            )

            cp_rows = (
                await conn.execute(
                    select(lg_checkpoints_table).where(
                        lg_checkpoints_table.c.thread_id == source_thread_id
                    )
                )
            ).all()
            if cp_rows:
                await conn.execute(
                    lg_checkpoints_table.insert(),
                    [
                        {
                            "thread_id": target_thread_id,
                            "checkpoint_ns": r._mapping["checkpoint_ns"],
                            "checkpoint_id": r._mapping["checkpoint_id"],
                            "parent_checkpoint_id": r._mapping["parent_checkpoint_id"],
                            "checkpoint_type": r._mapping["checkpoint_type"],
                            "checkpoint_blob": r._mapping["checkpoint_blob"],
                            "metadata_type": r._mapping["metadata_type"],
                            "metadata_blob": r._mapping["metadata_blob"],
                            "git_commit_sha": r._mapping["git_commit_sha"],
                            "created_at": now,
                        }
                        for r in cp_rows
                    ],
                )

            w_rows = (
                await conn.execute(
                    select(lg_checkpoint_writes_table).where(
                        lg_checkpoint_writes_table.c.thread_id == source_thread_id
                    )
                )
            ).all()
            if w_rows:
                await conn.execute(
                    lg_checkpoint_writes_table.insert(),
                    [
                        {
                            "thread_id": target_thread_id,
                            "checkpoint_ns": r._mapping["checkpoint_ns"],
                            "checkpoint_id": r._mapping["checkpoint_id"],
                            "task_id": r._mapping["task_id"],
                            "idx": r._mapping["idx"],
                            "channel": r._mapping["channel"],
                            "val_type": r._mapping["val_type"],
                            "val_blob": r._mapping["val_blob"],
                            "task_path": r._mapping["task_path"],
                        }
                        for r in w_rows
                    ],
                )

            b_rows = (
                await conn.execute(
                    select(lg_checkpoint_blobs_table).where(
                        lg_checkpoint_blobs_table.c.thread_id == source_thread_id
                    )
                )
            ).all()
            if b_rows:
                await conn.execute(
                    lg_checkpoint_blobs_table.insert(),
                    [
                        {
                            "thread_id": target_thread_id,
                            "checkpoint_ns": r._mapping["checkpoint_ns"],
                            "channel": r._mapping["channel"],
                            "version": r._mapping["version"],
                            "blob_type": r._mapping["blob_type"],
                            "blob_data": r._mapping["blob_data"],
                        }
                        for r in b_rows
                    ],
                )

    async def prune_checkpoints_sql(self, thread_id: str, keep_checkpoint_ids: set[str]) -> None:
        """Delete checkpoints and writes outside keep_checkpoint_ids (used by branch rewind)."""
        async with self.db.transaction() as conn:
            if not keep_checkpoint_ids:
                await conn.execute(
                    delete(lg_checkpoints_table).where(
                        lg_checkpoints_table.c.thread_id == thread_id
                    )
                )
                await conn.execute(
                    delete(lg_checkpoint_writes_table).where(
                        lg_checkpoint_writes_table.c.thread_id == thread_id
                    )
                )
                return
            await conn.execute(
                delete(lg_checkpoints_table).where(
                    and_(
                        lg_checkpoints_table.c.thread_id == thread_id,
                        lg_checkpoints_table.c.checkpoint_id.notin_(keep_checkpoint_ids),
                    )
                )
            )
            await conn.execute(
                delete(lg_checkpoint_writes_table).where(
                    and_(
                        lg_checkpoint_writes_table.c.thread_id == thread_id,
                        lg_checkpoint_writes_table.c.checkpoint_id.notin_(keep_checkpoint_ids),
                    )
                )
            )
