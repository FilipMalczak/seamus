"""FastAPI application factory for the Seamus harness server."""

from __future__ import annotations

import asyncio
import contextlib
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from seamus.server.routes import api_router
from seamus.startup import begin_startup, mark_ready
from seamus.telemetry import instrument_fastapi, setup_telemetry

logger = logging.getLogger(__name__)

REPO_ROOT = Path(__file__).resolve().parents[3]
UI_DIST_DIR = REPO_ROOT / "ui" / "dist"


async def _warmup_pricing_catalog() -> None:
    """Best-effort startup warmup of the OpenRouter pricing catalog."""
    try:
        from seamus.harness.usage import get_pricing_catalog

        await get_pricing_catalog().ensure_loaded()
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Startup pricing catalog warmup skipped", exc_info=True)


async def _background_hydration_and_recovery() -> None:
    """Retry Gitea hydration during staggered container wakeup and resume interrupted turns."""
    from seamus.harness.store import get_harness_store
    from seamus.persistence.backfill import backfill_store_to_sql
    from seamus.persistence.workspace import get_workspace_manager

    while True:
        try:
            ws_mgr = get_workspace_manager()
            store = get_harness_store()
            hydrated = await asyncio.to_thread(store.ensure_hydrated)
            if hydrated:
                await asyncio.to_thread(ws_mgr.sync_unpushed_local_commits)
                await backfill_store_to_sql(store)
                await store.resume_interrupted_sessions()
                return
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.debug("Background startup hydration retry failed", exc_info=True)
        await asyncio.sleep(2.0)


# Startup recovery runs off the lifespan's critical path, so the background tasks it
# spawns are parked here for the lifespan to cancel at shutdown.
_pricing_task: asyncio.Task[None] | None = None
_background_recovery_task: asyncio.Task[None] | None = None


async def _startup_recovery() -> None:
    """Initialize schema, start the outbox, hydrate state, and resume interrupted turns."""
    global _background_recovery_task, _pricing_task

    try:
        from seamus.harness.store import HarnessStore, get_harness_store, reset_harness_store
        from seamus.persistence.backfill import (
            BACKFILL_SCHEMA_VERSION,
            BACKFILL_STATE_KEY,
            backfill_store_to_sql,
            run_schema_v3_compaction_migration,
        )
        from seamus.persistence.db.engine import get_db_manager
        from seamus.persistence.db.repository import SqlPersistenceRepository
        from seamus.persistence.outbox import get_outbox_worker
        from seamus.persistence.workspace import get_workspace_manager

        await get_db_manager().init_schema()
        if _pricing_task is None or _pricing_task.done():
            _pricing_task = asyncio.create_task(_warmup_pricing_catalog())
        # Start draining the outbox before hydration so recovery work overlaps.
        await get_outbox_worker().start()

        sql_repo = SqlPersistenceRepository()
        backfill_status = await sql_repo.get_system_value(BACKFILL_STATE_KEY)
        if backfill_status and backfill_status.get("completed") is True:
            current_ver = int(backfill_status.get("schema_version") or 1)
            if current_ver < BACKFILL_SCHEMA_VERSION:
                await run_schema_v3_compaction_migration(sql_repo)
            sql_store = HarnessStore()
            await sql_store.hydrate_from_sql()
            store = reset_harness_store(sql_store)
            if current_ver < 2:
                await backfill_store_to_sql(store, force=True)
            await store.resume_interrupted_sessions()
        else:
            # Release the gate before touching the legacy store: ensure_hydrated() can
            # block on Gitea, and API requests must not wait out the readiness timeout for it.
            mark_ready()
            ws_mgr = get_workspace_manager()
            store = get_harness_store()
            if store._hydrated:
                await asyncio.to_thread(ws_mgr.sync_unpushed_local_commits)
                await backfill_store_to_sql(store)
                await store.resume_interrupted_sessions()
            else:
                _background_recovery_task = asyncio.create_task(
                    _background_hydration_and_recovery()
                )
    except asyncio.CancelledError:
        raise
    except Exception:
        logger.debug("Startup recovery hook encountered an error", exc_info=True)
    finally:
        mark_ready()


@asynccontextmanager
async def _app_lifespan(_app: FastAPI) -> AsyncIterator[None]:
    """Arm the readiness gate, start recovery in the background, and serve HTTP immediately."""
    global _background_recovery_task, _pricing_task

    begin_startup()
    startup_task = asyncio.create_task(_startup_recovery())

    try:
        yield
    finally:
        if not startup_task.done():
            startup_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await startup_task
        with contextlib.suppress(Exception):
            from seamus.persistence.outbox import get_outbox_worker

            await get_outbox_worker().stop()
        if _background_recovery_task is not None and not _background_recovery_task.done():
            _background_recovery_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await _background_recovery_task
        _background_recovery_task = None
        if _pricing_task is not None and not _pricing_task.done():
            _pricing_task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await _pricing_task
        _pricing_task = None


def create_app(dist_dir: Path | None = None) -> FastAPI:
    """Create, configure, and return the FastAPI application instance."""
    setup_telemetry()

    try:
        from seamus.persistence.git_lock import sweep_workspace_stale_locks
        from seamus.persistence.workspace import get_workspace_manager

        ws_mgr = get_workspace_manager()
        sweep_workspace_stale_locks(ws_mgr.workspace_root)
    except Exception:
        pass

    app = FastAPI(
        title="Seamus Agent Harness Server",
        description=(
            "FastAPI harness service managing DeepAgent agents, sessions, and AG-UI event streaming"
        ),
        version="0.1.0",
        docs_url="/docs",
        redoc_url="/redoc",
        lifespan=_app_lifespan,
    )

    instrument_fastapi(app)

    # Enable permissive CORS for web UI clients
    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    # Mount API routes under /api/v-alpha/
    app.include_router(api_router)

    @app.get("/health", tags=["system"])
    async def health_check() -> dict[str, str]:
        """System health probe endpoint."""
        return {"status": "ok", "service": "seamus"}

    # Mount static assets and index route if built UI distribution exists
    target_dist = dist_dir if dist_dir is not None else UI_DIST_DIR
    assets_dir = target_dist / "assets"
    index_file = target_dist / "index.html"

    if index_file.exists() and assets_dir.exists():
        app.mount("/assets", StaticFiles(directory=str(assets_dir)), name="assets")

        @app.api_route("/", methods=["GET", "HEAD"], include_in_schema=False)
        async def serve_ui_root() -> FileResponse:
            """Serve the React web UI single-page application entrypoint."""
            return FileResponse(index_file)

    return app
