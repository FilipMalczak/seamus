# Live Execute Output

## Context

The tool-result streaming behavior in [0146-stream-tool-results.md](./0146-stream-tool-results.md) surfaces a completed tool while sibling calls are still running, but it cannot show command output while an `execute` call itself is still active. OpenSandbox's synchronous command API already exposes stdout and stderr handlers during its SSE stream.

## Decision

`SeamusOpenSandboxBackend.execute()` registers synchronous stdout and stderr handlers and dispatches a named, non-persisted `CUSTOM` progress event for each callback while retaining normal SDK log accumulation and existing `ExecuteResponse` formatting. A scoped context variable carries the active raw tool-call ID and RunnableConfig through the synchronous SDK callback path. The event adapter translates the raw ID to the public tool-call ID; the UI appends fragments to stream-specific provisional output on that tool card without changing its WIP status. Final or canonical result events clear provisional output and remain authoritative.

Progress events are transport-only: they do not trigger health completion callbacks, enter graph/checkpoint history, or unblock sibling tools. Stale-sandbox recovery remains around the streamed command invocation.

## Consequences

- Users can inspect stdout and stderr while commands are executing.
- Output remains associated with one tool call and each stream is displayed separately.
- Existing final results, workspace commit behavior, and batch continuation semantics remain unchanged.
- The chunk event name and payload are shared internal protocol details between backend, adapter, persistence filter, and UI.

## Related

- [0146-stream-tool-results.md](./0146-stream-tool-results.md)
- [REQ-020: Tool Call Lifecycle Visibility](../knowledge/requirements.md#req-020-tool-call-lifecycle-visibility--accurate-ui-stream-rendering)
- [INV-023: Tool Call Lifecycle and State Representation](../knowledge/invariants.md#inv-023-tool-call-lifecycle-and-state-representation)
