export type StatusGroup = "IDLE" | "WORKING" | "FINISHED" | "ERROR";

export interface SidebarPreferences {
  groupSessionsByStatus: boolean;
  hiddenStatusGroups: StatusGroup[];
}

export const SIDEBAR_GROUP_BY_STATUS_KEY = "seamus.sidebar.groupSessionsByStatus";
export const SIDEBAR_HIDDEN_STATUS_GROUPS_KEY = "seamus.sidebar.hiddenStatusGroups";

const STATUS_GROUPS: readonly StatusGroup[] = ["IDLE", "WORKING", "FINISHED", "ERROR"];

function preferenceStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.localStorage) return null;
    return window.localStorage;
  } catch {
    return null;
  }
}

export function readSidebarPreferences(): SidebarPreferences {
  const preferences: SidebarPreferences = {
    groupSessionsByStatus: false,
    hiddenStatusGroups: [],
  };
  const storage = preferenceStorage();
  if (!storage) return preferences;

  try {
    const grouping = storage.getItem(SIDEBAR_GROUP_BY_STATUS_KEY);
    if (grouping !== null) {
      const parsed: unknown = JSON.parse(grouping);
      if (typeof parsed === "boolean") preferences.groupSessionsByStatus = parsed;
    }
  } catch {
    // Invalid or inaccessible browser storage retains the default preference.
  }

  try {
    const hiddenGroups = storage.getItem(SIDEBAR_HIDDEN_STATUS_GROUPS_KEY);
    if (hiddenGroups !== null) {
      const parsed: unknown = JSON.parse(hiddenGroups);
      if (
        Array.isArray(parsed) &&
        parsed.every(
          (group): group is StatusGroup =>
            typeof group === "string" && STATUS_GROUPS.includes(group as StatusGroup)
        )
      ) {
        preferences.hiddenStatusGroups = parsed;
      }
    }
  } catch {
    // Invalid or inaccessible browser storage retains the default preference.
  }

  return preferences;
}

export function writeGroupSessionsByStatus(value: boolean): void {
  const storage = preferenceStorage();
  if (!storage) return;
  try {
    storage.setItem(SIDEBAR_GROUP_BY_STATUS_KEY, JSON.stringify(value));
  } catch {
    // Ignore storage quota or disabled storage errors.
  }
}

export function writeHiddenStatusGroups(groups: Iterable<StatusGroup>): void {
  const storage = preferenceStorage();
  if (!storage) return;
  try {
    storage.setItem(SIDEBAR_HIDDEN_STATUS_GROUPS_KEY, JSON.stringify([...groups]));
  } catch {
    // Ignore storage quota or disabled storage errors.
  }
}
