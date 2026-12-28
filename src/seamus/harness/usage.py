"""LLM token-usage normalization, OpenRouter request context, and pricing catalog."""

from __future__ import annotations

import asyncio
import logging
import os
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal, InvalidOperation
from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID
from weakref import WeakKeyDictionary

import httpx
from pydantic import BaseModel, Field

from seamus.config.models import InferenceFormat

if TYPE_CHECKING:
    from seamus.providers.base import InferenceProvider

logger = logging.getLogger(__name__)

QUANT_8DP = Decimal("0.00000001")
PRICING_STATE_KEY = "openrouter_pricing_catalog"
DEFAULT_PRICING_TTL_SECONDS = 86400.0
_OPENROUTER_VARIANT_SUFFIXES: tuple[str, ...] = (
    ":free",
    ":batch",
    ":nitro",
    ":floor",
    ":online",
    ":extended",
    ":thinking",
)

CostSource = Literal["provider", "estimated", "unavailable"]
UsageSource = Literal["stream", "response"]
UsageRole = Literal["agent", "daemon"]
DaemonKind = Literal[
    "naming",
    "pr_description",
    "autocontinue",
    "health_judge",
    "plan_execute_supervisor",
    "chat_prompt_prep",
    "chat_supervisor",
]


def _non_negative_int(value: Any) -> int:
    if isinstance(value, bool) or value is None:
        return 0
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return 0
    return parsed if parsed > 0 else 0


def _to_decimal_cost(value: Any) -> Decimal | None:
    """Parse a numeric/string USD cost into an 8-dp non-negative Decimal, or None."""
    if value is None or isinstance(value, bool):
        return None
    try:
        dec = value if isinstance(value, Decimal) else Decimal(str(value).strip())
    except (InvalidOperation, ValueError, TypeError):
        return None
    if not dec.is_finite() or dec < Decimal("0"):
        return None
    return dec.quantize(QUANT_8DP)


def has_meaningful_usage(raw: Any) -> bool:
    """Return True if raw usage mapping contains at least one token or cost field."""
    if not isinstance(raw, Mapping):
        return False
    for key in (
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
        "input_tokens",
        "output_tokens",
        "cost",
    ):
        if raw.get(key) is not None:
            return True
    return False


@dataclass(frozen=True)
class OpenRouterRequestContext:
    """Immutable UUID-only correlation context attached to OpenRouter requests."""

    agent_id: UUID
    session_id: UUID
    attempt_id: UUID | None = None
    thread_id: UUID | None = None
    role: UsageRole = "agent"
    daemon_kind: DaemonKind | None = None
    session_tracking: bool = True

    def to_request_fields(self) -> tuple[str, dict[str, Any]]:
        """Return ``(user, extra_body)`` for OpenAI SDK chat completion payloads."""
        user = self.agent_id.hex
        metadata: dict[str, str] = {
            "agent_id": self.agent_id.hex,
            "session_id": self.session_id.hex,
            "role": self.role,
        }
        trace: dict[str, str] = {
            "trace_id": self.session_id.hex,
            "trace_name": self.role,
            "span_name": self.daemon_kind or "agent_turn",
        }
        if self.attempt_id is not None:
            metadata["attempt_id"] = self.attempt_id.hex
            trace["attempt_id"] = self.attempt_id.hex
        if self.thread_id is not None:
            metadata["thread_id"] = self.thread_id.hex
            trace["thread_id"] = self.thread_id.hex
        if self.daemon_kind is not None:
            metadata["daemon_kind"] = self.daemon_kind

        extra_body: dict[str, Any] = {
            "metadata": metadata,
            "trace": trace,
        }
        if self.session_tracking:
            extra_body["session_id"] = self.session_id.hex
        return user, extra_body


class RawUsage(BaseModel):
    """Normalized provider-level usage extracted from a single LLM call."""

    model: str
    provider_format: InferenceFormat
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    provider_cost_usd: Decimal | None = None
    usage_source: UsageSource
    provider_generation_id: str | None = None


class UsageRecord(BaseModel):
    """Attributed, cost-resolved LLM usage record ready for SQL persistence."""

    agent_id: UUID
    session_id: UUID
    attempt_id: UUID | None = None
    thread_id: UUID | None = None
    role: UsageRole
    daemon_kind: DaemonKind | None = None
    model: str
    provider_format: str
    input_tokens: int = 0
    output_tokens: int = 0
    cached_input_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: Decimal | None = None
    cost_source: CostSource
    usage_source: UsageSource
    provider_generation_id: str | None = None
    created_at: datetime = Field(default_factory=lambda: datetime.now(UTC))


