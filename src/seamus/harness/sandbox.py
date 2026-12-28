"""OpenSandbox backend integration, runtime-managed API key, and sandbox system prompt."""

import contextlib
import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable
from contextvars import copy_context
from datetime import timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any, TypeVar, cast
from uuid import UUID

import httpx
from deepagents.backends.protocol import (
    ExecuteResponse,
    FileDownloadResponse,
    FileUploadResponse,
)
from langchain_core.callbacks.manager import dispatch_custom_event
from langchain_opensandbox import OpenSandboxBackend
from opensandbox import SandboxSync
from opensandbox.config.connection_sync import ConnectionConfigSync
from opensandbox.exceptions import SandboxTimeoutException
from opensandbox.exceptions.sandbox import SandboxApiException
from opensandbox.models.execd import RunCommandOpts
from opensandbox.models.execd_sync import ExecutionHandlersSync
from opensandbox.models.sandboxes import PVC, Host, Volume
from pydantic import BaseModel, Field

from seamus.config.models import (
    ArtifactsImplementation,
    ExternalRepositoryConfig,
    ToolchainManifest,
)
from seamus.config.settings import resolve_skill_path
from seamus.domain.tool_events import (
    ACTIVE_TOOL_EXECUTION,
    TOOL_OUTPUT_CHUNK_EVENT,
    tool_output_chunk_payload,
)
from seamus.harness.prompt import build_scaffold_prompt
from seamus.harness.toolchains import (
    TOOLCHAIN_DESCRIBE_TIMEOUT,
    TOOLCHAIN_RECONCILE_TIMEOUT,
    ToolchainCatalog,
    build_declarative_catalog,
    build_describe_command,
    build_reconcile_command,
    parse_describe_output,
)
from seamus.persistence.atomic import atomic_write_text
from seamus.persistence.external_repo import calculate_mount_paths

logger = logging.getLogger(__name__)
_T = TypeVar("_T")

_DEAD_SANDBOX_MARKERS = (
    "sandbox_not_found",
    "container_not_found",
    "no such container",
    "is not running",
    "not_running",
    "sandbox_expired",
    "sandbox_stopped",
    "sandbox_terminated",
    "connection refused",
    "connect error",
    "failed to proxy",
    "execd",
)


def is_sandbox_not_found(exc: BaseException) -> bool:
    """Return True when exc indicates the remote OpenSandbox container no longer exists."""
    if not isinstance(exc, SandboxApiException):
        return False
    if exc.status_code == 404:
        return True
    err_code = getattr(exc.error, "code", None) or ""
    if "SANDBOX_NOT_FOUND" in err_code:
        return True
    return "SANDBOX_NOT_FOUND" in str(exc)


def is_recoverable_sandbox_error(exc: BaseException) -> bool:
    """Return True when exc stems from a missing, stopped, or stale sandbox container."""
    if is_sandbox_not_found(exc):
        return True
    if isinstance(exc, SandboxApiException):
        if exc.status_code in (409, 410, 502, 503, 504):
            return True
        err_code = (getattr(exc.error, "code", None) or "").lower()
        err_msg = f"{getattr(exc.error, 'message', '')} {exc}".lower()
        combined = f"{err_code} {err_msg}"
        return any(marker in combined for marker in _DEAD_SANDBOX_MARKERS)
    return isinstance(exc, (httpx.HTTPError, ConnectionError, TimeoutError))


DEFAULT_OPERATIONAL_DIR = "/workspace"
DEFAULT_API_KEY_FILE = Path(".seamus/opensandbox/api_key")
DEFAULT_SANDBOX_IMAGE = "seamus-sandbox:latest"
BUNDLED_SKILLS_DIR = Path(__file__).resolve().parent.parent / "skills" / "bundled"

# Supplied at create time because the harness, not the image, decides the container PATH.
# Must stay in sync with `ENV PATH` in `opensandbox/Dockerfile.sandbox`.
SANDBOX_PATH = (
    "/opt/seamus/bin"
    ":/opt/pyenv/shims"
    ":/opt/pyenv/bin"
    ":/opt/nvm/current/bin"
    ":/opt/sdkman/candidates/java/current/bin"
    ":/usr/local/sbin:/usr/local/bin:/usr/sbin:/usr/bin:/sbin:/bin"
)

# Custom images legitimately lack the reconciler, so its absence is not an error.
TOOLCHAIN_PRESENCE_CHECK = "[ -x /usr/local/bin/seamus-toolchains ]"


