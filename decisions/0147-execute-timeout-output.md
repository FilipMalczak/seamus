# Preserve Sandbox Output on Command Timeout

## Context

Sandbox `execute` streams stdout and stderr callbacks to the live tool card, while the canonical `ExecuteResponse` is normally assembled from OpenSandbox's accumulated logs after the command completes. If the OpenSandbox transport raises `SandboxTimeoutException` after callbacks have already delivered output, the frontend has seen provisional output but the model-facing tool result otherwise receives none.

## Decision

`SeamusOpenSandboxBackend.execute()` retains valid stdout and stderr callback fragments locally as they arrive. On successful completion, the response continues to use OpenSandbox's accumulated logs. If `commands.run()` raises `SandboxTimeoutException`, `execute()` returns an `ExecuteResponse` containing the captured fragments in the existing stdout/`<stderr>...</stderr>` format and sets `exit_code=None`, since the command did not complete with a known exit status. Other exceptions continue to propagate.

Live custom output events remain provisional and non-persisted; the canonical tool result remains authoritative.

## Consequences

- A timed-out command's model-facing result retains output already received by the harness.
- Successful command output and live event delivery remain unchanged.
- No exit status is implied for a command interrupted by transport timeout.

## Related

- [REQ-020: Tool Call Lifecycle Visibility](../knowledge/requirements.md#req-020-tool-call-lifecycle-visibility--accurate-ui-stream-rendering)
- [INV-023: Tool Call Lifecycle and State Representation](../knowledge/invariants.md#inv-023-tool-call-lifecycle-and-state-representation)
- [0146-01-live-execute-output.md](./0146-01-live-execute-output.md)
- [0146-stream-tool-results.md](./0146-stream-tool-results.md)
