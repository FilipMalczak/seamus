# 0118: Persisted Agent Ordering

## Context

The sidebar already persisted per-agent session order, but active agents were always shown in creation order. Users could not group or prioritize agents according to their current work, and a client-only reorder would be lost on refresh. Agent ordering must remain separate from session ordering and must not change archived browsing or selection behavior.

## Decision

1. Add a non-null integer `agents.position` column. Its additive migration seeds existing rows from `(created_at, id)` exactly once; subsequent schema initialization never derives positions again.
2. The active-agent order is `(position, created_at, id)`. New agents append after the greatest existing active position. Archived browsing continues to sort agents by creation time.
3. `POST /agents/order` accepts `{agent_ids}` and requires an exact permutation of active agent IDs. Duplicate, omitted, extra, and archived IDs are rejected with HTTP 400. Positions are assigned densely from zero in one SQL transaction.
4. Routine agent upserts preserve a stored position unless the caller explicitly supplies a position. The `Agent` model and SQL-first hydration carry the persisted position; the active tree list and `/tree` response preserve it.
5. In the active sidebar, dragging an agent row above or below another reorders agents. Agent drags are distinct from session drags; dropping a session onto an agent continues to move the session, and session-on-session ordering is unchanged. Read-only archived views cannot initiate or apply reorders.
6. The UI optimistically reorders the tree and resynchronizes from the server on request failure. Selection, expansion, sessions, and default-selection behavior remain unchanged.

## Consequences

Agent display order is durable SQL state and is validated at the API boundary against the current active set. Ordering changes are presentational and do not touch `last_touched_at`. See [REQ-076](../knowledge/requirements.md#req-076-persisted-agent-and-session-ordering) and [INV-092](../knowledge/invariants.md#inv-092-ordering-participation-and-reorder-exactness).
