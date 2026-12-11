export const COMPOSER_DRAFT_STORAGE_PREFIX = "seamus.draft.";

// Drafts expire after 72h without a text edit. The exact window is
// deliberately arbitrary: long enough to survive a browser restart or a
// weekend, short enough that abandoned drafts do not accumulate forever.
export const COMPOSER_DRAFT_TTL_MS = 72 * 60 * 60 * 1000;

const PRUNE_INTERVAL_MS = 60 * 60 * 1000;
let lastPruneAt = 0;

export interface ComposerDraftScope {
  sessionId: string | null;
  threadId: string | null;
  threadIsOpen: boolean;
  isSessionView: boolean;
}

/**
 * Drafts live in one space per session and one per closed thread. The session
 * view and the session's open thread share a space because the tree resolver
 * falls back to the last (possibly closed) thread when rendering a session.
 */
export function composerDraftKey(scope: ComposerDraftScope): string | null {
  const { sessionId, threadId, threadIsOpen, isSessionView } = scope;
  if (!sessionId) return null;
  if (isSessionView || !threadId || threadIsOpen) {
    return `${COMPOSER_DRAFT_STORAGE_PREFIX}session:${sessionId}`;
  }
  return `${COMPOSER_DRAFT_STORAGE_PREFIX}thread:${threadId}`;
}

interface ComposerDraftRecord {
  text: string;
  expiresAt: number;
}

function draftStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.localStorage) return null;
    return window.localStorage;
  } catch {
    // Accessing localStorage can throw when storage is blocked entirely
    return null;
  }
}

function parseDraftRecord(raw: string | null): ComposerDraftRecord | null {
  if (raw === null) return null;
  try {
    const parsed: unknown = JSON.parse(raw);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) return null;
    const record = parsed as Record<string, unknown>;
    if (typeof record.text !== "string") return null;
    if (typeof record.expiresAt !== "number" || !Number.isFinite(record.expiresAt)) return null;
    return { text: record.text, expiresAt: record.expiresAt };
  } catch {
    // Legacy raw-string drafts and unreadable values count as absent
    return null;
  }
}

export function readComposerDraft(key: string | null, now: number = Date.now()): string {
  if (!key) return "";
  const storage = draftStorage();
  if (!storage) return "";
  try {
    const record = parseDraftRecord(storage.getItem(key));
    if (!record || record.expiresAt <= now) return "";
    return record.text;
  } catch {
    return "";
  }
}

export function writeComposerDraft(
  key: string | null,
  text: string,
  now: number = Date.now()
): void {
  if (!key) return;
  const storage = draftStorage();
  if (!storage) return;
  try {
    if (text === "") {
      storage.removeItem(key);
      return;
    }
    const current = parseDraftRecord(storage.getItem(key));
    // Unchanged text keeps the original expiry: restoring or merely viewing a
    // draft must not extend its lifetime. Only an actual edit refreshes it.
    if (current && current.expiresAt > now && current.text === text) return;
    const record: ComposerDraftRecord = { text, expiresAt: now + COMPOSER_DRAFT_TTL_MS };
    storage.setItem(key, JSON.stringify(record));
  } catch {
    // Ignore storage quota or disabled storage errors
    return;
  }
  maybePrune(now);
}

function maybePrune(now: number): void {
  if (now - lastPruneAt < PRUNE_INTERVAL_MS) return;
  lastPruneAt = now;
  pruneExpiredDrafts(now);
}

/**
 * Removes every expired, corrupt, or legacy `seamus.draft.*` entry. Names are
 * collected before deletion because removing shifts the storage indices.
 */
export function pruneExpiredDrafts(now: number = Date.now()): number {
  const storage = draftStorage();
  if (!storage) return 0;
  try {
    const candidates: string[] = [];
    for (let index = 0; index < storage.length; index += 1) {
      const name = storage.key(index);
      if (name !== null && name.startsWith(COMPOSER_DRAFT_STORAGE_PREFIX)) {
        candidates.push(name);
      }
    }
    let removed = 0;
    for (const name of candidates) {
      const record = parseDraftRecord(storage.getItem(name));
      if (record && record.expiresAt > now) continue;
      try {
        storage.removeItem(name);
        removed += 1;
      } catch {
        // Another tab may have removed the entry concurrently
      }
    }
    return removed;
  } catch {
    return 0;
  }
}
