"""Sandbox toolchain manifests, reconciliation commands, and the capability catalog.

This module is deliberately free of I/O and of harness container access so that both the
sandbox backend (which reconciles a container) and the system-prompt builder (which is
assembled before any container exists) can import it without cycles.
"""

from __future__ import annotations

import json
import logging
import shlex
from typing import Any, Literal

from pydantic import BaseModel, Field

from seamus.config.models import ToolchainManifest

logger = logging.getLogger(__name__)

TOOLCHAINS_BIN = "/usr/local/bin/seamus-toolchains"

CATALOG_CAP_ENTRIES = 32
CATALOG_CAP_CHARS = 4096

# A genuinely missing version triggers a network install (Java ~350 MB, Node ~50 MB,
# Python ~35 MB), so reconciliation must be bounded far above ordinary command timeouts.
TOOLCHAIN_RECONCILE_TIMEOUT = 900
TOOLCHAIN_DESCRIBE_TIMEOUT = 60

# Manager attribution and curated one-liners for the zero-I/O declarative tier, ordered to
# match `opensandbox/tool-catalog.json` so tier 1 and tier 2 read identically.
BUILTIN_TOOL_MANAGERS: dict[str, str] = {
    "python3": "pyenv",
    "pip": "pyenv",
    "uv": "uv",
    "uvx": "uv",
    "node": "nvm",
    "npm": "nvm",
    "java": "sdkman",
    "javac": "sdkman",
    "sdk": "sdkman",
    "pyenv": "pyenv",
    "nvm": "nvm",
    "jq": "apt",
    "curl": "apt",
    "tree": "apt",
    "gcc": "apt",
    "make": "apt",
}

BUILTIN_TOOL_DESCRIPTIONS: dict[str, str] = {
    "python3": "Version-managed CPython interpreter (pyenv)",
    "pip": "Python package installer for the selected interpreter",
    "uv": "Fast Python package and project manager",
    "uvx": "Run a Python tool in a throwaway environment",
    "node": "Version-managed Node.js runtime (nvm)",
    "npm": "Node.js package manager bundled with the selected Node",
    "java": "Version-managed JDK (SDKMAN)",
    "javac": "Java compiler from the selected JDK",
    "sdk": "SDKMAN version manager for JVM toolchains",
    "pyenv": "Python version manager",
    "nvm": "Node.js version manager",
    "jq": "Command-line JSON processor",
    "curl": "HTTP client",
    "tree": "Recursive directory listing",
    "gcc": "C compiler from build-essential",
    "make": "Build automation tool",
    "git": "Harness-mediated Git RPC shim (not native git)",
}


class SandboxToolInfo(BaseModel):
    """A single available command with its resolved version and usage synopsis."""

    name: str
    manager: str
    version: str | None = None
    usage: str | None = None
    description: str | None = None
    missing: bool | None = None


class ToolchainCatalog(BaseModel):
    """Deterministic description of the toolchains available in the sandbox."""

    source: Literal["declarative", "probed"]
    managers: dict[str, str] | None = None
    tools: list[SandboxToolInfo] = Field(default_factory=list)
    truncated: bool | None = None


def build_reconcile_command(
    manifest: ToolchainManifest,
    *,
    verify: bool = False,
    allow_install: bool = True,
) -> str:
    """Build the shell command that reconciles a sandbox to `manifest`."""
    parts = [
        shlex.quote(TOOLCHAINS_BIN),
        "verify" if verify else "ensure",
        "--java",
        shlex.quote(manifest.java),
        "--python",
        shlex.quote(manifest.python),
        "--node",
        shlex.quote(manifest.node),
    ]
    if not verify and not allow_install:
        parts.append("--no-install")
    return " ".join(parts)


def build_verify_command(manifest: ToolchainManifest) -> str:
    """Build the probe-only command that verifies a reconciled sandbox."""
    return build_reconcile_command(manifest, verify=True)


def build_describe_command() -> str:
    """Build the command that emits the probed capability catalog as JSON."""
    return f"{shlex.quote(TOOLCHAINS_BIN)} describe --json"


