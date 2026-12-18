# 0127-01. Stable-Topic Naming and Explicit No-Change Responses

Date: 2026-12-17

## Status

Accepted

## Context

Thread and session naming daemons can run after incidental messages or implementation activity, and the existing prompts do not provide the effective names or their custom-versus-daemon provenance. As a result, a daemon may replace an accurate name based on recent context rather than the conversation's lasting topic.

## Decision

1. Thread and session naming prompts prioritize the stable overarching topic over recent activity and receive custom/user-set, daemon-generated, and effective name values as distinct context.
2. Session naming context includes the same provenance for every thread in `session.resolve_attempt_threads()`'s visible timeline, along with each thread ID.
3. Either daemon may respond with the exact marker `<no-change>`. The handler recognizes it before loose slug parsing, emits the raw answer through the existing daemon-answer path for audit, and returns without mutating names, persisting a name change, or broadcasting `THREAD_NAMED` / `SESSION_NAMED`.
4. Other outputs retain the existing parsing and naming behavior, including single-thread session mirroring and collision handling.

## Consequences

- Existing accurate names remain stable when the daemon judges them to capture the core topic.
- Daemons can distinguish user intent from generated fallback names without inferring provenance from the effective name.
- The marker is an exact response contract; other output continues through the existing loose slug parser.