class ToolchainReconcileError(RuntimeError):
    """Raised when a sandbox cannot be reconciled to the session's declared toolchains."""

    def __init__(self, message: str, *, exit_code: int | None = None, output: str = "") -> None:
        super().__init__(message)
        self.exit_code = exit_code
        self.output = output


def sync_bundled_skills(target_dir: Path) -> Path:
    """Synchronize bundled platform skills from BUNDLED_SKILLS_DIR to target_dir.

    Ensures the target directory exists and copies all built-in platform skills idempotently,
    enabling shared volume mounts in containerized environments.
    """
    if not BUNDLED_SKILLS_DIR.is_dir():
        return target_dir
    target_dir.mkdir(parents=True, exist_ok=True)
    shutil.copytree(BUNDLED_SKILLS_DIR, target_dir, dirs_exist_ok=True)
    return target_dir


class SandboxSettings(BaseModel):
    """Runtime settings for OpenSandbox server connection and container mounts."""

    domain: str = Field(default_factory=lambda: os.getenv("OPENSANDBOX_DOMAIN", "localhost:8080"))
    protocol: str = Field(default_factory=lambda: os.getenv("OPENSANDBOX_PROTOCOL", "http"))
    image: str = Field(
        default_factory=lambda: os.getenv("OPENSANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE)
    )
    timeout: int = Field(default_factory=lambda: int(os.getenv("OPENSANDBOX_TIMEOUT", "300")))
    sandbox_timeout: int = Field(
        default_factory=lambda: int(os.getenv("OPENSANDBOX_SANDBOX_TIMEOUT", "3600"))
    )
    workdir: str = Field(
        default_factory=lambda: os.getenv("OPENSANDBOX_WORKDIR", DEFAULT_OPERATIONAL_DIR)
    )
    workspace_volume: str | None = Field(
        default_factory=lambda: os.getenv("OPENSANDBOX_WORKSPACE_VOLUME", "").strip() or None
    )
    use_server_proxy: bool = Field(
        default_factory=lambda: (
            os.getenv("OPENSANDBOX_USE_SERVER_PROXY", "true").lower() in ("true", "1", "yes")
        )
    )
    api_key_file: Path = Field(
        default_factory=lambda: Path(
            os.getenv("SEAMUS_OPENSANDBOX_KEY_FILE", str(DEFAULT_API_KEY_FILE))
        )
    )


@lru_cache(maxsize=1)
def get_sandbox_settings() -> SandboxSettings:
    """Return cached singleton OpenSandbox settings."""
    return SandboxSettings()


def get_or_create_sandbox_api_key(settings: SandboxSettings | None = None) -> str:
    """Retrieve or autogenerate the runtime-managed OpenSandbox server API key.

    The API key is strictly internal to the runtime and is never exposed to users.
    """
    env_key = os.getenv("OPENSANDBOX_SERVER_API_KEY", "").strip()
    if env_key:
        return env_key

    cfg = settings or get_sandbox_settings()
    key_path = cfg.api_key_file

    if key_path.exists():
        existing = key_path.read_text(encoding="utf-8").strip()
        if existing:
            return existing

    generated = secrets.token_urlsafe(32)
    atomic_write_text(key_path, f"{generated}\n")
    with contextlib.suppress(OSError):
        key_path.chmod(0o600)
    return generated


def build_sandbox_system_prompt(operational_dir: str = DEFAULT_OPERATIONAL_DIR) -> str:
    """Construct the XML-formatted sandbox scaffolding prompt via seamus.harness.prompt."""
    return build_scaffold_prompt(operational_dir)


class SeamusOpenSandboxBackend(OpenSandboxBackend):  # type: ignore[misc]
    """Session-scoped OpenSandboxBackend with lazy container provisioning and volume mounting."""

    def __init__(
        self,
        *,
        agent_id: UUID,
        session_id: UUID,
        data_dir: Path,
        artifacts_dir: Path | None = None,
        workspace_root: Path | None = None,
        settings: SandboxSettings | None = None,
        skill_directories: list[str] | None = None,
        repositories: list[ExternalRepositoryConfig] | None = None,
        sandbox: SandboxSync | None = None,
        toolchains: ToolchainManifest | None = None,
    ) -> None:
        self.agent_id = agent_id
        self.session_id = session_id
        self.data_dir = data_dir
        self.artifacts_dir = artifacts_dir or (data_dir.parent / "artifacts")
        self.settings = settings or get_sandbox_settings()
        self.skill_directories = skill_directories if skill_directories is not None else []
        self.repositories = list(repositories) if repositories else []
        self.toolchains = toolchains
        self._active_sandbox: SandboxSync | None = sandbox
        self._lifecycle_lock = threading.RLock()
        self.native_git_shadow_warning: str | None = None
        self._toolchains_reconciled = False
        self._reconciling_toolchains = False
        self._probed_catalog: ToolchainCatalog | None = None
        if workspace_root is not None:
            self.workspace_root = workspace_root
        else:
            try:
                from seamus.persistence.workspace import get_workspace_manager

                self.workspace_root = get_workspace_manager().workspace_root
            except Exception:
                self.workspace_root = data_dir.parent.parent.parent
        super().__init__(sandbox=sandbox, timeout=self.settings.timeout)

    @property
    def _sandbox(self) -> SandboxSync:
        """Lazily initialize and return the underlying OpenSandbox SandboxSync instance."""
        return self._ensure_sandbox()

    @_sandbox.setter
    def _sandbox(self, value: SandboxSync | None) -> None:
        self._active_sandbox = value

    @property
    def toolchain_catalog(self) -> ToolchainCatalog | None:
        """Return the sandbox capability catalog, preferring the probed tier.

        Tier 1 (declarative) needs no I/O, so it is available before any container exists and
        is what the first prompt renders. Tier 2 replaces it once the sandbox has been
        reconciled and `describe` has run. Custom images get no section at all rather than
        claims that cannot be verified.
        """
        if self._probed_catalog is not None:
            return self._probed_catalog
        if self.settings.image != os.getenv("OPENSANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE):
            return None
        return build_declarative_catalog(self.toolchains or ToolchainManifest())

    def build_workspace_volume(self) -> Volume:
        """Build the read-write OpenSandbox Volume mounting only the session's data/ directory."""
        self.data_dir.mkdir(parents=True, exist_ok=True)
        if self.settings.workspace_volume:
            return Volume(
                name="workspace",
                mountPath=self.settings.workdir,
                readOnly=False,
                pvc=PVC(
                    claimName=self.settings.workspace_volume,
                    createIfNotExists=True,
                    deleteOnSandboxTermination=False,
                ),
                subPath=f"{self.agent_id}/{self.session_id}/data",
            )
        return Volume(
            name="workspace",
            mountPath=self.settings.workdir,
            readOnly=False,
            host=Host(path=str(self.data_dir.resolve())),
        )

    def build_artifact_volume(self) -> Volume:
        """Build the read-only OpenSandbox Volume mounting the session's artifacts/ directory."""
        self.artifacts_dir.mkdir(parents=True, exist_ok=True)
        if self.settings.workspace_volume:
            return Volume(
                name="artifacts",
                mountPath="/artifacts",
                readOnly=True,
                pvc=PVC(
                    claimName=self.settings.workspace_volume,
                    createIfNotExists=True,
                    deleteOnSandboxTermination=False,
                ),
                subPath=f"{self.agent_id}/{self.session_id}/artifacts",
            )
        return Volume(
            name="artifacts",
            mountPath="/artifacts",
            readOnly=True,
            host=Host(path=str(self.artifacts_dir.resolve())),
        )

    def build_bundled_skill_volume(self) -> Volume | None:
        """Build read-only OpenSandbox Volume for built-in platform skills if present."""
        if not BUNDLED_SKILLS_DIR.is_dir():
            return None

        if self.settings.workspace_volume:
            target_dir = self.workspace_root / "bundled_skills"
            sync_bundled_skills(target_dir)
            return Volume(
                name="skills-bundled",
                mountPath="/skills/bundled",
                readOnly=True,
                pvc=PVC(
                    claimName=self.settings.workspace_volume,
                    createIfNotExists=True,
                    deleteOnSandboxTermination=False,
                ),
                subPath="bundled_skills",
            )

        return Volume(
            name="skills-bundled",
            mountPath="/skills/bundled",
            readOnly=True,
            host=Host(path=str(BUNDLED_SKILLS_DIR.resolve())),
        )

    def build_skill_volumes(self) -> list[Volume]:
        """Build read-only OpenSandbox Volumes for system-wide skill directories.

        Each configured system skill directory is mounted at `/skills/system/{idx}`,
        where `idx` matches its 0-based position in `self.skill_directories`.
        Non-existent directories are cleanly skipped while preserving index mapping.
        """
        volumes: list[Volume] = []
        for idx, skill_dir_str in enumerate(self.skill_directories):
            skill_path = resolve_skill_path(skill_dir_str)
            if skill_path is None:
                # Non-existent or invalid directories are cleanly skipped
                continue
            volumes.append(
                Volume(
                    name=f"skill-{idx}",
                    mountPath=f"/skills/system/{idx}",
                    readOnly=True,
                    host=Host(path=str(skill_path)),
                )
            )
        return volumes

    def build_repository_volumes(self) -> list[Volume]:
        """Build read-write OpenSandbox Volumes for mounted Git repositories under /projects/."""
        volumes: list[Volume] = []
        if not self.repositories:
            return volumes

        mount_paths = calculate_mount_paths(self.repositories)
        projects_dir = self.workspace_root / str(self.agent_id) / str(self.session_id) / "projects"

        for repo in self.repositories:
            mount_name = mount_paths.get(repo.id, "repo")
            repo_dir = projects_dir / mount_name
            repo_dir.mkdir(parents=True, exist_ok=True)

            if self.settings.workspace_volume:
                volumes.append(
                    Volume(
                        name=f"project-{mount_name}",
                        mountPath=f"/projects/{mount_name}",
                        readOnly=False,
                        pvc=PVC(
                            claimName=self.settings.workspace_volume,
                            createIfNotExists=True,
                            deleteOnSandboxTermination=False,
                        ),
                        subPath=f"{self.agent_id}/{self.session_id}/projects/{mount_name}",
                    )
                )
            else:
                volumes.append(
                    Volume(
                        name=f"project-{mount_name}",
                        mountPath=f"/projects/{mount_name}",
                        readOnly=False,
                        host=Host(path=str(repo_dir.resolve())),
                    )
                )
        return volumes

    def get_skill_sources(
        self,
        artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS,
    ) -> list[tuple[str, str]]:
        """Return the prioritized list of in-sandbox skill sources for DeepAgents.

        DeepAgents resolves skill collisions with 'last one wins' (later sources in the
        list override earlier ones). To enforce the precedence hierarchy:
        1. /workspace/skills (top priority: explicit session workspace skills)
        2. /workspace/.skills (session background/default skills)
        3. auxiliary project mounts (/projects/<repo>/skills, then /projects/<repo>/.skills)
        4. system[0] (highest priority system default, mounted at /skills/system/0)
        5. system[1] ...
        6. system[last] (lowest priority system default)

        The source list is ordered from lowest to highest priority:
        [
            system[last],
            ...,
            system[1],
            system[0],
            ("/projects/<repo>/.skills", "Project <repo> (.skills)"),
            ("/projects/<repo>/skills", "Project <repo>"),
            ("/workspace/.skills", "Session (.skills)"),
            ("/workspace/skills", "Session"),
        ]
        """
        system_sources: list[tuple[str, str]] = []
        for idx, skill_dir_str in enumerate(self.skill_directories):
            skill_path = resolve_skill_path(skill_dir_str)
            if skill_path is None:
                continue
            label = f"System #{idx}" if len(self.skill_directories) > 1 else "System"
            system_sources.append((f"/skills/system/{idx}", label))

        # Reverse system sources: system[last] lowest priority, system[0] highest among system
        sources: list[tuple[str, str]] = list(reversed(system_sources))

        # Append auxiliary project skills in reverse order:
        # projects[last] is lowest priority among projects, projects[0] is highest.
        # Within each project, dotted (.skills) first, non-dotted (skills) last so non-dotted wins.
        if self.repositories:
            mount_paths = calculate_mount_paths(self.repositories)
            for repo in reversed(self.repositories):
                mount_name = mount_paths.get(repo.id, "repo")
                sources.append(
                    (f"/projects/{mount_name}/.skills", f"Project {mount_name} (.skills)")
                )
                sources.append((f"/projects/{mount_name}/skills", f"Project {mount_name}"))

        # Append session workspace skills (dotted first, non-dotted last so non-dotted wins)
        sources.append((f"{self.settings.workdir}/.skills", "Session (.skills)"))
        sources.append((f"{self.settings.workdir}/skills", "Session"))

        # Append bundled platform skills (top-most priority, wins against all collisions)
        if artifacts_implementation != ArtifactsImplementation.NONE and BUNDLED_SKILLS_DIR.is_dir():
            sources.append(("/skills/bundled", "Bundled"))

        return sources

    def build_connection_config(self) -> ConnectionConfigSync:
        """Build the OpenSandbox SDK connection configuration with runtime-managed auth."""
        api_key = get_or_create_sandbox_api_key(self.settings)
        return ConnectionConfigSync(
            domain=self.settings.domain,
            protocol=self.settings.protocol,
            api_key=api_key,
            use_server_proxy=self.settings.use_server_proxy,
        )

    def _ensure_sandbox(self) -> SandboxSync:
        """Create the remote OpenSandbox container if not already active."""
        with self._lifecycle_lock:
            if self._active_sandbox is None:
                connection_config = self.build_connection_config()
                workspace_volume = self.build_workspace_volume()
                artifact_volume = self.build_artifact_volume()
                bundled_volume = self.build_bundled_skill_volume()
                skill_volumes = self.build_skill_volumes()
                repository_volumes = self.build_repository_volumes()
                from seamus.harness.git_shim import (
                    GIT_SHIM_MOUNT_DIR,
                    ensure_git_shim_dir,
                    issue_git_rpc_token,
                )

                if self.settings.workspace_volume:
                    ensure_git_shim_dir(self.workspace_root / "git_shim")
                    shim_volume = Volume(
                        name="seamus-git-shim",
                        mountPath=GIT_SHIM_MOUNT_DIR,
                        readOnly=True,
                        pvc=PVC(
                            claimName=self.settings.workspace_volume,
                            createIfNotExists=True,
                            deleteOnSandboxTermination=False,
                        ),
                        subPath="git_shim",
                    )
                else:
                    shim_host_dir = ensure_git_shim_dir()
                    shim_volume = Volume(
                        name="seamus-git-shim",
                        host=Host(path=str(shim_host_dir)),
                        mountPath=GIT_SHIM_MOUNT_DIR,
                        readOnly=True,
                    )
                all_volumes = [
                    workspace_volume,
                    artifact_volume,
                    shim_volume,
                    *([bundled_volume] if bundled_volume is not None else []),
                    *skill_volumes,
                    *repository_volumes,
                ]
                port = os.environ.get("PORT", "8000").strip() or "8000"
                rpc_url = os.environ.get(
                    "SEAMUS_GIT_RPC_URL",
                    f"http://host.docker.internal:{port}/api/v-alpha/internal/git-rpc",
                )
                rpc_token = issue_git_rpc_token(self.agent_id, self.session_id)
                logger.info(
                    "Creating OpenSandbox (image=%s, domain=%s, workdir=%s, "
                    "repos=%d) for session %s",
                    self.settings.image,
                    self.settings.domain,
                    self.settings.workdir,
                    len(repository_volumes),
                    self.session_id,
                )
                last_create_exc: Exception | None = None
                manifest = self.toolchains or ToolchainManifest()
                from seamus.harness.dind import DindSidecarManager

                dind_mgr = DindSidecarManager()
                sandbox_env = {
                    "PATH": SANDBOX_PATH,
                    "PYENV_VERSION": manifest.python,
                    "SEAMUS_GIT_RPC_URL": rpc_url,
                    "SEAMUS_GIT_RPC_TOKEN": rpc_token,
                }
                if dind_mgr.is_available():
                    sandbox_env["DOCKER_HOST"] = f"tcp://127.0.0.1:{dind_mgr.settings.port}"
                for attempt in range(4):
                    try:
                        self._active_sandbox = SandboxSync.create(
                            self.settings.image,
                            connection_config=connection_config,
                            volumes=all_volumes,
                            env=sandbox_env,
                            timeout=timedelta(seconds=self.settings.sandbox_timeout),
                            metadata={
                                "seamus.agent_id": str(self.agent_id),
                                "seamus.session_id": str(self.session_id),
                            },
                        )
                        break
                    except (SandboxApiException, httpx.HTTPError, ConnectionError) as exc:
                        last_create_exc = exc
                        is_transient_daemon = isinstance(
                            exc, (httpx.HTTPError, ConnectionError)
                        ) or (
                            isinstance(exc, SandboxApiException)
                            and exc.status_code in (502, 503, 504)
                        )
                        if is_transient_daemon and attempt < 3:
                            time.sleep(0.4 * (2**attempt))
                            continue
                        raise
                if self._active_sandbox is None and last_create_exc is not None:
                    raise last_create_exc
                self._ensure_dind_sidecar(dind_mgr)
                self._probe_native_git_shadowing()
            if not self._toolchains_reconciled and not self._reconciling_toolchains:
                self._reconcile_toolchains()
            assert self._active_sandbox is not None
            return self._active_sandbox

    def _reconcile_toolchains(self) -> None:
        """Apply the session's declared toolchain manifest to the fresh container.

        Runs before the agent gets control, and again after any sandbox recreation, so a
        checkpointed session never observes a container whose managers disagree with its
        manifest. Uses `super().execute` deliberately: going through `self.execute` would
        recurse into `run_with_recovery` -> `_ensure_sandbox` while holding the lifecycle
        lock.
        """
        with self._lifecycle_lock:
            if self._active_sandbox is None or self._toolchains_reconciled:
                return
            if self.toolchains is None:
                # `None` means "image defaults, do not reconcile", which keeps custom images
                # and legacy sessions on their pre-manifest behaviour.
                self._toolchains_reconciled = True
                return

            # `super().execute` resolves the sandbox through this class's `_sandbox`
            # property, which re-enters `_ensure_sandbox`. The guard breaks that cycle.
            self._reconciling_toolchains = True
            try:
                presence = super().execute(TOOLCHAIN_PRESENCE_CHECK, timeout=30)
                if presence.exit_code != 0:
                    logger.info(
                        "Sandbox image %s has no seamus-toolchains reconciler; skipping "
                        "toolchain reconciliation for session %s",
                        self.settings.image,
                        self.session_id,
                    )
                    self._toolchains_reconciled = True
                    return

                command = build_reconcile_command(self.toolchains)
                logger.info(
                    "Reconciling toolchains for session %s (java=%s python=%s node=%s)",
                    self.session_id,
                    self.toolchains.java,
                    self.toolchains.python,
                    self.toolchains.node,
                )
                result = super().execute(command, timeout=TOOLCHAIN_RECONCILE_TIMEOUT)
            finally:
                self._reconciling_toolchains = False

            output = result.output or ""
            if output.strip():
                logger.info("Toolchain reconciliation output: %s", output.strip())
            if result.exit_code != 0:
                # Deliberately left unreconciled: the next turn retries rather than keeping a
                # session permanently unable to run its declared toolchains.
                raise ToolchainReconcileError(
                    f"Failed to reconcile sandbox toolchains for session {self.session_id} "
                    f"(exit code {result.exit_code}).",
                    exit_code=result.exit_code,
                    output=output,
                )
            self._toolchains_reconciled = True
            self._probe_toolchain_catalog()

    def _probe_toolchain_catalog(self) -> None:
        """Cache the observed capability catalog; never fails the turn."""
        try:
            result = super().execute(build_describe_command(), timeout=TOOLCHAIN_DESCRIBE_TIMEOUT)
            if result.exit_code != 0:
                logger.debug(
                    "Toolchain describe exited %s; keeping the declarative catalog",
                    result.exit_code,
                )
                return
            parsed = parse_describe_output(result.output or "")
            if parsed is None:
                logger.debug("Unparseable toolchain describe output; keeping declarative catalog")
                return
            self._probed_catalog = parsed
        except Exception:
            logger.debug("Toolchain catalog probe failed", exc_info=True)

    def _ensure_dind_sidecar(self, dind_mgr: Any) -> None:
        """Provision a per-sandbox DinD sidecar sharing the sandbox's netns and mounts."""
        if not dind_mgr.is_available() or self._active_sandbox is None:
            return
        try:
            from seamus.harness.dind import DindMountSpec, get_session_docker_data_dir

            sandbox_id = getattr(self._active_sandbox, "id", None)
            sandbox_docker_id = dind_mgr.find_sandbox_container_id(
                str(sandbox_id) if sandbox_id else None,
                self.session_id,
            )
            if not sandbox_docker_id:
                logger.debug(
                    "Skipping DinD sidecar for session %s: sandbox container not found on socket",
                    self.session_id,
                )
                return

            ws_vol = self.settings.workspace_volume
            docker_data_dir = get_session_docker_data_dir(
                self.workspace_root, self.agent_id, self.session_id
            )
            docker_data_dir.mkdir(parents=True, exist_ok=True)
            self.data_dir.mkdir(parents=True, exist_ok=True)
            self.artifacts_dir.mkdir(parents=True, exist_ok=True)

            mounts = [
                DindMountSpec(
                    target="/var/lib/docker",
                    workspace_volume=ws_vol,
                    subpath=f"{self.agent_id}/{self.session_id}/docker_data",
                    host_path=docker_data_dir,
                ),
                DindMountSpec(
                    target=self.settings.workdir,
                    workspace_volume=ws_vol,
                    subpath=f"{self.agent_id}/{self.session_id}/data",
                    host_path=self.data_dir,
                ),
                DindMountSpec(
                    target="/artifacts",
                    read_only=True,
                    workspace_volume=ws_vol,
                    subpath=f"{self.agent_id}/{self.session_id}/artifacts",
                    host_path=self.artifacts_dir,
                ),
            ]
            if self.repositories:
                mount_paths = calculate_mount_paths(self.repositories)
                projects_dir = (
                    self.workspace_root / str(self.agent_id) / str(self.session_id) / "projects"
                )
                for repo in self.repositories:
                    mount_name = mount_paths.get(repo.id, "repo")
                    repo_dir = projects_dir / mount_name
                    repo_dir.mkdir(parents=True, exist_ok=True)
                    mounts.append(
                        DindMountSpec(
                            target=f"/projects/{mount_name}",
                            workspace_volume=ws_vol,
                            subpath=f"{self.agent_id}/{self.session_id}/projects/{mount_name}",
                            host_path=repo_dir,
                        )
                    )

            dind_mgr.ensure_sidecar(
                agent_id=self.agent_id,
                session_id=self.session_id,
                sandbox_docker_id=sandbox_docker_id,
                mounts=mounts,
            )
            commands = getattr(self._active_sandbox, "commands", None)
            if commands is not None and callable(getattr(commands, "run", None)):

                def _probe(cmd: str) -> tuple[int, str]:
                    res = commands.run(cmd)
                    code = getattr(res, "exit_code", None)
                    if code is None:
                        code = 0 if not getattr(res, "error", None) else 1
                    return int(code), ""

                if not dind_mgr.wait_until_ready(_probe):
                    logger.warning(
                        "DinD sidecar for session %s did not respond to docker info before timeout",
                        self.session_id,
                    )
        except Exception:
            logger.exception("Failed to provision DinD sidecar for session %s", self.session_id)

    def _probe_native_git_shadowing(self) -> None:
        """Detect if a custom sandbox image includes native `git` and emit a shadowing warning."""
        default_image = os.getenv("OPENSANDBOX_IMAGE", DEFAULT_SANDBOX_IMAGE)
        if self._active_sandbox is None or self.settings.image == default_image:
            self.native_git_shadow_warning = None
            return
        try:
            probe = super().execute(
                "which -a git 2>/dev/null | grep -v '^/opt/seamus/bin/git$' || true",
                timeout=10,
            )
            found = (probe.output or "").strip()
            if found:
                msg = (
                    f"Custom sandbox image '{self.settings.image}' has native git installed "
                    f"({found}); the Seamus Git shim at /opt/seamus/bin/git shadows it."
                )
                self.native_git_shadow_warning = msg
                logger.warning(msg)
            else:
                self.native_git_shadow_warning = None
        except Exception:
            logger.debug("Native git shadowing probe failed", exc_info=True)

    def _reset_stale_sandbox(
        self,
        *,
        expected_sandbox_id: str | None = None,
        destroy_zombie: bool = False,
    ) -> None:
        """Close local transport (and destroy zombie record if needed) and clear cached sandbox."""
        with self._lifecycle_lock:
            stale_id = (
                getattr(self._active_sandbox, "id", None)
                if self._active_sandbox is not None
                else None
            )
            if expected_sandbox_id is not None and stale_id != expected_sandbox_id:
                logger.debug(
                    "Skipping stale sandbox reset for session %s (expected=%s, current=%s)",
                    self.session_id,
                    expected_sandbox_id,
                    stale_id,
                )
                return
            logger.warning(
                "OpenSandbox %s unavailable for session %s; resetting to provision "
                "a fresh container",
                stale_id,
                self.session_id,
            )
            if destroy_zombie and self._active_sandbox is not None:
                with contextlib.suppress(Exception):
                    self._active_sandbox.destroy()
            with contextlib.suppress(Exception):
                from seamus.harness.dind import DindSidecarManager

                DindSidecarManager().destroy_sidecar(self.session_id)
            self.close()
            self._active_sandbox = None
            self._toolchains_reconciled = False
            self._probed_catalog = None

    def run_with_recovery(self, fn: Callable[[], _T]) -> _T:
        """Execute fn, recreating the sandbox once if the remote container vanished or stopped."""
        failed_id = (
            getattr(self._active_sandbox, "id", None) if self._active_sandbox is not None else None
        )
        try:
            return fn()
        except Exception as exc:
            if not is_recoverable_sandbox_error(exc):
                raise
            self._reset_stale_sandbox(
                expected_sandbox_id=failed_id,
                destroy_zombie=not is_sandbox_not_found(exc),
            )
            return fn()

    def execute(
        self,
        command: str,
        *,
        timeout: int | None = None,
    ) -> ExecuteResponse:
        """Execute a shell command, streaming progress and recovering stale sandboxes."""

        callback_context = copy_context()

        def run() -> ExecuteResponse:
            effective_timeout = timeout if timeout is not None else self._default_timeout
            opts = RunCommandOpts(
                timeout=timedelta(seconds=effective_timeout) if effective_timeout else None,
            )
            active_tool = callback_context.get(ACTIVE_TOOL_EXECUTION)
            stdout_chunks: list[str] = []
            stderr_chunks: list[str] = []

            def emit(stream: str, message: Any) -> None:
                text = getattr(message, "text", None)
                if not isinstance(text, str) or not text:
                    return
                chunks = stdout_chunks if stream == "stdout" else stderr_chunks
                chunks.append(text)
                if active_tool is None:
                    return
                tool_call_id, config = active_tool
                dispatch_custom_event(
                    TOOL_OUTPUT_CHUNK_EVENT,
                    tool_output_chunk_payload(tool_call_id, stream, f"{text}\n"),
                    config=config,
                )

            handlers = ExecutionHandlersSync(
                on_stdout=lambda message: emit("stdout", message),
                on_stderr=lambda message: emit("stderr", message),
            )
            try:
                execution = self._sandbox.commands.run(command, opts=opts, handlers=handlers)
            except SandboxTimeoutException:
                stdout = "\n".join(stdout_chunks)
                stderr = "\n".join(stderr_chunks)
                output = stdout
                if stderr.strip():
                    output += f"\n<stderr>{stderr.strip()}</stderr>"
                return ExecuteResponse(output=output, exit_code=None, truncated=False)
            stdout = "\n".join(msg.text for msg in execution.logs.stdout)
            stderr = "\n".join(msg.text for msg in execution.logs.stderr)
            output = stdout
            if stderr.strip():
                output += f"\n<stderr>{stderr.strip()}</stderr>"
            return ExecuteResponse(output=output, exit_code=execution.exit_code, truncated=False)

        return self.run_with_recovery(run)

    def upload_files(self, files: list[tuple[str, bytes]]) -> list[FileUploadResponse]:
        """Upload files into the sandbox, recovering once if the remote sandbox vanished."""
        responses = cast(
            list[FileUploadResponse],
            self.run_with_recovery(
                lambda: super(SeamusOpenSandboxBackend, self).upload_files(files)
            ),
        )
        if any(r.error and "SANDBOX_NOT_FOUND" in r.error for r in responses):
            active_id = (
                getattr(self._active_sandbox, "id", None)
                if self._active_sandbox is not None
                else None
            )
            self._reset_stale_sandbox(expected_sandbox_id=active_id)
            return cast(list[FileUploadResponse], super().upload_files(files))
        return responses

    def download_files(self, paths: list[str]) -> list[FileDownloadResponse]:
        """Download files from the sandbox, recovering once if the remote sandbox vanished."""
        responses = cast(
            list[FileDownloadResponse],
            self.run_with_recovery(
                lambda: super(SeamusOpenSandboxBackend, self).download_files(paths)
            ),
        )
        if any(r.error and "SANDBOX_NOT_FOUND" in r.error for r in responses):
            active_id = (
                getattr(self._active_sandbox, "id", None)
                if self._active_sandbox is not None
                else None
            )
            self._reset_stale_sandbox(expected_sandbox_id=active_id)
            return cast(list[FileDownloadResponse], super().download_files(paths))
        return responses

    def destroy(self) -> None:
        """Terminate the remote sandbox container and release local HTTP resources."""
        from seamus.harness.git_shim import revoke_git_rpc_token

        with self._lifecycle_lock:
            revoke_git_rpc_token(self.session_id)
            with contextlib.suppress(Exception):
                from seamus.harness.dind import DindSidecarManager

                DindSidecarManager().destroy_sidecar(self.session_id)
            if self._active_sandbox is not None:
                try:
                    self._active_sandbox.destroy()
                except Exception:
                    logger.exception(
                        "Failed to destroy OpenSandbox for session %s", self.session_id
                    )
                finally:
                    self._active_sandbox = None
                    self._toolchains_reconciled = False
                    self._probed_catalog = None

    def close(self) -> None:
        """Close local HTTP resources without terminating the remote sandbox."""
        with self._lifecycle_lock:
            if self._active_sandbox is not None:
                try:
                    self._active_sandbox.close()
                except Exception:
                    logger.exception(
                        "Failed to close OpenSandbox transport for session %s", self.session_id
                    )

    def __repr__(self) -> str:
        active_id: Any = self._active_sandbox.id if self._active_sandbox is not None else None
        return (
            f"SeamusOpenSandboxBackend(agent_id={self.agent_id!r}, "
            f"session_id={self.session_id!r}, workdir={self.settings.workdir!r}, "
            f"sandbox_id={active_id!r})"
        )
