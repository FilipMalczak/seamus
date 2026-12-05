> Supersedes in part [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md).

# 0092: Dynamic Attempt Thread Resolution & Per-Thread Attempt Badges


## Context


[0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md) introduced `Attempt` execution epochs where each forked `Attempt` owns **only** its forked replacement thread (`HarnessStore._apply_attempt_fork()` in `src/seamus/harness/store.py` stores `threads={new_thread.id: new_thread}`), while `Session.threads` delegates to `head_attempt.threads`. In multi-phase sessions (plan/discuss → plan/make → plan/execute), retrying inside a non-first thread made every earlier completed phase thread disappear from:

- the navigation tree (`GET /api/v-alpha/tree`) and session detail (`GET .../session/{id}`), which serialized `sorted(session.threads.values())` — the head attempt's own threads only;
- the unified chat feed `build_attempt_chat_messages` and the SSE replay `stream_session_events`;
- thread overlap seeding (`_seed_thread_overlap`), naming daemons (`naming.py`), thread-slug uniqueness (`_ensure_thread_slug_unique`), and `_locate_branch_target` when an explicit `attempt` was passed.

Since phase threads are pure `Thread` entities (not mode-switch closures inside one attempt), each attempt fork literally dropped all ancestor phase threads from the visible feed, breaking the multi-phase plan workflow for any session with a retry.

Additionally, sidebar sessions showed an aggregate `N att` badge but individual thread rows carried no attempt information, and `App.tsx`'s retry handler discarded the returned `AttemptDetail`, leaving the UI pinned to the superseded thread ID after a retry.


## Decision


1. **Dynamic resolved-thread-timeline resolution (no SQL change)**: `src/seamus/domain/entities.py` gains pure lineage resolution over the in-memory `Attempt`/`Thread` DAG:
   - `resolve_thread_root_id_from_map(threads_by_id, thread_id, attempts_by_id=None)`: iterative parent-walk root resolution. When `attempts_by_id` is provided, a pre-0088 materialized fork head (copied threads with no `parent_thread_id`) remaps to its `AttemptProvenance.parent_thread_id`, following chains recursively — healing already-persisted sessions automatically.
   - `resolve_attempt_threads_from_map(attempts_by_id, attempt)`: walks the `parent_attempt_id` chain to the root, reverses to chronological order, and accumulates the visible timeline: the root attempt's own threads, then for each forked attempt the accumulated timeline is cut at the fork point (`provenance.parent_thread_id`, else the attempt's own first thread's `parent_thread_id` for post-0088 zero-copy forks without provenance), located by **plain** parent-walk root (provenance remap excluded) so depth-1 path compression in zero-copy forks (`store.py` may point a fork-of-fork's `parent_thread_id` at a grandparent thread) still matches. Strictly-preceding threads are kept, the fork thread itself and the superseded tail are dropped, and the attempt's own threads extend the timeline. Unresolvable forks fall back to keeping the parent timeline intact (fork-at-end).
   - `Session` methods: `resolve_attempt_threads(attempt=None)` (head attempt by default), `resolve_thread_root_id(thread_id)`, and `thread_attempt_counts()` (per phase root, one increment per attempt owning a thread mapping to that root, deduped per attempt).
   - `Session.total_exchange_count` now sums `exchange_count` across the resolved timeline (zero-copy fork threads count only their own exchanges; inherited prefixes are counted by the ancestor phase threads that remain visible).

2. **Resolved view across consumers**:
   - `ThreadResponse.attempt_count: int = 1` (`src/seamus/server/schemas.py`) and `ThreadInfo.attempt_count?: number` (`ui/src/api/types.ts`); `thread_to_response(thread, session)` computes the count via `thread_attempt_counts()` + `resolve_thread_root_id()`.
   - Session detail (`_to_session_detail`) and the tree route (`get_agents_tree`) iterate `session.resolve_attempt_threads()` — ancestor phase threads reappear in the tree and session detail.
   - Hydration in `stream_session` and `get_session_messages` loads cold ancestor threads via `ensure_thread_events_loaded` across the resolved view before feed building.
   - `build_attempt_chat_messages` and `stream_session_events` iterate the resolved timeline (with a pure fallback to attempt-scoped iteration when no session is available).
   - Naming daemons (occupied slugs, slug-mirror condition, session-naming thread slugs), naming stepback gates in `runner.py` (`len(...) > 1`), `_seed_thread_overlap`, `_ensure_thread_slug_unique`, and `_locate_branch_target` (explicit attempt) all switch to the resolved view, so multi-phase sessions trigger session naming again and retry-target lookup searches ancestor phase threads.

3. **UI per-thread attempt badges & retry selection switch**:
   - `Sidebar.tsx` thread rows render an amber `.thread-attempts-badge` (`{n} attempts`) when `attempt_count > 1`, styled compactly in `App.css` next to `.session-attempts-badge`.
   - `App.tsx` `onRetryMessage` captures the returned `AttemptDetail`; when a thread was selected, selection switches to the new attempt's open thread (`attempt.threads.find(t => t.is_open) || attempt.threads[0]`) via `selectThread` before `refreshTree()`.


## Consequences


- **Positive**: Multi-phase sessions remain fully navigable and replayable after in-thread retries without any SQL migration — pre-0088 sessions (materialized fork copies) heal automatically from `AttemptProvenance` lineage. Per-phase retry counts are visible at a glance in the sidebar, and the UI follows the retry into the new attempt instead of staying pinned to a superseded thread. Session-naming triggers fire again for multi-phase sessions (a latent regression of 0087's `len(session.threads)`-based gates).
- **Negative**: Resolution walks attempt chains and thread maps on every feed build (linear in attempts/threads, negligible at realistic sizes); the duplicate-freedom guarantee is now inductive on the resolution algorithm rather than a trivial head-attempt property, and is enforced by dedicated tests instead.
- **Compatibility**: `Session.threads` delegator, `all_threads()`, `create_thread`, `get_open_thread` (INV-005), `Attempt.total_exchange_count`, attempt strip summaries, `threads.py` direct `ThreadResponse(...)` constructions (default `attempt_count=1`), the legacy `config.json` workspace mirror, and cold-thread eviction are unchanged. `tests/test_session_stream.py`'s hand-built retry fixture gained `AttemptProvenance` to mirror real `fork_attempt` output; all its assertions remain unchanged.
- **Cross-References**: [0087-SUPERSEDED-session-attempt-layer.md](./0087-SUPERSEDED-session-attempt-layer.md), [0088-storage-split-and-event-dedup.md](./0088-storage-split-and-event-dedup.md), [requirements.md](../knowledge/requirements.md#req-060-intermediate-attempt-execution-epoch-layer), [invariants.md](../knowledge/invariants.md#inv-074-monotonic-main-rewind-tip-ref-pinning--duplicate-free-head-feed), [invariants.md](../knowledge/invariants.md#inv-077-resolved-attempt-timeline-visibility--counting), [abstractions.md](../knowledge/abstractions.md), [architecture.md](../knowledge/architecture.md).