def normalize_raw_usage(
    raw: Mapping[str, Any],
    *,
    provider_format: InferenceFormat,
    model: str,
    usage_source: UsageSource,
    generation_id: str | None = None,
) -> RawUsage:
    """Normalize an OpenAI/OpenRouter usage dict into a ``RawUsage`` value object.

    Provider-reported monetary cost is extracted exclusively for ``InferenceFormat.OPENROUTER``.
    """
    input_tokens = _non_negative_int(
        raw.get("prompt_tokens")
        if raw.get("prompt_tokens") is not None
        else raw.get("input_tokens")
    )
    output_tokens = _non_negative_int(
        raw.get("completion_tokens")
        if raw.get("completion_tokens") is not None
        else raw.get("output_tokens")
    )

    prompt_details = raw.get("prompt_tokens_details")
    input_details = raw.get("input_token_details")
    cached_raw: Any = None
    if isinstance(prompt_details, Mapping):
        cached_raw = prompt_details.get("cached_tokens")
    if cached_raw is None and isinstance(input_details, Mapping):
        cached_raw = input_details.get("cache_read")
    cached_input_tokens = _non_negative_int(cached_raw)

    completion_details = raw.get("completion_tokens_details")
    output_details = raw.get("output_token_details")
    reasoning_raw: Any = None
    if isinstance(completion_details, Mapping):
        reasoning_raw = completion_details.get("reasoning_tokens")
    if reasoning_raw is None and isinstance(output_details, Mapping):
        reasoning_raw = output_details.get("reasoning")
    reasoning_tokens = _non_negative_int(reasoning_raw)

    provider_cost_usd: Decimal | None = None
    if provider_format == InferenceFormat.OPENROUTER:
        provider_cost_usd = _to_decimal_cost(raw.get("cost"))
        if provider_cost_usd is None:
            cost_details = raw.get("cost_details")
            if isinstance(cost_details, Mapping):
                provider_cost_usd = _to_decimal_cost(cost_details.get("upstream_inference_cost"))

    return RawUsage(
        model=model,
        provider_format=provider_format,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        cached_input_tokens=cached_input_tokens,
        reasoning_tokens=reasoning_tokens,
        provider_cost_usd=provider_cost_usd,
        usage_source=usage_source,
        provider_generation_id=generation_id,
    )


def resolve_usage_cost(
    raw: RawUsage,
    *,
    provider: InferenceProvider | None = None,
    catalog: PricingCatalog | None = None,
) -> tuple[Decimal | None, CostSource]:
    """Resolve monetary USD cost and provenance following provider > estimated > unavailable."""
    if raw.provider_format == InferenceFormat.OPENROUTER and raw.provider_cost_usd is not None:
        return raw.provider_cost_usd, "provider"
    if provider is not None:
        estimated = provider.estimate_price(
            raw.model,
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            cached_input_tokens=raw.cached_input_tokens,
        )
        if estimated is not None:
            return estimated, "estimated"
    elif raw.provider_format == InferenceFormat.OPENROUTER and catalog is not None:
        estimated = catalog.estimate(
            raw.model,
            input_tokens=raw.input_tokens,
            output_tokens=raw.output_tokens,
            cached_input_tokens=raw.cached_input_tokens,
        )
        if estimated is not None:
            return estimated, "estimated"
    return None, "unavailable"


class UsageBuffer:
    """In-memory buffer of un-flushed ``UsageRecord`` entries on an asyncio loop."""

    def __init__(self) -> None:
        self._records: list[UsageRecord] = []

    def add(self, record: UsageRecord) -> None:
        """Append a finalized usage record to the buffer."""
        self._records.append(record)

    def drain(self) -> list[UsageRecord]:
        """Atomically drain and return all buffered usage records."""
        if not self._records:
            return []
        drained = self._records
        self._records = []
        return drained

    def requeue(self, records: Sequence[UsageRecord]) -> None:
        """Restore previously drained records to the front of the buffer after a flush failure."""
        if not records:
            return
        self._records = [*records, *self._records]

    def __bool__(self) -> bool:
        return bool(self._records)

    def __len__(self) -> int:
        return len(self._records)


