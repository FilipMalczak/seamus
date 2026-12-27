"""Session agent execution runner, DeepAgent lifecycle, and AG-UI event broadcasting."""

import asyncio
import contextlib
import gc
import hashlib
import json
import logging
import os
import time
import traceback
import urllib.error
import urllib.request
from collections.abc import AsyncGenerator, Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast
from uuid import UUID, uuid4

import logfire
from ag_ui.core.events import (
    EventType,
    TextMessageContentEvent,
    TextMessageEndEvent,
    TextMessageStartEvent,
)
from ag_ui.core.types import RunAgentInput, TextInputContent, UserMessage
from ag_ui.encoder import EventEncoder
from ag_ui_langgraph import LangGraphAgent
from deepagents import create_deep_agent
from langchain.agents.middleware import TodoListMiddleware
from langchain.agents.middleware.todo import (
    WRITE_TODOS_SYSTEM_PROMPT,
    WRITE_TODOS_TOOL_DESCRIPTION,
    PlanningState,
)
from langchain.agents.middleware.types import AgentMiddleware, ContextT, ResponseT
from langchain.tools import ToolRuntime
from langchain_core.messages import HumanMessage, ToolMessage
from langchain_core.outputs import ChatGenerationChunk, ChatResult
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import StructuredTool
from langchain_openai import ChatOpenAI
from langgraph.errors import GraphDrained, GraphRecursionError
from langgraph.runtime import RunControl
from langgraph.types import Command
from pydantic import BaseModel, Field, PrivateAttr, SecretStr, model_validator

from seamus.config.models import (
    AgentConfig,
    ArtifactsImplementation,
    HealthMode,
    InferenceConfig,
    InferenceFormat,
    ReasoningEffort,
    SkillsImplementation,
    SubagentsImplementation,
    TodoImplementation,
    WebSearchImplementation,
)
from seamus.config.settings import get_system_settings_store
from seamus.credentials import (
    ApiTokenCredential,
    CredentialResolutionError,
    SecretLeaf,
    get_credential_resolver,
    get_credential_store,
)
from seamus.domain.artifacts import (
    SUPERVISORY_MESSAGE_INDICATOR,
    SYNTHETIC_MESSAGE_INDICATOR,
    ArtifactManifest,
    ClickResult,
)
from seamus.domain.entities import (
    Agent,
    AgentStatus,
    Attempt,
    AttemptStatus,
    AttemptTrigger,
    Session,
    SessionStatus,
    Thread,
    resolve_thread_root_id_from_map,
)
from seamus.domain.modes import (
    ALL_HARNESS_TOOLS,
    ModeName,
    PlanPhase,
    normalize_mode_and_phase,
    resolve_available_harness_tools,
)
from seamus.domain.resolution import resolve_attempt
from seamus.domain.tool_events import EARLY_TOOL_RESULT_EVENT, TOOL_OUTPUT_CHUNK_EVENT
from seamus.harness.artifacts import (
    ArtifactBuilder,
    ArtifactResolver,
    FormBuilder,
    PlanBuilder,
    Question,
    QuestionItem,
    QuestionnaireBuilder,
    auto_declare_manifest_buttons,
    check_a2ui_surface_warnings,
    dispatch_button_click,
    normalize_a2ui_components,
    seed_default_artifacts,
    validate_a2ui_surface,
)
from seamus.harness.budget import (
    BudgetCheck,
    BudgetEvaluator,
    BudgetMiddleware,
)
from seamus.harness.chat_supervision import (
    ChatPrepScheduler,
    ChatPromptPrepSupervisor,
    ChatSupervisionScheduler,
    ChatSupervisionSupervisor,
    is_chat_supervision_active,
)
from seamus.harness.daemon_messages import (
    build_daemon_answer_events,
    daemon_info_from_event,
)
from seamus.harness.daemons.formatter import format_thread_history
from seamus.harness.execution_context import (
    collect_repo_git_snapshot,
    format_ground_truth_summary,
    format_todos_snapshot,
    read_active_plan_text,
)
from seamus.harness.health import (
    ErrorDisposition,
    HealthActionDecision,
    HealthJudgeAction,
    SessionHealthMiddleware,
    SessionHealthSupervisor,
    classify_provider_error,
    infer_tool_result_is_error,
)
from seamus.harness.health_judge import (
    find_last_successful_bubble,
    find_last_successful_bubble_across_attempts,
    invoke_health_judge,
)
from seamus.harness.plan_supervision import (
    PlanDiscussSupervisor,
    PlanExecuteScheduler,
    PlanExecuteSupervisor,
    PlanMakeSupervisor,
    PlanPhaseScheduler,
    format_supervisory_directive,
    is_plan_supervision_active,
)
from seamus.harness.prompt import (
    ActiveSkillPromptItem,
    AvailableSkillPromptItem,
    DynamicSystemPromptMiddleware,
    SkillsPromptDocument,
    build_effective_system_prompt,
    build_scaffold_prompt,
    discover_context_files,
)
from seamus.harness.sandbox import (
    SeamusOpenSandboxBackend,
    get_sandbox_settings,
)
from seamus.harness.skills import (
    DiscoveredSkill,
    SeamusSkillsMiddleware,
    discover_session_skills,
)
from seamus.harness.steerable import (
    SteerableChatModel,
    agent_instance_id,
    build_steerable_model,
    daemon_instance_id,
    get_steerable_registry,
)
from seamus.harness.supervision import SupervisionMiddleware
from seamus.harness.todos import (
    SeamusTodoMiddleware,
    render_plan_text,
)
from seamus.harness.usage import (
    DaemonKind,
    OpenRouterRequestContext,
    RawUsage,
    UsageBuffer,
    UsageRecord,
    UsageRole,
    UsageSource,
    get_pricing_catalog,
    has_meaningful_usage,
    normalize_raw_usage,
    resolve_usage_cost,
)
from seamus.harness.web_search import (
    WEB_SEARCH_TOOL_NAMES,
    get_web_search_tools,
)
from seamus.persistence import (
    STRUCTURAL_FLUSH_TYPES,
    GitCheckpointSaver,
    calculate_mount_paths,
    get_external_repo_manager,
    get_workspace_manager,
    is_persisted_event,
    normalize_event_type_name,
    serialize_event_for_storage,
    subagent_run_id_of,
)
from seamus.vault import get_default_vault_client

logger = logging.getLogger(__name__)

DEFAULT_RECURSION_LIMIT: int = 5000

CANCELLED_TOOL_RESULT_CONTENT: str = (
    f"{SYNTHETIC_MESSAGE_INDICATOR} Cancelled due to user interruption"
)


def _find_pending_tool_calls(messages: Sequence[Any]) -> list[tuple[str, str]]:
    """Return ordered (tool_call_id, name) pairs from AIMessages lacking a ToolMessage."""
    answered_ids: set[str] = set()
    for msg in messages:
        msg_type = getattr(msg, "type", None)
        tc_id = getattr(msg, "tool_call_id", None)
        if msg_type == "tool" and tc_id:
            answered_ids.add(str(tc_id))

    pending: list[tuple[str, str]] = []
    seen: set[str] = set()
    for msg in messages:
        if getattr(msg, "type", None) != "ai":
            continue
        for tc in getattr(msg, "tool_calls", None) or ():
            if isinstance(tc, Mapping):
                raw_id = tc.get("id")
                raw_name = tc.get("name")
            else:
                raw_id = getattr(tc, "id", None)
                raw_name = getattr(tc, "name", None)
            tc_id_str = str(raw_id or "").strip()
            if not tc_id_str or tc_id_str in answered_ids or tc_id_str in seen:
                continue
            seen.add(tc_id_str)
            pending.append((tc_id_str, str(raw_name or "")))
    return pending


def _find_pending_tool_calls_from_events(events: Sequence[Any]) -> list[tuple[str, str]]:
    """Fallback scan of AG-UI thread events for started tool calls missing TOOL_CALL_RESULT."""
    answered_ids: set[str] = set()
    started: list[tuple[str, str]] = []
    for ev in events:
        ev_type = normalize_event_type_name(ev)
        if isinstance(ev, Mapping):
            raw_id = ev.get("tool_call_id") or ev.get("toolCallId")
            raw_name = ev.get("tool_call_name") or ev.get("toolCallName") or ev.get("name")
        else:
            raw_id = getattr(ev, "tool_call_id", None) or getattr(ev, "toolCallId", None)
            raw_name = (
                getattr(ev, "tool_call_name", None)
                or getattr(ev, "toolCallName", None)
                or getattr(ev, "name", None)
            )
        tc_id = str(raw_id or "").strip()
        if not tc_id:
            continue
        if ev_type == "TOOL_CALL_RESULT":
            answered_ids.add(tc_id)
        elif ev_type == "TOOL_CALL_START":
            started.append((tc_id, str(raw_name or "")))

    pending: list[tuple[str, str]] = []
    seen: set[str] = set()
    for tc_id, tc_name in started:
        if tc_id in answered_ids or tc_id in seen:
            continue
        seen.add(tc_id)
        pending.append((tc_id, tc_name))
    return pending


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


def _ensure_ollama_model(base_url: str, model_name: str) -> str:
    """Perform healthcheck on Ollama and ensure model is running / loaded into memory.

    Returns the effective base URL (auto-resolving localhost to host.docker.internal
    if running inside a container and localhost refuses connection).
    Returns the effective base URL (auto-resolving localhost to internal docker
    service 'ollama' or 'host.docker.internal' if running in a container).
    """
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

    last_exc: Exception | None = None
    for cand in candidates:
        ollama_base = cand.strip().rstrip("/").removesuffix("/v1").rstrip("/")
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
                        # Auto-pull model if missing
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
                            # Retry generate to load model into memory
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

    ollama_base = base_url.strip().rstrip("/").removesuffix("/v1").rstrip("/")
    raise RuntimeError(
        f"Ollama healthcheck failed at {ollama_base}. "
        f"Ensure Ollama is running in background. If Seamus backend is running inside Docker "
        f"and Ollama is on the host, ensure Ollama is listening on all interfaces "
        f"(set OLLAMA_HOST=0.0.0.0): {last_exc}"
        f"Ensure Ollama is running (e.g. docker-compose 'ollama' service "
        f"or local daemon): {last_exc}"
    ) from last_exc


