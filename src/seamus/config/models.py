"""Configuration models for inference and agent execution."""

import logging
from collections.abc import Mapping
from decimal import Decimal
from enum import StrEnum
from typing import Any, Literal, Self
from urllib.parse import urlparse
from uuid import uuid4

from pydantic import BaseModel, Field, field_validator, model_validator

logger = logging.getLogger(__name__)


class InferenceFormat(StrEnum):
    """Supported inference provider identifiers."""

    OPENROUTER = "openrouter"
    OLLAMA = "ollama"
    STEERABLE = "steerable"


class SteerableEmptyQueueStrategy(StrEnum):
    """Behaviour of a steerable model when its response queue is empty."""

    ERROR = "error"
    WAIT = "wait"
    REPEAT = "repeat"


class TodoImplementation(StrEnum):
    """Supported task list / planning middleware implementations."""

    NONE = "none"
    DEEPAGENTS = "deepagents"
    SEAMUS = "seamus"


class SkillsImplementation(StrEnum):
    """Supported skills discovery and disclosure middleware implementations."""

    NONE = "none"
    DEEPAGENTS = "deepagents"
    SEAMUS = "seamus"


class WebSearchImplementation(StrEnum):
    """Supported web search tool implementations."""

    NONE = "none"
    DUCKDUCKGO = "duckduckgo"


class ArtifactsImplementation(StrEnum):
    """Supported artifacts and interactive UI middleware implementations."""

    NONE = "none"
    SEAMUS = "seamus"


class SubagentsImplementation(StrEnum):
    """Supported subagent delegation implementations."""

    NONE = "none"
    DEEPAGENTS = "deepagents"


class OperationalMode(StrEnum):
    """Supported operational modes."""

    CHAT = "chat"
    PLAN = "plan"


class ReasoningEffort(StrEnum):
    """Reasoning effort level for inference requests."""

    DEFAULT = "default"
    NONE = "none"
    MINIMAL = "minimal"
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"
    XHIGH = "xhigh"


class SteerableConfig(BaseModel):
    """Configuration of a steerable (scripted) model provider."""

    empty_queue_strategy: SteerableEmptyQueueStrategy = SteerableEmptyQueueStrategy.WAIT
    default_response: str = "No scripted response available."
    wait_timeout: float = 300.0


class InferenceConfig(BaseModel):
    """Inference API connection and credentials configuration."""

    provider: InferenceFormat = InferenceFormat.OPENROUTER
    base_url: str = "https://openrouter.ai/api/v1"
    credential: str | None = None
    reasoning_effort: ReasoningEffort = ReasoningEffort.DEFAULT
    openrouter_session_tracking: bool = True
    resample_k: int = Field(default=0, ge=0)
    steerable: SteerableConfig = Field(default_factory=SteerableConfig)

    @property
    def format(self) -> InferenceFormat:
        """Legacy read-only alias for ``provider``."""
        return self.provider

    @model_validator(mode="before")
    @classmethod
    def _normalize_legacy_openrouter(cls, data: Any) -> Any:
        """Accept legacy ``format`` key and auto-migrate ``openai`` OpenRouter configs."""
        if not isinstance(data, Mapping):
            return data
        d = dict(data)
        if d.get("provider") is None and "format" in d:
            d["provider"] = d.pop("format")
        elif "format" in d:
            d.pop("format")

        raw_provider = d.get("provider")
        is_legacy_openai = (
            isinstance(raw_provider, str) and raw_provider.strip().lower() == "openai"
        )
        if is_legacy_openai:
            raw_url = d.get("base_url")
            effective_url = (
                raw_url
                if isinstance(raw_url, str) and raw_url.strip()
                else "https://openrouter.ai/api/v1"
            )
            parsed = urlparse(effective_url.strip())
            host = (parsed.hostname or "").lower()
            if host == "openrouter.ai" or host.endswith(".openrouter.ai"):
                d["provider"] = InferenceFormat.OPENROUTER
            else:
                raise ValueError(
                    "The 'openai' provider is not currently supported; "
                    "use 'openrouter', 'ollama', or 'steerable'."
                )

        if d.get("base_url") is None or (
            isinstance(d.get("base_url"), str) and not d["base_url"].strip()
        ):
            eff_provider = d.get("provider")
            if eff_provider == InferenceFormat.OLLAMA or eff_provider == "ollama":
                d["base_url"] = "http://localhost:11434/v1"
            elif eff_provider == InferenceFormat.STEERABLE or eff_provider == "steerable":
                d["base_url"] = ""
            else:
                d["base_url"] = "https://openrouter.ai/api/v1"
        return d

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.base_url, str) and "${" in self.base_url:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in 'inference.base_url'."
            )
        if isinstance(self.credential, str) and "${" in self.credential:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in 'inference.credential'; "
                "reference a credential ID instead."
            )
        return self

    def requires_api_key(self) -> bool:
        """Return True if this inference configuration needs an API token credential."""
        return self.provider == InferenceFormat.OPENROUTER

    def is_complete(self) -> bool:
        """Return True if all required inference fields are present and non-empty."""
        requires_cred = self.requires_api_key()
        return bool(
            self.provider and (not requires_cred or (self.credential and self.credential.strip()))
        )


