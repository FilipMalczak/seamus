# Stream Individual Tool Results Before the Tool Batch Completes

## Context

LangGraph executes the tool calls in a model response as a batch. The adapter currently emits canonical `TOOL_CALL_RESULT` events after that batch has completed, so the UI cannot show a fast tool's result while a sibling tool is still running. However, model continuation must remain gated on completion of the full batch, and canonical results must remain the source of persisted history and workspace commits.

## Decision

After each individual tool handler returns, middleware emits a named, non-persisted AG-UI `CUSTOM` event containing the raw tool-call ID, normalized result text, and error flag. The adapter translates the call ID to its public stream ID and dispatches the event with normal subagent attribution. The UI applies this notification to the matching tool record only. It does not alter graph messages, checkpoints, batch scheduling, runner status, or health evaluation.

For sandbox `execute`, OpenSandbox's synchronous stdout/stderr handlers emit a separate named, non-persisted `CUSTOM` chunk event while `commands.run()` is consuming output. A scoped context variable carries only the current raw tool-call ID and RunnableConfig into SDK callbacks. Chunks preserve their stream label and callback delivery order; normal SDK accumulation remains enabled and `ExecuteResponse` formatting is unchanged. The UI appends provisional fragments to the matching card without changing WIP status, then removes provisional display when the early-final or canonical result arrives.

Only these named custom events are excluded from persistence. The existing canonical `TOOL_CALL_RESULT` path remains responsible for durable events and workspace commits; consumers reconcile live progress and early display with the eventual canonical result.

## Consequences

- Fast results become visible before slower sibling tools finish.
- The next model invocation still waits until every tool in the batch completes.
- Early notifications are live-only and do not duplicate persisted tool output.
- The event name and payload are internal transport details shared by middleware, adapter, persistence filtering, and UI reducer.

## Related

- [REQ-020: Tool Call Lifecycle Visibility](../knowledge/requirements.md#req-020-tool-call-lifecycle-visibility--accurate-ui-stream-rendering)
- [INV-023: Tool Call Lifecycle and State Representation](../knowledge/invariants.md#inv-023-tool-call-lifecycle-and-state-representation)
