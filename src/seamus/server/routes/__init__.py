"""Routes package for Seamus FastAPI application."""

from fastapi import APIRouter

from seamus.server.routes.agents import router as agents_router
from seamus.server.routes.archive import router as archive_router
from seamus.server.routes.artifacts import router as artifacts_router
from seamus.server.routes.avatars import router as avatars_router
from seamus.server.routes.config import router as config_router
from seamus.server.routes.credentials import router as credentials_router
from seamus.server.routes.git_rpc import router as git_rpc_router
from seamus.server.routes.providers import router as providers_router
from seamus.server.routes.sessions import router as sessions_router
from seamus.server.routes.settings import router as settings_router
from seamus.server.routes.system import router as system_router
from seamus.server.routes.threads import router as threads_router
from seamus.server.routes.vault import router as vault_router

api_router = APIRouter(prefix="/api/v-alpha")
api_router.include_router(config_router)
api_router.include_router(credentials_router)
api_router.include_router(git_rpc_router)
api_router.include_router(providers_router)
api_router.include_router(settings_router)
api_router.include_router(agents_router)
api_router.include_router(archive_router)
api_router.include_router(sessions_router)
api_router.include_router(artifacts_router)
api_router.include_router(avatars_router)
api_router.include_router(threads_router)
api_router.include_router(system_router)
api_router.include_router(vault_router)

__all__ = ["api_router"]
