export const COMPOSER_DRAFT_STORAGE_PREFIX = "seamus.draft.";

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

function draftStorage(): Storage | null {
  try {
    if (typeof window === "undefined" || !window.sessionStorage) return null;
    return window.sessionStorage;
  } catch {
    // Accessing sessionStorage can throw when storage is blocked entirely
    return null;
  }
}

export function readComposerDraft(key: string | null): string {
  if (!key) return "";
  const storage = draftStorage();
  if (!storage) return "";
  try {
    return storage.getItem(key) ?? "";
  } catch {
    return "";
  }
}

export function writeComposerDraft(key: string | null, text: string): void {
  if (!key) return;
  const storage = draftStorage();
  if (!storage) return;
  try {
    if (text === "") {
      storage.removeItem(key);
    } else {
      storage.setItem(key, text);
    }
  } catch {
    // Ignore storage quota or disabled storage errors
  }
}