class PricingCatalog:
    """Cached OpenRouter ``/models`` pricing catalog backed by ``system_state``."""

    def __init__(
        self,
        *,
        ttl_seconds: float | None = None,
        http_client: httpx.AsyncClient | None = None,
    ) -> None:
        if ttl_seconds is None:
            raw_ttl = os.getenv("SEAMUS_OPENROUTER_PRICING_TTL_S", "").strip()
            try:
                ttl_seconds = float(raw_ttl) if raw_ttl else DEFAULT_PRICING_TTL_SECONDS
            except ValueError:
                ttl_seconds = DEFAULT_PRICING_TTL_SECONDS
        self._ttl_seconds = max(0.0, ttl_seconds)
        self._http_client = http_client
        self._models: dict[str, dict[str, str]] = {}
        self._modalities: dict[str, dict[str, list[str]]] = {}
        self._model_ids: list[str] = []
        self._fetched_at: datetime | None = None
        self._locks: WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
            WeakKeyDictionary()
        )

    def _get_loop_lock(self) -> asyncio.Lock:
        loop = asyncio.get_running_loop()
        lock = self._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            self._locks[loop] = lock
        return lock

    def _is_fresh(self, now: datetime) -> bool:
        if self._fetched_at is None or not (self._models or self._model_ids):
            return False
        return (now - self._fetched_at).total_seconds() < self._ttl_seconds

    def list_models(self) -> list[str]:
        """Return known OpenRouter model IDs from the cached catalog."""
        if self._model_ids:
            return list(self._model_ids)
        return sorted(self._models.keys())

    def get_model_pricing_entry(self, model: str) -> Mapping[str, str] | None:
        """Return raw cached pricing strings for ``model``, if available."""
        return self._lookup_pricing(model)

    def get_model_modalities_entry(self, model: str) -> Mapping[str, list[str]] | None:
        """Return raw cached input/output modality lists for ``model``, if available."""
        raw = model.strip()
        if not raw:
            return None
        return self._modalities.get(raw)

    def _hydrate_from_payload(
        self,
        models: Mapping[str, Any],
        fetched_at: datetime,
        *,
        model_ids: list[str] | None = None,
        modalities: Mapping[str, Any] | None = None,
    ) -> None:
        normalized: dict[str, dict[str, str]] = {}
        for model_id, entry in models.items():
            if not isinstance(model_id, str) or not isinstance(entry, Mapping):
                continue
            cleaned: dict[str, str] = {}
            for key in ("prompt", "completion", "input_cache_read"):
                val = entry.get(key)
                if val is not None:
                    cleaned[key] = str(val)
            if cleaned:
                normalized[model_id] = cleaned
        if normalized:
            self._models = normalized
            self._fetched_at = fetched_at
        if isinstance(modalities, Mapping):
            norm_mods: dict[str, dict[str, list[str]]] = {}
            for model_id, mod_entry in modalities.items():
                if not isinstance(model_id, str) or not isinstance(mod_entry, Mapping):
                    continue
                parsed_mod: dict[str, list[str]] = {}
                for dim in ("input", "output"):
                    vals = mod_entry.get(dim)
                    if isinstance(vals, list):
                        parsed_mod[dim] = [str(v) for v in vals if isinstance(v, str)]
                if parsed_mod:
                    norm_mods[model_id] = parsed_mod
            if norm_mods:
                self._modalities = norm_mods
        if model_ids:
            self._model_ids = list(model_ids)
        elif normalized and not self._model_ids:
            self._model_ids = sorted(normalized.keys())

    async def ensure_loaded(
        self,
        *,
        base_url: str = "https://openrouter.ai/api/v1",
        repo: Any | None = None,
    ) -> None:
        """Ensure OpenRouter pricing data is loaded in memory, degrading silently on error."""
        now = datetime.now(UTC)
        if self._is_fresh(now):
            return

        async with self._get_loop_lock():
            now = datetime.now(UTC)
            if self._is_fresh(now):
                return

            if repo is None:
                try:
                    from seamus.persistence.db.repository import SqlPersistenceRepository

                    repo = SqlPersistenceRepository()
                except Exception:
                    repo = None

            if repo is not None:
                try:
                    cached = await repo.get_system_value(PRICING_STATE_KEY)
                    if cached and isinstance(cached.get("models"), Mapping):
                        raw_ts = cached.get("fetched_at")
                        if isinstance(raw_ts, str):
                            parsed_ts = datetime.fromisoformat(raw_ts)
                            if parsed_ts.tzinfo is None:
                                parsed_ts = parsed_ts.replace(tzinfo=UTC)
                            if (now - parsed_ts).total_seconds() < self._ttl_seconds:
                                self._hydrate_from_payload(
                                    cached["models"],
                                    parsed_ts,
                                    modalities=cached.get("modalities"),
                                )
                                if self._models:
                                    return
                except Exception:
                    logger.debug("Failed to read OpenRouter pricing cache from SQL", exc_info=True)

            models_url = f"{base_url.rstrip('/')}/models"
            fetched_models: dict[str, dict[str, str]] = {}
            fetched_modalities: dict[str, dict[str, list[str]]] = {}
            fetched_model_ids: list[str] = []
            try:
                if self._http_client is not None:
                    resp = await self._http_client.get(models_url)
                    resp.raise_for_status()
                    payload = resp.json()
                else:
                    async with httpx.AsyncClient(timeout=5.0) as client:
                        resp = await client.get(models_url)
                        resp.raise_for_status()
                        payload = resp.json()

                data_items = payload.get("data") if isinstance(payload, Mapping) else None
                if isinstance(data_items, list):
                    for item in data_items:
                        if not isinstance(item, Mapping):
                            continue
                        model_id = item.get("id")
                        if not isinstance(model_id, str) or not model_id.strip():
                            continue
                        fetched_model_ids.append(model_id)
                        arch = item.get("architecture")
                        if isinstance(arch, Mapping):
                            mod_entry: dict[str, list[str]] = {}
                            in_mods = arch.get("input_modalities")
                            if isinstance(in_mods, list):
                                mod_entry["input"] = [str(v) for v in in_mods if isinstance(v, str)]
                            out_mods = arch.get("output_modalities")
                            if isinstance(out_mods, list):
                                mod_entry["output"] = [
                                    str(v) for v in out_mods if isinstance(v, str)
                                ]
                            if mod_entry:
                                fetched_modalities[model_id] = mod_entry
                        pricing = item.get("pricing")
                        if not isinstance(pricing, Mapping):
                            continue
                        entry: dict[str, str] = {}
                        for key in ("prompt", "completion", "input_cache_read"):
                            val = pricing.get(key)
                            if val is not None:
                                entry[key] = str(val)
                        if entry:
                            fetched_models[model_id] = entry
            except Exception:
                logger.debug(
                    "Failed to fetch OpenRouter pricing catalog from %s",
                    models_url,
                    exc_info=True,
                )
                return

            if not fetched_models and not fetched_model_ids:
                return

            self._hydrate_from_payload(
                fetched_models,
                now,
                model_ids=fetched_model_ids,
                modalities=fetched_modalities,
            )
            if repo is not None:
                try:
                    async with repo.db.transaction() as conn:
                        await repo.set_system_value(
                            conn,
                            PRICING_STATE_KEY,
                            {
                                "fetched_at": now.isoformat(),
                                "models": fetched_models,
                                "modalities": fetched_modalities,
                            },
                        )
                except Exception:
                    logger.debug(
                        "Failed to persist OpenRouter pricing catalog to SQL",
                        exc_info=True,
                    )

    def _lookup_pricing(self, model: str) -> Mapping[str, str] | None:
        raw = model.strip()
        if not raw:
            return None

        candidates = [raw]
        no_tilde = raw[1:] if raw.startswith("~") else raw
        if no_tilde not in candidates:
            candidates.append(no_tilde)

        for candidate in list(candidates):
            for suffix in _OPENROUTER_VARIANT_SUFFIXES:
                if candidate.endswith(suffix):
                    stripped = candidate[: -len(suffix)]
                    if stripped and stripped not in candidates:
                        candidates.append(stripped)

        for candidate in candidates:
            entry = self._models.get(candidate)
            if entry is not None:
                return entry

        if no_tilde.endswith(":free"):
            return {"prompt": "0", "completion": "0"}
        return None

    def estimate(
        self,
        model: str,
        *,
        input_tokens: int,
        output_tokens: int,
        cached_input_tokens: int = 0,
    ) -> Decimal | None:
        """Estimate USD cost for a model call from catalog pricing, or None if unavailable."""
        entry = self._lookup_pricing(model)
        if entry is None:
            return None

        prompt_rate = _to_decimal_cost(entry.get("prompt"))
        completion_rate = _to_decimal_cost(entry.get("completion"))
        if prompt_rate is None or completion_rate is None:
            return None

        in_toks = max(0, input_tokens)
        out_toks = max(0, output_tokens)
        cached_toks = max(0, cached_input_tokens)
        cache_read_rate = _to_decimal_cost(entry.get("input_cache_read"))

        if cache_read_rate is not None and cached_toks > 0:
            billable_cached = min(cached_toks, in_toks)
            uncached_input = max(0, in_toks - billable_cached)
            cost = (
                Decimal(uncached_input) * prompt_rate
                + Decimal(billable_cached) * cache_read_rate
                + Decimal(out_toks) * completion_rate
            )
        else:
            cost = Decimal(in_toks) * prompt_rate + Decimal(out_toks) * completion_rate

        return cost.quantize(QUANT_8DP)


