import type { UsageBreakdownInfo, UsageTotalsInfo } from "../api/types";

export interface UsageFilterOptions {
  includeDaemons: boolean;
  includeEstimates: boolean;
}

export type CostProvenance = "provider" | "estimated" | "mixed" | "unavailable";

export interface FilteredScopeTotals {
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  total_tokens: number;
  cost_usd: number | null;
  call_count: number;
  provenance: CostProvenance;
}

export interface FilteredModelRow {
  model: string;
  role: string;
  input_tokens: number;
  output_tokens: number;
  cached_input_tokens: number;
  reasoning_tokens: number;
  cost_usd: number | null;
  call_count: number;
  provenance: CostProvenance;
}

export function formatCost(value: number | null | undefined): string {
  if (value === null || value === undefined || !Number.isFinite(value)) {
    return "—";
  }
  if (value === 0) {
    return "$0.00";
  }
  if (value > 0 && value < 0.0001) {
    return "< $0.0001";
  }
  return `$${value.toFixed(4)}`;
}

export function formatTokens(count: number | null | undefined): string {
  if (count === null || count === undefined || !Number.isFinite(count)) {
    return "0";
  }
  return new Intl.NumberFormat("en-US").format(Math.trunc(count));
}

function resolveProvenance(sources: Iterable<string>): CostProvenance {
  const unique = new Set<string>();
  for (const s of sources) {
    if (s === "provider" || s === "estimated") {
      unique.add(s);
    }
  }
  if (unique.size === 0) return "unavailable";
  if (unique.size > 1) return "mixed";
  return unique.has("provider") ? "provider" : "estimated";
}

export function computeFilteredScopeTotals(
  scope: UsageTotalsInfo | null | undefined,
  opts: UsageFilterOptions
): FilteredScopeTotals {
  if (!scope) {
    return {
      input_tokens: 0,
      output_tokens: 0,
      cached_input_tokens: 0,
      reasoning_tokens: 0,
      total_tokens: 0,
      cost_usd: null,
      call_count: 0,
      provenance: "unavailable",
    };
  }

  const buckets = scope.buckets && scope.buckets.length > 0 ? scope.buckets : [];
  if (buckets.length === 0) {
    return {
      input_tokens: scope.input_tokens,
      output_tokens: scope.output_tokens,
      cached_input_tokens: scope.cached_input_tokens,
      reasoning_tokens: scope.reasoning_tokens,
      total_tokens: scope.total_tokens,
      cost_usd: scope.cost_usd,
      call_count: scope.call_count,
      provenance: resolveProvenance(scope.cost_sources || []),
    };
  }

  let input_tokens = 0;
  let output_tokens = 0;
  let cached_input_tokens = 0;
  let reasoning_tokens = 0;
  let call_count = 0;
  let costSum = 0;
  let hasCost = false;
  const sources: string[] = [];

  for (const b of buckets) {
    if (!opts.includeDaemons && b.role === "daemon") continue;
    input_tokens += b.input_tokens;
    output_tokens += b.output_tokens;
    cached_input_tokens += b.cached_input_tokens;
    reasoning_tokens += b.reasoning_tokens;
    call_count += b.call_count;

    const includeCost = opts.includeEstimates || b.cost_source !== "estimated";
    if (includeCost && b.cost_usd !== null && b.cost_usd !== undefined) {
      costSum += b.cost_usd;
      hasCost = true;
      sources.push(b.cost_source);
    }
  }

  return {
    input_tokens,
    output_tokens,
    cached_input_tokens,
    reasoning_tokens,
    total_tokens: input_tokens + output_tokens,
    cost_usd: hasCost ? Number(costSum.toFixed(8)) : null,
    call_count,
    provenance: resolveProvenance(sources),
  };
}

export function computeFilteredByModel(
  rows: UsageBreakdownInfo[] | null | undefined,
  opts: UsageFilterOptions
): FilteredModelRow[] {
  if (!rows || rows.length === 0) return [];
  const grouped = new Map<
    string,
    {
      model: string;
      role: string;
      input_tokens: number;
      output_tokens: number;
      cached_input_tokens: number;
      reasoning_tokens: number;
      costSum: number;
      hasCost: boolean;
      call_count: number;
      sources: string[];
    }
  >();

  for (const r of rows) {
    if (!opts.includeDaemons && r.role === "daemon") continue;
    const key = `${r.model}\0${r.role}`;
    let acc = grouped.get(key);
    if (!acc) {
      acc = {
        model: r.model,
        role: r.role,
        input_tokens: 0,
        output_tokens: 0,
        cached_input_tokens: 0,
        reasoning_tokens: 0,
        costSum: 0,
        hasCost: false,
        call_count: 0,
        sources: [],
      };
      grouped.set(key, acc);
    }
    acc.input_tokens += r.input_tokens;
    acc.output_tokens += r.output_tokens;
    acc.cached_input_tokens += r.cached_input_tokens;
    acc.reasoning_tokens += r.reasoning_tokens;
    acc.call_count += r.call_count;

    const includeCost = opts.includeEstimates || r.cost_source !== "estimated";
    if (includeCost && r.cost_usd !== null && r.cost_usd !== undefined) {
      acc.costSum += r.cost_usd;
      acc.hasCost = true;
      acc.sources.push(r.cost_source);
    }
  }

  return Array.from(grouped.values()).map((acc) => ({
    model: acc.model,
    role: acc.role,
    input_tokens: acc.input_tokens,
    output_tokens: acc.output_tokens,
    cached_input_tokens: acc.cached_input_tokens,
    reasoning_tokens: acc.reasoning_tokens,
    cost_usd: acc.hasCost ? Number(acc.costSum.toFixed(8)) : null,
    call_count: acc.call_count,
    provenance: resolveProvenance(acc.sources),
  }));
}

