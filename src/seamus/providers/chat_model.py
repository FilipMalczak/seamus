"""OpenAI-compatible LangChain chat model preserving reasoning and usage telemetry."""

from __future__ import annotations

import logging
from collections.abc import Callable, Mapping
from typing import Any

from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_openai import ChatOpenAI
from pydantic import PrivateAttr

from seamus.config.models import InferenceFormat
from seamus.harness.usage import (
    OpenRouterRequestContext,
    RawUsage,
    UsageSource,
    has_meaningful_usage,
    normalize_raw_usage,
)

logger = logging.getLogger(__name__)


def _extract_reasoning_text(payload: Mapping[str, Any]) -> str | None:
    """Extract reasoning text from OpenAI-compatible or OpenRouter message/delta payloads."""
    for key in ("reasoning", "reasoning_content"):
        val = payload.get(key)
        if isinstance(val, str) and val:
            return val

    details = payload.get("reasoning_details")
    if isinstance(details, list):
        parts: list[str] = []
        for item in details:
            if isinstance(item, Mapping):
                text = item.get("text") or item.get("summary")
                if isinstance(text, str) and text:
                    parts.append(text)
        if parts:
            return "".join(parts)

    return None


def _normalize_wire_messages(messages: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Ensure wire messages start with a user turn (after system) and never end on assistant."""
    if not messages:
        return [{"role": "user", "content": "Continue."}]

    normalized = [dict(m) for m in messages]
    sys_end = 0
    while sys_end < len(normalized) and normalized[sys_end].get("role") in ("system", "developer"):
        sys_end += 1

    if sys_end >= len(normalized):
        normalized.append({"role": "user", "content": "Continue."})
        return normalized

    if normalized[sys_end].get("role") != "user":
        normalized.insert(
            sys_end,
            {"role": "user", "content": "Continue from the previous phase context."},
        )

    if normalized[-1].get("role") == "assistant":
        normalized.append({"role": "user", "content": "Continue."})

    return normalized


def _is_anthropic_model(model_name: str | None) -> bool:
    """Return True if ``model_name`` targets an Anthropic Claude model."""
    normalized = (model_name or "").strip().lower()
    if not normalized:
        return False
    return normalized.startswith("anthropic/") or "claude" in normalized


def _with_ephemeral_cache_control(message: Mapping[str, Any]) -> dict[str, Any]:
    """Return a shallow-copied wire message with Anthropic ephemeral ``cache_control``."""
    updated = dict(message)
    content = updated.get("content")
    if isinstance(content, str):
        if content:
            updated["content"] = [
                {"type": "text", "text": content, "cache_control": {"type": "ephemeral"}}
            ]
        return updated
    if isinstance(content, list) and content:
        blocks = [dict(b) if isinstance(b, Mapping) else b for b in content]
        for idx in range(len(blocks) - 1, -1, -1):
            if isinstance(blocks[idx], dict):
                blocks[idx]["cache_control"] = {"type": "ephemeral"}
                break
        updated["content"] = blocks
    return updated


def _apply_openrouter_anthropic_caching(
    messages: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    """Attach ``cache_control`` breakpoints to system prompt and penultimate turn."""
    if not messages:
        return messages
    result = [dict(m) for m in messages]
    breakpoints = 0
    for idx, msg in enumerate(result):
        if msg.get("role") in ("system", "developer") and breakpoints < 2:
            result[idx] = _with_ephemeral_cache_control(msg)
            breakpoints += 1
    if len(result) >= 2 and breakpoints < 4:
        # Cache the growing conversation prefix up to the turn before the latest message.
        target_idx = len(result) - 2
        if result[target_idx].get("role") not in ("system", "developer"):
            result[target_idx] = _with_ephemeral_cache_control(result[target_idx])
    return result


class ReasoningChatOpenAI(ChatOpenAI):
    """ChatOpenAI subclass preserving reasoning fields, usage capture, and OpenRouter context."""

    _usage_sink: Callable[[RawUsage], None] | None = PrivateAttr(default=None)
    _provider_format: InferenceFormat = PrivateAttr(default=InferenceFormat.OPENROUTER)
    _openrouter_request_context: OpenRouterRequestContext | None = PrivateAttr(default=None)
    _seed_value: int | None = PrivateAttr(default=None)
    _seed_enabled: bool = PrivateAttr(default=False)

    def _get_request_payload(
        self,
        input_: Any,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict[str, Any]:
        payload: dict[str, Any] = super()._get_request_payload(input_, stop=stop, **kwargs)
        wire_msgs = payload.get("messages")
        if isinstance(wire_msgs, list):
            normalized = _normalize_wire_messages(wire_msgs)
            if self._provider_format == InferenceFormat.OPENROUTER and _is_anthropic_model(
                self.model_name
            ):
                normalized = _apply_openrouter_anthropic_caching(normalized)
            payload["messages"] = normalized
        if (
            self._seed_enabled
            and self._seed_value is not None
            and self._provider_format == InferenceFormat.OPENROUTER
        ):
            payload["seed"] = self._seed_value
        if (
            self._provider_format == InferenceFormat.OPENROUTER
            and self._openrouter_request_context is not None
        ):
            user_id, extra = self._openrouter_request_context.to_request_fields()
            payload["user"] = user_id
            existing_extra = payload.get("extra_body")
            merged_extra = dict(existing_extra) if isinstance(existing_extra, Mapping) else {}
            merged_extra.update(extra)
            payload["extra_body"] = merged_extra
        return payload

    def _emit_raw_usage(
        self,
        raw_usage: Any,
        *,
        usage_source: UsageSource,
        generation_id: Any,
    ) -> None:
        if self._usage_sink is None or not has_meaningful_usage(raw_usage):
            return
        try:
            normalized = normalize_raw_usage(
                raw_usage,
                provider_format=self._provider_format,
                model=self.model_name or "",
                usage_source=usage_source,
                generation_id=str(generation_id) if generation_id else None,
            )
            self._usage_sink(normalized)
        except Exception:
            logger.debug("Failed to emit normalized LLM usage", exc_info=True)

    def _convert_chunk_to_generation_chunk(
        self,
        chunk: dict[str, Any],
        default_chunk_class: type,
        base_generation_info: dict[str, Any] | None,
    ) -> ChatGenerationChunk | None:
        gen_chunk = super()._convert_chunk_to_generation_chunk(
            chunk, default_chunk_class, base_generation_info
        )
        nested = chunk.get("chunk")
        nested_map = nested if isinstance(nested, Mapping) else {}
        raw_usage = chunk.get("usage") or nested_map.get("usage")
        gen_id = chunk.get("id") or nested_map.get("id")
        self._emit_raw_usage(raw_usage, usage_source="stream", generation_id=gen_id)
        if gen_chunk is not None:
            choices = chunk.get("choices") or nested_map.get("choices") or []
            if choices and isinstance(choices[0], Mapping):
                delta = choices[0].get("delta")
                if isinstance(delta, Mapping):
                    reasoning_text = _extract_reasoning_text(delta)
                    if reasoning_text:
                        gen_chunk.message.additional_kwargs["reasoning_content"] = reasoning_text
        return gen_chunk

    def _create_chat_result(
        self,
        response: dict[str, Any] | Any,
        generation_info: dict[str, Any] | None = None,
    ) -> ChatResult:
        result = super()._create_chat_result(response, generation_info)
        response_dict: Mapping[str, Any] = (
            response
            if isinstance(response, Mapping)
            else response.model_dump(
                exclude={"choices": {"__all__": {"message": {"parsed"}}}},
                warnings=False,
            )
            if hasattr(response, "model_dump")
            else {}
        )
        self._emit_raw_usage(
            response_dict.get("usage"),
            usage_source="response",
            generation_id=response_dict.get("id"),
        )
        choices = response_dict.get("choices") or []
        for choice, gen in zip(choices, result.generations, strict=False):
            if isinstance(choice, Mapping):
                msg_dict = choice.get("message")
                if isinstance(msg_dict, Mapping):
                    reasoning_text = _extract_reasoning_text(msg_dict)
                    if reasoning_text:
                        gen.message.additional_kwargs["reasoning_content"] = reasoning_text
        return result
