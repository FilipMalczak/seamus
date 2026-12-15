export type ExpansionMap = Record<string, boolean>;

export const TREE_EXPANDED_AGENTS_KEY = "seamus.tree.expandedAgents";
export const TREE_EXPANDED_SESSIONS_KEY = "seamus.tree.expandedSessions";
export const TREE_EXPANDED_STATUS_GROUPS_KEY = "seamus.tree.expandedStatusGroups";

/** Status groups repeat under every agent, so the persisted id is agent-scoped. */
export function statusGroupExpansionId(agentId: string, group: string): string {
  return `${agentId}:${group}`;
}

function expansionStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.localStorage) return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readExpansionMap(key: string): ExpansionMap {
  const storage = expansionStorage();
  if (!storage) return {};
  try {
    const raw = storage.getItem(key);
    if (!raw) return {};
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return {};
    const entries = parsed as Record<string, unknown>;
    const next: ExpansionMap = {};
    for (const id of Object.keys(entries)) {
      const value = entries[id];
      if (typeof value === "boolean") next[id] = value;
    }
    return next;
  } catch {
    // Unreadable or corrupt stored state falls back to all-expanded defaults
    return {};
  }
}

export function writeExpansionMap(key: string, map: ExpansionMap): void {
  const storage = expansionStorage();
  if (!storage) return;
  try {
    storage.setItem(key, JSON.stringify(map));
  } catch {
    // Ignore storage quota or disabled storage errors
  }
}

/**
 * Absent ids are visually expanded, so the first toggle collapses them.
 * Returning a new map keeps the updater pure for StrictMode double-invocation.
 */
export function toggleExpansion(
  map: ExpansionMap,
  id: string,
  defaultExpanded = true
): ExpansionMap {
  return { ...map, [id]: !(map[id] ?? defaultExpanded) };
}
