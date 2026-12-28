"""One-shot LLM invocation engine for non-agentic background daemons."""

from __future__ import annotations

import inspect
import logging
from collections.abc import Callable
from typing import TYPE_CHECKING, Any

from langchain_core.messages import HumanMessage
from langchain_core.runnables import Runnable
from langchain_core.runnables.config import RunnableConfig, var_child_runnable_config

from seamus.config.models import InferenceConfig, InferenceFormat
from seamus.harness.daemons.parser import parse_loose_slug
from seamus.harness.usage import OpenRouterRequestContext, RawUsage
from seamus.providers import ModelBuildOptions, get_provider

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

    from seamus.harness.steerable import DEFAULT_STEERABLE_MODEL_NAME, daemon_instance_id

    inference_provider = get_provider(provider)
    api_key = ""
    cred_id = (provider.credential or fallback_credential_id or "").strip()

    if inference_provider.requires_api_key():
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
                    provider.base_url,
                )
                return None, None

    await inference_provider.ensure_ready()

    resolved_model = model or (
        DEFAULT_STEERABLE_MODEL_NAME if provider.provider == InferenceFormat.STEERABLE else model
    )
    options = ModelBuildOptions(
        api_key=api_key,
        temperature=0.0,
        stream_usage=True,
        usage_sink=usage_sink,
        openrouter_context=(
            openrouter_context if provider.provider == InferenceFormat.OPENROUTER else None
        ),
        steerable_instance_id=steerable_instance_id or daemon_instance_id("default"),
        steerable_role="daemon",
    )

    try:
        llm = inference_provider.get_model(resolved_model, options=options)
    except Exception:
        logger.exception("Failed to initialize %s model for daemon: %s", provider.provider, model)
        return None, None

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
