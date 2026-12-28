"""Dedicated Ollama local model provider implementation."""

from __future__ import annotations

import json
import logging
import urllib.error
import urllib.request
from collections.abc import Mapping
from decimal import Decimal
from typing import Any

import httpx
from pydantic import SecretStr

from seamus.config.models import InferenceConfig, InferenceFormat, ReasoningEffort
from seamus.providers.base import (
    InferenceProvider,
    Modality,
    ModelBuildOptions,
    ModelInfo,
    ModelModalities,
)
from seamus.providers.chat_model import ReasoningChatOpenAI

logger = logging.getLogger(__name__)

DEFAULT_OLLAMA_BASE_URL = "http://localhost:11434/v1"
OLLAMA_UPSTREAM_TAGS_URL = "https://ollama.com/api/tags"


def _candidate_ollama_urls(base_url: str) -> list[str]:
    """Return candidate base URLs, adding Docker service/host fallbacks for loopback."""
    candidates = [base_url]
    parsed_base = base_url.strip().rstrip("/")
    if "localhost" in parsed_base or "127.0.0.1" in parsed_base:
        docker_service_url = parsed_base.replace("localhost", "ollama").replace(
            "127.0.0.1", "ollama"
        )
        if docker_service_url not in candidates:
            candidates.append(docker_service_url)
        docker_host_url = parsed_base.replace("localhost", "host.docker.internal").replace(
            "127.0.0.1", "host.docker.internal"
        )
        if docker_host_url not in candidates:
            candidates.append(docker_host_url)
    return candidates


def _strip_v1(url: str) -> str:
    return url.strip().rstrip("/").removesuffix("/v1").rstrip("/")