def _managed_versions(manifest: ToolchainManifest) -> dict[str, str]:
    """Map catalog tool names to the manifest version that manages them."""
    versions: dict[str, str] = {}
    for name, manager in BUILTIN_TOOL_MANAGERS.items():
        if manager == "pyenv" and name in ("python3", "pip"):
            versions[name] = manifest.python
        elif manager == "nvm":
            versions[name] = manifest.node
        elif manager == "sdkman" and name in ("java", "javac"):
            versions[name] = manifest.java
    return versions


def build_declarative_catalog(manifest: ToolchainManifest) -> ToolchainCatalog:
    """Build the zero-I/O capability catalog from a manifest and curated descriptions."""
    versions = _managed_versions(manifest)
    return ToolchainCatalog(
        source="declarative",
        tools=[
            SandboxToolInfo(
                name=name,
                manager=manager,
                version=versions.get(name),
                description=BUILTIN_TOOL_DESCRIPTIONS.get(name),
            )
            for name, manager in BUILTIN_TOOL_MANAGERS.items()
        ],
    )


def _coerce_tool(raw: Any) -> SandboxToolInfo | None:
    if not isinstance(raw, dict):
        return None
    raw_name = raw.get("name")
    if not isinstance(raw_name, str) or not raw_name.strip():
        return None
    name = raw_name.strip()
    raw_manager = raw.get("manager")
    manager = raw_manager.strip() if isinstance(raw_manager, str) and raw_manager.strip() else None
    version = raw.get("version")
    usage = raw.get("usage")
    missing = raw.get("missing")
    return SandboxToolInfo(
        name=name,
        manager=manager or "unknown",
        version=version if isinstance(version, str) and version.strip() else None,
        usage=usage if isinstance(usage, str) and usage.strip() else None,
        description=BUILTIN_TOOL_DESCRIPTIONS.get(name),
        missing=missing if isinstance(missing, bool) else None,
    )


def parse_describe_output(output: str) -> ToolchainCatalog | None:
    """Parse `seamus-toolchains describe --json` output into a probed catalog.

    Returns `None` for malformed input so the caller can keep the declarative tier.
    """
    if not output or not output.strip():
        return None
    try:
        payload = json.loads(output)
    except (TypeError, ValueError):
        logger.debug("Malformed toolchain describe payload", exc_info=True)
        return None
    if not isinstance(payload, dict):
        return None
    raw_tools = payload.get("tools")
    if not isinstance(raw_tools, list):
        return None

    tools = [tool for tool in (_coerce_tool(raw) for raw in raw_tools) if tool is not None]
    if not tools:
        return None

    managers: dict[str, str] | None = None
    raw_managers = payload.get("managers")
    if isinstance(raw_managers, dict):
        collected = {
            key: value
            for key, value in raw_managers.items()
            if isinstance(key, str) and key and isinstance(value, str) and value
        }
        managers = collected or None

    return ToolchainCatalog(source="probed", managers=managers, tools=tools)


def _entry_cost(tool: SandboxToolInfo) -> int:
    return (
        sum(len(field) for field in (tool.name, tool.manager, tool.version or "", tool.usage or ""))
        + len(tool.description or "")
        + 40
    )


def apply_catalog_caps(catalog: ToolchainCatalog) -> ToolchainCatalog:
    """Bound catalog size so the prompt section cannot grow without limit."""
    tools = list(catalog.tools)
    truncated: bool | None = None
    if len(tools) > CATALOG_CAP_ENTRIES:
        tools = tools[:CATALOG_CAP_ENTRIES]
        truncated = True

    total = 0
    kept: list[SandboxToolInfo] = []
    for tool in tools:
        cost = _entry_cost(tool)
        if kept and total + cost > CATALOG_CAP_CHARS:
            truncated = True
            break
        kept.append(tool)
        total += cost

    return ToolchainCatalog(
        source=catalog.source,
        managers=dict(catalog.managers) if catalog.managers else None,
        tools=kept,
        truncated=truncated,
    )