class HealthMode(StrEnum):
    """Operational mode for session health monitoring and recovery."""

    ACTIVE = "active"
    OBSERVE = "observe"
    OFF = "off"


class HealthJudgeConfig(BaseModel):
    """Configuration for the Tier-N LLM Health Judge final fallback."""

    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-120b"
    max_judge_interventions_per_session: int = Field(default=3, ge=0)
    invoke_on_ambiguous_error: bool = True
    invoke_before_pause: bool = True

    @model_validator(mode="after")
    def _validate_model_if_enabled(self) -> Self:
        if self.enabled and not (self.model and self.model.strip()):
            msg = "health.judge.model must be specified when health.judge is enabled."
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.model, str) and "${" in self.model:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in 'health.judge.model'."
            )
        return self


class SessionHealthConfig(BaseModel):
    """Configuration for session health tracking, stall detection, and recovery."""

    mode: HealthMode = HealthMode.OBSERVE
    transient_backoff: bool = True
    auto_continue_empty_turn: bool = True
    loop_detection: bool = True
    stagnation_detection: bool = True
    allow_evidence_notes: bool = True
    allow_toolkit_swap: bool = True
    allow_clean_point_reseed: bool = True
    pause_on_exhausted: bool = True
    identical_call_threshold: int = Field(default=3, ge=2)
    identical_call_window: int = Field(default=10, ge=2)
    identical_output_threshold: int = Field(default=3, ge=2)
    tool_error_cluster_threshold: int = Field(default=4, ge=2)
    tool_error_cluster_window: int = Field(default=6, ge=2)
    same_mistake_threshold: int = Field(default=3, ge=2)
    workspace_stagnation_turns: int = Field(default=8, ge=2)
    max_empty_continues: int = Field(default=2, ge=0)
    max_transient_retries: int = Field(default=2, ge=0)
    backoff_base_seconds: float = Field(default=1.0, ge=0.0, le=30.0)
    max_interventions_per_attempt: int = Field(default=4, ge=1)
    max_reseed_forks_per_session: int = Field(default=3, ge=0)
    judge: HealthJudgeConfig = Field(default_factory=HealthJudgeConfig)


BudgetScope = Literal["agent", "session", "thread", "attempt", "mode"]
TokenKind = Literal["total", "input", "cached_input", "uncached_input", "output"]
BudgetOnExhausted = Literal["pause", "grace_then_pause", "autoresume"]
BudgetWhenOver = Literal["complain", "reset", "nothing"]


