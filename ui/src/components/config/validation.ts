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
    cfg.daemons?.naming?.enabled &&
    (!cfg.daemons?.naming?.model || !String(cfg.daemons.naming.model).trim())
  ) {
    return "Naming daemon model must be specified when naming daemon is enabled.";
  }

  if (
    cfg.daemons?.autocontinue?.enabled &&
    (!cfg.daemons?.autocontinue?.model || !String(cfg.daemons.autocontinue.model).trim())
  ) {
    return "Autocontinue daemon model must be specified when autocontinue daemon is enabled.";
  }

  return null;
}