def ensure_ollama_model(base_url: str, model_name: str) -> str:
    """Perform healthcheck on Ollama and ensure model is running / loaded into memory.

    Returns the effective base URL (auto-resolving localhost to internal docker
    service ``ollama`` or ``host.docker.internal`` if running in a container).
    """
    candidates = _candidate_ollama_urls(base_url)

    last_exc: Exception | None = None
    for cand in candidates:
        ollama_base = _strip_v1(cand)
        try:
            req = urllib.request.Request(
                f"{ollama_base}/api/generate",
                data=json.dumps({"model": model_name}).encode("utf-8"),
                headers={"Content-Type": "application/json"},
            )
            with urllib.request.urlopen(req, timeout=30) as resp:
                data = json.loads(resp.read().decode("utf-8"))
                if isinstance(data, dict) and "error" in data:
                    err_msg = str(data["error"])
                    if "not found" in err_msg.lower():
                        try:
                            pull_req = urllib.request.Request(
                                f"{ollama_base}/api/pull",
                                data=json.dumps({"model": model_name, "stream": False}).encode(
                                    "utf-8"
                                ),
                                headers={"Content-Type": "application/json"},
                            )
                            with urllib.request.urlopen(pull_req, timeout=600):
                                pass
                            with urllib.request.urlopen(req, timeout=60) as retry_resp:
                                retry_data = json.loads(retry_resp.read().decode("utf-8"))
                                if isinstance(retry_data, dict) and "error" in retry_data:
                                    raise RuntimeError(
                                        f"Failed to run model '{model_name}' on Ollama after pull: "
                                        f"{retry_data['error']}"
                                    )
                                return cand
                        except Exception as pull_exc:
                            raise RuntimeError(
                                f"Failed to pull and run model '{model_name}' on Ollama: {pull_exc}"
                            ) from pull_exc
                    raise RuntimeError(
                        f"Failed to run model '{model_name}' on Ollama: {data['error']}"
                    )
            return cand
        except urllib.error.HTTPError as exc:
            err_msg = ""
            try:
                err_data = json.loads(exc.read().decode("utf-8"))
                if isinstance(err_data, dict):
                    err_msg = str(err_data.get("error", ""))
            except Exception:
                err_msg = str(exc)

            if exc.code == 404 and "not found" in err_msg.lower():
                try:
                    pull_req = urllib.request.Request(
                        f"{ollama_base}/api/pull",
                        data=json.dumps({"model": model_name, "stream": False}).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    with urllib.request.urlopen(pull_req, timeout=600):
                        pass
                    with urllib.request.urlopen(req, timeout=60) as retry_resp:
                        retry_data = json.loads(retry_resp.read().decode("utf-8"))
                        if isinstance(retry_data, dict) and "error" in retry_data:
                            raise RuntimeError(
                                f"Failed to run model '{model_name}' on Ollama after pull: "
                                f"{retry_data['error']}"
                            )
                        return cand
                except Exception as pull_exc:
                    raise RuntimeError(
                        f"Failed to pull and run model '{model_name}' on Ollama: {pull_exc}"
                    ) from pull_exc

            raise RuntimeError(
                f"Failed to run model '{model_name}' on Ollama: {err_msg or exc}"
            ) from exc
        except urllib.error.URLError as exc:
            last_exc = exc
            continue

    ollama_base = _strip_v1(base_url)
    raise RuntimeError(
        f"Ollama healthcheck failed at {ollama_base}. "
        f"Ensure Ollama is running in background. If Seamus backend is running inside Docker "
        f"and Ollama is on the host, ensure Ollama is listening on all interfaces "
        f"(set OLLAMA_HOST=0.0.0.0): {last_exc}"
        f"Ensure Ollama is running (e.g. docker-compose 'ollama' service "
        f"or local daemon): {last_exc}"
    ) from last_exc


class OllamaProvider(InferenceProvider):
    """Inference provider for local Ollama instances."""

    def __init__(
        self,
        config: InferenceConfig,
        *,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        super().__init__(config)
        self._http_client = http_client

    @property
    def kind(self) -> InferenceFormat:
        """Return ``InferenceFormat.OLLAMA``."""
        return InferenceFormat.OLLAMA

    def requires_api_key(self) -> bool:
        """Local Ollama does not require an API key."""
        return False

    def requires_model_identifier(self) -> bool:
        """Ollama requires a model identifier."""
        return True

    def effective_base_url(self) -> str:
        """Return the configured Ollama base URL, falling back to localhost."""
        raw = (self._config.base_url or "").strip()
        return raw or DEFAULT_OLLAMA_BASE_URL

    async def _fetch_tags(self, tags_url: str) -> list[tuple[str, list[str]]] | None:
        try:
            if self._http_client is not None:
                resp = await self._http_client.get(tags_url)
                resp.raise_for_status()
                payload = resp.json()
            else:
                async with httpx.AsyncClient(timeout=5.0) as client:
                    resp = await client.get(tags_url)
                    resp.raise_for_status()
                    payload = resp.json()
            models_raw = payload.get("models") if isinstance(payload, Mapping) else None
            if isinstance(models_raw, list):
                parsed: list[tuple[str, list[str]]] = []
                for item in models_raw:
                    if not isinstance(item, Mapping):
                        continue
                    name = item.get("name")
                    if not isinstance(name, str) or not name.strip():
                        continue
                    raw_caps = item.get("capabilities")
                    caps = (
                        [str(c).strip().lower() for c in raw_caps if isinstance(c, str)]
                        if isinstance(raw_caps, list)
                        else []
                    )
                    parsed.append((name, caps))
                return parsed
        except Exception:
            logger.debug("Failed to query Ollama tags at %s", tags_url, exc_info=True)
        return None

    async def list_models(self, *, include_remote: bool = False) -> list[ModelInfo]:
        """List locally pulled Ollama models, optionally including upstream library models."""
        by_name: dict[str, set[str]] = {}
        order: list[str] = []

        for cand in _candidate_ollama_urls(self.effective_base_url()):
            local_entries = await self._fetch_tags(f"{_strip_v1(cand)}/api/tags")
            if local_entries is not None:
                for name, caps in local_entries:
                    if name not in by_name:
                        by_name[name] = set()
                        order.append(name)
                    by_name[name].update(caps)
                break

        if include_remote:
            remote_entries = await self._fetch_tags(OLLAMA_UPSTREAM_TAGS_URL)
            if remote_entries is not None:
                for name, caps in remote_entries:
                    if name not in by_name:
                        by_name[name] = set()
                        order.append(name)
                    by_name[name].update(caps)

        models: list[ModelInfo] = []
        for name in order:
            cap_set = by_name[name]
            input_mods = [Modality.TEXT, Modality.IMAGE] if "vision" in cap_set else [Modality.TEXT]
            models.append(
                ModelInfo(
                    name=name,
                    pricing=None,
                    modalities=ModelModalities(
                        input=input_mods,
                        output=[Modality.TEXT],
                        tool_result=[Modality.TEXT],
                    ),
                )
            )
        return models

    def get_model(
        self,
        model_name: str,
        *,
        options: ModelBuildOptions | None = None,
    ) -> ReasoningChatOpenAI:
        """Ensure the Ollama model is loaded and return a ``ReasoningChatOpenAI``."""
        opts = options or ModelBuildOptions()
        resolved_base = ensure_ollama_model(self.effective_base_url(), model_name)
        if not resolved_base.rstrip("/").endswith("/v1"):
            resolved_base = f"{resolved_base.rstrip('/')}/v1"

        api_key = opts.api_key or "ollama"
        reasoning_effort = opts.reasoning_effort
        if reasoning_effort is None and self._config.reasoning_effort != ReasoningEffort.DEFAULT:
            reasoning_effort = self._config.reasoning_effort.value

        kwargs: dict[str, Any] = {
            "model": model_name,
            "api_key": SecretStr(api_key),
            "base_url": resolved_base,
            "stream_usage": opts.stream_usage,
            "max_retries": opts.max_retries,
        }
        if reasoning_effort is not None:
            kwargs["reasoning_effort"] = reasoning_effort
        if opts.temperature is not None:
            kwargs["temperature"] = opts.temperature

        llm = ReasoningChatOpenAI(**kwargs)
        llm._provider_format = InferenceFormat.OLLAMA
        llm._usage_sink = opts.usage_sink
        llm._openrouter_request_context = None
        return llm

    def estimate_price(
        self,
        model_name: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal | None:
        """Local Ollama inference has no monetary price estimate."""
        return None

    def get_model_link(self, model_name: str) -> str | None:
        """Return the upstream Ollama library URL for ``model_name``."""
        cleaned = model_name.strip()
        if not cleaned:
            return None
        canonical = cleaned.split(":", 1)[0]
        if not canonical:
            return None
        return f"https://ollama.com/library/{canonical}"