class ReasoningChatOpenAI(ChatOpenAI):
    """ChatOpenAI subclass preserving reasoning fields, usage capture, and OpenRouter context."""

    _usage_sink: Callable[[RawUsage], None] | None = PrivateAttr(default=None)
    _provider_format: InferenceFormat = PrivateAttr(default=InferenceFormat.OPENAI)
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
            payload["messages"] = _normalize_wire_messages(wire_msgs)
        if (
            self._seed_enabled
            and self._seed_value is not None
            and self._provider_format in (InferenceFormat.OPENROUTER, InferenceFormat.OPENAI)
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


class SeamusLangGraphAgent(LangGraphAgent):  # type: ignore[misc]
    """LangGraphAgent subclass that preserves checkpoint history and pending-node resumption."""

    async def _handle_single_event(self, event: Any, state: Any) -> AsyncGenerator[Any, None]:
        if (
            isinstance(event, Mapping)
            and event.get("event") == "on_custom_event"
            and event.get("name") in {EARLY_TOOL_RESULT_EVENT, TOOL_OUTPUT_CHUNK_EVENT}
        ):
            data = event.get("data")
            if isinstance(data, Mapping) and data.get("tool_call_id"):
                event = {
                    **event,
                    "data": {
                        **data,
                        "tool_call_id": self._resolve_public_tool_call_id(
                            str(data["tool_call_id"])
                        ),
                    },
                }
        async for processed in super()._handle_single_event(event, state):
            yield processed

    async def _handle_stream_events(self, input: RunAgentInput) -> AsyncGenerator[Any, None]:
        """Capture exception type and traceback before LangGraphAgent converts it."""
        self._last_error: tuple[str, str] | None = None
        self._was_drained: bool = False
        self._drain_reason: str | None = None
        self._current_run_input: RunAgentInput | None = input
        self._current_agent_state: Any = None
        try:
            async for event in super()._handle_stream_events(input):
                yield event
        except GraphDrained as exc:
            self._was_drained = True
            self._drain_reason = exc.reason
            return
        except Exception as exc:
            self._last_error = (type(exc).__name__, traceback.format_exc())
            raise
        finally:
            self._current_run_input = None
            self._current_agent_state = None

    async def prepare_stream(
        self,
        input: RunAgentInput,
        agent_state: Any,
        config: RunnableConfig,
    ) -> Any:
        """Record active input and checkpoint state before stream construction."""
        self._current_run_input = input
        self._current_agent_state = agent_state
        prepared = await super().prepare_stream(input, agent_state, config)
        stream = prepared.get("stream") if isinstance(prepared, dict) else None
        if stream is not None and not prepared.get("events_to_dispatch"):
            subgraphs_stream_enabled = (
                input.forwarded_props.get("stream_subgraphs", True)
                if input.forwarded_props
                else True
            )
            prepared["stream"] = self._wrap_stream_with_recursion_resume(
                stream=stream,
                config=prepared.get("config") or config,
                subgraphs=bool(subgraphs_stream_enabled),
            )
        return prepared

    async def _wrap_stream_with_recursion_resume(
        self,
        *,
        stream: Any,
        config: RunnableConfig,
        subgraphs: bool,
    ) -> AsyncGenerator[Any, None]:
        """Resume from the latest saved checkpoint when LangGraph hits recursion_limit."""
        current_stream: Any = stream
        slice_idx = 0
        while True:
            try:
                async for event in current_stream:
                    yield event
                return
            except GraphRecursionError:
                if current_stream is not None:
                    with contextlib.suppress(Exception):
                        await current_stream.aclose()
                    current_stream = None
                run_control = getattr(self, "_run_control", None)
                if run_control is not None and getattr(run_control, "is_draining", False):
                    raise GraphDrained(
                        getattr(run_control, "drain_reason", None) or "paused"
                    ) from None
                gc.collect()
                slice_idx += 1
                thread_id = (config.get("configurable") or {}).get("thread_id")
                logger.warning(
                    "LangGraph recursion limit reached (slice=%d, thread_id=%s); "
                    "ran gc.collect() and resuming from latest checkpoint",
                    slice_idx,
                    thread_id,
                )
                logfire.info(
                    "LangGraph recursion limit reached; resuming from checkpoint",
                    slice=slice_idx,
                    thread_id=str(thread_id) if thread_id is not None else None,
                )
                if getattr(self.graph, "checkpointer", None) is None:
                    raise
                next_state = await self.graph.aget_state(config)
                if next_state is None or getattr(next_state, "created_at", None) is None:
                    raise
                if not getattr(next_state, "next", None):
                    return
                self._current_agent_state = next_state
                kwargs = self.get_stream_kwargs(
                    input=None,
                    subgraphs=subgraphs,
                    version="v2",
                    config=config,
                )
                current_stream = self.graph.astream_events(**kwargs)

    def get_stream_kwargs(
        self,
        input: Any,
        subgraphs: bool = False,
        version: Literal["v1", "v2"] = "v2",
        config: RunnableConfig | None = None,
        context: dict[str, Any] | None = None,
        fork: Any | None = None,
    ) -> dict[str, Any]:
        """Pass input=None when resuming a checkpoint with pending graph nodes and no new input."""
        run_input = getattr(self, "_current_run_input", None)
        agent_state = getattr(self, "_current_agent_state", None)
        if (
            run_input is not None
            and not run_input.messages
            and not getattr(run_input, "resume", None)
            and agent_state is not None
            and bool(getattr(agent_state, "next", None))
        ):
            input = None
        res: dict[str, Any] = super().get_stream_kwargs(
            input=input,
            subgraphs=subgraphs,
            version=version,
            config=config,
            context=context,
            fork=fork,
        )
        run_control = getattr(self, "_run_control", None)
        if run_control is not None:
            res["control"] = run_control
            res["durability"] = "sync"
        return res

    def langgraph_default_merge_state(
        self,
        state: Any,
        messages: list[Any],
        input: RunAgentInput,
    ) -> Any:
        existing_messages = list(state.get("messages", [])) if isinstance(state, Mapping) else []
        merged = super().langgraph_default_merge_state(state, messages, input)
        if isinstance(merged, dict):
            delta_messages = list(merged.get("messages", []))
            delta_by_id = {
                getattr(m, "id", None): m for m in delta_messages if getattr(m, "id", None)
            }
            existing_ids = {
                getattr(m, "id", None) for m in existing_messages if getattr(m, "id", None)
            }
            combined = [delta_by_id.get(getattr(m, "id", None), m) for m in existing_messages]
            combined.extend(m for m in delta_messages if getattr(m, "id", None) not in existing_ids)
            merged["messages"] = combined
        return merged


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


def select_message_overlap(messages: list[Any], max_count: int) -> list[Any]:
    """Select up to max_count trailing messages, keeping tool-call pairs balanced at both ends."""
    if not messages or max_count <= 0:
        return []

    def _is_tool_msg(msg: Any) -> bool:
        if isinstance(msg, Mapping):
            return str(msg.get("type") or msg.get("role") or "").lower() == "tool"
        return (
            getattr(msg, "type", None) == "tool"
            or getattr(msg, "role", None) == "tool"
            or type(msg).__name__ == "ToolMessage"
        )

    def _tool_msg_call_id(msg: Any) -> str:
        val = (
            msg.get("tool_call_id")
            if isinstance(msg, Mapping)
            else getattr(msg, "tool_call_id", None)
        )
        return str(val or "")

    def _ai_tool_call_ids(msg: Any) -> list[str]:
        tcs = (
            msg.get("tool_calls") if isinstance(msg, Mapping) else getattr(msg, "tool_calls", None)
        )
        if not tcs:
            return []
        ids: list[str] = []
        for tc in tcs:
            if isinstance(tc, Mapping):
                ids.append(str(tc.get("id") or ""))
            else:
                ids.append(str(getattr(tc, "id", "") or ""))
        return ids

    # Strip any trailing incomplete tool-call batch (unanswered or partially answered AIMessage)
    end = len(messages)
    while end > 0:
        t_start = end
        answered_ids: set[str] = set()
        while t_start > 0 and _is_tool_msg(messages[t_start - 1]):
            t_start -= 1
            cid = _tool_msg_call_id(messages[t_start])
            if cid:
                answered_ids.add(cid)
        if t_start > 0:
            tc_ids = _ai_tool_call_ids(messages[t_start - 1])
            if tc_ids:
                tool_count = end - t_start
                all_answered = tool_count >= len(tc_ids) and all(
                    (not cid or cid in answered_ids) for cid in tc_ids
                )
                if not all_answered:
                    end = t_start - 1
                    continue
        break

    trimmed = messages[:end]
    if not trimmed:
        return []

    window = list(trimmed[-max_count:])
    while window and _is_tool_msg(window[0]):
        idx_in_orig = len(trimmed) - len(window)
        if idx_in_orig > 0:
            window.insert(0, trimmed[idx_in_orig - 1])
        else:
            window.pop(0)
    return window


class SessionBusyError(RuntimeError):
    """Raised when an input is dispatched to a session while it is still running a task."""


class EventBroadcaster:
    """Pub-sub broadcaster distributing events to all active thread SSE subscribers."""

    def __init__(self) -> None:
        self._subscribers: set[asyncio.Queue[Any]] = set()

    def subscribe(self) -> asyncio.Queue[Any]:
        """Register a new listener queue."""
        queue: asyncio.Queue[Any] = asyncio.Queue()
        self._subscribers.add(queue)
        return queue

    def unsubscribe(self, queue: asyncio.Queue[Any]) -> None:
        """Remove a listener queue."""
        self._subscribers.discard(queue)

    async def broadcast(self, event: Any) -> None:
        """Deliver an event to all registered subscriber queues."""
        for queue in list(self._subscribers):
            try:
                await queue.put(event)
            except Exception:
                logger.exception("Failed to deliver event to subscriber queue")

    def broadcast_sync(self, event: Any) -> None:
        """Deliver an event synchronously without awaiting queue.put."""
        for queue in list(self._subscribers):
            try:
                queue.put_nowait(event)
            except Exception:
                pass


class ResilientTodoItem(BaseModel):
    """Normalized todo item accepting common LLM field variations."""

    content: str = Field(description="The content/description of the todo item.")
    status: Literal["pending", "in_progress", "completed"] = Field(
        default="pending",
        description="The current status of the todo item.",
    )

    @model_validator(mode="before")
    @classmethod
    def _normalize_item(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        d = dict(data)
        if "content" not in d:
            for alias in ("task", "name", "title", "description", "todo"):
                if alias in d and d[alias]:
                    d["content"] = str(d[alias])
                    break
        status_val = d.get("status")
        if status_val is None:
            for alias in ("state", "progress", "condition"):
                if alias in d:
                    status_val = d[alias]
                    break
        if isinstance(status_val, str):
            s = status_val.strip().lower().replace("-", "_").replace(" ", "_")
            if s in ("pending", "todo", "open", "not_started", "unstarted", "waiting"):
                d["status"] = "pending"
            elif s in ("in_progress", "inprogress", "running", "active", "started", "working"):
                d["status"] = "in_progress"
            elif s in ("completed", "complete", "done", "finished", "closed", "resolved"):
                d["status"] = "completed"
            else:
                d["status"] = "pending"
        else:
            d["status"] = "pending"
        return d


class ResilientWriteTodosInput(BaseModel):
    """Input schema for write_todos tool that normalizes LLM argument variations."""

    todos: list[ResilientTodoItem] = Field(description="List of todo items.")

    @model_validator(mode="before")
    @classmethod
    def _normalize_todos(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        d = dict(data)
        if "todos" not in d:
            for alias in ("tasks", "items", "todo_list", "plan"):
                if alias in d:
                    d["todos"] = d[alias]
                    break
        if not isinstance(d.get("todos"), list):
            if isinstance(d.get("todos"), dict):
                d["todos"] = [d["todos"]]
            elif "content" in d or "task" in d or "name" in d:
                d["todos"] = [d]
        return d


def _resilient_write_todos(
    runtime: ToolRuntime[ContextT, PlanningState[ResponseT]],
    todos: Sequence[Any],
) -> Command[Any]:
    validated = ResilientWriteTodosInput.model_validate({"todos": list(todos)})
    normalized = [{"content": t.content, "status": t.status} for t in validated.todos]
    return Command(
        update={
            "todos": normalized,
            "messages": [
                ToolMessage(
                    content=f"Updated todo list to {normalized}",
                    tool_call_id=runtime.tool_call_id,
                )
            ],
        }
    )


async def _aresilient_write_todos(
    runtime: ToolRuntime[ContextT, PlanningState[ResponseT]],
    todos: Sequence[Any],
) -> Command[Any]:
    return _resilient_write_todos(runtime, todos=todos)


SEAMUS_WRITE_TODOS_SYSTEM_PROMPT = f"""{WRITE_TODOS_SYSTEM_PROMPT}

## Expected Tool Arguments Schema

When calling `write_todos`, always provide `todos` as a list of objects with `content` and `status`:
```json
{{
  "todos": [
    {{"content": "Step 1 description", "status": "in_progress"}},
    {{"content": "Step 2 description", "status": "pending"}}
  ]
}}
```
Valid statuses: "pending", "in_progress", "completed".
"""


class MakeArtifactInput(BaseModel):
    """Input schema for make_artifact tool."""

    family: str = Field(
        description=(
            "Artifact family directory under /artifacts/ "
            "(e.g. 'questionnaires', 'forms', 'plans', 'custom')"
        ),
    )
    manifest: dict[str, Any] | ArtifactManifest | str = Field(
        description="Behavioral and exposition manifest for the artifact",
    )
    components: list[dict[str, Any]] | Any = Field(
        description="A2UI basic catalog components sequence for body.json",
    )
    uuid: str | None = Field(
        default=None,
        description="Optional custom UUID for the artifact instance",
    )


class MakeQuestionnaireInput(BaseModel):
    """Input schema for make_questionnaire tool."""

    title: str = Field(
        default="Questionnaire",
        description="Display title for the questionnaire",
    )
    questions: list[Question] = Field(
        description="List of questions (body, answers, multiple_choice)",
    )
    blocking: bool = Field(
        default=True,
        description="Whether user text input is blocked until the questionnaire is submitted",
    )
    exposition: Literal["tabbed", "embedded"] = Field(
        default="embedded",
        description="Whether to expose questionnaire embedded in chat or in a tab",
    )


class MakeFormInput(BaseModel):
    """Input schema for make_form tool."""

    title: str = Field(
        default="Form",
        description="Display title for the form tab",
    )
    fields: list[Question] = Field(
        description="List of fields (body, answers, multiple_choice)",
    )
    blocking: bool = Field(
        default=False,
        description="Whether user text input is blocked until the form is submitted",
    )
    exposition: Literal["tabbed", "embedded"] = Field(
        default="tabbed",
        description="Whether to expose form in a dedicated tab or embedded in chat",
    )


class WaitForClickInput(BaseModel):
    """Input schema for wait_for_click tool."""

    artifact_id: str = Field(description="UUID of the artifact to observe.")
    button_id: str | None = Field(
        default=None,
        description=(
            "Optional button ID to filter on (e.g. 'submit_btn' for questionnaires/forms, "
            "'proceed_btn' for plans); if omitted, resumes on any button click."
        ),
    )
    fresh: bool = Field(
        default=True,
        description="If True, ignores past interactions and suspends until a new click occurs.",
    )
    timeout: float | None = Field(
        default=None,
        description="Optional timeout in seconds to wait before unblocking.",
    )


class PlanTransitionInput(BaseModel):
    """Input schema for the plan() phase transition tool."""

    retained_skills: list[str] = Field(
        default_factory=list,
        description="Optional list of active skill names to retain into the new thread.",
    )


class StartExecutingInput(BaseModel):
    """Input schema for the start_executing() phase transition tool."""

    retained_skills: list[str] = Field(
        default_factory=list,
        description="Optional list of active skill names to retain into the new thread.",
    )


class MakePlanInput(BaseModel):
    """Input schema for the make_plan tool in Plan/Make phase."""

    title: str = Field(
        default="Plan",
        description="Display title for the Plan tab (defaults to 'Plan').",
    )
    steps: list[str] = Field(
        default_factory=list,
        description="List of markdown steps or section texts.",
    )
    content: str | None = Field(
        default=None,
        description="Full markdown plan body (overrides steps if provided).",
    )
    name: str | None = Field(
        default=None,
        description="Optional alias for title.",
    )
    blocking: bool = Field(
        default=False,
        description="Whether user text input is blocked until the plan is approved",
    )
    exposition: Literal["tabbed", "embedded"] = Field(
        default="tabbed",
        description="Exposition mode (defaults to 'tabbed')",
    )


class UpdatePlanInput(BaseModel):
    """Input schema for the update_plan tool in Plan/Make phase."""

    content: str = Field(description="Updated full GitHub-Flavored Markdown content of the plan.")


class EditPlanInput(BaseModel):
    """Input schema for the edit_plan tool in Plan/Make phase."""

    old_string: str = Field(
        description="Exact existing substring in the active plan Markdown to replace."
    )
    new_string: str = Field(description="Replacement string to substitute in place of old_string.")


class EnterPlanModeInput(BaseModel):
    """Input schema for the enter_plan_mode() tool available in Chat mode."""

    retained_skills: list[str] = Field(
        default_factory=list,
        description="Optional list of active skill names to retain into the new thread.",
    )


class ResumeDiscussingInput(BaseModel):
    """Input schema for the resume_discussing() tool across Plan mode phases."""


class SeamusTodoListMiddleware(TodoListMiddleware):
    """TodoListMiddleware providing resilient argument normalization and JSON schema guidance."""

    def __init__(
        self,
        *,
        system_prompt: str = SEAMUS_WRITE_TODOS_SYSTEM_PROMPT,
        tool_description: str = WRITE_TODOS_TOOL_DESCRIPTION,
    ) -> None:
        super().__init__(system_prompt=system_prompt, tool_description=tool_description)
        self.tools = [
            StructuredTool.from_function(
                name="write_todos",
                description=tool_description,
                func=_resilient_write_todos,
                coroutine=_aresilient_write_todos,
                args_schema=ResilientWriteTodosInput,
                infer_schema=False,
            )
        ]


class NoSubAgentMiddleware(AgentMiddleware[Any, Any, Any]):
    """Name-colliding stand-in that removes subagent delegation from the DeepAgent stack."""

    name = "SubAgentMiddleware"
    tools: list[Any] = []


class SessionAgentRunner:
    """Manages the DeepAgent instance and execution loop for a single session."""

    def __init__(
        self,
        session: Session,
        agent: LangGraphAgent | None = None,
        agent_entity: Agent | None = None,
        recursion_limit: int | None = None,
    ) -> None:
        self.session = session
        self._explicit_recursion_limit = recursion_limit
        self.broadcaster = EventBroadcaster()
        self._lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None
        self._turn_finishing: bool = False
        self._agent_entity = agent_entity
        self._sandbox_backend: SeamusOpenSandboxBackend | None = None
        self.checkpointer: GitCheckpointSaver | None = getattr(agent, "checkpointer", None)
        self._turn_created_artifact_ids: set[str] = set()
        self._turn_timestamp: datetime | None = None
        self._pending_phase_transition: tuple[str, str | None, bool] | None = None
        self._pending_retained_skills: list[str] | None = None
        self._pending_attempt_resume: tuple[Thread, UserMessage | None] | None = None
        self._current_run_control: RunControl | None = None
        self._pending_pause_wake: bool = False
        self._pending_pause_naming_threads: list[UUID] = []
        self._pending_pause_session_naming: bool = False
        self._pending_pause_health_triage: (
            tuple[Thread, Exception | None, dict[str, Any], str | None, str] | None
        ) = None
        self._pending_clicks: dict[tuple[str, str | None], asyncio.Future[str]] = {}
        self._loaded_secret_versions: dict[tuple[str, str], int] = {}
        self._loaded_head_attempt_id: UUID | None = session.head_attempt_id
        self._loaded_sandbox_image: str | None = session.config.sandbox_image
        self._loaded_repo_snapshots: dict[str, Any] = {
            r.id: r.model_dump(mode="json") for r in session.config.repositories
        }
        self._blocked_error: CredentialResolutionError | None = None
        self._resolved_system_prompt: str | None = None
        self._llm: ReasoningChatOpenAI | SteerableChatModel | None = None
        self._usage_buffer = UsageBuffer()
        self._active_usage_thread_id: UUID | None = None
        self._sql_flushed_seq: dict[UUID, int] = {
            t.id: len(t.events) for t in session.all_threads().values()
        }
        self._sql_dirty_tail: dict[UUID, bool] = {}
        self._sql_flush_locks: dict[UUID, asyncio.Lock] = {}
        self._last_sql_flush_monotonic: dict[UUID, float] = {}
        self._buffered_delta_bytes: dict[UUID, int] = {}
        self._current_workspace_sha: str | None = None
        self._last_execute_supervision_record: dict[str, Any] | None = None
        self._last_chat_prep_record: dict[str, Any] | None = None
        self._last_chat_supervision_record: dict[str, Any] | None = None
        reseed_count = len(
            {
                att.config.inference.resample_k
                for att in session.ordered_attempts()
                if getattr(att.config.inference, "resample_k", 0) > 0
            }
        )
        self.health_supervisor = SessionHealthSupervisor(
            session_id=session.id,
            config=session.config.health,
            resample_k=session.config.inference.resample_k,
            reseed_forks_this_session=reseed_count,
        )
        open_th = session.get_open_thread() if (session.is_active or session.threads) else None
        prior_events: list[Any] = []
        for att in session.ordered_attempts():
            for th in att.threads.values():
                if open_th is not None and th.id == open_th.id:
                    continue
                if th.events:
                    prior_events.extend(th.events)
        prior_backoff_cnt = sum(
            1
            for ev in prior_events
            if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, Mapping) else None))
            == "HEALTH_INTERVENTION"
            and (
                getattr(ev, "responder", None)
                or (ev.get("responder") if isinstance(ev, Mapping) else None)
            )
            == "backoff_hold"
            and (
                getattr(ev, "status", None)
                or (ev.get("status") if isinstance(ev, Mapping) else None)
            )
            == "applied"
        )
        prior_judge_cnt = sum(
            1
            for ev in prior_events
            if (getattr(ev, "type", None) or (ev.get("type") if isinstance(ev, Mapping) else None))
            == "HEALTH_INTERVENTION"
            and (
                getattr(ev, "responder", None)
                or (ev.get("responder") if isinstance(ev, Mapping) else None)
            )
            == "llm_judge"
            and (
                getattr(ev, "status", None)
                or (ev.get("status") if isinstance(ev, Mapping) else None)
            )
            in ("applied", "succeeded")
        )
        if open_th is not None:
            self.health_supervisor.rehydrate_from_events(
                session.resolve_thread_events(open_th.id),
                prior_reseed_count=reseed_count,
                prior_transient_retries=prior_backoff_cnt,
                prior_judge_interventions=prior_judge_cnt,
            )
        self._pending_health_drain: HealthActionDecision | None = None
        self._pending_reseed_carryover_note: str | None = None
        self._health_tool_schemas: dict[str, Any] = {}
        self._health_evaluated_tool_call_ids: set[str] = set()

        self._budget = BudgetEvaluator(
            session.config.budget,
            session_id=session.id,
            root_resolver=self._budget_thread_root,
            mode_of_thread=self._budget_thread_mode,
        )
        self._budget.rehydrate_from_events(
            [*prior_events, *(session.resolve_thread_events(open_th.id) if open_th else [])]
        )
        self._pending_budget_drain: str | None = None

        if agent is not None:
            self._agent = agent
            if hasattr(self._agent, "config"):
                agent_cfg = dict(self._agent.config) if self._agent.config else {}
                if "recursion_limit" not in agent_cfg:
                    agent_cfg["recursion_limit"] = self.recursion_limit
                    self._agent.config = agent_cfg
        else:
            self._agent = self._build_deep_agent()

    @property
    def recursion_limit(self) -> int:
        """Resolve effective LangGraph recursion limit from override or SystemSettings."""
        if self._explicit_recursion_limit is not None:
            return self._explicit_recursion_limit
        try:
            return get_system_settings_store().get_settings().recursion_limit
        except Exception:
            return int(os.environ.get("SEAMUS_RECURSION_LIMIT", str(DEFAULT_RECURSION_LIMIT)))

    def _resolve_agent_entity(self) -> Agent | None:
        """Resolve the parent Agent entity if not already provided."""
        if self._agent_entity is not None:
            return self._agent_entity
        try:
            from seamus.harness.store import get_harness_store

            store = get_harness_store()
            self._agent_entity = store.resolve_agent(str(self.session.agent_id))
            return self._agent_entity
        except Exception:
            return None

    def _resolve_inference_api_key_sync(self) -> tuple[str, dict[tuple[str, str], int]]:
        """Resolve the configured inference API token credential synchronously."""
        inf = self.session.config.inference
        if not inf.requires_api_key():
            return "", {}
        cred_id = (inf.credential or "").strip()
        if not cred_id:
            return "", {}
        return get_credential_resolver().resolve_api_token_sync(cred_id)

    async def _resolve_inference_api_key_async(self) -> tuple[str, dict[tuple[str, str], int]]:
        """Resolve the configured inference API token credential asynchronously."""
        inf = self.session.config.inference
        if not inf.requires_api_key():
            return "", {}
        cred_id = (inf.credential or "").strip()
        if not cred_id:
            return "", {}
        return await get_credential_resolver().resolve_api_token_async(cred_id)

    def _build_deep_agent(self) -> LangGraphAgent:
        """Instantiate the DeepAgent graph and wrap it in a SeamusLangGraphAgent."""
        self.session.config.validate_complete()
        resolved_config = self.session.config
        api_key, version_map = self._resolve_inference_api_key_sync()
        self._blocked_error = None
        self._loaded_secret_versions = dict(version_map)
        self.session.secret_versions = {
            f"{k[0]}:{k[1]}": v for k, v in self._loaded_secret_versions.items()
        }
        self._resolved_system_prompt = resolved_config.system_prompt
        base_url = resolved_config.inference.base_url

        if resolved_config.inference.format == InferenceFormat.OLLAMA or "11434" in base_url:
            base_url = _ensure_ollama_model(base_url, resolved_config.model_name)
            if not api_key:
                api_key = "ollama"
            if not base_url.rstrip("/").endswith("/v1"):
                base_url = f"{base_url.rstrip('/')}/v1"

        reasoning_effort = (
            resolved_config.inference.reasoning_effort.value
            if resolved_config.inference.reasoning_effort != ReasoningEffort.DEFAULT
            else None
        )
        if resolved_config.inference.format == InferenceFormat.STEERABLE:
            steerable_llm = build_steerable_model(
                instance_id=agent_instance_id(self.session.id),
                role="agent",
                config=resolved_config.inference.steerable,
                model_name=resolved_config.model_name,
            )
            self._attach_steerable_usage_hooks(steerable_llm)
            llm: ReasoningChatOpenAI | SteerableChatModel = steerable_llm
        else:
            use_health_backoff = (
                resolved_config.health.mode == HealthMode.ACTIVE
                and resolved_config.health.transient_backoff
            )
            llm = ReasoningChatOpenAI(
                model=resolved_config.model_name,
                api_key=SecretStr(api_key),
                base_url=base_url,
                reasoning_effort=reasoning_effort,
                stream_usage=True,
                max_retries=0 if use_health_backoff else 2,
            )
            self._attach_llm_usage_hooks(llm, resolved_config)
        self._llm = llm
        self._sync_llm_health_params()
        # The daemon may be steerable independently of the agent model, so its
        # instance is registered whenever the daemon provider is steerable.
        self._ensure_steerable_daemon_instance(resolved_config)

        # Prepare Git workspace and isolate agent files under data/
        ws_mgr = get_workspace_manager()
        agent_entity = self._resolve_agent_entity()
        if agent_entity is not None:
            ws_mgr.create_session_workspace(self.session, agent_entity)

        data_dir = ws_mgr.get_session_data_dir(self.session.agent_id, self.session.id)
        data_dir.mkdir(parents=True, exist_ok=True)
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        artifacts_dir.mkdir(parents=True, exist_ok=True)
        seed_default_artifacts(artifacts_dir)

        ext_mgr = get_external_repo_manager()
        if self.session.config.repositories:
            mount_paths = calculate_mount_paths(self.session.config.repositories)
            parent_sid = (
                self.session.provenance.parent_session_id if self.session.provenance else None
            )
            for repo_cfg in self.session.config.repositories:
                mount_name = mount_paths.get(repo_cfg.id, "repo")
                try:
                    ext_mgr.provision_session_working_copy(
                        agent_id=self.session.agent_id,
                        session_id=self.session.id,
                        repo_config=repo_cfg,
                        mount_name=mount_name,
                        parent_session_id=parent_sid,
                    )
                except Exception:
                    logger.exception(
                        "Failed to provision working copy for %s in session %s",
                        mount_name,
                        self.session.id,
                    )

        open_thread = (
            self.session.get_open_thread()
            if self.session.is_active or self.session.threads
            else None
        )
        mode = open_thread.mode if open_thread else ModeName.CHAT.value
        phase = open_thread.phase if open_thread else None

        sandbox_settings = get_sandbox_settings()
        if self.session.config.sandbox_image:
            sandbox_settings = sandbox_settings.model_copy(
                update={"image": self.session.config.sandbox_image}
            )
        system_settings = get_system_settings_store().get_settings()
        sandbox_backend = SeamusOpenSandboxBackend(
            agent_id=self.session.agent_id,
            session_id=self.session.id,
            data_dir=data_dir,
            artifacts_dir=artifacts_dir,
            workspace_root=getattr(ws_mgr, "workspace_root", None),
            settings=sandbox_settings,
            skill_directories=system_settings.skill_directories,
            repositories=self.session.config.repositories,
            toolchains=self.session.config.toolchains,
        )
        self._sandbox_backend = sandbox_backend
        sandbox_prompt = build_scaffold_prompt(
            sandbox_settings.workdir,
            mode=mode,
            phase=phase,
            active_plan_id=self.session.active_plan_id,
            active_plan_title=self._get_active_plan_title(),
            artifacts_implementation=self.session.config.artifacts_implementation,
            persona=self.session.config.persona,
            toolchain_catalog=sandbox_backend.toolchain_catalog,
            mounted_projects=self._mounted_project_paths(),
            todo_implementation=self.session.config.todo_implementation,
            thread_message_overlap=self.session.config.thread_message_overlap,
            include_supervisory_messages=self._should_include_supervisory_prompt(open_thread),
        )
        effective_prompt = self.build_effective_system_prompt()

        self._sandbox_system_prompt = sandbox_prompt
        self._effective_system_prompt = effective_prompt

        dynamic_prompt_middleware = DynamicSystemPromptMiddleware(
            prompt_provider=self._provide_prompt_for_request,
            tools_provider=lambda req: self.get_active_tools_for_request(req.tools),
            messages_provider=self._provide_messages_for_request,
            should_short_circuit=lambda _req: self._pending_phase_transition is not None,
        )

        checkpointer = GitCheckpointSaver(
            agent_id=self.session.agent_id,
            session_id=self.session.id,
            workspace_manager=ws_mgr,
            session=self.session,
            secret_versions_provider=lambda: dict(self._loaded_secret_versions),
            external_repo_manager=ext_mgr,
        )
        self.checkpointer = checkpointer

        skill_sources = (
            sandbox_backend.get_skill_sources(
                artifacts_implementation=self.session.config.artifacts_implementation
            )
            if self.session.config.skills_implementation == SkillsImplementation.DEEPAGENTS
            else None
        )

        health_middleware = SessionHealthMiddleware(
            get_supervisor=lambda: self.health_supervisor,
            emit_events=lambda evs: self._emit_health_events(self.session.get_open_thread(), evs),
            is_aborting=lambda: bool(self.session.paused or not self.session.is_active),
            on_seed_unsupported=lambda _reason: self._sync_llm_health_params(),
            on_tool_completed=self._handle_health_tool_completed,
            on_directive=self._emit_supervision_directive,
        )
        budget_middleware = BudgetMiddleware(
            get_evaluator=lambda: self._budget,
            on_directive=self._emit_supervision_directive,
            request_drain=self._request_budget_drain,
            refresh_agent_scope=self._refresh_budget_agent_scope,
        )
        plan_discuss_supervision = SupervisionMiddleware(
            name="PlanDiscussSupervision",
            supervisor=PlanDiscussSupervisor(
                is_transition_pending=lambda: self._pending_phase_transition is not None,
                on_directive=self._emit_supervision_directive,
            ),
            scheduler=PlanPhaseScheduler(
                target_phase=PlanPhase.DISCUSS,
                get_thread=lambda: self.session.get_open_thread(),
                get_interval=lambda: self.session.config.plan_supervision_interval,
            ),
            directive_formatter=format_supervisory_directive,
        )
        plan_make_supervision = SupervisionMiddleware(
            name="PlanMakeSupervision",
            supervisor=PlanMakeSupervisor(
                get_artifacts_implementation=lambda: self.session.config.artifacts_implementation,
                is_transition_pending=lambda: self._pending_phase_transition is not None,
                on_directive=self._emit_supervision_directive,
            ),
            scheduler=PlanPhaseScheduler(
                target_phase=PlanPhase.MAKE,
                get_thread=lambda: self.session.get_open_thread(),
                get_interval=lambda: self.session.config.plan_supervision_interval,
            ),
            directive_formatter=format_supervisory_directive,
        )
        plan_execute_supervision = SupervisionMiddleware(
            name="PlanExecuteSupervision",
            supervisor=PlanExecuteSupervisor(
                get_plan_text=lambda: read_active_plan_text(
                    agent_id=self.session.agent_id,
                    session_id=self.session.id,
                    active_plan_id=self.session.active_plan_id,
                    artifacts_implementation=self.session.config.artifacts_implementation,
                ),
                get_repo_snapshot=lambda: collect_repo_git_snapshot(
                    agent_id=self.session.agent_id,
                    session_id=self.session.id,
                    repositories=self.session.config.repositories,
                ),
                get_todos_snapshot=lambda: format_todos_snapshot(self.session.get_open_thread()),
                invoke_llm=self._invoke_plan_execute_supervisor,
                is_transition_pending=lambda: self._pending_phase_transition is not None,
                is_enabled=lambda: bool(
                    self.session.config.plan_execute_supervision.enabled
                    and self.session.config.plan_execute_supervision.model
                ),
                on_directive=self._emit_supervision_directive,
                on_record=self._record_execute_supervision,
            ),
            scheduler=PlanExecuteScheduler(
                get_thread=lambda: self.session.get_open_thread(),
                get_base_interval=lambda: self.session.config.plan_supervision_interval,
                get_execute_config=lambda: self.session.config.plan_execute_supervision,
            ),
            directive_formatter=format_supervisory_directive,
        )
        chat_prompt_prep_supervision = SupervisionMiddleware(
            name="ChatPromptPrepSupervision",
            supervisor=ChatPromptPrepSupervisor(
                get_transcript=lambda: self._chat_transcript_text(),
                invoke_llm=self._invoke_chat_prep_daemon,
                get_config=lambda: self.session.config.chat_supervision,
                is_active=lambda: is_chat_supervision_active(
                    self.session.get_open_thread(), self.session.config.chat_supervision
                ),
                on_record=self._record_chat_prep,
            ),
            scheduler=ChatPrepScheduler(
                get_thread=lambda: self.session.get_open_thread(),
                get_config=lambda: self.session.config.chat_supervision,
            ),
            directive_formatter=format_supervisory_directive,
        )
        chat_supervision = SupervisionMiddleware(
            name="ChatSupervision",
            supervisor=ChatSupervisionSupervisor(
                invoke_llm=self._invoke_chat_supervisor_daemon,
                get_config=lambda: self.session.config.chat_supervision,
                is_active=lambda: is_chat_supervision_active(
                    self.session.get_open_thread(), self.session.config.chat_supervision
                ),
                on_directive=self._emit_supervision_directive,
                on_record=self._record_chat_supervision,
            ),
            scheduler=ChatSupervisionScheduler(
                get_thread=lambda: self.session.get_open_thread(),
                get_config=lambda: self.session.config.chat_supervision,
            ),
            directive_formatter=format_supervisory_directive,
        )
        runner_middleware: list[Any] = [
            dynamic_prompt_middleware,
            health_middleware,
            budget_middleware,
            plan_discuss_supervision,
            plan_make_supervision,
            plan_execute_supervision,
            chat_prompt_prep_supervision,
            chat_supervision,
        ]
        if self.session.config.todo_implementation == TodoImplementation.DEEPAGENTS:
            runner_middleware.append(SeamusTodoListMiddleware())
        elif self.session.config.todo_implementation == TodoImplementation.SEAMUS:
            runner_middleware.append(
                SeamusTodoMiddleware(
                    get_thread=lambda: self.session.get_open_thread(),
                    workspace_manager=ws_mgr,
                    agent_id=self.session.agent_id,
                    session_id=self.session.id,
                    on_todos_changed=lambda: self.session.touch(),
                )
            )
        if self.session.config.subagents == SubagentsImplementation.NONE:
            # Name collision replaces the stock `SubAgentMiddleware` in place, which removes the
            # `task` tool while leaving every other harness middleware untouched.
            runner_middleware.append(NoSubAgentMiddleware())
        if self.session.config.skills_implementation == SkillsImplementation.SEAMUS:
            runner_middleware.append(
                SeamusSkillsMiddleware(
                    get_thread=lambda: self.session.get_open_thread(),
                    discovered_skills_provider=lambda: self.get_discovered_skills(),
                    on_skills_changed=lambda _skills: self.session.touch(),
                )
            )

        make_artifact_tool = StructuredTool.from_function(
            name="make_artifact",
            description=(
                "Create a new atomic A2UI renderable artifact under `/artifacts/<family>/<uuid>/` "
                "with a custom manifest and basic catalog components. Buttons do not require "
                "dynamic context pointers; all input widget values are automatically captured on "
                "click into event snapshots."
            ),
            func=self.handle_make_artifact,
            args_schema=MakeArtifactInput,
        )

        make_questionnaire_tool = StructuredTool.from_function(
            name="make_questionnaire",
            description=(
                "Create an atomic questionnaire artifact with a list of questions, whitelisted "
                "submit button ('submit_btn'), and optional blocking behavior. User answers are "
                "automatically captured on submission and summarized in answers.md."
            ),
            func=self.handle_make_questionnaire,
            args_schema=MakeQuestionnaireInput,
        )

        make_form_tool = StructuredTool.from_function(
            name="make_form",
            description=(
                "Create an atomic non-blocking form artifact in a dedicated tab with fields "
                "and whitelisted submit button ('submit_btn'). User answers are automatically "
                "captured on submission and summarized in answers.md."
            ),
            func=self.handle_make_form,
            args_schema=MakeFormInput,
        )

        wait_for_click_tool = StructuredTool.from_function(
            name="wait_for_click",
            description=(
                "Suspend agent execution within the current turn until the user clicks a button "
                "on an artifact. Returns the clicked button ID, event name, input data snapshot, "
                "and static context."
            ),
            func=lambda *args, **kwargs: "Suspended waiting for user click",
            coroutine=self.handle_wait_for_click,
            args_schema=WaitForClickInput,
        )

        plan_tool = StructuredTool.from_function(
            name="plan",
            description=(
                "Transition the session from Discuss to Make in a new thread. Call only after "
                "recording self-sufficient requirement notes in `/workspace`."
            ),
            func=self.handle_plan,
            args_schema=PlanTransitionInput,
        )

        start_executing_tool = StructuredTool.from_function(
            name="start_executing",
            description=(
                "Transition the session from Make to Execute in a new thread. Call only after "
                "saving the plan to `/workspace/plan.md`, presenting it in chat, and receiving "
                "user approval when artifacts are disabled."
            ),
            func=self.handle_start_executing,
            args_schema=StartExecutingInput,
        )

        make_plan_tool = StructuredTool.from_function(
            name="make_plan",
            description=(
                "Create the session's Markdown implementation plan artifact in a dedicated "
                "tab with a Proceed button. Once called, make_plan is replaced by update_plan "
                "and edit_plan."
            ),
            func=self.handle_make_plan,
            args_schema=MakePlanInput,
        )

        update_plan_tool = StructuredTool.from_function(
            name="update_plan",
            description=(
                "Overwrite the full Markdown content of the active session plan artifact."
            ),
            func=self.handle_update_plan,
            args_schema=UpdatePlanInput,
        )

        edit_plan_tool = StructuredTool.from_function(
            name="edit_plan",
            description=(
                "Perform an exact string replacement (old_string -> new_string) on the active "
                "session plan's Markdown content."
            ),
            func=self.handle_edit_plan,
            args_schema=EditPlanInput,
        )

        resume_discussing_tool = StructuredTool.from_function(
            name="resume_discussing",
            description=(
                "Close any active session plan and open a new thread back in the Discuss "
                "phase. Use ONLY when explicitly commanded by the user."
            ),
            func=self.handle_resume_discussing,
            args_schema=ResumeDiscussingInput,
        )

        enter_plan_mode_tool = StructuredTool.from_function(
            name="enter_plan_mode",
            description=(
                "Transition the session from Chat to Plan/Discuss in a new thread. Use when the "
                "work needs a phased explore -> plan -> execute workflow."
            ),
            func=self.handle_enter_plan_mode,
            args_schema=EnterPlanModeInput,
        )

        if self.session.config.artifacts_implementation == ArtifactsImplementation.NONE:
            artifact_tools = [
                plan_tool,
                start_executing_tool,
                resume_discussing_tool,
                enter_plan_mode_tool,
            ]
        else:
            artifact_tools = [
                make_artifact_tool,
                make_questionnaire_tool,
                make_form_tool,
                wait_for_click_tool,
                plan_tool,
                make_plan_tool,
                update_plan_tool,
                edit_plan_tool,
                resume_discussing_tool,
                enter_plan_mode_tool,
            ]

        if self.session.config.web_search == WebSearchImplementation.DUCKDUCKGO:
            artifact_tools.extend(get_web_search_tools())

        graph = create_deep_agent(
            model=llm,
            tools=artifact_tools,
            backend=sandbox_backend,
            system_prompt=effective_prompt,
            middleware=runner_middleware,
            checkpointer=checkpointer,
            skills=cast(Any, skill_sources),
        )
        self._health_tool_schemas = self._extract_tool_schemas_from_graph(graph)

        return SeamusLangGraphAgent(
            name=f"session-agent-{self.session.id}",
            graph=graph,
            description=f"DeepAgent for session {self.session.id}",
            config={"recursion_limit": self.recursion_limit},
            emit_raw_events=False,
            subagent_visibility=(
                "attributed"
                if self.session.config.subagents == SubagentsImplementation.DEEPAGENTS
                else "hidden"
            ),
        )

    def _ensure_steerable_daemon_instance(self, resolved_config: Any) -> None:
        """Register the session's daemon steerable instances so they can be queued up front."""
        naming_cfg = resolved_config.daemons.naming
        if naming_cfg.enabled:
            provider = naming_cfg.provider or resolved_config.inference
            if provider.format == InferenceFormat.STEERABLE:
                get_steerable_registry().get_or_create(
                    daemon_instance_id(self.session.id, "naming"),
                    "daemon",
                    provider.steerable,
                )

        judge_cfg = resolved_config.health.judge
        if judge_cfg.enabled:
            provider = judge_cfg.provider or resolved_config.inference
            if provider.format == InferenceFormat.STEERABLE:
                get_steerable_registry().get_or_create(
                    daemon_instance_id(self.session.id, "health_judge"),
                    "daemon",
                    provider.steerable,
                )
        exec_sup_cfg = resolved_config.plan_execute_supervision
        if exec_sup_cfg.enabled:
            provider = exec_sup_cfg.provider or resolved_config.inference
            if provider.format == InferenceFormat.STEERABLE:
                get_steerable_registry().get_or_create(
                    daemon_instance_id(self.session.id, "plan_execute_supervisor"),
                    "daemon",
                    provider.steerable,
                )

        chat_sup_cfg = resolved_config.chat_supervision
        if chat_sup_cfg.enabled:
            provider = chat_sup_cfg.provider or resolved_config.inference
            if provider.format == InferenceFormat.STEERABLE:
                for chat_daemon in ("chat_prompt_prep", "chat_supervisor"):
                    get_steerable_registry().get_or_create(
                        daemon_instance_id(self.session.id, chat_daemon),
                        "daemon",
                        provider.steerable,
                    )

    def _record_execute_supervision(self, record: dict[str, Any]) -> None:
        self._last_execute_supervision_record = dict(record)

    def _chat_transcript_text(self) -> str:
        """Render the open thread's full transcript for the chat prompt-prep daemon."""
        thread = self.session.get_open_thread()
        if thread is None:
            return "(empty conversation)"
        return format_thread_history(self.session.resolve_thread_events(thread.id), max_chars=6000)

    def _record_chat_prep(self, record: dict[str, Any]) -> None:
        self._last_chat_prep_record = dict(record)

    def _record_chat_supervision(self, record: dict[str, Any]) -> None:
        self._last_chat_supervision_record = dict(record)

    async def _invoke_chat_daemon(
        self,
        *,
        daemon_kind: Literal["chat_prompt_prep", "chat_supervisor"],
        instructions: str,
        payload: str,
    ) -> str:
        """Invoke one of the chat supervision daemons via the shared daemon engine."""
        from seamus.harness.daemons.engine import (
            flush_runner_usage,
            format_daemon_prompt,
            invoke_daemon,
        )

        cfg = self.session.config.chat_supervision
        if not cfg.enabled or not cfg.model:
            return ""
        provider = cfg.provider or self.session.config.inference
        thread = (
            self.session.get_open_thread()
            if (self.session.is_active or self.session.threads)
            else None
        )
        thread_id = thread.id if thread is not None else None
        steerable_id = daemon_instance_id(self.session.id, daemon=daemon_kind)
        try:
            res = await invoke_daemon(
                provider=provider,
                model=cfg.model,
                instructions=instructions,
                input_payload=payload,
                fallback_credential_id=self.session.config.inference.credential,
                steerable_instance_id=steerable_id,
                raw=True,
                usage_sink=self.make_daemon_usage_sink(
                    daemon_kind=daemon_kind,
                    thread_id=thread_id,
                ),
                openrouter_context=self.build_openrouter_context(
                    role="daemon",
                    daemon_kind=daemon_kind,
                    thread_id=thread_id,
                    provider=provider,
                ),
            )
            answer, reasoning = res
            if answer:
                await self._emit_daemon_answer(
                    daemon_kind=daemon_kind,
                    text=answer,
                    reasoning=reasoning,
                    thread=thread,
                    model=cfg.model,
                    prompt=format_daemon_prompt(instructions, payload),
                )
            return answer or ""
        finally:
            await flush_runner_usage(self)

    async def _invoke_chat_prep_daemon(self, instructions: str, payload: str) -> str:
        return await self._invoke_chat_daemon(
            daemon_kind="chat_prompt_prep",
            instructions=instructions,
            payload=payload,
        )

    async def _invoke_chat_supervisor_daemon(self, instructions: str, payload: str) -> str:
        return await self._invoke_chat_daemon(
            daemon_kind="chat_supervisor",
            instructions=instructions,
            payload=payload,
        )

    async def _invoke_plan_execute_supervisor(self, instructions: str, payload: str) -> str:
        """Invoke the LLM backing ``PlanExecuteSupervisor`` via the shared daemon engine."""
        from seamus.harness.daemons.engine import (
            flush_runner_usage,
            format_daemon_prompt,
            invoke_daemon,
        )

        cfg = self.session.config.plan_execute_supervision
        if not cfg.enabled or not cfg.model:
            return ""
        provider = cfg.provider or self.session.config.inference
        thread = (
            self.session.get_open_thread()
            if (self.session.is_active or self.session.threads)
            else None
        )
        thread_id = thread.id if thread is not None else None
        steerable_id = daemon_instance_id(self.session.id, daemon="plan_execute_supervisor")
        try:
            res = await invoke_daemon(
                provider=provider,
                model=cfg.model,
                instructions=instructions,
                input_payload=payload,
                fallback_credential_id=self.session.config.inference.credential,
                steerable_instance_id=steerable_id,
                raw=True,
                usage_sink=self.make_daemon_usage_sink(
                    daemon_kind="plan_execute_supervisor",
                    thread_id=thread_id,
                ),
                openrouter_context=self.build_openrouter_context(
                    role="daemon",
                    daemon_kind="plan_execute_supervisor",
                    thread_id=thread_id,
                    provider=provider,
                ),
            )
            answer, reasoning = res
            if answer:
                await self._emit_daemon_answer(
                    daemon_kind="plan_execute_supervisor",
                    text=answer,
                    reasoning=reasoning,
                    thread=thread,
                    model=cfg.model,
                    prompt=format_daemon_prompt(instructions, payload),
                )
            return answer or ""
        finally:
            await flush_runner_usage(self)

    def _get_active_plan_title(self) -> str | None:
        """Return the display title of the session's active plan if one exists."""
        if not self.session.active_plan_id:
            return None
        try:
            ws_mgr = get_workspace_manager()
            artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
            _, title = PlanBuilder.read_plan(artifacts_dir, self.session.active_plan_id)
            return title
        except Exception:
            return "Plan"

    def get_active_tools_for_request(
        self,
        request_tools: Sequence[Any],
        thread: Thread | None = None,
    ) -> list[Any]:
        """Filter bound tools dynamically for the current mode, phase, and active plan state."""
        if self._pending_phase_transition is not None:
            return []
        target_thread = thread or self.session.get_open_thread()
        has_active_plan = bool(self.session.active_plan_id)
        allowed_harness = resolve_available_harness_tools(
            target_thread.mode,
            target_thread.phase,
            has_active_plan=has_active_plan,
            artifacts_implementation=self.session.config.artifacts_implementation,
        )

        gated_tools: set[str] = set()
        unlocked_tools: set[str] = set()
        if self.session.config.skills_implementation == SkillsImplementation.SEAMUS:
            all_skills = self.get_discovered_skills(thread=target_thread)
            for s in all_skills:
                if s.active:
                    for t in s.allowed_tools:
                        gated_tools.add(t)
                        if s.loaded:
                            unlocked_tools.add(t)

        filtered: list[Any] = []
        is_web_search_enabled = self.session.config.web_search == WebSearchImplementation.DUCKDUCKGO
        disabled_tools = (
            set(self.session.config.disabled_tools)
            | self.health_supervisor.temporary_disabled_tools
        )
        for tool_obj in request_tools:
            t_name = getattr(tool_obj, "name", None) or (
                tool_obj.get("name") if isinstance(tool_obj, dict) else None
            )
            if isinstance(t_name, str) and t_name in disabled_tools:
                continue
            if (
                isinstance(t_name, str)
                and not is_web_search_enabled
                and t_name in WEB_SEARCH_TOOL_NAMES
            ):
                continue
            if isinstance(t_name, str) and t_name in gated_tools and t_name not in unlocked_tools:
                continue
            if isinstance(t_name, str) and t_name in ALL_HARNESS_TOOLS:
                if t_name in allowed_harness:
                    filtered.append(tool_obj)
            else:
                filtered.append(tool_obj)
        return filtered

    def _apply_resolved_config_to_llm(
        self, resolved_config: Any, resolved_api_key: str = ""
    ) -> None:
        """Update the active ReasoningChatOpenAI instance with newly resolved credential values."""
        self._resolved_system_prompt = resolved_config.system_prompt
        if self._llm is None:
            return
        if isinstance(self._llm, SteerableChatModel):
            # Steerable models have no credentials to refresh; re-attaching the usage sink
            # keeps scripted token declarations flowing into accounting after a config swap.
            self._attach_steerable_usage_hooks(self._llm)
            return
        new_api_key = resolved_api_key
        new_base_url = resolved_config.inference.base_url
        new_model = resolved_config.model_name

        if resolved_config.inference.format == InferenceFormat.OLLAMA or "11434" in new_base_url:
            new_base_url = _ensure_ollama_model(new_base_url, new_model)
            if not new_api_key:
                new_api_key = "ollama"
            if not new_base_url.rstrip("/").endswith("/v1"):
                new_base_url = f"{new_base_url.rstrip('/')}/v1"

        current_key = (
            self._llm.openai_api_key.get_secret_value()
            if isinstance(self._llm.openai_api_key, SecretStr)
            else str(self._llm.openai_api_key or "")
        )
        if (
            current_key != new_api_key
            or self._llm.openai_api_base != new_base_url
            or self._llm.model_name != new_model
        ):
            reasoning_effort = (
                self.session.config.inference.reasoning_effort.value
                if self.session.config.inference.reasoning_effort != ReasoningEffort.DEFAULT
                else None
            )
            use_health_backoff = (
                resolved_config.health.mode == HealthMode.ACTIVE
                and resolved_config.health.transient_backoff
            )
            fresh_llm = ReasoningChatOpenAI(
                model=new_model,
                api_key=SecretStr(new_api_key),
                base_url=new_base_url,
                reasoning_effort=reasoning_effort,
                stream_usage=True,
                max_retries=0 if use_health_backoff else 2,
            )
            self._llm.openai_api_key = fresh_llm.openai_api_key
            self._llm.openai_api_base = fresh_llm.openai_api_base
            self._llm.model_name = fresh_llm.model_name
            self._llm.stream_usage = True
            for attr in ("root_client", "client", "root_async_client", "async_client"):
                if hasattr(fresh_llm, attr):
                    setattr(self._llm, attr, getattr(fresh_llm, attr))
            self._attach_llm_usage_hooks(self._llm, resolved_config)
        self._sync_llm_health_params()

    def _sync_llm_health_params(self) -> None:
        """Synchronize deterministic sampling seed and retry count onto the active LLM."""
        if not isinstance(self._llm, ReasoningChatOpenAI):
            return
        seed = self.health_supervisor.effective_seed()
        self._llm._seed_value = seed
        self._llm._seed_enabled = seed is not None
        use_health_backoff = (
            self.session.config.health.mode == HealthMode.ACTIVE
            and self.session.config.health.transient_backoff
        )
        desired_retries = 0 if use_health_backoff else 2
        if getattr(self._llm, "max_retries", None) != desired_retries:
            self._llm.max_retries = desired_retries
        for attr in ("root_client", "root_async_client"):
            client = getattr(self._llm, attr, None)
            if client is not None and hasattr(client, "max_retries"):
                with contextlib.suppress(Exception):
                    client.max_retries = desired_retries

    @staticmethod
    def _extract_tool_schemas_from_graph(graph: Any) -> dict[str, Any]:
        """Extract JSON schemas keyed by tool name for deterministic EvidenceNote hints."""
        schemas: dict[str, Any] = {}
        try:
            tools_node = getattr(graph, "nodes", {}).get("tools")
            bound = getattr(tools_node, "bound", None) if tools_node is not None else None
            tools_dict = (
                getattr(bound, "tools_by_name", None)
                or getattr(bound, "_tools_by_name", None)
                or {}
            )
            for name, tool in tools_dict.items():
                args_schema = getattr(tool, "args_schema", None)
                if args_schema is not None and hasattr(args_schema, "model_json_schema"):
                    schemas[str(name)] = args_schema.model_json_schema()
        except Exception:
            logger.debug("Failed extracting tool schemas for health guidance", exc_info=True)
        return schemas

    def _budget_thread_root(self, thread_id: UUID) -> UUID:
        """Resolve a thread's phase root for ``thread``-scoped budget rules."""
        return resolve_thread_root_id_from_map(
            self.session.all_threads(),
            thread_id,
            {att.id: att for att in self.session.ordered_attempts()},
        )

    def _budget_thread_mode(self, thread_id: UUID) -> str | None:
        """Resolve a thread's operational mode for ``mode``-scoped budget rules."""
        thread = self.session.all_threads().get(thread_id)
        return str(thread.mode) if thread is not None and thread.mode is not None else None

    def _budget_scopes_needed(self) -> set[str]:
        """Return the scopes referenced by active budget rules."""
        if not self._budget.has_rules:
            return set()
        return {rule.scope for rule in self.session.config.budget.rules}

    async def _seed_budget_meter(self, thread: Thread) -> None:
        """Seed the evaluator from persisted usage at run start.

        Only scopes that actually have a rule are queried; a failure degrades to
        zero-seeded counters for that scope rather than blocking the run (mirrors
        ``_load_usage_inspect_info``).
        """
        self._budget.set_config(self.session.config.budget)
        self._budget.set_active_context(
            thread_id=thread.id,
            attempt_id=self.session.head_attempt_id,
            phase=str(thread.phase) if thread.phase is not None else None,
        )
        scopes = self._budget_scopes_needed()
        if not scopes:
            return

        from seamus.persistence.db.repository import SqlPersistenceRepository

        repo = SqlPersistenceRepository()
        try:
            if "session" in scopes:
                self._budget.seed(
                    "session",
                    await repo.get_budget_totals(session_id=self.session.id),
                )
            if "attempt" in scopes and self.session.head_attempt_id is not None:
                self._budget.seed(
                    "attempt",
                    await repo.get_budget_totals(
                        session_id=self.session.id, attempt_id=self.session.head_attempt_id
                    ),
                )
            if "thread" in scopes:
                root = self._budget_thread_root(thread.id)
                peers = [
                    tid
                    for tid in self.session.all_threads()
                    if self._budget_thread_root(tid) == root
                ]
                self._budget.seed(
                    "thread",
                    await repo.get_budget_totals(
                        session_id=self.session.id, thread_ids=peers or [thread.id]
                    ),
                    thread_id=thread.id,
                )
            if "mode" in scopes:
                mode = self._budget_thread_mode(thread.id)
                if mode:
                    self._budget.seed(
                        "mode",
                        await repo.get_budget_totals(session_id=self.session.id, mode=mode),
                        mode=mode,
                    )
            if "agent" in scopes:
                self._budget.seed(
                    "agent", await repo.get_budget_totals(agent_id=self.session.agent_id)
                )
        except Exception:
            logger.debug("Budget seeding failed for session %s", self.session.id, exc_info=True)
        finally:
            self._budget.prime_after_seed()

    async def _refresh_budget_agent_scope(self) -> None:
        """Re-aggregate agent-scoped counters from SQL before a model step."""
        if "agent" not in self._budget_scopes_needed():
            return
        from seamus.persistence.db.repository import SqlPersistenceRepository

        totals = await SqlPersistenceRepository().get_budget_totals(agent_id=self.session.agent_id)
        self._budget.refresh_agent_scope(totals)

    def _request_budget_drain(self, reason: str) -> None:
        """Record a budget drain request and forward it to the active run control."""
        self._pending_budget_drain = reason
        if self._current_run_control is not None:
            self._current_run_control.request_drain(reason)

    async def _broadcast_budget_updated(self, thread: Thread | None = None) -> None:
        """Broadcast a non-persisted BUDGET_UPDATED live state snapshot over SSE."""
        target_thread = thread or (
            self.session.get_open_thread()
            if self.session.is_active or self.session.threads
            else None
        )
        await self.broadcaster.broadcast(
            {
                "type": "BUDGET_UPDATED",
                "session_id": str(self.session.id),
                "thread_id": str(target_thread.id) if target_thread is not None else None,
                "budget": self._budget.snapshot().model_dump(mode="json"),
            }
        )

    def _budget_events_for_check(self, check: BudgetCheck) -> list[dict[str, Any]]:
        """Translate a check outcome into persisted budget events."""
        events: list[dict[str, Any]] = []
        for rule_id, threshold in check.newly_crossed:
            events.append(
                {
                    "type": "BUDGET_THRESHOLD",
                    "rule_id": rule_id,
                    "threshold": threshold,
                }
            )
        if check.exhausted:
            payload = self._budget.exhausted_event_payload()
            events.append(
                {
                    "type": "BUDGET_EXHAUSTED",
                    "rule_id": check.exhausted[0],
                    "rule_ids": payload["rule_ids"],
                    "on_exhausted": payload["on_exhausted"],
                }
            )
        return events

    async def _handle_budget_unpause(self) -> None:
        """Apply the over-budget policy after the user resumes a paused session.


        Exhaustion latches a rule so the meter cannot re-pause the session on the same
        spend; the resume therefore clears the latch and either resets the meter or
        suspends the exhausted allowance until the operator extends it.
        """
        if not self._budget.has_rules:
            return
        try:
            self._budget.on_unpause()
        except Exception:
            logger.debug(
                "Budget unpause handling failed for session %s",
                self.session.id,
                exc_info=True,
            )
        await self._broadcast_budget_updated()

    async def _persist_budget_pause(self, thread: Thread) -> None:
        """Mark the session paused after the budget drain completes.

        Deliberately does not set ``_pending_pause_wake``: resuming stays user-controlled, as
        the meter would otherwise re-pause on the same spend.
        """
        self.session.paused = True
        self.session.touch()
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            repo = SqlPersistenceRepository()
            async with repo.db.transaction() as conn:
                await repo.update_session_paused(
                    conn,
                    session_id=self.session.id,
                    paused=True,
                    touched_at=self.session.last_touched_at,
                )
        except Exception:
            logger.debug(
                "Failed to persist budget pause for session %s",
                self.session.id,
                exc_info=True,
            )
        await self.broadcaster.broadcast(
            {
                "type": "SESSION_PAUSED",
                "session_id": str(self.session.id),
                "paused": True,
                "draining": False,
            }
        )
        await self._broadcast_budget_updated(thread)

    async def _broadcast_health_updated(self, thread: Thread | None = None) -> None:
        """Broadcast a non-persisted HEALTH_UPDATED live state snapshot over SSE."""
        target_thread = thread or (
            self.session.get_open_thread()
            if self.session.is_active or self.session.threads
            else None
        )
        snapshot = self.health_supervisor.get_snapshot(is_session_paused=self.session.paused)
        await self.broadcaster.broadcast(
            {
                "type": "HEALTH_UPDATED",
                "session_id": str(self.session.id),
                "thread_id": str(target_thread.id) if target_thread is not None else None,
                "health": snapshot.model_dump(mode="json"),
            }
        )

    async def _emit_health_events(
        self,
        thread: Thread,
        events: Sequence[dict[str, Any]],
    ) -> None:
        """Persist HEALTH_SIGNAL / HEALTH_INTERVENTION events and broadcast live delta."""
        if not events:
            return
        for ev in events:
            thread.append_event(ev)
        await self._flush_unpersisted_events_to_sql(thread)
        for ev in events:
            await self.broadcaster.broadcast(ev)
        await self._broadcast_health_updated(thread)

    async def _emit_supervision_directive(
        self,
        directive: str,
        message_id: str | None = None,
    ) -> None:
        """Transport a supervision directive to the UI with the supervisory indicator prefix."""
        thread = self.session.get_open_thread()
        if thread is None:
            return
        msg_id = message_id or str(uuid4())
        transport_text = format_supervisory_directive(directive)
        events: list[dict[str, Any]] = [
            {
                "type": EventType.TEXT_MESSAGE_START.value,
                "message_id": msg_id,
                "role": "user",
            },
            {
                "type": EventType.TEXT_MESSAGE_CONTENT.value,
                "message_id": msg_id,
                "delta": transport_text,
            },
            {
                "type": EventType.TEXT_MESSAGE_END.value,
                "message_id": msg_id,
            },
        ]
        for ev in events:
            thread.append_event(ev)
        await self._flush_unpersisted_events_to_sql(thread)
        for ev in events:
            await self.broadcaster.broadcast(ev)

    async def _emit_daemon_answer(
        self,
        *,
        daemon_kind: str,
        text: str,
        thread: Thread | None = None,
        scope: str = "thread",
        name: str | None = None,
        model: str | None = None,
        prompt: str | None = None,
        reasoning: str | None = None,
    ) -> None:
        """Transport a daemon model answer to the UI as a dedicated daemon chat bubble.

        Emission is explicit at each call site: daemon answers must never inherit
        callbacks from the surrounding graph, or they would leak into the assistant
        stream as ordinary text.
        """
        target_thread = thread or self.session.get_open_thread()
        if target_thread is None:
            return
        if not target_thread.events_loaded and target_thread.persisted_event_count > 0:
            try:
                from seamus.harness.store import get_harness_store

                await get_harness_store().ensure_thread_events_loaded(
                    self.session, target_thread.id
                )
                self._sql_flushed_seq[target_thread.id] = len(target_thread.events)
            except Exception:
                logger.debug(
                    "Failed lazy-loading thread %s before emitting daemon answer",
                    target_thread.id,
                    exc_info=True,
                )
        events = build_daemon_answer_events(
            text=text,
            kind=daemon_kind,
            scope=scope,
            name=name,
            model=model,
            prompt=prompt,
            reasoning=reasoning,
        )
        if not events:
            return
        for ev in events:
            target_thread.append_event(ev)
        await self._flush_unpersisted_events_to_sql(target_thread)
        for ev in events:
            await self.broadcaster.broadcast(ev)

    def _compute_workspace_digest(self) -> str | None:
        """Compute a fast stat digest across ``/workspace`` and mounted ``/projects/<name>``."""
        skip_dirs = frozenset(
            {
                ".git",
                "node_modules",
                ".venv",
                "__pycache__",
                ".mypy_cache",
                ".pytest_cache",
                ".ruff_cache",
                "dist",
                "build",
            }
        )
        roots: list[tuple[str, Path]] = []
        ws_dir = get_workspace_manager().get_session_data_dir(
            self.session.agent_id, self.session.id
        )
        if ws_dir.exists():
            roots.append(("workspace", ws_dir))

        projects_dir = get_external_repo_manager().get_session_projects_dir(
            self.session.agent_id, self.session.id
        )
        if projects_dir.exists():
            try:
                for child in sorted(projects_dir.iterdir(), key=lambda p: p.name):
                    if child.is_dir():
                        roots.append((f"projects/{child.name}", child))
            except OSError:
                pass

        if not roots:
            return self._current_workspace_sha

        hasher = hashlib.blake2b(digest_size=16)
        entries: list[tuple[str, int, int]] = []
        for prefix, root_dir in roots:
            # Track lightweight Git metadata so staging/committing/branching counts as progress.
            git_dir = root_dir / ".git"
            if git_dir.is_dir():
                for meta_name in ("HEAD", "index", "MERGE_HEAD", "REBASE_HEAD"):
                    meta_path = git_dir / meta_name
                    try:
                        st = os.stat(meta_path, follow_symlinks=False)
                        entries.append((f"{prefix}/.git/{meta_name}", st.st_mtime_ns, st.st_size))
                    except OSError:
                        continue
                try:
                    head_raw = (
                        (git_dir / "HEAD").read_text(encoding="utf-8", errors="replace").strip()
                    )
                    if head_raw.startswith("ref: "):
                        ref_path = git_dir / head_raw[5:].strip()
                        st = os.stat(ref_path, follow_symlinks=False)
                        entries.append((f"{prefix}/.git/HEAD_REF", st.st_mtime_ns, st.st_size))
                except OSError:
                    pass

            for cur_root, dirs, files in os.walk(root_dir):
                dirs[:] = sorted(d for d in dirs if d not in skip_dirs)
                rel_root = os.path.relpath(cur_root, root_dir)
                for fname in sorted(files):
                    fpath = os.path.join(cur_root, fname)
                    rel_path = fname if rel_root == "." else f"{rel_root}/{fname}"
                    try:
                        st = os.stat(fpath, follow_symlinks=False)
                    except OSError:
                        continue
                    entries.append((f"{prefix}/{rel_path}", st.st_mtime_ns, st.st_size))

        entries.sort()
        for rel_path, mtime_ns, size in entries:
            hasher.update(f"{rel_path}:{mtime_ns}:{size}\n".encode("utf-8", errors="replace"))
        return hasher.hexdigest()

    async def _handle_health_tool_completed(
        self,
        tool_name: str,
        args: Any,
        result_text: str,
        is_error: bool,
        tool_call_id: str | None = None,
    ) -> None:
        """Evaluate tool execution synchronously inside middleware before the next model step."""
        from seamus.harness.health import READ_ONLY_INSPECTION_TOOLS

        if tool_call_id:
            self._health_evaluated_tool_call_ids.add(tool_call_id)
        if not (self.session.is_active or self.session.threads):
            return
        thread = self.session.get_open_thread()
        # Pass None for read-only tools so SessionHealthSupervisor never compares a 40-char
        # Git commit SHA against a 32-char blake2b workspace digest.
        workspace_sha: str | None = None
        if (
            self.health_supervisor.config.stagnation_detection
            and tool_name not in READ_ONLY_INSPECTION_TOOLS
        ):
            workspace_sha = await asyncio.to_thread(self._compute_workspace_digest)
        health_decision = self.health_supervisor.on_tool_call_completed(
            tool_name=tool_name,
            args=args or {},
            result_text=result_text,
            is_error=is_error,
            workspace_sha=workspace_sha,
            mode=str(thread.mode),
            phase=str(thread.phase) if thread.phase is not None else None,
            available_tool_schemas=self._health_tool_schemas,
        )
        if health_decision.events:
            await self._emit_health_events(thread, health_decision.events)
        if health_decision.request_drain is not None:
            self._pending_health_drain = health_decision
            if self._current_run_control is not None:
                self._current_run_control.request_drain(f"health_{health_decision.request_drain}")

    def _resolve_clean_reseed_target(self, thread: Thread) -> tuple[str, str, str] | None:
        """Locate the cleanest cut point ``(attempt_id, target_id, item_type)`` for a reseed."""
        from seamus.harness.health import READ_ONLY_INSPECTION_TOOLS

        resolved = self.session.resolve_thread_events(thread.id)
        last_user_id: str | None = None
        last_user_idx: int = -1
        for idx, ev in enumerate(resolved):
            ev_type = normalize_event_type_name(ev)
            role = str(
                getattr(ev, "role", None)
                or (ev.get("role") if isinstance(ev, Mapping) else "")
                or ""
            ).lower()
            if ev_type == "USER_MESSAGE" or (ev_type == "TEXT_MESSAGE_START" and role == "user"):
                mid = (
                    getattr(ev, "message_id", None)
                    or getattr(ev, "id", None)
                    or (ev.get("message_id") or ev.get("id") if isinstance(ev, Mapping) else None)
                )
                delta_or_text = str(
                    getattr(ev, "content", None)
                    or getattr(ev, "text", None)
                    or (ev.get("content") or ev.get("text") if isinstance(ev, Mapping) else "")
                    or ""
                )
                if (
                    mid
                    and SYNTHETIC_MESSAGE_INDICATOR not in delta_or_text
                    and SUPERVISORY_MESSAGE_INDICATOR not in delta_or_text
                ):
                    # Also check next content event for synthetic or supervisory indicator
                    is_synth = False
                    if idx + 1 < len(resolved):
                        nxt = resolved[idx + 1]
                        nxt_delta = str(
                            getattr(nxt, "delta", None)
                            or (nxt.get("delta") if isinstance(nxt, Mapping) else "")
                            or ""
                        )
                        if (
                            SYNTHETIC_MESSAGE_INDICATOR in nxt_delta
                            or SUPERVISORY_MESSAGE_INDICATOR in nxt_delta
                        ):
                            is_synth = True
                    if not is_synth:
                        last_user_id = str(mid)
                        last_user_idx = idx

        # In plan/execute, once mutating tool calls have already occurred after the last user
        # turn (e.g. initial "Proceed"), rewinding all the way back to that user message wipes
        # conversation memory while leaving mutated files on disk. Prefer the latest clean bubble.
        if (
            last_user_id
            and thread.mode == ModeName.PLAN.value
            and thread.phase == PlanPhase.EXECUTE.value
        ):
            has_post_user_mutations = False
            for ev in resolved[last_user_idx + 1 :]:
                if normalize_event_type_name(ev) == "TOOL_CALL_START":
                    tname = str(
                        getattr(ev, "tool_call_name", None)
                        or (ev.get("tool_call_name") if isinstance(ev, Mapping) else "")
                        or ""
                    )
                    if tname and tname not in READ_ONLY_INSPECTION_TOOLS:
                        has_post_user_mutations = True
                        break
            if has_post_user_mutations:
                bubble = find_last_successful_bubble(thread, session=self.session)
                if bubble is not None:
                    return str(self.session.head_attempt_id), bubble[0], bubble[1]

        if last_user_id:
            return str(self.session.head_attempt_id), last_user_id, "user_message"

        bubble = find_last_successful_bubble(thread, session=self.session)
        if bubble is not None:
            return str(self.session.head_attempt_id), bubble[0], bubble[1]
        return find_last_successful_bubble_across_attempts(self.session)

    def build_openrouter_context(
        self,
        *,
        role: UsageRole = "agent",
        daemon_kind: DaemonKind | None = None,
        thread_id: UUID | None = None,
        provider: InferenceConfig | None = None,
    ) -> OpenRouterRequestContext | None:
        """Build UUID-only OpenRouter request correlation context when format is OPENROUTER."""
        eff_provider = provider or self.session.config.inference
        if eff_provider.format != InferenceFormat.OPENROUTER:
            return None
        resolved_thread_id = thread_id if thread_id is not None else self._active_usage_thread_id
        if role == "daemon" and thread_id is None:
            resolved_thread_id = None
        return OpenRouterRequestContext(
            agent_id=self.session.agent_id,
            session_id=self.session.id,
            attempt_id=self.session.head_attempt_id,
            thread_id=resolved_thread_id,
            role=role,
            daemon_kind=daemon_kind,
            session_tracking=eff_provider.openrouter_session_tracking,
        )

    def _attach_llm_usage_hooks(
        self,
        llm: ReasoningChatOpenAI,
        config: AgentConfig,
    ) -> None:
        """Attach usage sink, provider format, and OpenRouter context onto a chat model."""
        llm._provider_format = config.inference.format
        llm._usage_sink = self._on_agent_raw_usage
        llm._openrouter_request_context = self.build_openrouter_context(
            role="agent",
            provider=config.inference,
        )

    def _attach_steerable_usage_hooks(self, llm: SteerableChatModel) -> None:
        """Attach the agent usage sink to a steerable model.

        Steerable responses default to zero tokens, so this changes nothing for scripted
        queues that do not declare usage; declaring tokens makes budgets and the usage
        inspector exercisable without a provider.
        """
        llm._usage_sink = self._on_agent_raw_usage

    def _on_agent_raw_usage(self, raw: RawUsage) -> None:
        self._record_raw_usage(
            raw,
            role="agent",
            daemon_kind=None,
            thread_id=self._active_usage_thread_id,
        )

    def make_daemon_usage_sink(
        self,
        *,
        daemon_kind: DaemonKind,
        thread_id: UUID | None = None,
    ) -> Callable[[RawUsage], None]:
        """Return a synchronous sink that attributes a daemon LLM call to this session."""

        def _sink(raw: RawUsage) -> None:
            self._record_raw_usage(
                raw,
                role="daemon",
                daemon_kind=daemon_kind,
                thread_id=thread_id,
            )

        return _sink

    def _record_raw_usage(
        self,
        raw: RawUsage,
        *,
        role: UsageRole,
        daemon_kind: DaemonKind | None,
        thread_id: UUID | None,
    ) -> None:
        cost_usd, cost_source = resolve_usage_cost(raw, catalog=get_pricing_catalog())
        record = UsageRecord(
            agent_id=self.session.agent_id,
            session_id=self.session.id,
            attempt_id=self.session.head_attempt_id,
            thread_id=thread_id,
            role=role,
            daemon_kind=daemon_kind,
            model=raw.model,
            provider_format=raw.provider_format.value,
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            cached_input_tokens=raw.cached_input_tokens,
            reasoning_tokens=raw.reasoning_tokens,
            cost_usd=cost_usd,
            cost_source=cost_source,
            usage_source=raw.usage_source,
            provider_generation_id=raw.provider_generation_id,
        )
        self._usage_buffer.add(record)
        self._budget_on_usage(record)
        self.broadcaster.broadcast_sync(
            {
                "type": "USAGE_UPDATED",
                "agent_id": str(self.session.agent_id),
                "session_id": str(self.session.id),
                "attempt_id": str(record.attempt_id) if record.attempt_id else None,
                "thread_id": str(record.thread_id) if record.thread_id else None,
                "role": record.role,
                "daemon_kind": record.daemon_kind,
                "model": record.model,
                "input_tokens": record.input_tokens,
                "output_tokens": record.output_tokens,
                "cached_input_tokens": record.cached_input_tokens,
                "reasoning_tokens": record.reasoning_tokens,
                "delta_cost_usd": float(record.cost_usd) if record.cost_usd is not None else None,
                "cost_source": record.cost_source,
            }
        )

    def _budget_on_usage(self, record: UsageRecord) -> None:
        """Feed one usage record into the budget meter and publish the outcome.

        Runs inside the synchronous usage sink shared by agent, subagent, and daemon calls,
        so it must stay non-blocking: events are appended in memory (the next flush persists
        them) and the live snapshot goes out through the sync broadcast path.
        """
        try:
            check = self._budget.on_usage(record)
        except Exception:
            logger.debug("Budget evaluation failed for session %s", self.session.id, exc_info=True)
            return

        if check.drain:
            self._pending_budget_drain = "budget_exhausted"
            if self._current_run_control is not None:
                self._current_run_control.request_drain("budget_exhausted")

        # Bookkeeping is best-effort: an operator-visible advisory or a lost event must never
        # mask the drain above, or the session would keep spending past an exhausted budget.
        try:
            thread = self.session.get_open_thread()
            if thread is not None:
                events = self._budget_events_for_check(check)
                if events:
                    for ev in events:
                        thread.append_event(ev)
                    self.session.touch()
            if self._budget.has_rules:
                self._budget_sync_broadcast()
        except Exception:
            logger.debug(
                "Failed recording budget outcome for session %s", self.session.id, exc_info=True
            )

    def _budget_sync_broadcast(self) -> None:
        """Emit a BUDGET_UPDATED snapshot without awaiting (usage sinks are synchronous)."""
        try:
            thread = self.session.get_open_thread()
            self.broadcaster.broadcast_sync(
                {
                    "type": "BUDGET_UPDATED",
                    "session_id": str(self.session.id),
                    "thread_id": str(thread.id) if thread is not None else None,
                    "budget": self._budget.snapshot().model_dump(mode="json"),
                }
            )
        except Exception:
            logger.debug(
                "Failed broadcasting budget snapshot for session %s",
                self.session.id,
                exc_info=True,
            )

    async def flush_usage(self, *, conn: Any | None = None) -> None:
        """Persist buffered LLM usage records to SQL, re-queuing on failure."""
        records = self._usage_buffer.drain()
        if not records:
            return
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            repo = SqlPersistenceRepository()
            if conn is not None:
                await repo.append_llm_usage_batch(conn, records=records)
            else:
                async with repo.db.transaction() as tx_conn:
                    await repo.append_llm_usage_batch(tx_conn, records=records)
        except Exception:
            self._usage_buffer.requeue(records)
            logger.debug(
                "Async SQL usage flush failed for session %s", self.session.id, exc_info=True
            )

    def _get_watched_secret_refs(self) -> list[tuple[str, str]]:
        """Return `(normalized_path, field)` pairs for the inference credential."""
        inf = self.session.config.inference
        if not inf.requires_api_key() or not inf.credential:
            return []
        cred = get_credential_store().get(inf.credential.strip())
        if isinstance(cred, ApiTokenCredential) and isinstance(cred.token, SecretLeaf):
            return [(cred.token.secret.path, cred.token.secret.field)]
        return []

    def refresh_secrets_sync(self) -> bool:
        """Check referenced secrets in OpenBao and reload if any version has increased."""
        refs = self._get_watched_secret_refs()
        if not refs:
            return False

        client = get_default_vault_client()
        needs_reload = False
        checked_paths: dict[str, int] = {}

        for norm_path, field in refs:
            loaded_ver = self._loaded_secret_versions.get((norm_path, field))
            if loaded_ver is None:
                needs_reload = True
                break
            if norm_path not in checked_paths:
                try:
                    meta = client.get_secret_metadata_sync(norm_path)
                    checked_paths[norm_path] = int(meta.get("current_version") or 1)
                except Exception:
                    try:
                        _, ver = client.get_secret_with_version_sync(norm_path)
                        checked_paths[norm_path] = ver
                    except Exception:
                        logger.debug(
                            "Failed to check secret version for %s during sync refresh",
                            norm_path,
                            exc_info=True,
                        )
                        continue
            current_ver = checked_paths.get(norm_path)
            if current_ver is not None and current_ver > loaded_ver:
                needs_reload = True
                break

        if not needs_reload:
            return False

        new_api_key, version_map = self._resolve_inference_api_key_sync()
        self._loaded_secret_versions = dict(version_map)
        self.session.secret_versions = {
            f"{k[0]}:{k[1]}": v for k, v in self._loaded_secret_versions.items()
        }
        self._apply_resolved_config_to_llm(self.session.config, new_api_key)
        logger.info(
            "Reloaded updated secret versions for session %s: %s",
            self.session.id,
            self._loaded_secret_versions,
        )
        return True

    async def refresh_secrets(self) -> bool:
        """Async check referenced secrets in OpenBao and reload if any version increased."""
        refs = self._get_watched_secret_refs()
        if not refs:
            return False

        client = get_default_vault_client()
        needs_reload = False
        checked_paths: dict[str, int] = {}

        for norm_path, field in refs:
            loaded_ver = self._loaded_secret_versions.get((norm_path, field))
            if loaded_ver is None:
                needs_reload = True
                break
            if norm_path not in checked_paths:
                try:
                    meta = await client.get_secret_metadata(norm_path)
                    checked_paths[norm_path] = int(meta.get("current_version") or 1)
                except Exception:
                    try:
                        _, ver = await client.get_secret_with_version(norm_path)
                        checked_paths[norm_path] = ver
                    except Exception:
                        logger.debug(
                            "Failed to check secret version for %s during async refresh",
                            norm_path,
                            exc_info=True,
                        )
                        continue
            current_ver = checked_paths.get(norm_path)
            if current_ver is not None and current_ver > loaded_ver:
                needs_reload = True
                break

        if not needs_reload:
            return False

        new_api_key, version_map = await self._resolve_inference_api_key_async()
        self._loaded_secret_versions = dict(version_map)
        self.session.secret_versions = {
            f"{k[0]}:{k[1]}": v for k, v in self._loaded_secret_versions.items()
        }
        self._apply_resolved_config_to_llm(self.session.config, new_api_key)
        logger.info(
            "Reloaded updated secret versions for session %s: %s",
            self.session.id,
            self._loaded_secret_versions,
        )
        return True

    def _provide_prompt_for_request(self, _req: Any) -> str:
        """Check for newer secret versions per-inference and return the effective system prompt."""
        try:
            self.refresh_secrets_sync()
        except Exception:
            logger.debug("Error refreshing secrets before model inference", exc_info=True)
        return self.build_effective_system_prompt()

    def _provide_messages_for_request(self, request: Any) -> list[Any] | None:
        """Supply a synthetic trigger HumanMessage when auto-waking a fresh phase thread."""
        msgs = getattr(request, "messages", None)
        if not msgs:
            open_thread = self.session.get_open_thread()
            return [
                HumanMessage(
                    content=(
                        f"Begin mode '{open_thread.mode}'"
                        + (f" phase '{open_thread.phase}'." if open_thread.phase else ".")
                    )
                )
            ]
        return None

    def get_sandbox_backend(self) -> SeamusOpenSandboxBackend:
        """Return or lazily initialize the SeamusOpenSandboxBackend for this session."""
        if self._sandbox_backend is None:
            self._agent = self._build_deep_agent()
        if self._sandbox_backend is None:
            msg = f"Sandbox backend was not initialized for session {self.session.id}"
            raise RuntimeError(msg)
        return self._sandbox_backend

    async def stream_terminal_command(
        self,
        command: str,
        working_directory: str | None = None,
        timeout: int | None = 300,
    ) -> AsyncGenerator[str, None]:
        """Stream command execution inside the sandbox container via SSE events.

        Yields SSE formatted data lines:
        - data: {"type": "stdout", "data": line}
        - data: {"type": "stderr", "data": line}
        - data: {"type": "exit", "exit_code": int, "working_directory": str}
        - data: {"type": "error", "message": str}
        """
        backend = self.get_sandbox_backend()
        effective_timeout = timeout if timeout is not None else 300
        initial_workdir = (working_directory or "").strip() or backend.settings.workdir

        cmd_stripped = command.strip()
        if not cmd_stripped:
            exit_data = {
                "type": "exit",
                "exit_code": 0,
                "working_directory": initial_workdir,
            }
            yield f"data: {json.dumps(exit_data)}\n\n"
            return

        wrapped_command = (
            f"{command}\n"
            f"__SEAMUS_STATUS__=$?\n"
            f'echo "__SEAMUS_CWD__=$(pwd)"\n'
            f"exit $__SEAMUS_STATUS__"
        )

        queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue()
        loop = asyncio.get_running_loop()
        current_workdir = initial_workdir
        delivered_any = False

        def on_stdout(msg: Any) -> None:
            nonlocal current_workdir, delivered_any
            text = getattr(msg, "text", str(msg))
            if text.startswith("__SEAMUS_CWD__="):
                current_workdir = text.split("__SEAMUS_CWD__=", 1)[1].strip()
                return
            delivered_any = True
            loop.call_soon_threadsafe(queue.put_nowait, {"type": "stdout", "data": text})

        def on_stderr(msg: Any) -> None:
            nonlocal delivered_any
            text = getattr(msg, "text", str(msg))
            delivered_any = True
            loop.call_soon_threadsafe(queue.put_nowait, {"type": "stderr", "data": text})

        def run_sync() -> None:
            try:
                from datetime import timedelta

                from opensandbox.models.execd import RunCommandOpts
                from opensandbox.models.execd_sync import ExecutionHandlersSync

                handlers = ExecutionHandlersSync(
                    on_stdout=on_stdout,
                    on_stderr=on_stderr,
                )
                opts = RunCommandOpts(
                    working_directory=initial_workdir,
                    timeout=timedelta(seconds=effective_timeout) if effective_timeout else None,
                )

                def _exec_in_sandbox() -> Any:
                    sandbox = backend._sandbox
                    return sandbox.commands.run(wrapped_command, opts=opts, handlers=handlers)

                execution = backend.run_with_recovery(_exec_in_sandbox)

                # Fallback delivery for mocked / non-streaming execution handlers in tests
                if not delivered_any and hasattr(execution, "logs"):
                    for m in getattr(execution.logs, "stdout", []):
                        on_stdout(m)
                    for m in getattr(execution.logs, "stderr", []):
                        on_stderr(m)

                exit_code = getattr(execution, "exit_code", 0)
                if exit_code is None:
                    exit_code = 0

                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {
                        "type": "exit",
                        "exit_code": int(exit_code),
                        "working_directory": current_workdir,
                    },
                )
            except Exception as exc:
                logger.error("Terminal command execution failed: %s", exc, exc_info=True)
                loop.call_soon_threadsafe(
                    queue.put_nowait,
                    {"type": "error", "message": str(exc)},
                )
            finally:
                loop.call_soon_threadsafe(queue.put_nowait, None)

        task = asyncio.create_task(asyncio.to_thread(run_sync))
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield f"data: {json.dumps(item)}\n\n"
        finally:
            if not task.done():
                task.cancel()

    def complete_terminal_input(
        self,
        prefix: str,
        working_directory: str | None = None,
    ) -> dict[str, Any]:
        """Return shell completion candidates and common prefix for a terminal input prefix."""
        import os
        import shlex

        backend = self.get_sandbox_backend()
        effective_workdir = (working_directory or "").strip() or backend.settings.workdir

        trailing_space = prefix.endswith(" ")
        parts = prefix.split()
        if trailing_space or not parts:
            token = ""
            is_first_word = len(parts) == 0
        else:
            token = parts[-1]
            is_first_word = len(parts) == 1

        # If the first word contains '/', complete as a file/executable path
        # instead of a bare command.
        if is_first_word and "/" not in token:
            compgen_flag = "-c"
        else:
            compgen_flag = "-f"

        quoted_token = shlex.quote(token)
        probe_cmd = (
            f"bash -lc 'for m in $(compgen {compgen_flag} -- {quoted_token}); do "
            f'[ -d "$m" ] && printf "%s/\\n" "$m" || printf "%s\\n" "$m"; '
            f"done' | sort -u | head -n 50"
        )

        from datetime import timedelta

        from opensandbox.models.execd import RunCommandOpts

        opts = RunCommandOpts(
            working_directory=effective_workdir,
            timeout=timedelta(seconds=5),
        )

        def _exec_probe() -> Any:
            return backend._sandbox.commands.run(probe_cmd, opts=opts)

        execution = backend.run_with_recovery(_exec_probe)
        stdout_lines: list[str] = []
        logs = getattr(execution, "logs", None)
        if logs is not None:
            for item in getattr(logs, "stdout", []) or []:
                text = getattr(item, "text", str(item))
                stdout_lines.extend(text.splitlines())

        candidates = sorted({line.strip() for line in stdout_lines if line.strip()})
        common_prefix = os.path.commonprefix(candidates) if candidates else token
        return {
            "token": token,
            "common_prefix": common_prefix,
            "candidates": candidates,
        }

    def _mounted_project_paths(self) -> list[str]:
        """Return ordered `/projects/<mount_name>` paths for configured repositories."""
        if not self.session.config.repositories:
            return []
        mount_paths = calculate_mount_paths(self.session.config.repositories)
        return [
            f"/projects/{mount_paths.get(repo.id, 'repo')}"
            for repo in self.session.config.repositories
        ]

    def build_effective_system_prompt(
        self,
        include_dynamic_context: bool = True,
        thread: Thread | None = None,
        timestamp: datetime | None = None,
    ) -> str:
        """Dynamically assemble the effective LMXML system prompt for the session."""
        sandbox_settings = get_sandbox_settings()
        raw_prompt = (
            self._resolved_system_prompt
            if self._resolved_system_prompt is not None
            else (self.session.config.system_prompt or "")
        )
        custom_prompt = raw_prompt.strip()
        target_thread = thread or (
            self.session.get_open_thread()
            if self.session.is_active or self.session.threads
            else None
        )
        mode = target_thread.mode if target_thread else ModeName.CHAT.value
        phase = target_thread.phase if target_thread else None

        ws_mgr = get_workspace_manager()
        data_dir = ws_mgr.get_session_data_dir(self.session.agent_id, self.session.id)
        ext_mgr = get_external_repo_manager()
        projects_dir = ext_mgr.get_session_projects_dir(self.session.agent_id, self.session.id)
        discovered = discover_context_files(
            workspace_data_dir=data_dir,
            repositories=self.session.config.repositories,
            projects_dir=projects_dir,
            rules_patterns=self.session.config.rules_patterns,
        )

        skills_doc: SkillsPromptDocument | None = None
        if self.session.config.skills_implementation == SkillsImplementation.SEAMUS:
            all_skills = self.get_discovered_skills(thread=target_thread)
            avail = [
                AvailableSkillPromptItem(name=s.name, description=s.description)
                for s in all_skills
                if s.active
            ]
            active_items = [
                ActiveSkillPromptItem(name=s.name, instructions=s.instructions)
                for s in all_skills
                if s.active and s.loaded
            ]
            if avail:
                skills_doc = SkillsPromptDocument(
                    available_skills=avail,
                    active_skills=active_items if active_items else None,
                )

        plan_str: str | None = None
        if self.session.config.todo_implementation == TodoImplementation.SEAMUS:
            if target_thread and target_thread.todos:
                plan_str = render_plan_text(target_thread.todos)

        effective_timestamp = timestamp if timestamp is not None else self._turn_timestamp

        return build_effective_system_prompt(
            workdir=sandbox_settings.workdir,
            custom_prompt=custom_prompt or None,
            session_id=str(self.session.id),
            agent_id=str(self.session.agent_id),
            include_dynamic_context=include_dynamic_context,
            timestamp=effective_timestamp,
            mode=mode,
            phase=phase,
            active_plan_id=self.session.active_plan_id,
            active_plan_title=self._get_active_plan_title(),
            discovered_context=discovered,
            skills=skills_doc,
            plan=plan_str,
            artifacts_implementation=self.session.config.artifacts_implementation,
            persona=self.session.config.persona,
            toolchain_catalog=(
                self._sandbox_backend.toolchain_catalog
                if self._sandbox_backend is not None
                else None
            ),
            mounted_projects=self._mounted_project_paths(),
            todo_implementation=self.session.config.todo_implementation,
            thread_message_overlap=self.session.config.thread_message_overlap,
            include_supervisory_messages=self._should_include_supervisory_prompt(target_thread),
        )

    def _should_include_supervisory_prompt(self, thread: Thread | None) -> bool:
        """Return True when supervisory message guidance should be included in the system prompt."""
        return (
            self.session.config.health.mode == HealthMode.ACTIVE
            or is_plan_supervision_active(
                thread,
                self.session.config.plan_supervision_interval,
                execute_supervision_config=self.session.config.plan_execute_supervision,
            )
            or is_chat_supervision_active(thread, self.session.config.chat_supervision)
        )

    def get_discovered_skills(self, thread: Thread | None = None) -> list[DiscoveredSkill]:
        """Return discovered skills for this session, reflecting precedence and load state."""
        target_thread = thread or (
            self.session.get_open_thread()
            if self.session.is_active or self.session.threads
            else None
        )
        active_skill_names = target_thread.active_skills if target_thread else []
        return discover_session_skills(
            agent_id=self.session.agent_id,
            session_id=self.session.id,
            skills_implementation=self.session.config.skills_implementation,
            repositories=self.session.config.repositories,
            active_skill_names=active_skill_names,
            artifacts_implementation=self.session.config.artifacts_implementation,
        )

    @property
    def sandbox_system_prompt(self) -> str:
        """Return the base OpenSandbox scaffolding system prompt."""
        sandbox_settings = get_sandbox_settings()
        open_thread = self.session.get_open_thread()
        return build_scaffold_prompt(
            sandbox_settings.workdir,
            mode=open_thread.mode,
            phase=open_thread.phase,
            active_plan_id=self.session.active_plan_id,
            active_plan_title=self._get_active_plan_title(),
            artifacts_implementation=self.session.config.artifacts_implementation,
            persona=self.session.config.persona,
            mounted_projects=self._mounted_project_paths(),
            todo_implementation=self.session.config.todo_implementation,
            thread_message_overlap=self.session.config.thread_message_overlap,
            include_supervisory_messages=self._should_include_supervisory_prompt(open_thread),
        )

    @property
    def effective_system_prompt(self) -> str:
        """Return the composite effective system prompt passed to the agent."""
        return self.build_effective_system_prompt()

    @property
    def agent(self) -> LangGraphAgent:
        """Return the underlying LangGraphAgent instance."""
        return self._agent

    def reload_config(self, session: Session | None = None) -> None:
        """Recompile agent graph with updated session config while preserving SSE and state."""
        if session is not None:
            old_repos = {r.id: r for r in self.session.config.repositories}
            new_repos = {r.id: r for r in session.config.repositories}
            removed_ids = set(old_repos.keys()) - set(new_repos.keys())
            if removed_ids:
                old_mounts = calculate_mount_paths(self.session.config.repositories)
                ext_mgr = get_external_repo_manager()
                for rem_id in removed_ids:
                    mount_name = old_mounts.get(rem_id, "repo")
                    ext_mgr.unmount_working_copy(self.session.agent_id, self.session.id, mount_name)
            new_repo_snapshots = {
                r.id: r.model_dump(mode="json") for r in session.config.repositories
            }
            if self._sandbox_backend is not None and (
                self._loaded_sandbox_image != session.config.sandbox_image
                or self._loaded_repo_snapshots != new_repo_snapshots
            ):
                self._sandbox_backend.destroy()
                self._sandbox_backend = None
            if session.head_attempt_id != self._loaded_head_attempt_id:
                self._pending_pause_health_triage = None
                reseed_count = len(
                    {
                        att.config.inference.resample_k
                        for att in session.ordered_attempts()
                        if getattr(att.config.inference, "resample_k", 0) > 0
                    }
                )
                carryover = self._pending_reseed_carryover_note
                self._pending_reseed_carryover_note = None
                self.health_supervisor.update_config(
                    session.config.health,
                    resample_k=session.config.inference.resample_k,
                )
                self.health_supervisor.reset_for_new_attempt(
                    resample_k=session.config.inference.resample_k,
                    reseed_forks_this_session=reseed_count,
                    initial_guidance=carryover,
                )
            else:
                self.health_supervisor.update_config(
                    session.config.health,
                    resample_k=session.config.inference.resample_k,
                )
            self.session = session
            self._loaded_head_attempt_id = session.head_attempt_id
            self._loaded_sandbox_image = session.config.sandbox_image
            self._loaded_repo_snapshots = new_repo_snapshots
        try:
            self._agent = self._build_deep_agent()
        except CredentialResolutionError as exc:
            self._blocked_error = exc
            self._agent = None
            raise

    def is_draining(self) -> bool:
        """Return True when pause has been requested while a turn is still finishing."""
        return bool(
            self.session.paused and self._active_task is not None and not self._active_task.done()
        )

    def request_pause(self) -> bool:
        """Mark session paused and request cooperative drain of any active graph run."""
        self.session.paused = True
        self.session.touch()
        if self._current_run_control is not None:
            self._current_run_control.request_drain("paused")
        return self.is_draining()

    async def pause(self) -> bool:
        """Enable pause for this session and broadcast pause state."""
        draining = self.request_pause()
        await self.broadcaster.broadcast(
            {
                "type": "SESSION_PAUSED",
                "session_id": str(self.session.id),
                "paused": True,
                "draining": draining,
            }
        )
        return draining

    def _flush_deferred_naming(self) -> None:
        """Schedule any naming daemon runs that were deferred while paused using current config."""
        thread_ids = list(dict.fromkeys(self._pending_pause_naming_threads))
        self._pending_pause_naming_threads.clear()
        run_session_naming = self._pending_pause_session_naming
        self._pending_pause_session_naming = False

        if not self.session.is_active:
            return
        naming_cfg = self.session.config.daemons.naming
        if not naming_cfg.enabled or not naming_cfg.model:
            return

        from seamus.harness.daemons.naming import (
            execute_session_naming,
            execute_thread_naming,
        )

        all_threads = self.session.all_threads()
        for tid in thread_ids:
            th = all_threads.get(tid) or self.session.get_open_thread()
            if th is not None:
                asyncio.create_task(execute_thread_naming(self, th))
        if run_session_naming and len(self.session.resolve_attempt_threads()) > 1:
            asyncio.create_task(execute_session_naming(self))

    async def _sleep_interruptible(self, delay: float) -> bool:
        """Sleep up to ``delay`` seconds in short slices; return False if paused/killed."""
        if delay <= 0:
            return not self.session.paused and self.session.is_active
        deadline = asyncio.get_running_loop().time() + delay
        while True:
            if self.session.paused or not self.session.is_active:
                return False
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return True
            await asyncio.sleep(min(0.1, remaining))

    async def _fork_health_recovery_attempt(
        self,
        thread: Thread,
        *,
        reason: str,
        reseed: bool,
        guidance_note: str | None = None,
    ) -> Attempt | None:
        """Fork an explicit ``RECOVERY`` Attempt from the last clean bubble."""
        parent_attempt_id: str | None = str(self.session.head_attempt_id)
        bubble = find_last_successful_bubble(thread, session=self.session)
        if bubble is not None:
            target_id, item_type = bubble
        else:
            cross_bubble = find_last_successful_bubble_across_attempts(self.session)
            if not cross_bubble:
                logger.warning(
                    "Health recovery wanted to retry session %s but found no clean bubble",
                    self.session.id,
                )
                return None
            parent_attempt_id, target_id, item_type = cross_bubble

        new_cfg = None
        if reseed:
            next_k = self.session.config.inference.resample_k + 1
            new_cfg = self.session.config.model_copy(deep=True)
            new_cfg.inference.resample_k = next_k

        if guidance_note:
            self._pending_reseed_carryover_note = guidance_note

        from seamus.harness.store import get_harness_store

        store = get_harness_store()
        try:
            att = await store.fork_attempt_async(
                agent_identifier=str(self.session.agent_id),
                session_identifier=str(self.session.id),
                trigger=AttemptTrigger.RECOVERY,
                trigger_reason=reason,
                target_id=target_id,
                position="after",
                item_type=item_type,
                parent_attempt_id=parent_attempt_id,
                new_config=new_cfg,
                allow_active_runner=True,
                defer_resume=True,
            )
            await self._broadcast_health_updated()
            return att
        except Exception:
            if guidance_note:
                self._pending_reseed_carryover_note = None
            logger.exception("Health recovery Attempt fork failed for session %s", self.session.id)
            return None

    async def _persist_health_pause(
        self,
        thread: Thread,
        *,
        restore_active_attempt: bool = False,
    ) -> None:
        """Mark session paused from health guardrails and persist to SQL."""
        self.health_supervisor.paused_by_health = True
        self.session.paused = True
        if restore_active_attempt and self.session.head_attempt.status == AttemptStatus.RETRYING:
            self.session.head_attempt.status = AttemptStatus.ACTIVE
            thread.status = AgentStatus.AWAITING_USER
        self.session.touch()
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            _hp_repo = SqlPersistenceRepository()
            async with _hp_repo.db.transaction() as _conn:
                await _hp_repo.update_session_paused(
                    _conn,
                    session_id=self.session.id,
                    paused=True,
                    touched_at=self.session.last_touched_at,
                )
        except Exception:
            logger.debug(
                "Failed to persist health pause for session %s",
                self.session.id,
                exc_info=True,
            )
        await self._broadcast_health_updated(thread)

    async def _handle_health_crash_triage(
        self,
        thread: Thread,
        caught_exc: Exception | None,
        err_dict: dict[str, Any],
        err_reason: str | None,
        *,
        disposition: ErrorDisposition,
        disp_reason: str,
    ) -> Literal["retried", "paused", "fail"]:
        """Execute active crash recovery (R0 backoff Attempt fork -> Tier-N LLM Judge)."""
        err_type = str(
            err_dict.get("error_type")
            or err_dict.get("errorType")
            or (type(caught_exc).__name__ if caught_exc else "UnknownError")
        )
        raw_status = err_dict.get("status_code") or err_dict.get("statusCode")
        status_code = raw_status if isinstance(raw_status, int) else None
        sup = self.health_supervisor
        sig = sup.record_error_signal(
            disposition,
            disp_reason,
            status_code=status_code,
            error_type=err_type,
        )
        sig_ev = sup._signal_to_event(sig)

        can_r0 = (
            disposition == ErrorDisposition.TRANSIENT
            and sup.config.transient_backoff
            and sup.transient_retries_this_session < sup.config.max_transient_retries
        )
        if can_r0:
            retry_idx = sup.transient_retries_this_session
            sup.transient_retries_this_session += 1
            delay = sup.compute_backoff_delay(retry_idx)
            int_ev = sup.make_transient_intervention_event(
                sig,
                status="applied",
                summary=(
                    f"Waiting {delay:.2f}s before forking RECOVERY Attempt "
                    f"(transient retry {retry_idx + 1}/{sup.config.max_transient_retries})"
                ),
                details={
                    "delay_seconds": round(delay, 3),
                    "retry_number": retry_idx + 1,
                    "max_retries": sup.config.max_transient_retries,
                },
            )
            await self._emit_health_events(thread, [sig_ev, int_ev])
            ok = await self._sleep_interruptible(delay)
            if not ok:
                return "fail"
            att = await self._fork_health_recovery_attempt(
                thread,
                reason=err_reason or disp_reason,
                reseed=False,
            )
            if att is not None:
                return "retried"
            return "fail"

        # Transient retries exhausted or unclassified/ambiguous error -> Tier-N LLM Health Judge
        judge_cfg = sup.config.judge
        can_judge = (
            disposition != ErrorDisposition.PERMANENT
            and judge_cfg.enabled
            and judge_cfg.invoke_on_ambiguous_error
            and bool(judge_cfg.model)
            and sup.judge_interventions_this_session < judge_cfg.max_judge_interventions_per_session
        )
        if not can_judge:
            await self._emit_health_events(thread, [sig_ev])
            return "fail"

        await self._emit_health_events(thread, [sig_ev])
        try:
            decision = await invoke_health_judge(
                self,
                thread,
                entry_point="crash",
                exc=caught_exc,
                err_event=err_dict,
                disposition=disposition,
            )
        except Exception:
            logger.exception("Tier-N Health Judge invocation failed on crash")
            return "fail"

        if decision is None:
            return "fail"

        if decision.action in (
            HealthJudgeAction.RETRY_CLEAN_POINT,
            HealthJudgeAction.RETRY_WITH_RESEED,
        ):
            reseed = decision.action == HealthJudgeAction.RETRY_WITH_RESEED
            next_k = self.session.config.inference.resample_k + (1 if reseed else 0)
            int_ev = sup.make_judge_intervention_event(
                sig,
                status="applied",
                summary=decision.reason
                or (
                    f"LLM Judge forking RECOVERY Attempt (reseed k={next_k})"
                    if reseed
                    else "LLM Judge forking RECOVERY Attempt"
                ),
                details={
                    "action": decision.action.value,
                    "reason": decision.reason,
                    "guidance_note": decision.guidance_note,
                    "delay_seconds": decision.delay_seconds,
                    "next_resample_k": next_k if reseed else None,
                },
            )
            await self._emit_health_events(thread, [int_ev])
            ok = await self._sleep_interruptible(decision.delay_seconds)
            if not ok:
                return "fail"
            att = await self._fork_health_recovery_attempt(
                thread,
                reason=decision.reason or err_reason or "LLM Judge recovery",
                reseed=reseed,
                guidance_note=decision.guidance_note,
            )
            if att is not None:
                return "retried"
            return "fail"

        if decision.action == HealthJudgeAction.PAUSE_CONSULT:
            int_ev = sup.make_judge_intervention_event(
                sig,
                status="applied",
                summary=decision.reason or "LLM Judge paused session for operator review",
                details={
                    "action": decision.action.value,
                    "reason": decision.reason,
                    "guidance_note": decision.guidance_note,
                },
            )
            await self._emit_health_events(thread, [int_ev])
            await self._persist_health_pause(thread, restore_active_attempt=True)
            await self.broadcaster.broadcast(
                {
                    "type": "SESSION_PAUSED",
                    "session_id": str(self.session.id),
                    "paused": True,
                    "draining": False,
                }
            )
            await self.broadcaster.broadcast(
                {
                    "type": "STATUS_CHANGED",
                    "status": AgentStatus.AWAITING_USER.value,
                }
            )
            return "paused"

        int_ev = sup.make_judge_intervention_event(
            sig,
            status="failed",
            summary=decision.reason or "LLM Judge classified failure as unrecoverable",
            details={
                "action": decision.action.value,
                "reason": decision.reason,
            },
        )
        await self._emit_health_events(thread, [int_ev])
        return "fail"

    async def _run_deferred_health_crash_triage(
        self,
        thread: Thread,
        caught_exc: Exception | None,
        err_dict: dict[str, Any],
        err_reason: str | None,
        run_id: str,
    ) -> None:
        """Run crash health triage that was deferred while the session was paused."""
        if not self.session.is_active or self.session.paused:
            return
        outcome = "fail"
        if self.session.config.health.mode == HealthMode.ACTIVE:
            err_type = str(
                err_dict.get("error_type")
                or err_dict.get("errorType")
                or (type(caught_exc).__name__ if caught_exc else "UnknownError")
            )
            disposition, disp_reason = classify_provider_error(
                caught_exc,
                error_type=err_type,
                error_message=err_reason,
            )
            outcome = await self._handle_health_crash_triage(
                thread,
                caught_exc,
                err_dict,
                err_reason,
                disposition=disposition,
                disp_reason=disp_reason,
            )

        if outcome == "paused":
            return

        if outcome == "fail":
            if self.session.is_active or self.session.head_attempt.status == AttemptStatus.RETRYING:
                self.session.fail(reason=err_reason)
            if self._sandbox_backend is not None:
                self._sandbox_backend.destroy()
            try:
                ws_mgr = get_workspace_manager()
                agent_entity = self._resolve_agent_entity()
                if agent_entity is not None:
                    ws_mgr.close_sync_pr(self.session, agent_entity)
            except Exception:
                logger.exception("Failed to close Sync PR on deferred session failure")
            await self._flush_run_final_state(thread, f"{run_id}-fail")
            return

        pending_resume = self._pending_attempt_resume
        self._pending_attempt_resume = None
        if pending_resume is not None and self.session.is_active and not self.session.paused:
            next_thread, next_user_msg = pending_resume
            await self.resume_turn(next_thread, user_message=next_user_msg)

    async def unpause(self) -> bool:
        """Disable pause for this session and resume pending checkpoint/deferred work."""
        self.session.paused = False
        self.session.touch()
        await self.broadcaster.broadcast(
            {
                "type": "SESSION_PAUSED",
                "session_id": str(self.session.id),
                "paused": False,
                "draining": False,
            }
        )
        if self.health_supervisor.paused_by_health:
            self.health_supervisor.paused_by_health = False
            self.health_supervisor.interventions_this_attempt = max(
                0, self.health_supervisor.interventions_this_attempt - 2
            )
            await self._broadcast_health_updated()
        await self._handle_budget_unpause()
        if self._active_task is not None and not self._active_task.done():
            return False

        self._flush_deferred_naming()

        if self._pending_pause_health_triage is not None:
            ac_thread, ac_exc, ac_err_dict, ac_err_reason, ac_run_id = (
                self._pending_pause_health_triage
            )
            self._pending_pause_health_triage = None
            if self.session.is_active and ac_thread.id in self.session.threads:
                asyncio.create_task(
                    self._run_deferred_health_crash_triage(
                        ac_thread, ac_exc, ac_err_dict, ac_err_reason, ac_run_id
                    )
                )
                return True

        if not self.session.is_active:
            return False

        if self._pending_pause_wake:
            self._pending_pause_wake = False
            await self.resume_turn(self.session.get_open_thread(), user_message=None)
            return True

        open_thread = self.session.get_open_thread()
        graph = getattr(self._agent, "graph", None)
        if graph is not None and hasattr(graph, "aget_state"):
            try:
                state = await graph.aget_state({"configurable": {"thread_id": open_thread.id.hex}})
                if state is not None and bool(getattr(state, "next", None)):
                    await self.resume_turn(open_thread, user_message=None)
                    return True
            except Exception:
                logger.debug(
                    "Failed inspecting checkpoint state on unpause for %s",
                    self.session.id,
                    exc_info=True,
                )
        return False

    def is_awaiting_user(self) -> bool:
        """Check if the session's active thread is currently awaiting user input."""
        if not self.session.is_active:
            return False
        thread = self.session.get_open_thread()
        return thread.status == AgentStatus.AWAITING_USER and (
            self._active_task is None or self._active_task.done()
        )

    @staticmethod
    def _cancel_future_threadsafe(fut: asyncio.Future[Any]) -> None:
        """Cancel an asyncio Future/Task safely from its owning loop or another thread."""
        if fut.done():
            return
        try:
            running_loop = asyncio.get_running_loop()
        except RuntimeError:
            running_loop = None
        fut_loop = fut.get_loop()
        if running_loop is fut_loop:
            fut.cancel()
        elif not fut_loop.is_closed():
            with contextlib.suppress(RuntimeError):
                fut_loop.call_soon_threadsafe(fut.cancel)

    def kill(self) -> None:
        """Manually terminate the runner task and transition session to KILLED."""
        self._current_run_control = None
        self._pending_pause_wake = False
        self._pending_pause_naming_threads.clear()
        self._pending_pause_session_naming = False
        self._pending_pause_health_triage = None
        active_task = self._active_task
        was_running = active_task is not None and not active_task.done()
        self.health_supervisor.paused_by_health = False
        if active_task is not None and not active_task.done():
            self._cancel_future_threadsafe(active_task)
        for pending_fut in list(self._pending_clicks.values()):
            if not pending_fut.done():
                self._cancel_future_threadsafe(pending_fut)
        if self._sandbox_backend is not None:
            self._sandbox_backend.destroy()

        try:
            thread = self.session.get_open_thread()
            started_tids: set[str] = set()
            finished_tids: set[str] = set()
            for ev in thread.events:
                ev_type = getattr(ev, "type", None) or (
                    ev.get("type") if isinstance(ev, dict) else None
                )
                tid = getattr(ev, "tool_call_id", None) or (
                    ev.get("tool_call_id") if isinstance(ev, dict) else None
                )
                if tid:
                    if ev_type in ("TOOL_CALL_START", "TOOL_CALL_ARGS", "TOOL_CALL_END"):
                        started_tids.add(str(tid))
                    elif ev_type in ("TOOL_CALL_RESULT", "tool_call_result"):
                        finished_tids.add(str(tid))

            pending_tids = started_tids - finished_tids
            if pending_tids or thread.status == AgentStatus.EXECUTING_TOOL:
                if not pending_tids:
                    pending_tids = {"interrupted"}
                for tid in sorted(pending_tids):
                    interrupted_res = {
                        "type": "TOOL_CALL_RESULT",
                        "tool_call_id": tid,
                        "content": "Execution interrupted: session was killed.",
                        "role": "tool",
                        "is_error": True,
                    }
                    thread.append_event(interrupted_res)
                    self.broadcaster.broadcast_sync(interrupted_res)

            is_active_turn = thread.status in (
                AgentStatus.AWAITING_LLM,
                AgentStatus.EXECUTING_TOOL,
            )
            if was_running or is_active_turn:
                err_event = {
                    "type": "RUN_ERROR",
                    "message": "Session was killed mid-execution.",
                }
                thread.append_event(err_event)
                self.broadcaster.broadcast_sync(err_event)

            thread.status = AgentStatus.ERROR
            thread.touch()
            try:
                loop = asyncio.get_running_loop()
                loop.create_task(self._flush_unpersisted_events_to_sql(thread))
            except RuntimeError:
                pass
        except Exception:
            logger.exception("Error cleaning up interrupted tool calls on kill")

        self.session.kill()

    async def release_for_relocation(self) -> None:
        """Detach the sandbox before the session's identity moves; never emits RUN_ERROR.

        Callers have already proven the session idle, so thread/attempt status must stay
        untouched; only the sandbox (whose subPaths and git-RPC token are bound to the old
        agent id) is destroyed.
        """
        backend = self._sandbox_backend
        if backend is None:
            return
        self._sandbox_backend = None
        await asyncio.to_thread(backend.destroy)

    async def resume_turn(
        self,
        thread: Thread | None = None,
        user_message: UserMessage | None = None,
    ) -> None:
        """Resume execution in an existing thread.

        Used when branching to retry inference or re-execute tool calls.
        """
        async with self._lock:
            if not self.session.is_active:
                msg = f"Session '{self.session.id}' is not active."
                raise SessionBusyError(msg)
            target_thread = thread or self.session.get_open_thread()
            target_thread.status = AgentStatus.AWAITING_LLM
            target_thread.touch()
            self.session.touch()
            try:
                from seamus.persistence.db.repository import SqlPersistenceRepository

                _repo = SqlPersistenceRepository()
                async with _repo.db.transaction() as _conn:
                    await _repo.update_thread_status(
                        _conn,
                        thread_id=target_thread.id,
                        status=target_thread.status.value,
                    )
            except Exception:
                logger.debug("Failed to flush thread status on resume_turn", exc_info=True)

            self._active_task = asyncio.create_task(
                self._run_loop(target_thread, user_message=user_message)
            )

    def handle_make_artifact(
        self,
        family: str,
        manifest: ArtifactManifest | dict[str, Any] | str,
        components: list[dict[str, Any]] | Any,
        uuid: str | None = None,
    ) -> str:
        """Create an atomic A2UI renderable artifact in /artifacts/<family>/<uuid>/."""
        mutations: list[str] = []

        raw_manifest = manifest
        if isinstance(raw_manifest, str):
            try:
                raw_manifest = json.loads(raw_manifest)
                mutations.append("Parsed manifest from JSON string.")
            except Exception as e:
                return (
                    f"Failed to render A2UI surface. Artifact was not stored.\n"
                    f"Validation errors:\n- Invalid manifest JSON: {e}"
                )

        manifest_obj: ArtifactManifest | None = None
        manifest_errors: list[str] = []
        if isinstance(raw_manifest, ArtifactManifest):
            manifest_obj = raw_manifest
        elif isinstance(raw_manifest, dict):
            try:
                manifest_obj = ArtifactManifest.model_validate(raw_manifest)
            except Exception as e:
                manifest_errors.append(f"Invalid manifest: {e}")
        else:
            manifest_errors.append(
                f"Invalid manifest: expected dict or ArtifactManifest, got "
                f"{type(raw_manifest).__name__}."
            )

        if manifest_errors or manifest_obj is None:
            formatted_errors = "\n".join(f"- {err}" for err in manifest_errors)
            return (
                f"Failed to render A2UI surface. Artifact was not stored.\n"
                f"Validation errors:\n{formatted_errors}"
            )

        # Normalize components loosely and auto-declare any undeclared buttons in manifest
        normalized_components = normalize_a2ui_components(components, mutation_log=mutations)
        auto_declare_manifest_buttons(manifest_obj, normalized_components, mutation_log=mutations)

        surface_errors = validate_a2ui_surface(
            components=normalized_components,
            manifest=manifest_obj,
        )
        if surface_errors:
            formatted_errors = "\n".join(f"- {err}" for err in surface_errors)
            return (
                f"Failed to render A2UI surface. Artifact was not stored.\n"
                f"Validation errors:\n{formatted_errors}"
            )

        surface_warnings = check_a2ui_surface_warnings(components=components)

        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        inst_uuid = ArtifactBuilder.create_artifact(
            artifacts_dir=artifacts_dir,
            family=family,
            manifest=manifest_obj,
            components=normalized_components,
            uuid=uuid,
        )
        art_event = {
            "type": "ARTIFACT_CREATED",
            "artifact_id": inst_uuid,
            "kind": family,
            "uuid": inst_uuid,
            "title": manifest_obj.name,
        }
        self.broadcaster.broadcast_sync(art_event)
        thread = self.session.get_open_thread()
        if thread is not None:
            thread.append_event(art_event)

        response = inst_uuid
        if mutations:
            mutations_text = "\n".join(f"- {m}" for m in mutations)
            response += f"\n\nNotice: Automatically normalized component tree:\n{mutations_text}"
        if surface_warnings:
            warnings_text = "\n".join(f"- {w}" for w in surface_warnings)
            response += f"\n\nWarning: Incomplete A2UI component tree:\n{warnings_text}"

        return response

    def handle_make_questionnaire(
        self,
        title: str = "Questionnaire",
        questions: list[Question | dict[str, Any]] | None = None,
        blocking: bool = True,
        exposition: Literal["tabbed", "embedded"] = "embedded",
    ) -> str:
        """Create an atomic questionnaire artifact."""
        q_objs: list[Question] = []
        for q in questions or []:
            if isinstance(q, Question):
                q_objs.append(q)
            elif isinstance(q, QuestionItem):
                q_objs.append(q.to_question())
            elif isinstance(q, dict):
                q_objs.append(Question.model_validate(q))
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        inst_uuid = QuestionnaireBuilder.create_questionnaire(
            artifacts_dir=artifacts_dir,
            title=title,
            questions=q_objs,
            blocking=blocking,
            exposition=exposition,
        )
        art_event = {
            "type": "ARTIFACT_CREATED",
            "artifact_id": inst_uuid,
            "kind": "questionnaires",
            "uuid": inst_uuid,
            "title": title,
        }
        self.broadcaster.broadcast_sync(art_event)
        thread = self.session.get_open_thread()
        if thread is not None:
            thread.append_event(art_event)
        return inst_uuid

    def handle_make_form(
        self,
        title: str = "Form",
        fields: list[Question | dict[str, Any]] | None = None,
        blocking: bool = False,
        exposition: Literal["tabbed", "embedded"] = "tabbed",
    ) -> str:
        """Create an atomic form artifact."""
        f_objs: list[Question] = []
        for f in fields or []:
            if isinstance(f, Question):
                f_objs.append(f)
            elif isinstance(f, QuestionItem):
                f_objs.append(f.to_question())
            elif isinstance(f, dict):
                f_objs.append(Question.model_validate(f))
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        inst_uuid = FormBuilder.create_form(
            artifacts_dir=artifacts_dir,
            title=title,
            fields=f_objs,
            blocking=blocking,
            exposition=exposition,
        )
        art_event = {
            "type": "ARTIFACT_CREATED",
            "artifact_id": inst_uuid,
            "kind": "forms",
            "uuid": inst_uuid,
            "title": title,
        }
        self.broadcaster.broadcast_sync(art_event)
        thread = self.session.get_open_thread()
        if thread is not None:
            thread.append_event(art_event)
        return inst_uuid

    @staticmethod
    def _read_interaction_click(artifact_id: str, button_id: str, path: Path) -> str | None:
        """Read the latest recorded click from a .jsonl or legacy .json interaction file."""
        try:
            raw_text = path.read_text(encoding="utf-8")
            if path.suffix == ".jsonl":
                lines = [ln for ln in raw_text.splitlines() if ln.strip()]
                if not lines:
                    return None
                record = json.loads(lines[-1])
                if not isinstance(record, dict):
                    return None
                if "event" in record or "timestamp" in record:
                    event_val = record.get("event")
                    ctx_val = record.get("context")
                    data_val = record.get("data")
                    comments_val = record.get("comments")
                    ts_val = record.get("timestamp")
                    eff_ts: str | float = (
                        float(ts_val)
                        if isinstance(ts_val, int | float)
                        else (ts_val if isinstance(ts_val, str) else path.stat().st_mtime)
                    )
                    return ClickResult(
                        artifact_id=artifact_id,
                        button_id=button_id,
                        event=event_val if isinstance(event_val, str) else "",
                        timestamp=eff_ts,
                        context=ctx_val if isinstance(ctx_val, dict) else {},
                        data=data_val if isinstance(data_val, dict) else {},
                        comments=comments_val if isinstance(comments_val, list) else [],
                    ).model_dump_json()
                return ClickResult(
                    artifact_id=artifact_id,
                    button_id=button_id,
                    context=record,
                    timestamp=path.stat().st_mtime,
                ).model_dump_json()

            ctx = json.loads(raw_text)
            return ClickResult(
                artifact_id=artifact_id,
                button_id=button_id,
                context=ctx if isinstance(ctx, dict) else {},
                timestamp=path.stat().st_mtime,
            ).model_dump_json()
        except Exception:
            return None

    async def handle_wait_for_click(
        self,
        artifact_id: str,
        button_id: str | None = None,
        fresh: bool = True,
        timeout: float | None = None,
    ) -> str:
        """Suspend execution until the user clicks a button on the specified artifact."""
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        resolver = ArtifactResolver(artifacts_dir)
        matched = resolver.resolve_artifact(artifact_id)
        if matched is None:
            raise ValueError(f"Artifact '{artifact_id}' does not exist.")

        family = matched.family
        inst_dir = artifacts_dir / family / artifact_id
        interactions_dir = inst_dir / "interactions"

        # Check existing clicks if fresh=False
        if not fresh and interactions_dir.is_dir():
            if button_id:
                norm_id = button_id.replace("-", "_")
                candidate_ids = [button_id] if norm_id == button_id else [button_id, norm_id]
                for ext in (".jsonl", ".json"):
                    for cid in candidate_ids:
                        btn_file = interactions_dir / f"{cid}{ext}"
                        if btn_file.is_file():
                            result = self._read_interaction_click(artifact_id, button_id, btn_file)
                            if result is not None:
                                return result
            else:
                jsonl_files = sorted(
                    interactions_dir.glob("*.jsonl"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                json_files = sorted(
                    interactions_dir.glob("*.json"),
                    key=lambda p: p.stat().st_mtime,
                    reverse=True,
                )
                for latest in (*jsonl_files, *json_files):
                    result = self._read_interaction_click(artifact_id, latest.stem, latest)
                    if result is not None:
                        return result

        # Validate button_id against declared manifest buttons before suspending
        effective_button_id = button_id
        if button_id is not None:
            declared_ids = [btn.id for btn in matched.manifest.buttons]
            norm_id = button_id.replace("-", "_")
            if button_id in declared_ids:
                effective_button_id = button_id
            elif norm_id in declared_ids:
                effective_button_id = norm_id
            else:
                available = ", ".join(declared_ids) or "none"
                raise ValueError(
                    f"Button '{button_id}' does not exist on artifact '{artifact_id}'. "
                    f"Available buttons: {available}."
                )

        # We must suspend waiting for a user click
        thread = self.session.get_open_thread()
        tool_call_id: str | None = None
        for ev in reversed(thread.events):
            ev_type = getattr(ev, "type", None) or (
                ev.get("type") if isinstance(ev, dict) else None
            )
            if ev_type in ("TOOL_CALL_START", "tool_call_start"):
                name = getattr(ev, "tool_call_name", None) or (
                    ev.get("tool_call_name") if isinstance(ev, dict) else None
                )
                if name == "wait_for_click":
                    tool_call_id = getattr(ev, "tool_call_id", None) or (
                        ev.get("tool_call_id") if isinstance(ev, dict) else None
                    )
                    break
        if not tool_call_id:
            tool_call_id = f"call_{uuid4().hex[:12]}"

        wait_payload = {
            "artifact_id": artifact_id,
            "button_id": effective_button_id,
            "tool_call_id": tool_call_id,
            "thread_id": str(thread.id),
        }
        thread.pending_wait = wait_payload

        local_sha = await asyncio.to_thread(
            ws_mgr.commit_local_data_changes,
            self.session.agent_id,
            self.session.id,
            thread.id,
        )
        if local_sha:
            await self._record_workspace_commit(thread, local_sha)
        await self._flush_unpersisted_events_to_sql(thread)
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            _wait_repo = SqlPersistenceRepository()
            async with _wait_repo.db.transaction() as _conn:
                await _wait_repo.set_thread_pending_wait(
                    _conn, thread_id=thread.id, pending_wait_json=wait_payload
                )
                await _wait_repo.update_thread_status(
                    _conn, thread_id=thread.id, status=AgentStatus.AWAITING_USER.value
                )
        except Exception:
            logger.debug("Failed persisting pending_wait in SQL for thread %s", thread.id)

        thread.status = AgentStatus.AWAITING_USER
        thread.touch()
        self.session.touch()

        # Broadcast status change to AWAITING_USER so frontend knows execution
        # is suspended waiting for user interaction
        await self.broadcaster.broadcast(
            {
                "type": "STATUS_CHANGED",
                "status": AgentStatus.AWAITING_USER.value,
            }
        )

        fut: asyncio.Future[str] = asyncio.get_running_loop().create_future()
        key = (artifact_id, effective_button_id)
        self._pending_clicks[key] = fut

        try:
            if timeout is not None:
                try:
                    res = await asyncio.wait_for(fut, timeout=timeout)
                except TimeoutError:
                    thread.status = AgentStatus.EXECUTING_TOOL
                    thread.touch()
                    try:
                        from seamus.persistence.db.repository import SqlPersistenceRepository

                        _timeout_repo = SqlPersistenceRepository()
                        async with _timeout_repo.db.transaction() as _conn:
                            await _timeout_repo.update_thread_status(
                                _conn,
                                thread_id=thread.id,
                                status=thread.status.value,
                            )
                    except Exception:
                        logger.debug(
                            "Failed updating thread status after wait_for_click timeout",
                            exc_info=True,
                        )
                    return json.dumps(
                        {
                            "clicked": False,
                            "message": "No click registered before timeout.",
                        }
                    )
            else:
                res = await fut
            return res
        finally:
            self._pending_clicks.pop(key, None)
            thread.pending_wait = None
            try:
                from seamus.persistence.db.repository import SqlPersistenceRepository

                _clr_repo = SqlPersistenceRepository()
                async with _clr_repo.db.transaction() as _conn:
                    await _clr_repo.set_thread_pending_wait(
                        _conn, thread_id=thread.id, pending_wait_json=None
                    )
            except Exception:
                logger.debug("Failed clearing pending_wait in SQL for thread %s", thread.id)

    def handle_enter_plan_mode(self, retained_skills: list[str] | None = None) -> str:
        """Transition from Chat to Plan/Discuss in a new thread and auto-wake."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.CHAT.value:
            raise ValueError("The 'enter_plan_mode' tool can only be called in Chat mode.")
        self._pending_phase_transition = (
            ModeName.PLAN.value,
            PlanPhase.DISCUSS.value,
            True,
        )
        self._pending_retained_skills = retained_skills
        return "Transitioning session to Plan/Discuss phase in a new thread."

    def handle_plan(self, retained_skills: list[str] | None = None) -> str:
        """Transition from Plan/Discuss to Plan/Make in a new thread and auto-wake."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value or open_thread.phase != PlanPhase.DISCUSS.value:
            raise ValueError("The 'plan' tool can only be called during the Plan/Discuss phase.")
        self._pending_phase_transition = (
            ModeName.PLAN.value,
            PlanPhase.MAKE.value,
            True,
        )
        self._pending_retained_skills = retained_skills
        return "Transitioning session to Plan/Make phase in a new thread."

    def handle_start_executing(self, retained_skills: list[str] | None = None) -> str:
        """Transition from Plan/Make to Plan/Execute in a new thread and auto-wake."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value or open_thread.phase != PlanPhase.MAKE.value:
            raise ValueError(
                "The 'start_executing' tool can only be called during the Plan/Make phase."
            )
        if self.session.config.artifacts_implementation != ArtifactsImplementation.NONE:
            raise ValueError(
                "The 'start_executing' tool is only available when artifacts_implementation is "
                "'none'."
            )
        self._pending_phase_transition = (
            ModeName.PLAN.value,
            PlanPhase.EXECUTE.value,
            True,
        )
        self._pending_retained_skills = retained_skills
        return "Transitioning session to Plan/Execute phase in a new thread."

    def handle_make_plan(
        self,
        content: str | None = None,
        name: str = "Plan",
        title: str | None = None,
        steps: list[str] | None = None,
        blocking: bool = False,
        exposition: Literal["tabbed", "embedded"] = "tabbed",
    ) -> str:
        """Create the session-local Plan artifact in Plan/Make phase."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value or open_thread.phase != PlanPhase.MAKE.value:
            raise ValueError("make_plan is only available in the Plan/Make phase.")

        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        resolver = ArtifactResolver(artifacts_dir)

        if self.session.active_plan_id and not resolver.is_closed(
            "plans", self.session.active_plan_id
        ):
            raise ValueError(
                f"Active plan '{self.session.active_plan_id}' already exists for this session. "
                "Use update_plan or edit_plan to modify it."
            )

        plan_id = uuid4().hex
        clean_title = (title or name or "Plan").strip() or "Plan"
        plan_text = content if content is not None else ("\n\n".join(steps) if steps else "")
        PlanBuilder.create_plan(artifacts_dir, plan_id, plan_text, title=clean_title)
        self.session.active_plan_id = plan_id
        self.session.touch()
        self._turn_created_artifact_ids.add(plan_id)

        art_event = {
            "type": "ARTIFACT_CREATED",
            "artifact_id": plan_id,
            "kind": "plans",
            "title": clean_title,
        }
        self.broadcaster.broadcast_sync(art_event)
        open_thread.append_event(art_event)
        return f"Created plan '{clean_title}' (id={plan_id})."

    def handle_update_plan(self, content: str) -> str:
        """Overwrite the full Markdown content of the active session plan in Plan/Make phase."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value or open_thread.phase != PlanPhase.MAKE.value:
            raise ValueError("update_plan is only available in the Plan/Make phase.")
        if not self.session.active_plan_id:
            raise ValueError("No active plan exists in this session. Call make_plan first.")

        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        plan_id = self.session.active_plan_id
        PlanBuilder.update_plan(artifacts_dir, plan_id, content)
        self.session.touch()

        upd_event = {
            "type": "ARTIFACT_UPDATED",
            "artifact_id": plan_id,
            "kind": "plans",
        }
        self.broadcaster.broadcast_sync(upd_event)
        open_thread.append_event(upd_event)
        return f"Updated plan (id={plan_id})."

    def handle_edit_plan(self, old_string: str, new_string: str) -> str:
        """Perform an exact string replacement on the active session plan in Plan/Make phase."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value or open_thread.phase != PlanPhase.MAKE.value:
            raise ValueError("edit_plan is only available in the Plan/Make phase.")
        if not self.session.active_plan_id:
            raise ValueError("No active plan exists in this session. Call make_plan first.")

        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        plan_id = self.session.active_plan_id
        PlanBuilder.edit_plan(artifacts_dir, plan_id, old_string, new_string)
        self.session.touch()

        upd_event = {
            "type": "ARTIFACT_UPDATED",
            "artifact_id": plan_id,
            "kind": "plans",
        }
        self.broadcaster.broadcast_sync(upd_event)
        open_thread.append_event(upd_event)
        return f"Edited plan (id={plan_id})."

    def close_active_plan(self) -> str | None:
        """Close the active session plan artifact if present and clear session.active_plan_id."""
        plan_id = self.session.active_plan_id
        if not plan_id:
            return None
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        PlanBuilder.close_plan(artifacts_dir, plan_id)
        self.session.active_plan_id = None
        self.session.touch()
        close_event = {
            "type": "ARTIFACT_CLOSED",
            "artifact_id": plan_id,
            "kind": "plans",
        }
        self.broadcaster.broadcast_sync(close_event)
        return plan_id

    def handle_resume_discussing(self) -> str:
        """Close any active session plan and open a new thread back in Plan/Discuss."""
        open_thread = self.session.get_open_thread()
        if open_thread.mode != ModeName.PLAN.value:
            raise ValueError("resume_discussing is only available in Plan mode.")

        closed_plan_id = self.close_active_plan()
        if closed_plan_id:
            open_thread.append_event(
                {
                    "type": "ARTIFACT_CLOSED",
                    "artifact_id": closed_plan_id,
                    "kind": "plans",
                }
            )

        # Also close any open forms or questionnaires in the session
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        resolver = ArtifactResolver(artifacts_dir)
        for art in resolver.list_artifacts():
            if not art.is_closed:
                del_file = artifacts_dir / art.family / art.uuid / "closed.marker"
                del_file.touch(exist_ok=True)
                close_ev = {
                    "type": "ARTIFACT_CLOSED",
                    "artifact_id": art.uuid,
                    "kind": art.family,
                    "family": art.family,
                    "uuid": art.uuid,
                }
                self.broadcaster.broadcast_sync(close_ev)
                open_thread.append_event(close_ev)

        try:
            ws_mgr.archive_session_plan_files(self.session.agent_id, self.session.id)
        except Exception:
            logger.debug(
                "Failed to archive plan files on resume_discussing for session %s",
                self.session.id,
                exc_info=True,
            )

        self._pending_phase_transition = (ModeName.PLAN.value, PlanPhase.DISCUSS.value, False)
        self._pending_retained_skills = None
        return "Closed the active plan and reset the session to a new Plan/Discuss thread."

    async def transition_to_phase(
        self,
        mode: str,
        phase: str | None = None,
        *,
        auto_wake: bool = False,
        retained_skills: list[str] | None = None,
    ) -> Thread:
        """Close the current thread, open a new thread in (mode, phase), and auto-wake if set."""
        resolved_mode, resolved_phase = normalize_mode_and_phase(mode, phase)
        new_thread = self.session.create_thread(
            mode=resolved_mode,
            phase=resolved_phase,
            retained_skills=retained_skills,
        )
        # Keep the persisted config in sync with the open thread (INV-028).
        self.session.config.mode = resolved_mode
        self.session.touch()
        if auto_wake and not self.session.paused:
            new_thread.status = AgentStatus.AWAITING_LLM

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            _tr_repo = SqlPersistenceRepository()
            async with _tr_repo.db.transaction() as _conn:
                for t_existing in self.session.head_attempt.threads.values():
                    if t_existing.id != new_thread.id:
                        await _tr_repo.update_thread_status(
                            _conn, thread_id=t_existing.id, status=t_existing.status.value
                        )
                await _tr_repo.upsert_thread(
                    _conn,
                    thread_id=new_thread.id,
                    attempt_id=self.session.head_attempt_id,
                    session_id=self.session.id,
                    custom_name=new_thread.custom_name,
                    daemon_name=new_thread.daemon_name,
                    mode=new_thread.mode,
                    phase=new_thread.phase,
                    status=new_thread.status.value,
                    is_open=new_thread.is_open,
                    active_skills_json=list(new_thread.active_skills),
                    todos_json=[t.model_dump(mode="json") for t in new_thread.todos],
                    exchange_count=new_thread.exchange_count,
                    parent_thread_id=new_thread.parent_thread_id,
                    parent_event_cutoff=new_thread.parent_event_cutoff,
                    base_commit_sha=new_thread.base_commit_sha,
                    event_count=len(new_thread.events),
                    pending_wait_json=new_thread.pending_wait,
                    metadata_json=new_thread.metadata.model_dump(mode="json"),
                    created_at=new_thread.created_at,
                    touched_at=new_thread.last_touched_at,
                )
                await _tr_repo.upsert_session(
                    _conn,
                    session_id=self.session.id,
                    agent_id=self.session.agent_id,
                    custom_name=self.session.custom_name,
                    daemon_name=self.session.daemon_name,
                    head_attempt_id=self.session.head_attempt_id,
                    config_json=self.session.config.model_dump(mode="json"),
                    status=self.session.status.value,
                    paused=self.session.paused,
                    active_plan_id=self.session.active_plan_id,
                    provenance_json=(
                        self.session.provenance.model_dump(mode="json")
                        if self.session.provenance
                        else None
                    ),
                    lineage_json=[p.model_dump(mode="json") for p in self.session.lineage],
                    total_exchange_count=self.session.total_exchange_count,
                    archived=getattr(self.session, "archived", False),
                    created_at=self.session.created_at,
                    touched_at=self.session.last_touched_at,
                )
        except Exception:
            logger.exception("Failed to persist thread transition for session %s", self.session.id)

        transition_event = {
            "type": "THREAD_TRANSITION",
            "thread_id": str(new_thread.id),
            "mode": new_thread.mode,
            "phase": new_thread.phase,
            "mode_label": new_thread.mode_label,
            "active_plan_id": self.session.active_plan_id,
            "auto_wake": auto_wake and not self.session.paused,
        }
        await self.broadcaster.broadcast(transition_event)

        naming_cfg = self.session.config.daemons.naming
        if self.session.is_active and naming_cfg.enabled and naming_cfg.model:
            if self.session.paused:
                if new_thread.id not in self._pending_pause_naming_threads:
                    self._pending_pause_naming_threads.append(new_thread.id)
            else:
                from seamus.harness.daemons.naming import execute_thread_naming

                asyncio.create_task(execute_thread_naming(self, new_thread))

        if auto_wake:
            if self.session.paused:
                self._pending_pause_wake = True
            else:
                self._active_task = asyncio.create_task(
                    self._run_loop(thread=new_thread, user_message=None)
                )
        return new_thread

    async def _record_workspace_commit(
        self,
        thread: Thread,
        commit_sha: str,
        *,
        enqueue_push: bool = True,
    ) -> None:
        """Update workspace SHA, checkpointer commit anchor, and optionally enqueue outbox push."""
        self._current_workspace_sha = commit_sha
        if self.checkpointer is not None and hasattr(self.checkpointer, "record_tool_commit_sha"):
            self.checkpointer.record_tool_commit_sha(thread.id, commit_sha)
        if not enqueue_push:
            return
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.outbox import enqueue_session_branch_push, get_outbox_worker

            ws_mgr = get_workspace_manager()
            session_dir = ws_mgr.get_session_workspace_path(self.session.agent_id, self.session.id)
            repo = SqlPersistenceRepository()
            async with repo.db.transaction() as conn:
                await enqueue_session_branch_push(
                    repo,
                    agent_id=self.session.agent_id,
                    session_id=self.session.id,
                    session_dir=session_dir,
                    commit_sha=commit_sha,
                    conn=conn,
                )
            get_outbox_worker().notify()
        except Exception:
            logger.debug("Failed to enqueue outbox push for commit %s", commit_sha, exc_info=True)

    def has_open_blocking_artifact(self) -> bool:
        """Check if the session currently has any open artifact with blocking=True."""
        try:
            ws_mgr = get_workspace_manager()
            artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
            resolver = ArtifactResolver(artifacts_dir)
            return resolver.has_open_blocking_artifact()
        except Exception:
            return False

    async def dispatch_artifact_click(
        self,
        family: str,
        uuid: str,
        button_id: str,
        context: dict[str, Any] | None = None,
        *,
        event: str | None = None,
        timestamp: str | None = None,
        data: dict[str, Any] | None = None,
        comments: list[dict[str, Any]] | None = None,
    ) -> ClickResult:
        """Process an artifact button click, update state/interactions, and handle resumption."""
        async with self._lock:
            if not self.session.is_active:
                msg = (
                    f"Session '{self.session.id}' is not active "
                    f"(current status: {self.session.status.value})."
                )
                raise SessionBusyError(msg)

            if self.session.paused:
                pending_fut = self._pending_clicks.get(
                    (uuid, button_id)
                ) or self._pending_clicks.get((uuid, None))
                if pending_fut is None or pending_fut.done():
                    msg = (
                        f"Session '{self.session.id}' is paused. "
                        "Turn off pause to interact with artifacts."
                    )
                    raise SessionBusyError(msg)

            ws_mgr = get_workspace_manager()
            artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
            target_dir = artifacts_dir / family / uuid
            if not target_dir.is_dir():
                msg = f"Artifact '{family}/{uuid}' does not exist."
                raise ValueError(msg)

            resolver = ArtifactResolver(artifacts_dir)
            if resolver.is_closed(family, uuid):
                msg = f"Artifact '{family}/{uuid}' is already closed."
                raise ValueError(msg)

            # Record click and update state.json
            click_res = dispatch_button_click(
                artifacts_dir,
                family,
                uuid,
                button_id,
                context=context,
                event=event,
                timestamp=timestamp,
                data=data,
                comments=comments,
            )

            thread = self.session.get_open_thread()
            art_click = {
                "type": "ARTIFACT_INTERACTION",
                "family": family,
                "uuid": uuid,
                "button_id": button_id,
                "event": click_res.event,
                "timestamp": click_res.timestamp,
                "context": click_res.context,
                "data": click_res.data,
                "comments": click_res.comments,
            }
            thread.append_event(art_click)
            await self.broadcaster.broadcast(art_click)

            # Check if artifact closed after click
            if resolver.is_closed(family, uuid):
                art_closed = {
                    "type": "ARTIFACT_CLOSED",
                    "artifact_id": uuid,
                    "kind": family,
                    "family": family,
                    "uuid": uuid,
                }
                thread.append_event(art_closed)
                await self.broadcaster.broadcast(art_closed)

            click_sha = await asyncio.to_thread(
                ws_mgr.commit_local_data_changes,
                self.session.agent_id,
                self.session.id,
                thread.id,
            )
            if click_sha:
                await self._record_workspace_commit(thread, click_sha)
            await self._flush_unpersisted_events_to_sql(thread)

            # Handle plan proceed transition
            if family == "plans" and button_id in ("proceed_btn", "proceed-btn", "proceed"):
                PlanBuilder.approve_plan(artifacts_dir, uuid)
                self.session.active_plan_id = uuid
                plan_sha = await asyncio.to_thread(
                    ws_mgr.commit_local_data_changes,
                    self.session.agent_id,
                    self.session.id,
                    thread.id,
                )
                if plan_sha:
                    await self._record_workspace_commit(thread, plan_sha)

                await self.transition_to_phase(
                    ModeName.PLAN.value,
                    PlanPhase.EXECUTE.value,
                    auto_wake=True,
                )
                return click_res

            # Check in-memory pending click future
            artifact_closed = resolver.is_closed(family, uuid)
            fut = self._pending_clicks.get((uuid, button_id)) or self._pending_clicks.get(
                (uuid, None)
            )
            if fut is None and artifact_closed:
                for (pending_uuid, _pending_btn), candidate_fut in self._pending_clicks.items():
                    if pending_uuid == uuid and not candidate_fut.done():
                        fut = candidate_fut
                        break
            if fut is not None and not fut.done():
                fut.set_result(click_res.model_dump_json())
                return click_res

            # Check SQL-backed pending_wait for restart-safe resumption
            wait_record = thread.pending_wait
            if isinstance(wait_record, dict):
                try:
                    if wait_record.get("artifact_id") == uuid and (
                        wait_record.get("button_id") is None
                        or wait_record.get("button_id") == button_id
                        or artifact_closed
                    ):
                        thread.pending_wait = None
                        try:
                            from seamus.persistence.db.repository import SqlPersistenceRepository

                            _pw_repo = SqlPersistenceRepository()
                            async with _pw_repo.db.transaction() as _conn:
                                await _pw_repo.set_thread_pending_wait(
                                    _conn, thread_id=thread.id, pending_wait_json=None
                                )
                        except Exception:
                            logger.debug("Failed clearing pending_wait in SQL on click")

                        call_id = wait_record.get("tool_call_id") or f"call_{uuid4().hex[:12]}"
                        tc_result = {
                            "type": "TOOL_CALL_RESULT",
                            "tool_call_id": call_id,
                            "content": click_res.model_dump_json(),
                            "role": "tool",
                        }
                        thread.append_event(tc_result)
                        await self._flush_unpersisted_events_to_sql(thread)
                        await self.broadcaster.broadcast(tc_result)

                        tool_msg = ToolMessage(
                            content=click_res.model_dump_json(),
                            tool_call_id=call_id,
                            name="wait_for_click",
                        )
                        try:
                            self._agent.graph.update_state(
                                {"configurable": {"thread_id": thread.id.hex}},
                                {"messages": [tool_msg]},
                                as_node="tools",
                            )
                        except Exception:
                            logger.exception(
                                "Failed to update graph state with synthetic tool message"
                            )

                        thread.status = AgentStatus.AWAITING_LLM
                        thread.touch()
                        self.session.touch()
                        await self._flush_unpersisted_events_to_sql(thread)

                        self._active_task = asyncio.create_task(
                            self._run_loop(thread=thread, user_message=None)
                        )
                        return click_res
                except Exception:
                    logger.exception("Failed to process pending_wait on click")

            # If agent is idle / turn completed, notify agent with synthetic message
            if self.is_awaiting_user():
                payload_str = json.dumps(click_res.model_dump(exclude_none=True))
                synthetic_msg = (
                    f"{SYNTHETIC_MESSAGE_INDICATOR} User clicked '{button_id}' on artifact "
                    f"'{uuid}' with payload: {payload_str}"
                )
                asyncio.create_task(self.dispatch_user_input(synthetic_msg, is_synthetic=True))

            return click_res

    async def dispatch_artifact_submission(
        self,
        kind: str,
        name: str,
        data: dict[str, Any],
    ) -> str:
        """Transitional bridge for dispatch_artifact_submission to dispatch_artifact_click."""
        ws_mgr = get_workspace_manager()
        artifacts_dir = ws_mgr.get_session_artifacts_dir(self.session.agent_id, self.session.id)
        button_id = "submit"
        try:
            manifest = ArtifactResolver(artifacts_dir).load_manifest(kind, name)
            declared_ids = {btn.id for btn in manifest.buttons}
            if "submit" not in declared_ids:
                if "submit_btn" in declared_ids:
                    button_id = "submit_btn"
                else:
                    for candidate in manifest.buttons:
                        if "submit" in candidate.id.lower() or (
                            candidate.unblocking and candidate.closing
                        ):
                            button_id = candidate.id
                            break
        except Exception:
            pass
        click_res = await self.dispatch_artifact_click(kind, name, button_id, data)
        return str(click_res.button_id)

    async def _cancel_pending_tool_calls_for_interruption(self, thread: Thread) -> list[str]:
        """Inject synthetic cancellation results for yet-to-be-executed tool calls."""
        graph = getattr(self._agent, "graph", None)
        pending: list[tuple[str, str]] = []
        if graph is not None and hasattr(graph, "aget_state"):
            try:
                state = await graph.aget_state({"configurable": {"thread_id": thread.id.hex}})
                messages = (state.values or {}).get("messages", []) if state is not None else []
                pending = _find_pending_tool_calls(messages)
            except Exception:
                logger.debug(
                    "Failed inspecting checkpoint state for pending tools on %s",
                    self.session.id,
                    exc_info=True,
                )
        elif graph is not None and hasattr(graph, "get_state"):
            try:
                state = graph.get_state({"configurable": {"thread_id": thread.id.hex}})
                messages = (state.values or {}).get("messages", []) if state is not None else []
                pending = _find_pending_tool_calls(messages)
            except Exception:
                logger.debug(
                    "Failed inspecting sync checkpoint state for pending tools on %s",
                    self.session.id,
                    exc_info=True,
                )

        if not pending:
            pending = _find_pending_tool_calls_from_events(thread.events)
        if not pending:
            return []

        tool_msgs = [
            ToolMessage(
                id=f"tool-cancel-{uuid4().hex}",
                content=CANCELLED_TOOL_RESULT_CONTENT,
                tool_call_id=tc_id,
                name=tc_name or None,
            )
            for tc_id, tc_name in pending
        ]
        if graph is not None:
            if hasattr(graph, "aupdate_state"):
                await graph.aupdate_state(
                    {"configurable": {"thread_id": thread.id.hex}},
                    {"messages": tool_msgs},
                    as_node="tools",
                )
            elif hasattr(graph, "update_state"):
                graph.update_state(
                    {"configurable": {"thread_id": thread.id.hex}},
                    {"messages": tool_msgs},
                    as_node="tools",
                )

        cancelled_events: list[dict[str, Any]] = []
        for tc_id, _tc_name in pending:
            tc_result: dict[str, Any] = {
                "type": "TOOL_CALL_RESULT",
                "tool_call_id": tc_id,
                "content": CANCELLED_TOOL_RESULT_CONTENT,
                "role": "tool",
            }
            thread.append_event(tc_result)
            cancelled_events.append(tc_result)

        await self._flush_unpersisted_events_to_sql(thread)
        for tc_result in cancelled_events:
            await self.broadcaster.broadcast(tc_result)

        return [tc_id for tc_id, _ in pending]

    async def dispatch_user_input(
        self,
        text: str,
        message_id: str | None = None,
        is_synthetic: bool = False,
    ) -> str:
        """Dispatch a user message to the active thread and start execution."""
        active_task = self._active_task
        if (
            active_task is not None
            and not active_task.done()
            and active_task is not asyncio.current_task()
            and self._turn_finishing
        ):
            await asyncio.shield(active_task)

        async with self._lock:
            if not self.session.is_active:
                msg = (
                    f"Session '{self.session.id}' is not active "
                    f"(current status: {self.session.status.value})."
                )
                raise SessionBusyError(msg)

            if self.is_draining():
                msg = (
                    f"Session '{self.session.id}' is currently pausing while active tools finish. "
                    "Wait until paused before sending messages."
                )
                raise SessionBusyError(msg)

            if (
                text.startswith(SYNTHETIC_MESSAGE_INDICATOR)
                or text.startswith(SUPERVISORY_MESSAGE_INDICATOR)
            ) and not is_synthetic:
                raise ValueError(
                    "Reserved platform message indicator prefix cannot be sent directly by users."
                )

            if self.has_open_blocking_artifact() and not is_synthetic:
                msg = (
                    f"Session '{self.session.id}' has an open blocking artifact. "
                    "User must interact with the blocking artifact before sending messages."
                )
                raise SessionBusyError(msg)

            thread = self.session.get_open_thread()
            if not self.is_awaiting_user():
                msg = (
                    f"Agent in session '{self.session.id}' is not in AWAITING_USER state "
                    f"(current status: {thread.status.value})."
                )
                raise SessionBusyError(msg)

            if self.session.paused:
                await self._cancel_pending_tool_calls_for_interruption(thread)
                self.session.paused = False
                self._pending_pause_wake = False
                self.health_supervisor.paused_by_health = False
                self.session.touch()
                try:
                    from seamus.persistence.db.repository import SqlPersistenceRepository

                    _p_repo = SqlPersistenceRepository()
                    async with _p_repo.db.transaction() as _conn:
                        await _p_repo.update_session_paused(
                            _conn,
                            session_id=self.session.id,
                            paused=False,
                            touched_at=self.session.last_touched_at,
                        )
                except Exception:
                    logger.debug(
                        "Failed to persist auto-unpause for session %s",
                        self.session.id,
                        exc_info=True,
                    )
                await self.broadcaster.broadcast(
                    {
                        "type": "SESSION_PAUSED",
                        "session_id": str(self.session.id),
                        "paused": False,
                        "draining": False,
                    }
                )
                self._flush_deferred_naming()
                await self._handle_budget_unpause()

            thread.status = AgentStatus.AWAITING_LLM
            thread.touch()
            self.session.touch()

            user_msg_id = message_id or uuid4().hex
            user_msg = UserMessage(
                id=user_msg_id,
                role="user",
                content=[TextInputContent(text=text)],
            )

            # Record user message as AG-UI events in thread history so they replay on reconnect
            user_start = TextMessageStartEvent(message_id=user_msg_id, role="user")
            user_content = TextMessageContentEvent(message_id=user_msg_id, delta=text)
            user_end = TextMessageEndEvent(message_id=user_msg_id)

            thread.append_event(user_start)
            thread.append_event(user_content)
            thread.append_event(user_end)
            self._record_naming_message(thread)
            await self._flush_unpersisted_events_to_sql(thread)
            await self.broadcaster.broadcast(user_start)
            await self.broadcaster.broadcast(user_content)
            await self.broadcaster.broadcast(user_end)

            logfire.info(
                "Dispatched user input to thread {thread_id} in session {session_id}",
                thread_id=str(thread.id),
                session_id=str(self.session.id),
                message_id=user_msg_id,
            )

            # Start execution task in the background
            self._active_task = asyncio.create_task(
                self._run_loop(thread=thread, user_message=user_msg)
            )

            return user_msg_id

    def _seed_thread_overlap(self, thread: Thread) -> None:
        """Seed an empty thread with trailing messages from its immediate predecessor thread."""
        overlap = getattr(self.session.config, "thread_message_overlap", 5)
        if overlap <= 0:
            return

        try:
            cur_state = self._agent.graph.get_state({"configurable": {"thread_id": thread.id.hex}})
            cur_messages = cur_state.values.get("messages", []) if cur_state else []
            if cur_messages:
                return

            thread_list = list(self.session.resolve_attempt_threads())
            if thread not in thread_list:
                return
            idx = thread_list.index(thread)
            if idx <= 0:
                return

            prev_thread = thread_list[idx - 1]
            prev_state = self._agent.graph.get_state(
                {"configurable": {"thread_id": prev_thread.id.hex}}
            )
            if not prev_state or not prev_state.values.get("messages"):
                return

            prev_messages = list(prev_state.values["messages"])
            carryover = select_message_overlap(prev_messages, overlap)
            if carryover:
                self._agent.graph.update_state(
                    {"configurable": {"thread_id": thread.id.hex}},
                    {"messages": carryover},
                )
                logger.info(
                    "Seeded thread %s with %d overlap messages from predecessor thread %s",
                    thread.id,
                    len(carryover),
                    prev_thread.id,
                )
        except Exception:
            logger.exception("Failed to seed thread message overlap for thread %s", thread.id)

    async def _flush_unpersisted_events_to_sql(
        self,
        thread: Thread,
        *,
        conn: Any | None = None,
        git_sha_by_seq: dict[int, str] | None = None,
        checkpoint_id_by_seq: dict[int, str] | None = None,
    ) -> None:
        """Persist coalesced or newly appended thread events from ``_sql_flushed_seq`` to SQL."""
        if conn is None:
            lock = self._sql_flush_locks.setdefault(thread.id, asyncio.Lock())
            async with lock:
                await self._flush_unpersisted_events_to_sql_unlocked(
                    thread,
                    conn=None,
                    git_sha_by_seq=git_sha_by_seq,
                    checkpoint_id_by_seq=checkpoint_id_by_seq,
                )
            return
        await self._flush_unpersisted_events_to_sql_unlocked(
            thread,
            conn=conn,
            git_sha_by_seq=git_sha_by_seq,
            checkpoint_id_by_seq=checkpoint_id_by_seq,
        )

    async def _flush_unpersisted_events_to_sql_unlocked(
        self,
        thread: Thread,
        *,
        conn: Any | None = None,
        git_sha_by_seq: dict[int, str] | None = None,
        checkpoint_id_by_seq: dict[int, str] | None = None,
    ) -> None:
        """Inner SQL flush implementation (caller holds per-thread lock if ``conn is None``)."""
        start_seq = self._sql_flushed_seq.get(thread.id, 0)
        dirty_tail = self._sql_dirty_tail.pop(thread.id, False)
        first_seq = start_seq - 1 if (dirty_tail and start_seq > 0) else start_seq
        end_seq = len(thread.events)
        if first_seq >= end_seq:
            await self.flush_usage(conn=conn)
            return

        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository

            repo = SqlPersistenceRepository()
            raw_cp_id = (
                self.checkpointer.get_last_checkpoint_id(thread.id)
                if self.checkpointer is not None
                and hasattr(self.checkpointer, "get_last_checkpoint_id")
                else None
            )
            last_cp_id = raw_cp_id if isinstance(raw_cp_id, str) else None
            rows: list[tuple[int, str, dict[str, Any], str | None, str | None]] = []
            for seq in range(first_seq, end_seq):
                ev = thread.events[seq]
                ev_type_name, ev_payload = serialize_event_for_storage(ev)
                row_git_sha = (git_sha_by_seq or {}).get(seq, self._current_workspace_sha)
                row_cp_id = (checkpoint_id_by_seq or {}).get(seq, last_cp_id)
                rows.append((seq, ev_type_name, ev_payload, row_git_sha, row_cp_id))

            async def _write(tx_conn: Any) -> None:
                await repo.append_thread_events_batch(
                    tx_conn,
                    thread_id=thread.id,
                    rows=rows,
                    total_event_count=end_seq,
                )
                await repo.update_thread_status(
                    tx_conn,
                    thread_id=thread.id,
                    status=thread.status.value,
                )
                await self.flush_usage(conn=tx_conn)

            if conn is not None:
                await _write(conn)
            else:
                async with repo.db.transaction() as tx_conn:
                    await _write(tx_conn)
            self._sql_flushed_seq[thread.id] = end_seq
            thread.persisted_event_count = end_seq
            self._buffered_delta_bytes[thread.id] = 0
            self._last_sql_flush_monotonic[thread.id] = time.monotonic()
        except Exception:
            if dirty_tail:
                self._sql_dirty_tail[thread.id] = True
            logger.debug("Async SQL event flush failed for thread %s", thread.id, exc_info=True)

    def _flush_turn_progress(self, thread: Thread) -> None:
        """Deprecated no-op: turn events are batched directly into SQL."""
        _ = thread
        return

    def _record_naming_message(self, thread: Thread) -> None:
        """Increment thread message counter and trigger naming daemons on stepback counts."""
        if not self.session.is_active:
            return
        thread.exchange_count += 1
        from seamus.harness.daemons.naming import (
            execute_session_naming,
            execute_thread_naming,
            is_stepback_trigger,
        )

        if self.session.paused:
            if is_stepback_trigger(thread.exchange_count):
                if thread.id not in self._pending_pause_naming_threads:
                    self._pending_pause_naming_threads.append(thread.id)
            if len(self.session.resolve_attempt_threads()) > 1 and is_stepback_trigger(
                thread.exchange_count
            ):
                self._pending_pause_session_naming = True
            return

        naming_cfg = self.session.config.daemons.naming
        if naming_cfg.enabled and naming_cfg.model:
            if is_stepback_trigger(thread.exchange_count):
                asyncio.create_task(execute_thread_naming(self, thread))

            if len(self.session.resolve_attempt_threads()) > 1 and is_stepback_trigger(
                thread.exchange_count
            ):
                asyncio.create_task(execute_session_naming(self))

    @staticmethod
    def _is_structural_flush_event(event: Any) -> bool:
        """Return True when an AG-UI event marks a step boundary worth flushing immediately."""
        return normalize_event_type_name(event) in STRUCTURAL_FLUSH_TYPES

    async def _run_loop(self, thread: Thread, user_message: UserMessage | None = None) -> None:
        """Internal execution loop with hierarchical agent, session, and thread spans."""
        agent_entity = self._resolve_agent_entity()
        agent_id_str = str(self.session.agent_id)
        agent_name = agent_entity.name if agent_entity else None
        agent_identifier = agent_name or agent_id_str

        session_id_str = str(self.session.id)
        session_name = self.session.name
        session_identifier = session_name or session_id_str

        thread_id_str = str(thread.id)
        thread_name = thread.name
        thread_identifier = thread_name or thread_id_str

        run_id = uuid4().hex
        if self.session.paused and user_message is None:
            thread.status = AgentStatus.AWAITING_USER
            thread.touch()
            self.session.touch()
            await self._flush_run_final_state(thread, run_id)
            await self.broadcaster.broadcast(
                {
                    "type": "SESSION_PAUSED",
                    "session_id": str(self.session.id),
                    "paused": True,
                    "draining": False,
                }
            )
            await self.broadcaster.broadcast(
                {
                    "type": "STATUS_CHANGED",
                    "status": AgentStatus.AWAITING_USER.value,
                }
            )
            return

        self._turn_finishing = False
        self._turn_timestamp = datetime.now(UTC)
        self._turn_created_artifact_ids.clear()
        self._pending_phase_transition = None
        self._active_usage_thread_id = thread.id
        # Seed the meter from persisted usage before the first model step: counters are
        # rebuilt rather than recomputed, so a resumed session must not restart from zero.
        await self._seed_budget_meter(thread)
        if isinstance(self._llm, ReasoningChatOpenAI):
            self._llm._openrouter_request_context = self.build_openrouter_context(
                role="agent",
                thread_id=thread.id,
            )
        if self.session.config.inference.format == InferenceFormat.OPENROUTER:
            await get_pricing_catalog().ensure_loaded(
                base_url=self.session.config.inference.base_url
            )
        self._seed_thread_overlap(thread)
        input_data = RunAgentInput(
            thread_id=thread.id.hex,
            run_id=run_id,
            messages=[user_message] if user_message is not None else [],
        )

        ws_mgr = get_workspace_manager()
        session_dir = ws_mgr.get_session_workspace_path(self.session.agent_id, self.session.id)
        try:
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.outbox import GitReconciler

            sql_repo = SqlPersistenceRepository()
            reconciler = GitReconciler(sql_repo)
            sync_state = await sql_repo.get_sync_state(f"session:{self.session.id}")
            if sync_state is not None:
                await reconciler.reconcile_session_if_diverged(
                    session_id=self.session.id,
                    repo_dir=session_dir,
                )
            else:
                await asyncio.to_thread(ws_mgr.sync_session_workspace, self.session)
        except Exception:
            await asyncio.to_thread(ws_mgr.sync_session_workspace, self.session)
        try:
            await self.refresh_secrets()
        except Exception:
            logger.debug("Error refreshing secrets at start of _run_loop", exc_info=True)

        try:
            from seamus.persistence.outbox import get_local_head_sha

            self._current_workspace_sha = await asyncio.to_thread(get_local_head_sha, session_dir)
        except Exception:
            logger.debug("Error reading initial workspace HEAD sha", exc_info=True)
        self._last_sql_flush_monotonic[thread.id] = time.monotonic()
        self._buffered_delta_bytes[thread.id] = 0

        head_attempt = self.session.head_attempt
        attempt_id_str = str(head_attempt.id)
        attempt_index = head_attempt.index
        attempt_trigger = (
            head_attempt.trigger.value
            if hasattr(head_attempt.trigger, "value")
            else str(head_attempt.trigger)
        )

        request_agent = self._agent.clone()
        run_control = RunControl()
        if self.session.paused:
            run_control.request_drain("paused")
        self._current_run_control = run_control
        with contextlib.suppress(AttributeError):
            request_agent._run_control = run_control
        caught_exc: Exception | None = None
        caught_err_event: dict[str, Any] | None = None
        self._pending_health_drain = None
        self._pending_budget_drain = None
        self._health_evaluated_tool_call_ids.clear()
        tool_calls_in_run: dict[str, dict[str, Any]] = {}
        saw_text_in_run = False
        saw_artifact_in_run = False
        last_non_text_kind_in_run = "none"
        last_tool_name_in_run: str | None = None
        with logfire.span(
            f"agent {agent_identifier}",
            agent_id=agent_id_str,
            agent_name=agent_name,
            agent_identifier=agent_identifier,
            model=self.session.config.model_name,
        ):
            with logfire.span(
                f"session {session_identifier}",
                session_id=session_id_str,
                session_name=session_name,
                session_identifier=session_identifier,
                agent_id=agent_id_str,
                attempt_id=attempt_id_str,
                attempt_index=attempt_index,
                attempt_trigger=attempt_trigger,
            ):
                with logfire.span(
                    f"thread {thread_identifier}",
                    thread_id=thread_id_str,
                    thread_name=thread_name,
                    thread_identifier=thread_identifier,
                    session_id=session_id_str,
                    agent_id=agent_id_str,
                    attempt_id=attempt_id_str,
                    attempt_index=attempt_index,
                    attempt_trigger=attempt_trigger,
                    run_id=run_id,
                ):
                    try:
                        async for event in request_agent.run(input_data):
                            if getattr(event, "type", None) == EventType.RUN_ERROR:
                                last_err = getattr(request_agent, "_last_error", None)
                                if last_err is not None:
                                    err_type, err_tb = last_err
                                    if hasattr(event, "model_copy"):
                                        event = event.model_copy(
                                            update={"error_type": err_type, "traceback": err_tb}
                                        )
                            if (
                                getattr(event, "type", None) == EventType.RUN_FINISHED
                                and self._pending_phase_transition is None
                            ):
                                self._turn_finishing = True
                            self._update_status_from_event(thread, event)
                            if not is_persisted_event(event):
                                await self.broadcaster.broadcast(event)
                                continue

                            ev_seq, merged = thread.append_event(event, coalesce=True)
                            if merged and ev_seq < self._sql_flushed_seq.get(thread.id, 0):
                                self._sql_dirty_tail[thread.id] = True
                            event_lane = subagent_run_id_of(event)
                            if getattr(event, "type", None) == EventType.TEXT_MESSAGE_END:
                                if not event_lane:
                                    self._record_naming_message(thread)

                            norm_type = normalize_event_type_name(event)
                            lane_text = event_lane and norm_type in (
                                "TEXT_MESSAGE_CHUNK",
                                "TEXT_MESSAGE_CONTENT",
                                "REASONING_MESSAGE_CONTENT",
                                "REASONING_MESSAGE_CHUNK",
                            )
                            if norm_type == "RUN_STARTED":
                                saw_text_in_run = False
                                saw_artifact_in_run = False
                                last_non_text_kind_in_run = "none"
                                last_tool_name_in_run = None
                            elif norm_type in ("TEXT_MESSAGE_CHUNK", "TEXT_MESSAGE_CONTENT"):
                                txt_delta = str(
                                    getattr(event, "delta", None)
                                    or getattr(event, "content", None)
                                    or (event.get("delta") if isinstance(event, Mapping) else "")
                                    or ""
                                )
                                ev_role = str(
                                    getattr(event, "role", None)
                                    or (event.get("role") if isinstance(event, Mapping) else "")
                                    or ""
                                ).lower()
                                if txt_delta.strip() and ev_role != "user" and not lane_text:
                                    saw_text_in_run = True
                            elif norm_type in (
                                "REASONING_MESSAGE_CONTENT",
                                "REASONING_MESSAGE_CHUNK",
                            ):
                                r_delta = str(
                                    getattr(event, "delta", None)
                                    or getattr(event, "content", None)
                                    or (event.get("delta") if isinstance(event, Mapping) else "")
                                    or ""
                                )
                                if r_delta.strip() and not lane_text:
                                    saw_text_in_run = False
                                    if last_non_text_kind_in_run != "tool_call":
                                        last_non_text_kind_in_run = "reasoning"
                            elif norm_type in ("ARTIFACT_CREATED", "ARTIFACT_UPDATED"):
                                saw_artifact_in_run = True
                            elif norm_type == "TOOL_CALL_START":
                                tc_id = str(
                                    getattr(event, "tool_call_id", None)
                                    or (
                                        event.get("tool_call_id") or event.get("toolCallId")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or ""
                                )
                                tc_name = str(
                                    getattr(event, "tool_call_name", None)
                                    or (
                                        event.get("tool_call_name") or event.get("toolCallName")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or "tool"
                                )
                                saw_text_in_run = False
                                saw_artifact_in_run = False
                                last_non_text_kind_in_run = "tool_call"
                                last_tool_name_in_run = tc_name
                                if tc_id:
                                    tool_calls_in_run[tc_id] = {
                                        "name": tc_name,
                                        "raw_args": "",
                                        "args": {},
                                    }
                            elif norm_type in ("TOOL_CALL_ARGS", "TOOL_CALL_CHUNK"):
                                tc_id = str(
                                    getattr(event, "tool_call_id", None)
                                    or (
                                        event.get("tool_call_id") or event.get("toolCallId")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or ""
                                )
                                delta_args = str(
                                    getattr(event, "delta", None)
                                    or (event.get("delta") if isinstance(event, Mapping) else "")
                                    or ""
                                )
                                if tc_id and tc_id in tool_calls_in_run and delta_args:
                                    tool_calls_in_run[tc_id]["raw_args"] += delta_args
                            elif norm_type == "TOOL_CALL_END":
                                tc_id = str(
                                    getattr(event, "tool_call_id", None)
                                    or (
                                        event.get("tool_call_id") or event.get("toolCallId")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or ""
                                )
                                if tc_id and tc_id in tool_calls_in_run:
                                    raw_a = tool_calls_in_run[tc_id]["raw_args"]
                                    if raw_a:
                                        with contextlib.suppress(Exception):
                                            tool_calls_in_run[tc_id]["args"] = json.loads(raw_a)
                            raw_chunk = (
                                getattr(event, "delta", None)
                                or getattr(event, "content", None)
                                or (event.get("delta") if isinstance(event, Mapping) else None)
                                or ""
                            )
                            self._buffered_delta_bytes[thread.id] = self._buffered_delta_bytes.get(
                                thread.id, 0
                            ) + (len(str(raw_chunk)) if raw_chunk else 64)

                            git_sha: str | None = None
                            if norm_type == "TOOL_CALL_RESULT":
                                git_sha = await asyncio.to_thread(
                                    ws_mgr.commit_local_data_changes,
                                    self.session.agent_id,
                                    self.session.id,
                                    thread.id,
                                )
                                if git_sha is not None:
                                    self._current_workspace_sha = git_sha
                                    if self.checkpointer is not None and hasattr(
                                        self.checkpointer, "record_tool_commit_sha"
                                    ):
                                        self.checkpointer.record_tool_commit_sha(thread.id, git_sha)
                                elif self.checkpointer is not None and hasattr(
                                    self.checkpointer, "get_last_commit_sha"
                                ):
                                    cp_sha = self.checkpointer.get_last_commit_sha(thread.id)
                                    if (
                                        isinstance(cp_sha, str)
                                        and cp_sha != self._current_workspace_sha
                                    ):
                                        self._current_workspace_sha = cp_sha
                                        git_sha = cp_sha

                            now_mono = time.monotonic()
                            should_flush_sql = (
                                norm_type in STRUCTURAL_FLUSH_TYPES
                                or git_sha is not None
                                or self._buffered_delta_bytes.get(thread.id, 0) >= 8192
                                or (now_mono - self._last_sql_flush_monotonic.get(thread.id, 0.0))
                                >= 0.5
                            )
                            if should_flush_sql:
                                try:
                                    from seamus.persistence.db.repository import (
                                        SqlPersistenceRepository,
                                    )
                                    from seamus.persistence.outbox import (
                                        enqueue_session_branch_push,
                                        get_outbox_worker,
                                    )

                                    _ev_repo = SqlPersistenceRepository()
                                    git_sha_map = {ev_seq: git_sha} if git_sha is not None else None
                                    async with _ev_repo.db.transaction() as _conn:
                                        await self._flush_unpersisted_events_to_sql(
                                            thread,
                                            conn=_conn,
                                            git_sha_by_seq=git_sha_map,
                                        )
                                        if git_sha is not None:
                                            await enqueue_session_branch_push(
                                                _ev_repo,
                                                agent_id=self.session.agent_id,
                                                session_id=self.session.id,
                                                session_dir=session_dir,
                                                commit_sha=git_sha,
                                                conn=_conn,
                                            )
                                    if git_sha is not None:
                                        get_outbox_worker().notify()
                                except Exception:
                                    logger.debug("Async SQL event append failed", exc_info=True)
                            await self.broadcaster.broadcast(event)
                            if norm_type == "TOOL_CALL_RESULT" and not event_lane:
                                tc_id = str(
                                    getattr(event, "tool_call_id", None)
                                    or (
                                        event.get("tool_call_id") or event.get("toolCallId")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or ""
                                )
                                if tc_id and tc_id in self._health_evaluated_tool_call_ids:
                                    continue
                                tc_meta = tool_calls_in_run.get(tc_id, {})
                                tc_name = str(
                                    tc_meta.get("name") or last_tool_name_in_run or "tool"
                                )
                                tc_args = tc_meta.get("args")
                                if not tc_args and tc_meta.get("raw_args"):
                                    with contextlib.suppress(Exception):
                                        tc_args = json.loads(str(tc_meta["raw_args"]))
                                raw_res = (
                                    getattr(event, "content", None)
                                    or getattr(event, "result", None)
                                    or (
                                        event.get("result") or event.get("content")
                                        if isinstance(event, Mapping)
                                        else ""
                                    )
                                    or ""
                                )
                                res_text = str(raw_res)
                                is_err = infer_tool_result_is_error(event, res_text)
                                health_decision = self.health_supervisor.on_tool_call_completed(
                                    tool_name=tc_name,
                                    args=tc_args or {},
                                    result_text=res_text,
                                    is_error=is_err,
                                    workspace_sha=git_sha or self._current_workspace_sha,
                                    mode=str(thread.mode),
                                    phase=str(thread.phase) if thread.phase is not None else None,
                                    available_tool_schemas=self._health_tool_schemas,
                                )
                                if health_decision.events:
                                    await self._emit_health_events(thread, health_decision.events)
                                if health_decision.request_drain is not None:
                                    self._pending_health_drain = health_decision
                                    run_control.request_drain(
                                        f"health_{health_decision.request_drain}"
                                    )
                    except Exception as exc:
                        caught_exc = exc
                        logger.exception("Error during session agent execution")
                        logfire.error(
                            "Session execution failed in thread {thread}: {error}",
                            thread=thread_identifier,
                            error=str(exc),
                        )
                        err_event = {
                            "type": "RUN_ERROR",
                            "message": str(exc) or type(exc).__name__,
                            "error_type": type(exc).__name__,
                            "traceback": traceback.format_exc(),
                        }
                        caught_err_event = err_event
                        thread.status = AgentStatus.ERROR
                        thread.append_event(err_event)
                        await self._flush_unpersisted_events_to_sql(thread)
                        await self.broadcaster.broadcast(err_event)
                    finally:
                        self._current_run_control = None
                        self._turn_timestamp = None
                        was_drained = bool(getattr(request_agent, "_was_drained", False))
                        pending_transition = self._pending_phase_transition
                        pending_skills = self._pending_retained_skills
                        self._pending_phase_transition = None
                        self._pending_retained_skills = None
                        self._turn_created_artifact_ids.clear()
                        if pending_transition is None and thread.status != AgentStatus.ERROR:
                            self._turn_finishing = True
                        should_run_crash_triage = False
                        deferred_crash_triage = False
                        err_reason: str | None = None
                        err_dict: dict[str, Any] = {}
                        crash_disposition = ErrorDisposition.AMBIGUOUS
                        crash_disp_reason = "Unhandled error"
                        if thread.status == AgentStatus.ERROR:
                            if caught_err_event is not None:
                                err_dict = caught_err_event
                            else:
                                last_err_ev: Any = next(
                                    (
                                        e
                                        for e in reversed(thread.events)
                                        if getattr(e, "type", None) == EventType.RUN_ERROR
                                        or (
                                            isinstance(e, dict)
                                            and str(e.get("type") or "").endswith("RUN_ERROR")
                                        )
                                    ),
                                    {},
                                )
                                err_dict = (
                                    last_err_ev.model_dump(mode="json")
                                    if hasattr(last_err_ev, "model_dump")
                                    else (
                                        dict(last_err_ev) if isinstance(last_err_ev, dict) else {}
                                    )
                                )
                            err_reason = (
                                str(
                                    err_dict.get("message")
                                    or err_dict.get("error_type")
                                    or err_dict.get("errorType")
                                    or ""
                                ).strip()
                                or (str(caught_exc).strip() if caught_exc else "")
                                or None
                            )
                            err_type_str = str(
                                err_dict.get("error_type")
                                or err_dict.get("errorType")
                                or (type(caught_exc).__name__ if caught_exc else "UnknownError")
                            )
                            raw_sc = err_dict.get("status_code") or err_dict.get("statusCode")
                            sc_int = raw_sc if isinstance(raw_sc, int) else None
                            crash_disposition, crash_disp_reason = classify_provider_error(
                                caught_exc,
                                error_type=err_type_str,
                                error_message=err_reason,
                                status_code=sc_int,
                            )
                            sup = self.health_supervisor
                            hcfg = sup.config
                            can_r0 = (
                                crash_disposition == ErrorDisposition.TRANSIENT
                                and hcfg.transient_backoff
                                and sup.transient_retries_this_session < hcfg.max_transient_retries
                            )
                            can_judge = (
                                crash_disposition != ErrorDisposition.PERMANENT
                                and hcfg.judge.enabled
                                and hcfg.judge.invoke_on_ambiguous_error
                                and bool(hcfg.judge.model)
                                and sup.judge_interventions_this_session
                                < hcfg.judge.max_judge_interventions_per_session
                            )
                            might_recover = bool(
                                self.session.is_active
                                and hcfg.mode == HealthMode.ACTIVE
                                and (can_r0 or can_judge)
                            )
                            if might_recover:
                                self.session.mark_retrying(reason=err_reason)
                                if self.session.paused:
                                    self._pending_pause_health_triage = (
                                        thread,
                                        caught_exc,
                                        err_dict,
                                        err_reason,
                                        run_id,
                                    )
                                    should_run_crash_triage = False
                                    deferred_crash_triage = True
                                else:
                                    should_run_crash_triage = True
                            else:
                                if self.session.is_active and hcfg.mode != HealthMode.OFF:
                                    sig = sup.record_error_signal(
                                        crash_disposition,
                                        crash_disp_reason,
                                        status_code=sc_int,
                                        error_type=err_type_str,
                                    )
                                    sig_ev = sup._signal_to_event(sig)
                                    if hcfg.mode == HealthMode.OBSERVE:
                                        if crash_disposition == ErrorDisposition.TRANSIENT:
                                            obs_ev = sup.make_transient_intervention_event(
                                                sig,
                                                status="observed_only",
                                                summary=(
                                                    "Observe mode: would wait with backoff and "
                                                    "fork RECOVERY Attempt"
                                                ),
                                                details={"would_responder": "backoff_hold"},
                                            )
                                        elif crash_disposition == ErrorDisposition.PERMANENT:
                                            obs_ev = sup.make_transient_intervention_event(
                                                sig,
                                                status="observed_only",
                                                summary=(
                                                    "Observe mode: permanent failure "
                                                    f"({crash_disp_reason}); would fail fast"
                                                ),
                                                details={"would_responder": "fail_fast"},
                                            )
                                        else:
                                            obs_ev = sup.make_judge_intervention_event(
                                                sig,
                                                status="observed_only",
                                                summary=(
                                                    "Observe mode: would consult Tier-N LLM Judge"
                                                ),
                                                details={"would_responder": "llm_judge"},
                                            )
                                        await self._emit_health_events(thread, [sig_ev, obs_ev])
                                    elif crash_disposition == ErrorDisposition.PERMANENT:
                                        fail_ev = sup.make_transient_intervention_event(
                                            sig,
                                            status="failed",
                                            summary=(
                                                f"Permanent failure ({crash_disp_reason}); "
                                                "failing fast without LLM Judge"
                                            ),
                                            details={"disposition": crash_disposition.value},
                                        )
                                        await self._emit_health_events(thread, [sig_ev, fail_ev])
                                    else:
                                        await self._emit_health_events(thread, [sig_ev])
                                if self.session.is_active:
                                    self.session.fail(reason=err_reason)
                                if self._sandbox_backend is not None:
                                    self._sandbox_backend.destroy()
                                try:
                                    ws_mgr = get_workspace_manager()
                                    agent_entity = self._resolve_agent_entity()
                                    if agent_entity is not None:
                                        ws_mgr.close_sync_pr(self.session, agent_entity)
                                except Exception:
                                    logger.exception("Failed to close Sync PR on session failure")
                        elif self.session.is_active:
                            thread.status = AgentStatus.AWAITING_USER
                        thread.touch()
                        self.session.touch()
                        await self._flush_run_final_state(thread, run_id)
                        if deferred_crash_triage:
                            await self.broadcaster.broadcast(
                                {
                                    "type": "SESSION_PAUSED",
                                    "session_id": str(self.session.id),
                                    "paused": True,
                                    "draining": False,
                                }
                            )
                            await self.broadcaster.broadcast(
                                {
                                    "type": "STATUS_CHANGED",
                                    "status": AgentStatus.ERROR.value,
                                }
                            )
                        pending_health_drain = self._pending_health_drain
                        self._pending_health_drain = None
                        pending_budget_drain = self._pending_budget_drain
                        self._pending_budget_drain = None
                        if (
                            was_drained
                            and pending_budget_drain is not None
                            and thread.status != AgentStatus.ERROR
                            and self.session.is_active
                        ):
                            await self._persist_budget_pause(thread)
                        if (
                            was_drained
                            and pending_health_drain is not None
                            and thread.status != AgentStatus.ERROR
                            and self.session.is_active
                        ):
                            if pending_health_drain.request_drain == "pause":
                                await self._persist_health_pause(thread)
                            elif (
                                pending_health_drain.request_drain == "reseed"
                                and not self.session.paused
                            ):
                                reseed_target = self._resolve_clean_reseed_target(thread)
                                if reseed_target is not None:
                                    p_att_id, tgt_id, itype = reseed_target
                                    next_k = self.session.config.inference.resample_k + 1
                                    reseed_cfg = self.session.config.model_copy(deep=True)
                                    reseed_cfg.inference.resample_k = next_k
                                    base_reseed_note = (
                                        pending_health_drain.reseed_note or ""
                                    ).strip()
                                    ground_truth = await asyncio.to_thread(
                                        format_ground_truth_summary,
                                        agent_id=self.session.agent_id,
                                        session_id=self.session.id,
                                        repositories=self.session.config.repositories,
                                        thread=thread,
                                    )
                                    self._pending_reseed_carryover_note = (
                                        f"{base_reseed_note}\n\n{ground_truth}".strip()
                                        if base_reseed_note
                                        else ground_truth
                                    )
                                    try:
                                        from seamus.harness.store import get_harness_store

                                        store = get_harness_store()
                                        await store.fork_attempt_async(
                                            agent_identifier=str(self.session.agent_id),
                                            session_identifier=str(self.session.id),
                                            trigger=AttemptTrigger.RECOVERY,
                                            trigger_reason=(
                                                pending_health_drain.drain_reason
                                                or f"Health clean-point reseed (k={next_k})"
                                            ),
                                            target_id=tgt_id,
                                            position="after",
                                            item_type=itype,
                                            parent_attempt_id=p_att_id,
                                            new_config=reseed_cfg,
                                            allow_active_runner=True,
                                            defer_resume=True,
                                        )
                                        await self._broadcast_health_updated()
                                    except Exception:
                                        self._pending_reseed_carryover_note = None
                                        logger.exception(
                                            "Health clean-point reseed fork failed for session %s",
                                            self.session.id,
                                        )
                            elif (
                                pending_health_drain.request_drain == "judge"
                                and not self.session.paused
                            ):
                                sup = self.health_supervisor
                                stall_sig = pending_health_drain.stall_signal
                                judge_dec = None
                                try:
                                    judge_dec = await invoke_health_judge(
                                        self,
                                        thread,
                                        entry_point="pre_pause_stall",
                                        stall_signal=stall_sig,
                                    )
                                except Exception:
                                    logger.exception("Pre-pause Tier-N Health Judge failed")

                                if judge_dec is not None and stall_sig is not None:
                                    if judge_dec.action == HealthJudgeAction.INJECT_GUIDANCE:
                                        note = (
                                            judge_dec.guidance_note
                                            or judge_dec.reason
                                            or "Change strategy based on repeated stall signals."
                                        )
                                        sup.apply_judge_guidance(note)
                                        int_ev = sup.make_judge_intervention_event(
                                            stall_sig,
                                            status="applied",
                                            summary=judge_dec.reason
                                            or "LLM Judge injected corrective guidance",
                                            details={
                                                "action": judge_dec.action.value,
                                                "reason": judge_dec.reason,
                                                "guidance_note": note,
                                            },
                                        )
                                        await self._emit_health_events(thread, [int_ev])
                                    elif judge_dec.action in (
                                        HealthJudgeAction.RETRY_CLEAN_POINT,
                                        HealthJudgeAction.RETRY_WITH_RESEED,
                                    ):
                                        do_reseed = (
                                            judge_dec.action == HealthJudgeAction.RETRY_WITH_RESEED
                                        )
                                        next_k = self.session.config.inference.resample_k + (
                                            1 if do_reseed else 0
                                        )
                                        int_ev = sup.make_judge_intervention_event(
                                            stall_sig,
                                            status="applied",
                                            summary=judge_dec.reason
                                            or (
                                                f"LLM Judge forking RECOVERY Attempt (k={next_k})"
                                                if do_reseed
                                                else "LLM Judge forking RECOVERY Attempt"
                                            ),
                                            details={
                                                "action": judge_dec.action.value,
                                                "reason": judge_dec.reason,
                                                "guidance_note": judge_dec.guidance_note,
                                                "next_resample_k": next_k if do_reseed else None,
                                            },
                                        )
                                        await self._emit_health_events(thread, [int_ev])
                                        await self._fork_health_recovery_attempt(
                                            thread,
                                            reason=judge_dec.reason
                                            or pending_health_drain.drain_reason
                                            or "LLM Judge stall recovery",
                                            reseed=do_reseed,
                                            guidance_note=judge_dec.guidance_note,
                                        )
                                    else:
                                        int_ev = sup.make_judge_intervention_event(
                                            stall_sig,
                                            status="applied",
                                            summary=judge_dec.reason
                                            or "LLM Judge paused session for operator review",
                                            details={
                                                "action": judge_dec.action.value,
                                                "reason": judge_dec.reason,
                                            },
                                        )
                                        await self._emit_health_events(thread, [int_ev])
                                        await self._persist_health_pause(thread)
                                else:
                                    await self._persist_health_pause(thread)
                        if (
                            was_drained
                            and thread.status != AgentStatus.ERROR
                            and self.session.is_active
                        ):
                            if not self.session.paused:
                                self._flush_deferred_naming()
                                if self._pending_attempt_resume is None:
                                    self._pending_attempt_resume = (thread, None)
                            else:
                                await self.broadcaster.broadcast(
                                    {
                                        "type": "SESSION_PAUSED",
                                        "session_id": str(self.session.id),
                                        "paused": True,
                                        "draining": False,
                                    }
                                )
                                await self.broadcaster.broadcast(
                                    {
                                        "type": "STATUS_CHANGED",
                                        "status": AgentStatus.AWAITING_USER.value,
                                    }
                                )
                        if should_run_crash_triage:
                            triage_outcome = await self._handle_health_crash_triage(
                                thread,
                                caught_exc,
                                err_dict,
                                err_reason,
                                disposition=crash_disposition,
                                disp_reason=crash_disp_reason,
                            )
                            if triage_outcome == "fail":
                                if (
                                    self.session.is_active
                                    or self.session.head_attempt.status == AttemptStatus.RETRYING
                                ):
                                    self.session.fail(reason=err_reason)
                                if self._sandbox_backend is not None:
                                    self._sandbox_backend.destroy()
                                try:
                                    ws_mgr = get_workspace_manager()
                                    agent_entity = self._resolve_agent_entity()
                                    if agent_entity is not None:
                                        ws_mgr.close_sync_pr(self.session, agent_entity)
                                except Exception:
                                    logger.exception("Failed to close Sync PR on session failure")
                                await self._flush_run_final_state(thread, f"{run_id}-fail")
                        if (
                            pending_transition is not None
                            and thread.status != AgentStatus.ERROR
                            and self.session.is_active
                        ):
                            t_mode, t_phase, t_auto_wake = pending_transition
                            await self.transition_to_phase(
                                t_mode,
                                t_phase,
                                auto_wake=t_auto_wake,
                                retained_skills=pending_skills,
                            )
                        if (
                            not was_drained
                            and thread.status != AgentStatus.ERROR
                            and self.session.is_active
                            and not self.session.paused
                            and pending_transition is None
                            and thread.pending_wait is None
                            and self._pending_attempt_resume is None
                        ):
                            finish_decision = self.health_supervisor.on_run_finished(
                                had_error=caught_exc is not None,
                                saw_text_since_last_non_text=saw_text_in_run,
                                saw_artifact_since_last_non_text=saw_artifact_in_run,
                                last_non_text_kind=last_non_text_kind_in_run,
                                last_tool_name=last_tool_name_in_run,
                                is_paused=self.session.paused,
                                has_pending_transition=pending_transition is not None,
                                has_pending_wait=thread.pending_wait is not None,
                            )
                            if finish_decision.events:
                                await self._emit_health_events(thread, finish_decision.events)
                            if finish_decision.auto_continue_message:
                                cont_msg_id = uuid4().hex
                                cont_user_msg = UserMessage(
                                    id=cont_msg_id,
                                    role="user",
                                    content=[
                                        TextInputContent(text=finish_decision.auto_continue_message)
                                    ],
                                )
                                u_start = TextMessageStartEvent(message_id=cont_msg_id, role="user")
                                u_content = TextMessageContentEvent(
                                    message_id=cont_msg_id,
                                    delta=finish_decision.auto_continue_message,
                                )
                                u_end = TextMessageEndEvent(message_id=cont_msg_id)
                                thread.status = AgentStatus.AWAITING_LLM
                                thread.append_event(u_start)
                                thread.append_event(u_content)
                                thread.append_event(u_end)
                                await self._flush_unpersisted_events_to_sql(thread)
                                await self.broadcaster.broadcast(u_start)
                                await self.broadcaster.broadcast(u_content)
                                await self.broadcaster.broadcast(u_end)
                                self._pending_attempt_resume = (thread, cont_user_msg)
                        self._turn_finishing = False
                        pending_resume = self._pending_attempt_resume
                        self._pending_attempt_resume = None
                        if pending_resume is not None and self.session.is_active:
                            if self.session.paused:
                                self._pending_pause_wake = True
                            else:
                                next_thread, next_user_msg = pending_resume
                                await self.resume_turn(next_thread, user_message=next_user_msg)

    async def _flush_run_final_state(self, thread: Thread, suffix: str) -> None:
        """Flush final events and SQL metadata, pushing deliverables only if dirty."""
        try:
            await self._flush_unpersisted_events_to_sql(thread)
            ws_mgr = get_workspace_manager()
            from seamus.credentials.resolver import build_credential_snapshot
            from seamus.persistence.db.repository import SqlPersistenceRepository
            from seamus.persistence.outbox import (
                OutboxOpType,
                create_delta_bundle,
                get_local_head_sha,
                get_outbox_worker,
            )

            _fin_repo = SqlPersistenceRepository()
            _repo_key = f"session:{self.session.id}"
            _session_dir = ws_mgr.get_session_workspace_path(self.session.agent_id, self.session.id)
            _local_head = await asyncio.to_thread(get_local_head_sha, _session_dir)
            _sync_st = await _fin_repo.get_sync_state(_repo_key)
            _remote_sha = _sync_st.get("remote_head_sha") if _sync_st else None
            _needs_push = bool(_local_head and _local_head != _remote_sha)
            _bundle = (
                await asyncio.to_thread(create_delta_bundle, _session_dir, _remote_sha)
                if _needs_push
                else None
            )
            owner_att = next(
                (a for a in self.session.attempts.values() if thread.id in a.threads),
                self.session.head_attempt,
            )
            att_cred_snap = build_credential_snapshot(owner_att.config).model_dump(
                mode="json", by_alias=True
            )
            async with _fin_repo.db.transaction() as _conn:
                await _fin_repo.update_thread_status(
                    _conn,
                    thread_id=thread.id,
                    status=thread.status.value,
                )
                await _fin_repo.update_thread_todos(
                    _conn,
                    thread_id=thread.id,
                    todos_json=[t.model_dump(mode="json") for t in thread.todos],
                )
                await _fin_repo.upsert_attempt(
                    _conn,
                    attempt_id=owner_att.id,
                    session_id=self.session.id,
                    index=owner_att.index,
                    parent_attempt_id=owner_att.parent_attempt_id,
                    status=owner_att.status.value,
                    trigger=(
                        owner_att.trigger.value
                        if hasattr(owner_att.trigger, "value")
                        else str(owner_att.trigger)
                    ),
                    trigger_reason=owner_att.trigger_reason,
                    failure_reason=owner_att.failure_reason,
                    config_json=owner_att.config.model_dump(mode="json"),
                    active_plan_id=owner_att.active_plan_id,
                    secret_versions_json=dict(owner_att.secret_versions),
                    credentials_snapshot_json=att_cred_snap,
                    provenance_json=(
                        owner_att.provenance.model_dump(mode="json")
                        if owner_att.provenance
                        else None
                    ),
                    tip_commit=owner_att.tip_commit,
                    created_at=owner_att.created_at,
                    touched_at=owner_att.last_touched_at,
                )
                await _fin_repo.upsert_session(
                    _conn,
                    session_id=self.session.id,
                    agent_id=self.session.agent_id,
                    custom_name=self.session.custom_name,
                    daemon_name=self.session.daemon_name,
                    head_attempt_id=self.session.head_attempt_id,
                    config_json=self.session.config.model_dump(mode="json"),
                    status=self.session.status.value,
                    paused=self.session.paused,
                    position=self.session.position,
                    active_plan_id=self.session.active_plan_id,
                    provenance_json=(
                        self.session.provenance.model_dump(mode="json")
                        if self.session.provenance
                        else None
                    ),
                    lineage_json=[p.model_dump(mode="json") for p in self.session.lineage],
                    total_exchange_count=self.session.total_exchange_count,
                    metadata_json=self.session.metadata.model_dump(mode="json"),
                    archived=getattr(self.session, "archived", False),
                    created_at=self.session.created_at,
                    touched_at=self.session.last_touched_at,
                )
                if _needs_push:
                    await _fin_repo.enqueue_outbox_job(
                        _conn,
                        repo_key=_repo_key,
                        session_id=self.session.id,
                        op_type=OutboxOpType.PUSH_BRANCH,
                        idempotency_key=f"turn-push:{self.session.id}:{suffix}",
                        payload_json={
                            "agent_id": str(self.session.agent_id),
                            "session_id": str(self.session.id),
                            "repo_path": str(_session_dir),
                        },
                        unpushed_bundle=_bundle,
                    )
            if _needs_push:
                get_outbox_worker().notify()
        except Exception:
            logger.exception(
                "Failed to flush final state on turn completion for session %s thread %s",
                self.session.id,
                thread.id,
            )

    def _update_status_from_event(self, thread: Thread, event: Any) -> None:
        """Update thread status based on AG-UI event type."""
        if daemon_info_from_event(event) is not None:
            # Post-turn daemons stream into the thread, but their bubbles are not
            # part of a turn: flipping an idle thread back to AWAITING_LLM would
            # strand the UI in a "thinking" state.
            return
        event_type = getattr(event, "type", None)
        if event_type == EventType.RUN_STARTED:
            thread.status = AgentStatus.AWAITING_LLM
        elif event_type in (
            EventType.TOOL_CALL_START,
            EventType.TOOL_CALL_ARGS,
            EventType.TOOL_CALL_CHUNK,
            EventType.TOOL_CALL_END,
        ):
            thread.status = AgentStatus.EXECUTING_TOOL
        elif event_type in (
            EventType.TOOL_CALL_RESULT,
            EventType.TEXT_MESSAGE_START,
            EventType.TEXT_MESSAGE_CHUNK,
            EventType.TEXT_MESSAGE_CONTENT,
            EventType.TEXT_MESSAGE_END,
            EventType.REASONING_START,
            EventType.REASONING_MESSAGE_START,
            EventType.REASONING_MESSAGE_CONTENT,
            EventType.REASONING_MESSAGE_CHUNK,
            EventType.REASONING_MESSAGE_END,
            EventType.REASONING_END,
        ):
            thread.status = AgentStatus.AWAITING_LLM
        elif event_type in (EventType.RUN_FINISHED,):
            thread.status = AgentStatus.AWAITING_USER
        elif event_type in (EventType.RUN_ERROR,):
            thread.status = AgentStatus.ERROR

    @staticmethod
    def _format_sse_event(encoder: EventEncoder, event: Any) -> str:
        """Format an event into an SSE data frame."""
        if hasattr(event, "model_dump_json"):
            return encoder.encode(event)
        if isinstance(event, dict):
            return f"data: {json.dumps(event)}\n\n"
        return f"data: {event}\n\n"

    async def stream_thread_events(
        self,
        thread: Thread,
        accept_header: str | None = None,
        follow: bool = True,
        replay: bool = True,
    ) -> AsyncGenerator[str, None]:
        """Stream past events from history, then stream live events if thread is open."""
        encoder = EventEncoder(accept=accept_header or "*/*")

        # 1. Replay past events if requested
        if replay:
            for event in self.session.resolve_thread_events(thread.id):
                yield self._format_sse_event(encoder, event)

        # If thread is closed or client requested replay only, finish stream immediately
        if not thread.is_open or not follow:
            return

        # 2. Subscribe and stream live events
        queue = self.broadcaster.subscribe()
        try:
            while thread.is_open:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    yield self._format_sse_event(encoder, event)
                except TimeoutError:
                    # Keepalive ping or check if thread was closed
                    continue
            while not queue.empty():
                event = queue.get_nowait()
                yield self._format_sse_event(encoder, event)
        finally:
            self.broadcaster.unsubscribe(queue)

    async def stream_session_events(
        self,
        session: Session,
        accept_header: str | None = None,
        follow: bool = True,
        replay: bool = True,
        attempt_id: str | None = None,
    ) -> AsyncGenerator[str, None]:
        """Stream past events for an attempt (default: head attempt), then stream live events."""
        encoder = EventEncoder(accept=accept_header or "*/*")
        target_attempt = (
            resolve_attempt(session, attempt_id) if attempt_id is not None else session.head_attempt
        )
        sorted_threads = session.resolve_attempt_threads(target_attempt)

        # 1. Replay past events across the target attempt's threads in chronological order
        if replay:
            for idx, thread in enumerate(sorted_threads):
                transition_ev = {
                    "type": "THREAD_TRANSITION",
                    "thread_id": str(thread.id),
                    "thread_name": thread.name,
                    "mode": thread.mode,
                    "phase": thread.phase,
                    "mode_label": thread.mode_label,
                    "is_first": idx == 0,
                    "is_open": thread.is_open,
                    "created_at": thread.created_at.isoformat(),
                }
                yield self._format_sse_event(encoder, transition_ev)

                for event in self.session.resolve_thread_events(thread.id):
                    yield self._format_sse_event(encoder, event)

        # Historical attempts are read-only; do not follow live events
        if attempt_id is not None and target_attempt.id != session.head_attempt_id:
            return

        # If session is terminal or client requested replay only, finish stream immediately
        if session.status != SessionStatus.ACTIVE or not follow:
            return

        # 2. Subscribe and stream live events from broadcaster across threads
        queue = self.broadcaster.subscribe()
        try:
            while session.status == SessionStatus.ACTIVE:
                try:
                    event = await asyncio.wait_for(queue.get(), timeout=1.0)
                    yield self._format_sse_event(encoder, event)
                except TimeoutError:
                    # Keepalive ping or check if session status changed
                    continue
            while not queue.empty():
                event = queue.get_nowait()
                yield self._format_sse_event(encoder, event)
        finally:
            self.broadcaster.unsubscribe(queue)


class RunnerRegistry:
    """Maintains active SessionAgentRunner instances keyed by session ID."""

    def __init__(self) -> None:
        self._runners: dict[str, SessionAgentRunner] = {}

    def peek_runner(self, session_id: str) -> SessionAgentRunner | None:
        """Return the cached SessionAgentRunner for `session_id` without creating one."""
        return self._runners.get(session_id)

    def get_runner(self, session: Session, agent: Agent | None = None) -> SessionAgentRunner:
        """Get or create the SessionAgentRunner for a session."""
        session_key = str(session.id)
        if session_key not in self._runners:
            self._runners[session_key] = SessionAgentRunner(session=session, agent_entity=agent)
        else:
            runner = self._runners[session_key]
            if agent is not None and runner._agent_entity is None:
                runner._agent_entity = agent
            if runner._agent is None:
                runner.reload_config(session)
        return self._runners[session_key]

    def get_or_create(self, session: Session, agent: Agent | None = None) -> SessionAgentRunner:
        """Alias for get_runner."""
        return self.get_runner(session, agent)

    def set_runner(self, session_id: str, runner: SessionAgentRunner) -> None:
        """Register a specific runner instance (useful for testing with mock agents)."""
        self._runners[session_id] = runner

    def reload_session_runner(self, session: Session) -> None:
        """Reload the SessionAgentRunner for a session if currently cached."""
        session_key = str(session.id)
        if session_key in self._runners:
            try:
                self._runners[session_key].reload_config(session)
            except CredentialResolutionError as exc:
                logger.warning(
                    "Session %s runner blocked on reload due to credential error: %s",
                    session_key,
                    exc,
                )


_GLOBAL_RUNNER_REGISTRY: RunnerRegistry | None = None


def get_runner_registry() -> RunnerRegistry:
    """Return the global runner registry."""
    global _GLOBAL_RUNNER_REGISTRY
    if _GLOBAL_RUNNER_REGISTRY is None:
        _GLOBAL_RUNNER_REGISTRY = RunnerRegistry()
    return _GLOBAL_RUNNER_REGISTRY


def reset_runner_registry(registry: RunnerRegistry | None = None) -> RunnerRegistry:
    """Reset the global runner registry (useful in tests)."""
    global _GLOBAL_RUNNER_REGISTRY
    _GLOBAL_RUNNER_REGISTRY = registry
    return get_runner_registry()
