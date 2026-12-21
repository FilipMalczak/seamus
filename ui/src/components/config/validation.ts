export function validateConfigDraft(parsed: unknown): string | null {
  if (!parsed || typeof parsed !== "object") {
    return "Configuration must be a valid JSON object.";
  }

  const cfg = parsed as Record<string, any>;

  if (
    "todo_implementation" in cfg &&
    cfg.todo_implementation !== null &&
    !["none", "deepagents", "seamus"].includes(cfg.todo_implementation)
  ) {
    return `Invalid todo_implementation '${cfg.todo_implementation}'. Allowed values: 'none', 'deepagents', 'seamus'.`;
  }

  if (
    "skills_implementation" in cfg &&
    cfg.skills_implementation !== null &&
    !["none", "deepagents", "seamus"].includes(cfg.skills_implementation)
  ) {
    return `Invalid skills_implementation '${cfg.skills_implementation}'. Allowed values: 'none', 'deepagents', 'seamus'.`;
  }

  if (
    "web_search" in cfg &&
    cfg.web_search !== null &&
    !["none", "duckduckgo"].includes(cfg.web_search)
  ) {
    return `Invalid web_search '${cfg.web_search}'. Allowed values: 'none', 'duckduckgo'.`;
  }

  if (
    "artifacts_implementation" in cfg &&
    cfg.artifacts_implementation !== null &&
    !["none", "seamus"].includes(cfg.artifacts_implementation)
  ) {
    return `Invalid artifacts_implementation '${cfg.artifacts_implementation}'. Allowed values: 'none', 'seamus'.`;
  }

  if (
    "subagents" in cfg &&
    cfg.subagents !== null &&
    !["none", "deepagents"].includes(cfg.subagents)
  ) {
    return `Invalid subagents '${cfg.subagents}'. Allowed values: 'none', 'deepagents'.`;
  }

  if (
    cfg.daemons?.naming?.enabled &&
    (!cfg.daemons?.naming?.model || !String(cfg.daemons.naming.model).trim())
  ) {
    return "Naming daemon model must be specified when naming daemon is enabled.";
  }

  if (
    cfg.daemons?.pr_description?.enabled &&
    (!cfg.daemons?.pr_description?.model || !String(cfg.daemons.pr_description.model).trim())
  ) {
    return "PR description daemon model must be specified when PR description daemon is enabled.";
  }

  if (
    cfg.health?.judge?.enabled &&
    (!cfg.health?.judge?.model || !String(cfg.health.judge.model).trim())
  ) {
    return "Health judge model must be specified when the LLM health judge is enabled.";
  }

  if (
    cfg.plan_execute_supervision?.enabled &&
    (!cfg.plan_execute_supervision?.model || !String(cfg.plan_execute_supervision.model).trim())
  ) {
    return "Plan execute supervision model must be specified when execute supervision is enabled.";
  }

  if (
    cfg.plan_execute_supervision?.interval !== undefined &&
    cfg.plan_execute_supervision?.interval !== null &&
    typeof cfg.plan_execute_supervision.interval === "number" &&
    cfg.plan_execute_supervision.interval < 1
  ) {
    return "plan_execute_supervision.interval must be at least 1.";
  }

  if (
    cfg.chat_supervision?.enabled &&
    (!cfg.chat_supervision?.model || !String(cfg.chat_supervision.model).trim())
  ) {
    return "Chat supervision model must be specified when chat supervision is enabled.";
  }

  for (const key of ["interval", "prep_interval"] as const) {
    const value = cfg.chat_supervision?.[key];
    if (value !== undefined && value !== null && typeof value === "number" && value < 1) {
      return `chat_supervision.${key} must be at least 1.`;
    }
  }

  if (
    cfg.chat_supervision?.max_adjustment_pct !== undefined &&
    cfg.chat_supervision?.max_adjustment_pct !== null &&
    typeof cfg.chat_supervision.max_adjustment_pct === "number" &&
    (cfg.chat_supervision.max_adjustment_pct < 0 || cfg.chat_supervision.max_adjustment_pct > 50)
  ) {
    return "chat_supervision.max_adjustment_pct must be between 0 and 50.";
  }

  if (cfg.health && typeof cfg.health === "object") {
    if (
      "mode" in cfg.health &&
      cfg.health.mode !== null &&
      !["active", "observe", "off"].includes(cfg.health.mode)
    ) {
      return `Invalid health.mode '${cfg.health.mode}'. Allowed values: 'active', 'observe', 'off'.`;
    }
    const min2Keys = [
      "identical_call_threshold",
      "identical_call_window",
      "identical_output_threshold",
      "tool_error_cluster_threshold",
      "tool_error_cluster_window",
      "same_mistake_threshold",
      "workspace_stagnation_turns",
    ];
    for (const key of min2Keys) {
      if (key in cfg.health && typeof cfg.health[key] === "number" && cfg.health[key] < 2) {
        return `health.${key} must be at least 2.`;
      }
    }
    if (
      "max_interventions_per_attempt" in cfg.health &&
      typeof cfg.health.max_interventions_per_attempt === "number" &&
      cfg.health.max_interventions_per_attempt < 1
    ) {
      return "health.max_interventions_per_attempt must be at least 1.";
    }
    if (
      "backoff_base_seconds" in cfg.health &&
      typeof cfg.health.backoff_base_seconds === "number" &&
      (cfg.health.backoff_base_seconds < 0 || cfg.health.backoff_base_seconds > 30)
    ) {
      return "health.backoff_base_seconds must be between 0 and 30.";
    }
  }

  if (cfg.budget && typeof cfg.budget === "object") {
    const budgetError = validateBudget(cfg.budget);
    if (budgetError) return budgetError;
  }

  return null;
}