_GLOBAL_PRICING_CATALOG: PricingCatalog | None = None


def get_pricing_catalog() -> PricingCatalog:
    """Return the process-wide singleton ``PricingCatalog``."""
    global _GLOBAL_PRICING_CATALOG
    if _GLOBAL_PRICING_CATALOG is None:
        _GLOBAL_PRICING_CATALOG = PricingCatalog()
    return _GLOBAL_PRICING_CATALOG


def reset_pricing_catalog(catalog: PricingCatalog | None = None) -> PricingCatalog:
    """Reset the singleton ``PricingCatalog`` (useful in tests)."""
    global _GLOBAL_PRICING_CATALOG
    _GLOBAL_PRICING_CATALOG = catalog if catalog is not None else PricingCatalog()
    return _GLOBAL_PRICING_CATALOG


def _format_usage_line(
    label: str,
    indent: str,
    cost: Decimal,
    input_tokens: int,
    cached_tokens: int,
    output_tokens: int,
) -> str:
    return (
        f"{indent}{label}: ${cost:.4f} / "
        f"input: {input_tokens}t (cached: {cached_tokens}t), output: {output_tokens}t"
    )


def format_session_pr_usage_summary(
    rows: Sequence[Mapping[str, Any]],
    *,
    thread_stages: Mapping[str, str] | None = None,
) -> str:
    """Format session cost, token usage, and models by stage -> role -> model for PRs."""

    # Accumulate stats as [cost, input, cached, output]
    def _empty_bucket() -> list[Any]:
        return [Decimal("0"), 0, 0, 0]

    def _add_to_bucket(bucket: list[Any], row: Mapping[str, Any]) -> None:
        cost = row.get("cost_usd")
        if cost is not None:
            bucket[0] += Decimal(str(cost))
        bucket[1] += int(row.get("input_tokens") or 0)
        bucket[2] += int(row.get("cached_input_tokens") or 0)
        bucket[3] += int(row.get("output_tokens") or 0)

    def _role_label(row: Mapping[str, Any]) -> str:
        role = str(row.get("role") or "agent")
        daemon_kind = row.get("daemon_kind")
        if role == "daemon" and daemon_kind:
            return f"{daemon_kind} daemon"
        return role

    def _stage_label(row: Mapping[str, Any]) -> str:
        mode = row.get("thread_mode")
        phase = row.get("thread_phase")
        if mode and phase:
            return f"{mode}/{phase}"
        if mode:
            return str(mode)
        tid = row.get("thread_id")
        if tid is not None and thread_stages and str(tid) in thread_stages:
            return thread_stages[str(tid)]
        return "session"

    stage_order: list[str] = ["Total"]
    stage_totals: dict[str, list[Any]] = {"Total": _empty_bucket()}
    # stage -> role -> model -> bucket
    hierarchy: dict[str, dict[str, dict[str, list[Any]]]] = {"Total": {}}

    for row in rows:
        role = _role_label(row)
        model = str(row.get("model") or "unknown")
        stage = _stage_label(row)
        if stage not in stage_totals:
            stage_order.append(stage)
            stage_totals[stage] = _empty_bucket()
            hierarchy[stage] = {}

        for target_stage in ("Total", stage):
            _add_to_bucket(stage_totals[target_stage], row)
            role_map = hierarchy[target_stage].setdefault(role, {})
            model_bucket = role_map.setdefault(model, _empty_bucket())
            _add_to_bucket(model_bucket, row)

    lines: list[str] = []
    for stage in stage_order:
        is_total = stage == "Total"
        stage_indent = "" if is_total else "  * "
        role_indent = "  - " if is_total else "    - "
        model_indent = "    > " if is_total else "      > "

        sc, si, sca, so = stage_totals[stage]
        lines.append(_format_usage_line(stage, stage_indent, sc, si, sca, so))

        # Order 'agent' first, then remaining roles in order of first appearance
        roles = list(hierarchy[stage].keys())
        ordered_roles = (["agent"] if "agent" in roles else []) + [r for r in roles if r != "agent"]
        for role in ordered_roles:
            model_map = hierarchy[stage][role]
            rc = sum((b[0] for b in model_map.values()), Decimal("0"))
            ri = sum(int(b[1]) for b in model_map.values())
            rca = sum(int(b[2]) for b in model_map.values())
            ro = sum(int(b[3]) for b in model_map.values())
            lines.append(_format_usage_line(role, role_indent, rc, ri, rca, ro))
            for model, mb in model_map.items():
                lines.append(_format_usage_line(model, model_indent, mb[0], mb[1], mb[2], mb[3]))

    code_block = "```text\n" + "\n".join(lines) + "\n```"
    return f"<details><summary>Costs</summary><p>\n\n{code_block}\n\n</p></details>"
