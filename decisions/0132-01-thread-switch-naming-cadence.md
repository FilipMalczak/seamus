# 0132-01. Reset Naming Cadence on Execution-Thread Transitions

Date: 2026-12-17

## Status

Accepted

## Context

Naming daemons use a geometric message-count schedule. Thread naming already evaluates each thread's own `exchange_count`, but session naming had used `Session.total_exchange_count`, carrying its cadence across execution threads. In addition, a newly created thread was only named when a later counted message reached a thread trigger, leaving auto-woken plan/execute threads without an initial attempt if execution did not produce assistant text.

## Decision

1. Multi-thread session-naming cadence uses the active execution thread's `exchange_count`. `Session.total_exchange_count` retains its aggregate semantics for metrics and persistence, and no independent counter or schema change is introduced.
2. `transition_to_phase()` schedules an initial thread-naming attempt for each newly created execution thread whenever naming is enabled and has a configured model, regardless of message count or `auto_wake`.
3. When the session is paused, transition-time naming is deferred through the existing pending-pause naming mechanism and is not run until unpaused. Existing naming configuration gates, pause semantics, and user-custom-name priority remain in effect.

## Consequences

- Both thread and session daemon schedules start from the new thread's count after an actual execution transition; selecting a historical thread in the UI does not itself reset cadence.
- New plan/execute threads receive a naming attempt without relying on assistant text output.
- Existing persisted per-thread counters suffice; aggregate session counts and database schema remain unchanged.

## Related Decisions

- [0046-daemons-naming.md](./0046-daemons-naming.md)
- [0085-naming-daemon-message-stepback.md](./0085-naming-daemon-message-stepback.md)
- [0127-stable-topic-naming-and-no-change.md](./0127-01-stable-topic-naming-and-no-change.md)