function validateBudget(budget: Record<string, any>): string | null {
  if (
    "on_exhausted" in budget &&
    budget.on_exhausted !== null &&
    !["pause", "grace_then_pause", "autoresume"].includes(budget.on_exhausted)
  ) {
    return `Invalid budget.on_exhausted '${budget.on_exhausted}'. Allowed values: 'pause', 'grace_then_pause', 'autoresume'.`;
  }

  if (
    "when_over_budget" in budget &&
    budget.when_over_budget !== null &&
    !["nothing", "complain", "reset"].includes(budget.when_over_budget)
  ) {
    return `Invalid budget.when_over_budget '${budget.when_over_budget}'. Allowed values: 'nothing', 'complain', 'reset'.`;
  }

  for (const key of ["grace_inferences", "complaint_interval_inferences"] as const) {
    const value = budget[key];
    if (value !== undefined && value !== null && typeof value === "number" && value < 1) {
      return `budget.${key} must be at least 1.`;
    }
  }

  if (budget.rules === undefined || budget.rules === null) {
    return null;
  }
  if (!Array.isArray(budget.rules)) {
    return "budget.rules must be a list of budget rules.";
  }

  const seenIds = new Set<string>();
  for (const [index, rule] of budget.rules.entries()) {
    if (!rule || typeof rule !== "object") {
      return `budget.rules[${index}] must be an object.`;
    }
    const label = `budget.rules[${index}]`;
    const id = rule.id;
    if (typeof id === "string" && id.trim()) {
      if (id.includes("${")) {
        return `${label}.id must not contain template expressions.`;
      }
      if (seenIds.has(id)) {
        return `${label}.id '${id}' is duplicated.`;
      }
      seenIds.add(id);
    }
    if (!["agent", "session", "thread", "attempt", "mode"].includes(rule.scope)) {
      return `${label}.scope '${rule.scope}' is invalid. Allowed values: 'agent', 'session', 'thread', 'attempt', 'mode'.`;
    }
    if (rule.scope === "mode" && (!rule.mode || !String(rule.mode).trim())) {
      return `${label}.mode is required for mode-scoped rules.`;
    }
    if (rule.scope !== "mode" && rule.mode !== undefined && rule.mode !== null) {
      return `${label}.mode is only valid when scope is 'mode'.`;
    }
    if (
      rule.token_kind !== undefined &&
      rule.token_kind !== null &&
      !["input", "output", "cached_input", "reasoning", "total"].includes(rule.token_kind)
    ) {
      return `${label}.token_kind '${rule.token_kind}' is invalid. Allowed values: 'input', 'output', 'cached_input', 'reasoning', 'total'.`;
    }
    const usd = rule.usd_limit;
    const tokens = rule.token_limit;
    const hasUsd = usd !== undefined && usd !== null && usd !== "";
    const hasTokens = tokens !== undefined && tokens !== null && tokens !== "";
    if (hasUsd === hasTokens) {
      return `${label} must specify exactly one of usd_limit or token_limit.`;
    }
    if (hasUsd && (Number(usd) <= 0 || Number.isNaN(Number(usd)))) {
      return `${label}.usd_limit must be greater than 0.`;
    }
    if (hasTokens) {
      if (!Number.isInteger(Number(tokens)) || Number(tokens) <= 0) {
        return `${label}.token_limit must be a positive whole number of tokens.`;
      }
      if (!rule.token_kind) {
        return `${label}.token_kind is required when token_limit is set.`;
      }
    }
    if (!hasTokens && rule.token_kind !== undefined && rule.token_kind !== null) {
      return `${label}.token_kind is only valid together with token_limit.`;
    }
    if (rule.thresholds !== undefined && rule.thresholds !== null) {
      if (!Array.isArray(rule.thresholds)) {
        return `${label}.thresholds must be a list of fractions.`;
      }
      if (rule.thresholds.length === 0) {
        return `${label}.thresholds must contain at least one fraction.`;
      }
      let previous = 0;
      for (const threshold of rule.thresholds) {
        if (typeof threshold !== "number" || threshold <= 0 || threshold >= 1) {
          return `${label}.thresholds entries must be strictly between 0 and 1.`;
        }
        if (threshold <= previous) {
          return `${label}.thresholds entries must be strictly increasing.`;
        }
        previous = threshold;
      }
    }
  }

  return null;
}