class BudgetRule(BaseModel):
    """A single spend limit expressed in USD or in one token metric."""

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    scope: BudgetScope
    mode: str | None = None
    usd_limit: Decimal | None = None
    token_limit: int | None = None
    token_kind: TokenKind | None = None
    thresholds: list[float] = Field(default_factory=lambda: [0.8, 0.95])
    include_daemons: bool = True
    follow_forks: bool = True

    @model_validator(mode="after")
    def _validate_rule(self) -> Self:
        if (self.usd_limit is None) == (self.token_limit is None):
            msg = "budget rule must specify exactly one of 'usd_limit' or 'token_limit'."
            raise ValueError(msg)
        if self.usd_limit is not None and self.usd_limit <= 0:
            raise ValueError("'usd_limit' must be greater than zero.")
        if self.token_limit is not None and self.token_limit <= 0:
            raise ValueError("'token_limit' must be greater than zero.")
        if self.token_limit is not None and self.token_kind is None:
            raise ValueError("'token_kind' is required when 'token_limit' is set.")
        if self.token_limit is None and self.token_kind is not None:
            raise ValueError("'token_kind' is only valid together with 'token_limit'.")
        if self.scope == "mode":
            if not (self.mode and self.mode.strip()):
                raise ValueError("'mode' is required when the rule scope is 'mode'.")
        elif self.mode is not None:
            raise ValueError("'mode' is only valid when the rule scope is 'mode'.")
        if not self.thresholds:
            raise ValueError("'thresholds' must contain at least one fraction.")
        previous = 0.0
        for threshold in self.thresholds:
            if not 0.0 < threshold < 1.0:
                raise ValueError("'thresholds' entries must be strictly between 0 and 1.")
            if threshold <= previous:
                raise ValueError("'thresholds' entries must be strictly increasing.")
            previous = threshold
        return self


class BudgetConfig(BaseModel):
    """Configuration for spend budgets evaluated against accumulated LLM usage."""

    rules: list[BudgetRule] = Field(default_factory=list)
    on_exhausted: BudgetOnExhausted = "pause"
    when_over_budget: BudgetWhenOver = "nothing"
    grace_inferences: int = Field(default=1, ge=1)
    complaint_interval_inferences: int = Field(default=10, ge=1)

    @model_validator(mode="after")
    def _validate_budget(self) -> Self:
        seen: set[str] = set()
        for rule in self.rules:
            if rule.id in seen:
                raise ValueError(f"Duplicate budget rule id '{rule.id}'.")
            seen.add(rule.id)
            if "${" in rule.id:
                raise ValueError(
                    "Secret/template expressions ('${') are not permitted in 'budget.rules[].id'."
                )
            if isinstance(rule.mode, str) and "${" in rule.mode:
                raise ValueError(
                    "Secret/template expressions ('${') are not permitted in 'budget.rules[].mode'."
                )
        if self.grace_inferences != 1 and self.on_exhausted != "grace_then_pause":
            logger.warning(
                "'budget.grace_inferences' has no effect unless 'on_exhausted' is "
                "'grace_then_pause'."
            )
        if self.complaint_interval_inferences != 10 and self.when_over_budget != "complain":
            logger.warning(
                "'budget.complaint_interval_inferences' has no effect unless "
                "'when_over_budget' is 'complain'."
            )
        return self


class ExternalRepositoryConfig(BaseModel):
    """Configuration for an external Git repository mounted into the sandbox."""

    id: str = Field(default_factory=lambda: uuid4().hex[:8])
    url: str
    branch: str = "main"
    credential: str | None = None
    forge_credential: str | None = None

    @field_validator("url")
    @classmethod
    def _validate_url(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Git repository URL cannot be empty.")
        if "${" in trimmed:
            raise ValueError(
                "Git repository URL cannot contain secret or template expressions ('${')."
            )
        if "@" in trimmed:
            raise ValueError(
                "Git repository URL cannot contain embedded credentials ('@'); "
                "configure a credential reference instead."
            )
        return trimmed

    @field_validator("credential", "forge_credential")
    @classmethod
    def _validate_credential_ref(cls, v: str | None) -> str | None:
        if v is None:
            return None
        trimmed = v.strip()
        if not trimmed:
            return None
        if "${" in trimmed:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in "
                "repository credential references; reference a credential ID instead."
            )
        return trimmed

    @field_validator("branch")
    @classmethod
    def _validate_branch(cls, v: str) -> str:
        trimmed = v.strip()
        if not trimmed:
            raise ValueError("Branch name cannot be empty.")
        if trimmed.startswith("-") or ".." in trimmed or " " in trimmed:
            raise ValueError(f"Invalid git branch name: '{trimmed}'")
        return trimmed


