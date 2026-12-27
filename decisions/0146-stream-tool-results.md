# Stream Individual Tool Results Before the Tool Batch Completes

## Context

LangGraph executes the tool calls in a model response as a batch. The adapter currently emits canonical `TOOL_CALL_RESULT` events after that batch has completed, so the UI cannot show a fast tool's result while a sibling tool is still running. However, model continuation must remain gated on completion of the full batch, and canonical results must remain the source of persisted history and workspace commits.

## Decision

After each individual tool handler returns, middleware emits a named, non-persisted AG-UI `CUSTOM` event containing the raw tool-call ID, normalized result text, and error flag. The adapter translates the call ID to its public stream ID and dispatches the event with normal subagent attribution. The UI applies this notification to the matching tool record only. It does not alter graph messages, checkpoints, batch scheduling, runner status, or health evaluation.

Only this named custom event is excluded from persistence. The existing canonical `TOOL_CALL_RESULT` path remains responsible for durable events and workspace commits; consumers reconcile the early display update with the eventual canonical result.

## Consequences

- Fast results become visible before slower sibling tools finish.
- The next model invocation still waits until every tool in the batch completes.
- Early notifications are live-only and do not duplicate persisted tool output.
- The event name and payload are internal transport details shared by middleware, adapter, persistence filtering, and UI reducer.

## Related

- [REQ-020: Tool Call Lifecycle Visibility](../knowledge/requirements.md#req-020-tool-call-lifecycle-visibility--accurate-ui-stream-rendering)
- [INV-023: Tool Call Lifecycle and State Representation](../knowledge/invariants.md#inv-023-tool-call-lifecycle-and-state-representation)
