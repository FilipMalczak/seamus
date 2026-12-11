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
   `ui/src/utils/composerDraft.ts` owns draft-key derivation plus guarded `localStorage` access, the 72h
   TTL envelope, and pruning; `ui/src/utils/treeExpansion.ts` owns validated `localStorage` maps and the
   pure toggle. The components stay thin and the rules are unit-testable without a DOM. No generic storage
   abstraction is introduced; `App.tsx`'s existing `readBooleanStorage` / `writeBooleanStorage` are
   untouched.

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

5. **Storage placement and failure mode.** Both drafts and expansion maps use `localStorage`, so they
   survive page reloads and browser restarts, and neither ever leaves the browser. A draft is stored as a
   JSON envelope `{ "text": string, "expiresAt": epochMillis }` with a 72h TTL
   (`COMPOSER_DRAFT_TTL_MS`); the exact window is deliberately arbitrary — long enough to survive a weekend,
   short enough that abandoned drafts do not accumulate forever. `expiresAt` is refreshed **only when the
   text changes**: `writeComposerDraft` is a no-op when the stored, unexpired record already holds the same
   text, which is what keeps restore, remount, navigation, reload, and cross-tab adoption from extending a
   draft's life. Empty drafts `removeItem` rather than storing `""`. Expired, corrupt, or legacy raw-string
   values read as absent (there is no migration; the earlier raw-string revision was never merged). Every
   access is guarded so blocked or quota-limited storage degrades silently to the previous behaviour.
   Corrupt or non-boolean expansion entries are discarded, and ids absent from the map render expanded.

6. **Proactive pruning without timers.** Expired drafts are swept by `pruneExpiredDrafts`, which collects
   matching `seamus.draft.*` key names before deleting (removal shifts storage indices). Sweeps run once at
   the single `ChatArea` mount and, piggy-backed on writes, at most once per hour. No `setInterval` /
   `setTimeout` is used: many UI tests never unmount, and a lingering timer would keep the process alive.

7. **Cross-tab sync is last-write-wins.** `ChatArea` subscribes to `storage` events for its active
   `draftKey` and adopts the new text via `readComposerDraft`; `key === null` (a remote `clear()`) empties
   the composer. Storage events never fire in the originating tab, and adoption makes the mirror write a
   no-op, so there is no echo loop and no TTL extension.

8. **Persistence runs in effects, never in updaters.** `StrictMode` is enabled, so updaters are
   double-invoked; keeping writes in `useEffect` and keeping the toggle pure keeps storage writes
   idempotent. The render-phase draft swap and lazy `useState` initializer stay read-only, so nothing
   mutates storage during render.

## Consequences

- Leaving a session/thread/agent clears the composer; returning restores exactly what was typed. Drafts
  survive reloads and browser restarts, expire 72h after the last edit, and never leave the browser.
- Two tabs showing the same draft space share edits live, last write wins.
- Collapsed agents and sessions stay collapsed across reloads and browser restarts; new entities still
  default to expanded.
- Restored drafts re-plan the composer height because `useAutoGrowTextarea` re-plans on `value`, so
  [INV-072](../knowledge/invariants.md#inv-072-composer-height-plan-bounds-and-graceful-degradation) holds.
- With storage blocked (private modes, restricted embeds), the UI behaves exactly as before without errors.

## Deferred Scope

- **Unpruned expansion maps.** Only drafts are TTL-bounded and swept; expansion entries for deleted agents
  and sessions still grow monotonically, as do drafts of deleted entities until their 72h TTL lapses.
  Recorded under `## Deferred` in [../knowledge/backlog.md](../knowledge/backlog.md); revisit alongside a
  storage-budget or navigation-tree cleanup pass.
