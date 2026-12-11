# 0107: Per-Entity Composer Drafts & Persisted Navigation-Tree Expansion

## Context

Two user-local UI state defects made the web UI lose work on navigation and refresh:

1. **The composer draft was global.** `ChatArea` owned a single `inputText` state and was mounted once
   (`App.tsx`) without a `key`. Text typed for session A was still in the composer after navigating to
   session B, and returning to A showed B's text. Users steering long autonomous runs lost prompts when
   hopping between sessions and threads.
2. **The navigation tree forgot its shape.** `Sidebar` kept `expandedAgents` / `expandedSessions` in plain
   `useState` maps, so every reload re-expanded collapsed agents and sessions.

Both are *browser-local layout/draft state*, not session data: nothing about them belongs in the API, the
checkpoint store, or a session's Git repository.

## Decision

1. **Two pure helper modules, side effects at the edges.**
   `ui/src/utils/composerDraft.ts` owns draft-key derivation and guarded `sessionStorage` access;
   `ui/src/utils/treeExpansion.ts` owns validated `localStorage` maps and the pure toggle. The components
   stay thin and the rules are unit-testable without a DOM. No generic storage abstraction is introduced;
   `App.tsx`'s existing `readBooleanStorage` / `writeBooleanStorage` are untouched.

2. **Draft space scoping.** A draft belongs to a *draft space*:
   `isSessionView || !threadId || threadIsOpen` → `seamus.draft.session:<sessionId>`, otherwise
   `seamus.draft.thread:<threadId>`. The session view must share the open thread's space because the tree
   resolver falls back to the session's last thread — which may be closed — when rendering a session view.
   Keying purely off `thread.is_open` would give such a session view a historical thread's space.

3. **Swap the draft in render, not by remounting.** `ChatArea` keeps its single mount (a `key` would
   discard scroll position and live stream state) and uses React's "adjust state when a prop changes"
   pattern guarded by a ref. The outgoing draft is already persisted by the previous commit's effect, which
   runs on every keystroke, so the swap never needs to write before reading.

4. **One write path.** Every existing `setInputText` call site remains the only mutation, and a single
   effect keyed on `[draftKey, inputText]` mirrors state into storage. Consequences follow for free:
   sending clears the field and therefore removes the stored entry; a failed send restores the text in
   `handleSend`'s catch block, which writes the draft back.

5. **Storage placement and failure mode.** Drafts use `sessionStorage` (browser-tab lifetime, never sent to
   the backend); expansion maps use `localStorage` (a layout preference that should survive browser
   restarts). Empty drafts `removeItem` rather than storing `""`. Every access is guarded so blocked or
   quota-limited storage degrades silently to the previous behaviour. Corrupt or non-boolean expansion
   entries are discarded, and ids absent from the map render expanded.

6. **Persistence runs in effects, never in updaters.** `StrictMode` is enabled, so updaters are
   double-invoked; keeping writes in `useEffect` and keeping the toggle pure keeps storage writes
   idempotent.

## Consequences

- Leaving a session/thread/agent clears the composer; returning restores exactly what was typed; drafts
  survive reloads within the tab and never leave the browser.
- Collapsed agents and sessions stay collapsed across reloads and browser restarts; new entities still
  default to expanded.
- Restored drafts re-plan the composer height because `useAutoGrowTextarea` re-plans on `value`, so
  [INV-072](../knowledge/invariants.md#inv-072-composer-height-plan-bounds-and-graceful-degradation) holds.
- With storage blocked (private modes, restricted embeds), the UI behaves exactly as before without errors.

## Deferred Scope

- **Pruning stale keys.** Draft keys for deleted sessions/threads and expansion entries for deleted agents
  and sessions are never garbage-collected. `sessionStorage` drafts die with the tab, but `localStorage`
  expansion maps grow monotonically. Recorded under `## Deferred` in
  [../knowledge/backlog.md](../knowledge/backlog.md); revisit alongside a storage-budget or
  navigation-tree cleanup pass.
- **Cross-tab synchronization.** Neither store is observed for `storage` events, so two tabs showing the
  same session do not share a live draft.