class DaemonNamingConfig(BaseModel):
    """Configuration for thread and session naming daemons."""

    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-20b"

    @model_validator(mode="after")
    def _validate_model_if_enabled(self) -> Self:
        if self.enabled and not (self.model and self.model.strip()):
            msg = "daemons.naming.model must be specified when daemons.naming is enabled."
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.model, str) and "${" in self.model:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in 'daemons.naming.model'."
            )
        return self


class PlanExecuteSupervisionConfig(BaseModel):
    """Configuration for the dynamic, plan-aware ``plan/execute`` supervisor."""

    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-120b"
    interval: int | None = Field(default=None, ge=1)

    @model_validator(mode="after")
    def _validate_model_if_enabled(self) -> Self:
        if self.enabled and not (self.model and self.model.strip()):
            msg = (
                "plan_execute_supervision.model must be specified when "
                "plan_execute_supervision is enabled."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.model, str) and "${" in self.model:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in "
                "'plan_execute_supervision.model'."
            )
        return self


class ChatSupervisionConfig(BaseModel):
    """Configuration for the two-daemon chat-mode intent supervision."""

    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-120b"
    interval: int | None = Field(default=10, ge=1)
    prep_interval: int | None = Field(default=10, ge=1)
    max_adjustment_pct: int = Field(default=10, ge=0, le=50)

    @model_validator(mode="after")
    def _validate_model_if_enabled(self) -> Self:
        if self.enabled and not (self.model and self.model.strip()):
            msg = "chat_supervision.model must be specified when chat_supervision is enabled."
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.model, str) and "${" in self.model:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in 'chat_supervision.model'."
            )
        return self


class DaemonPrDescriptionConfig(BaseModel):
    """Configuration for the Pull Request title and description generation daemon."""

    enabled: bool = True
    provider: InferenceConfig | None = None
    model: str | None = "openai/gpt-oss-20b"

    @model_validator(mode="after")
    def _validate_model_if_enabled(self) -> Self:
        if self.enabled and not (self.model and self.model.strip()):
            msg = (
                "daemons.pr_description.model must be specified when "
                "daemons.pr_description is enabled."
            )
            raise ValueError(msg)
        return self

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        if isinstance(self.model, str) and "${" in self.model:
            raise ValueError(
                "Secret/template expressions ('${') are not permitted in "
                "'daemons.pr_description.model'."
            )
        return self


class DaemonsConfig(BaseModel):
    """Configuration container for background daemon services."""

    naming: DaemonNamingConfig = Field(default_factory=DaemonNamingConfig)
    pr_description: DaemonPrDescriptionConfig = Field(default_factory=DaemonPrDescriptionConfig)


class ToolchainManifest(BaseModel):
    """Per-session desired sandbox toolchain versions.

    Defaults mirror `opensandbox/toolchains.json`, so `ToolchainManifest()` denotes exactly
    the bundled image's baked toolchains and reconciliation becomes a local selection step.
    Manager versions are deliberately absent: re-pinning a manager would imply reinstalling
    it, which reconciliation does not support.
    """

    java: str = "21.0.13.1+2-tem"
    python: str = "3.13.13"
    node: str = "22.23.5"

    @model_validator(mode="after")
    def _validate_versions(self) -> Self:
        for field_name in ("java", "python", "node"):
            val = getattr(self, field_name)
            if not isinstance(val, str) or not val.strip():
                raise ValueError(f"toolchains.{field_name} must be a non-empty version string.")
            if "${" in val:
                raise ValueError(
                    f"Secret/template expressions ('${{') are not permitted in "
                    f"'toolchains.{field_name}'."
                )
        return self


