"""One-shot LLM invocation engine for non-agentic background daemons."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import Runnable
from langchain_core.runnables.config import RunnableConfig, var_child_runnable_config
from pydantic import SecretStr

from seamus.config.models import InferenceConfig, InferenceFormat
from seamus.harness.daemons.parser import parse_loose_slug
from seamus.harness.usage import OpenRouterRequestContext, RawUsage, get_pricing_catalog

if TYPE_CHECKING:
    pass

logger = logging.getLogger(__name__)


async def flush_runner_usage(runner: Any) -> None:
    """Flush buffered usage on ``runner`` if it exposes an async ``flush_usage`` method."""
    flush_fn = getattr(runner, "flush_usage", None)
    if callable(flush_fn):
        res = flush_fn()
        if inspect.isawaitable(res):
            await res


async def _ainvoke_isolated(llm: Any, messages: list[Any]) -> Any:
    """Invoke a daemon LLM without inheriting parent LangGraph callbacks or streaming.

    Daemons such as ``ChatPromptPrepSupervisor``, ``ChatSupervisionSupervisor``, and
    ``PlanExecuteSupervisor`` run inside LangGraph middleware hooks during
    ``astream_events``. Without clearing ``var_child_runnable_config`` and passing an
    empty callback list, ``llm.ainvoke`` inherits the outer graph's event-stream
    callback handler and leaks daemon text chunks into the session's assistant stream.
    """
    token = var_child_runnable_config.set(None)
    try:
        if isinstance(llm, Runnable):
            return await llm.ainvoke(
                messages,
                config=RunnableConfig(callbacks=[], tags=[], metadata={}),
            )
        return await llm.ainvoke(messages)
    finally:
        var_child_runnable_config.reset(token)


def format_daemon_prompt(instructions: str, input_payload: str) -> str:
    """Format the plain-prefill prompt sent to a one-shot daemon model."""
    return f"Instructions:\n{instructions.strip()}\n\nInput:\n{input_payload.strip()}\n\nOutput:\n"


async def _invoke_steerable_daemon(
    provider: InferenceConfig,
    model: str,
    instructions: str,
    input_payload: str,
    occupied_slugs: set[str] | None,
    instance_id: str | None,
    raw: bool = False,
) -> tuple[str | None, str | None]:
    """Execute a daemon prompt against a steerable (scripted) model."""
    from seamus.harness.steerable import (
        DEFAULT_STEERABLE_MODEL_NAME,
        build_steerable_model,
        daemon_instance_id,
    )

    resolved_instance_id = instance_id or daemon_instance_id("default")
    llm = build_steerable_model(
        instance_id=resolved_instance_id,
        role="daemon",
        config=provider.steerable,
        model_name=model or DEFAULT_STEERABLE_MODEL_NAME,
    )

    prompt_text = format_daemon_prompt(instructions, input_payload)

    try:
        response = await _ainvoke_isolated(llm, [HumanMessage(content=prompt_text)])
        raw_output = response.content
        if isinstance(raw_output, list):
            raw_output = " ".join(str(item) for item in raw_output)

        reasoning = response.additional_kwargs.get("reasoning_content")
        if reasoning is not None:
            reasoning = str(reasoning)
        if raw:
            logger.info(
                "Steerable daemon invoked on instance %s; raw output: %r",
                resolved_instance_id,
                raw_output,
            )
            return str(raw_output).strip(), reasoning

        slug = parse_loose_slug(str(raw_output), occupied_slugs=occupied_slugs)
        logger.info(
            "Steerable daemon invoked on instance %s; raw output: %r; parsed slug: %r",
            resolved_instance_id,
            raw_output,
            slug,
        )
        return slug, reasoning
    except Exception:
        logger.exception("Steerable daemon invocation failed on instance %s", resolved_instance_id)
        return None, None


async def invoke_daemon(
    provider: InferenceConfig,
    model: str,
    instructions: str,
    input_payload: str,
    occupied_slugs: set[str] | None = None,
    fallback_credential_id: str | None = None,
    steerable_instance_id: str | None = None,
    raw: bool = False,
    usage_sink: Callable[[RawUsage], None] | None = None,
    openrouter_context: OpenRouterRequestContext | None = None,
) -> tuple[str | None, str | None]:
    """Execute a one-shot plain-prefill daemon prompt against the specified provider and model.

    Format:
    Instructions:
    {instructions}

    Input:
    {input_payload}

    Output:
    """
    import os

    from seamus.harness.runner import ReasoningChatOpenAI, _ensure_ollama_model

    if provider.format == InferenceFormat.STEERABLE:
        return await _invoke_steerable_daemon(
            provider=provider,
            model=model,
            instructions=instructions,
            input_payload=input_payload,
            occupied_slugs=occupied_slugs,
            instance_id=steerable_instance_id,
            raw=raw,
        )

    api_key = ""
    base_url = provider.base_url or "https://openrouter.ai/api/v1"
    cred_id = (provider.credential or fallback_credential_id or "").strip()

    if provider.format == InferenceFormat.OLLAMA or "11434" in base_url:
        try:
            base_url = _ensure_ollama_model(base_url, model)
        except Exception:
            logger.exception("Failed to probe/ensure Ollama model for daemon: %s", model)
            return None, None
        api_key = "ollama"
        if not base_url.rstrip("/").endswith("/v1"):
            base_url = f"{base_url.rstrip('/')}/v1"
    else:
        if cred_id:
            try:
                from seamus.credentials import get_credential_resolver

                api_key, _ = await get_credential_resolver().resolve_api_token_async(cred_id)
            except Exception as exc:
                logger.warning(
                    "Daemon invocation skipped for model %s: credential '%s' failed (%s)",
                    model,
                    cred_id,
                    exc,
                )
                return None, None
        else:
            env_key = (
                os.getenv("OPENROUTER_API_KEY", "").strip()
                or os.getenv("OPEN_ROUTER_API_KEY", "").strip()
            )
            if env_key:
                api_key = env_key
            else:
                logger.warning(
                    "Daemon invocation skipped for model %s: missing credential for %s",
                    model,
                    base_url,
                )
                return None, None

    if provider.format == InferenceFormat.OPENROUTER:
        await get_pricing_catalog().ensure_loaded(base_url=base_url)

    prompt_text = format_daemon_prompt(instructions, input_payload)

    try:
        llm = ReasoningChatOpenAI(
            model=model,
            api_key=SecretStr(api_key),
            base_url=base_url,
            temperature=0.0,
            stream_usage=True,
        )
        llm._provider_format = provider.format
        llm._usage_sink = usage_sink
        llm._openrouter_request_context = (
            openrouter_context if provider.format == InferenceFormat.OPENROUTER else None
        )
        response = await _ainvoke_isolated(llm, [HumanMessage(content=prompt_text)])
        raw_output = response.content
        if isinstance(raw_output, list):
            raw_output = " ".join(str(item) for item in raw_output)

        reasoning = response.additional_kwargs.get("reasoning_content")
        if reasoning is not None:
            reasoning = str(reasoning)
        if raw:
            logger.info(
                "Daemon invoked with model %s; raw output: %r",
                model,
                raw_output,
            )
            return str(raw_output).strip(), reasoning

        slug = parse_loose_slug(str(raw_output), occupied_slugs=occupied_slugs)
        logger.info(
            "Daemon invoked with model %s; raw output: %r; parsed slug: %r",
            model,
            raw_output,
            slug,
        )
        return slug, reasoning
    except Exception:
        logger.exception("Daemon invocation failed with model %s", model)
        return None, None
