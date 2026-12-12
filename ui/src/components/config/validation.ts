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

  return null;
}