class AgentConfig(BaseModel):
    """Full configuration for an agent or session instance."""

    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    model_name: str = "openai/gpt-oss-120b"
    mode: str = OperationalMode.PLAN.value
    persona: str = "coder"
    system_prompt: str | None = None
    todo_implementation: TodoImplementation = TodoImplementation.SEAMUS
    skills_implementation: SkillsImplementation = SkillsImplementation.SEAMUS
    web_search: WebSearchImplementation = WebSearchImplementation.DUCKDUCKGO
    artifacts_implementation: ArtifactsImplementation = ArtifactsImplementation.SEAMUS
    subagents: SubagentsImplementation = SubagentsImplementation.DEEPAGENTS
    thread_message_overlap: int = 5
    max_image_attachments: int = Field(default=5, ge=0)
    max_image_attachment_bytes: int = Field(default=20 * 1024 * 1024, ge=0)
    plan_supervision_interval: int | None = Field(default=10, ge=1)
    plan_execute_supervision: PlanExecuteSupervisionConfig = Field(
        default_factory=PlanExecuteSupervisionConfig
    )
    chat_supervision: ChatSupervisionConfig = Field(default_factory=ChatSupervisionConfig)
    budget: BudgetConfig = Field(default_factory=BudgetConfig)
    repositories: list[ExternalRepositoryConfig] = Field(default_factory=list)
    close_prs_on_archive: bool = True
    sandbox_image: str | None = None
    toolchains: ToolchainManifest | None = None
    daemons: DaemonsConfig = Field(default_factory=DaemonsConfig)
    health: SessionHealthConfig = Field(default_factory=SessionHealthConfig)
    rules_patterns: list[str] = Field(default_factory=lambda: ["AGENTS.md", ".seamus/rules/**"])
    disabled_tools: list[str] = Field(default_factory=list)

    @model_validator(mode="before")
    @classmethod
    def _migrate_legacy_autocontinue(cls, data: Any) -> Any:
        """Migrate legacy ``daemons.autocontinue`` into ``health.judge`` transparently."""
        if not isinstance(data, Mapping):
            return data
        d = dict(data)
        raw_daemons = d.get("daemons")
        legacy_ac: dict[str, Any] | None = None
        if isinstance(raw_daemons, Mapping) and "autocontinue" in raw_daemons:
            daemons_copy = dict(raw_daemons)
            ac_val = daemons_copy.pop("autocontinue")
            d["daemons"] = daemons_copy
            if isinstance(ac_val, Mapping):
                legacy_ac = dict(ac_val)
            elif hasattr(ac_val, "model_dump"):
                legacy_ac = ac_val.model_dump()
        if legacy_ac is not None:
            raw_health = d.get("health")
            health_copy = (
                dict(raw_health)
                if isinstance(raw_health, Mapping)
                else (
                    dict(raw_health.model_dump())
                    if raw_health is not None and hasattr(raw_health, "model_dump")
                    else {}
                )
            )
            if "judge" not in health_copy:
                migrated_judge: dict[str, Any] = {}
                for key in ("enabled", "provider", "model"):
                    if key in legacy_ac:
                        migrated_judge[key] = legacy_ac[key]
                health_copy["judge"] = migrated_judge
                d["health"] = health_copy
        return d

    @model_validator(mode="after")
    def _reject_secret_refs(self) -> Self:
        for field_name in ("model_name", "system_prompt", "sandbox_image"):
            val = getattr(self, field_name)
            if isinstance(val, str) and "${" in val:
                raise ValueError(
                    f"Secret/template expressions ('${{') are not permitted in '{field_name}'."
                )
        return self

    def is_complete(self) -> bool:
        """Return True if this configuration is complete enough to initialize an agent."""
        if self.inference.provider == InferenceFormat.STEERABLE:
            return self.inference.is_complete()
        return self.inference.is_complete() and bool(self.model_name and self.model_name.strip())

    def validate_complete(self) -> None:
        """Validate that configuration is complete, raising ValueError if fields are missing."""
        if not self.is_complete():
            missing: list[str] = []
            if self.inference.provider != InferenceFormat.STEERABLE and (
                not self.model_name or not self.model_name.strip()
            ):
                missing.append("model_name")
            if not self.inference.base_url or not self.inference.base_url.strip():
                missing.append("inference.base_url")
            requires_cred = self.inference.requires_api_key()

            if requires_cred and (
                not self.inference.credential or not self.inference.credential.strip()
            ):
                missing.append("inference.credential")
            msg = f"Agent configuration is incomplete. Missing or empty: {', '.join(missing)}"
            raise ValueError(msg)

    def copy_with_overrides(
        self,
        overrides: "AgentConfig | None" = None,
    ) -> Self:
        """Return a new AgentConfig derived from this instance with optional overrides merged."""
        if overrides is None:
            return self.model_copy(deep=True)

        inf_updates: dict[str, object] = {}
        for k in overrides.inference.model_fields_set:
            val = getattr(overrides.inference, k)
            if k == "steerable" and isinstance(val, SteerableConfig):
                inf_updates[k] = self.inference.steerable.model_copy(
                    update={sk: getattr(val, sk) for sk in val.model_fields_set}
                )
            else:
                inf_updates[k] = val
        merged_inference = self.inference.model_copy(update=inf_updates)

        if "toolchains" in overrides.model_fields_set:
            merged_toolchains = (
                overrides.toolchains.model_copy(deep=True)
                if overrides.toolchains is not None
                else None
            )
        else:
            merged_toolchains = (
                self.toolchains.model_copy(deep=True) if self.toolchains is not None else None
            )

        if "health" in overrides.model_fields_set and isinstance(
            overrides.health, SessionHealthConfig
        ):
            health_updates: dict[str, object] = {}
            for hk in overrides.health.model_fields_set:
                hval = getattr(overrides.health, hk)
                if hk == "judge" and isinstance(hval, HealthJudgeConfig):
                    health_updates[hk] = self.health.judge.model_copy(
                        update={jk: getattr(hval, jk) for jk in hval.model_fields_set},
                        deep=True,
                    )
                else:
                    health_updates[hk] = hval
            merged_health = self.health.model_copy(update=health_updates, deep=True)
        else:
            merged_health = self.health.model_copy(deep=True)

        if "plan_execute_supervision" in overrides.model_fields_set and isinstance(
            overrides.plan_execute_supervision, PlanExecuteSupervisionConfig
        ):
            exec_sup_updates: dict[str, object] = {}
            for ek in overrides.plan_execute_supervision.model_fields_set:
                exec_sup_updates[ek] = getattr(overrides.plan_execute_supervision, ek)
            merged_plan_execute_supervision = self.plan_execute_supervision.model_copy(
                update=exec_sup_updates, deep=True
            )
        else:
            merged_plan_execute_supervision = self.plan_execute_supervision.model_copy(deep=True)

        if "chat_supervision" in overrides.model_fields_set and isinstance(
            overrides.chat_supervision, ChatSupervisionConfig
        ):
            chat_sup_updates: dict[str, object] = {}
            for ck in overrides.chat_supervision.model_fields_set:
                chat_sup_updates[ck] = getattr(overrides.chat_supervision, ck)
            merged_chat_supervision = self.chat_supervision.model_copy(
                update=chat_sup_updates, deep=True
            )
        else:
            merged_chat_supervision = self.chat_supervision.model_copy(deep=True)

        if "budget" in overrides.model_fields_set and isinstance(overrides.budget, BudgetConfig):
            budget_updates: dict[str, object] = {}
            for bk in overrides.budget.model_fields_set:
                budget_updates[bk] = getattr(overrides.budget, bk)
            merged_budget = self.budget.model_copy(update=budget_updates, deep=True)
        else:
            merged_budget = self.budget.model_copy(deep=True)

        return self.model_copy(
            update={
                "inference": merged_inference,
                "model_name": (
                    overrides.model_name
                    if "model_name" in overrides.model_fields_set
                    else self.model_name
                ),
                "mode": (overrides.mode if "mode" in overrides.model_fields_set else self.mode),
                "persona": (
                    overrides.persona if "persona" in overrides.model_fields_set else self.persona
                ),
                "system_prompt": (
                    overrides.system_prompt
                    if "system_prompt" in overrides.model_fields_set
                    else self.system_prompt
                ),
                "todo_implementation": (
                    overrides.todo_implementation
                    if "todo_implementation" in overrides.model_fields_set
                    else self.todo_implementation
                ),
                "skills_implementation": (
                    overrides.skills_implementation
                    if "skills_implementation" in overrides.model_fields_set
                    else self.skills_implementation
                ),
                "web_search": (
                    overrides.web_search
                    if "web_search" in overrides.model_fields_set
                    else self.web_search
                ),
                "artifacts_implementation": (
                    overrides.artifacts_implementation
                    if "artifacts_implementation" in overrides.model_fields_set
                    else self.artifacts_implementation
                ),
                "subagents": (
                    overrides.subagents
                    if "subagents" in overrides.model_fields_set
                    else self.subagents
                ),
                "thread_message_overlap": (
                    overrides.thread_message_overlap
                    if "thread_message_overlap" in overrides.model_fields_set
                    else self.thread_message_overlap
                ),
                "max_image_attachments": (
                    overrides.max_image_attachments
                    if "max_image_attachments" in overrides.model_fields_set
                    else self.max_image_attachments
                ),
                "max_image_attachment_bytes": (
                    overrides.max_image_attachment_bytes
                    if "max_image_attachment_bytes" in overrides.model_fields_set
                    else self.max_image_attachment_bytes
                ),
                "plan_supervision_interval": (
                    overrides.plan_supervision_interval
                    if "plan_supervision_interval" in overrides.model_fields_set
                    else self.plan_supervision_interval
                ),
                "plan_execute_supervision": merged_plan_execute_supervision,
                "chat_supervision": merged_chat_supervision,
                "budget": merged_budget,
                "repositories": (
                    [r.model_copy(deep=True) for r in overrides.repositories]
                    if "repositories" in overrides.model_fields_set
                    else [r.model_copy(deep=True) for r in self.repositories]
                ),
                "close_prs_on_archive": (
                    overrides.close_prs_on_archive
                    if "close_prs_on_archive" in overrides.model_fields_set
                    else self.close_prs_on_archive
                ),
                "sandbox_image": (
                    overrides.sandbox_image
                    if "sandbox_image" in overrides.model_fields_set
                    else self.sandbox_image
                ),
                "toolchains": merged_toolchains,
                "daemons": (
                    overrides.daemons.model_copy(deep=True)
                    if "daemons" in overrides.model_fields_set
                    else self.daemons.model_copy(deep=True)
                ),
                "health": merged_health,
                "rules_patterns": (
                    list(overrides.rules_patterns)
                    if "rules_patterns" in overrides.model_fields_set
                    else list(self.rules_patterns)
                ),
                "disabled_tools": (
                    list(overrides.disabled_tools)
                    if "disabled_tools" in overrides.model_fields_set
                    else list(self.disabled_tools)
                ),
            },
            deep=True,
        )

    def execution_fingerprint(self) -> dict[str, Any]:
        """Return deterministic dictionary of execution-affecting configuration fields.

        Excludes operational `mode` (handled by thread transitions via INV-028),
        supervisory `daemons`, `health`, `budget`, and `plan_supervision_interval` settings so
        cosmetic/mode/daemon/health/budget/supervision cadence changes do not create a new
        execution epoch.
        """
        data = self.model_dump(mode="json")
        data.pop("mode", None)
        data.pop("daemons", None)
        data.pop("health", None)
        data.pop("budget", None)
        data.pop("plan_supervision_interval", None)
        data.pop("plan_execute_supervision", None)
        data.pop("chat_supervision", None)
        return data
