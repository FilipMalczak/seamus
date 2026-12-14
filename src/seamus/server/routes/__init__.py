"""Routes package for Seamus FastAPI application."""

from fastapi import APIRouter, Depends

from seamus.server.routes.agents import router as agents_router
from seamus.server.routes.archive import router as archive_router
from seamus.server.routes.artifacts import router as artifacts_router
from seamus.server.routes.config import router as config_router
from seamus.server.routes.credentials import router as credentials_router
from seamus.server.routes.git_rpc import router as git_rpc_router
from seamus.server.routes.sessions import router as sessions_router
from seamus.server.routes.settings import router as settings_router
from seamus.server.routes.system import router as system_router
from seamus.server.routes.threads import router as threads_router
from seamus.server.routes.vault import router as vault_router
from seamus.startup import require_ready

# Every API route depends on startup recovery so requests never observe a half-hydrated
# store. /health, the UI, and static assets stay outside this router and are always served.
api_router = APIRouter(prefix="/api/v-alpha", dependencies=[Depends(require_ready)])
api_router.include_router(config_router)
api_router.include_router(credentials_router)
api_router.include_router(git_rpc_router)
api_router.include_router(settings_router)
api_router.include_router(agents_router)
api_router.include_router(archive_router)
api_router.include_router(sessions_router)
api_router.include_router(artifacts_router)
api_router.include_router(threads_router)
api_router.include_router(system_router)
api_router.include_router(vault_router)

__all__ = ["api_router"]
