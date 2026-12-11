# Subagent Visibility — Steerable Showcase Queues

Ready-to-import `steerable` provider response queues demonstrating delegated DeepAgents subagent runs without incurring LLM API costs.

The parent agent and its `general-purpose` subagent share **one** scripted model, so a single queue feeds both. Responses are consumed in prompt order: the parent's turns and the subagent's turns interleave in the order they appear in the file.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`, and leave **Harness Behavior → Subagents** on `deepagents` (the default). With `none` the `task` tool is removed and these queues cannot delegate.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and pick any `.json` file from this directory.
4. Send a prompt in chat (for example, `"Run demo"`) and watch the `task` tool card.

The nested subagent card appears inside the `task` card: a header with the subagent name and status badge, the run's own streamed text and child tool calls, and its result (or error). Use the `Bot` toggle in the stream toggle cluster to hide or show it — the `task` card itself stays visible with its arguments and final result.

## Included Scenarios

| File | Demonstrates |
| :--- | :--- |
| `01-single-delegation.json` | The minimal shape: parent writes a file, delegates with `task`, the subagent runs `ls` + `read_file` inside its own lane, returns its result, and the parent summarizes. Watch the card go `wip` → `done`. |
| `02-child-tool-calls.json` | Several **sequential** child tool calls inside one lane (`grep` → `glob` → two `read_file`), showing that child tool cards nest inside the subagent card and that lane text never leaks into the parent transcript. |
| `03-parallel-delegation.json` | Two `task` calls in a single assistant turn, so both lanes run **concurrently** and interleave their events. |
| `04-subagent-error.json` | A failure raised *inside* the subagent: the card renders `error` with the message, and the parent turn ends in `RUN_ERROR`. |

## Caveats

- **Parallel lanes race on one queue.** In `03`, both lanes pop from the same FIFO, so which lane receives which scripted response depends on scheduling — the two summaries may swap between runs. That is inherent to the shared-model setup, not a defect. Import the file with **replace**, not **extend**, when re-running.
- **A lazily-created `task` record.** When `SUBAGENT_STARTED` arrives before its parent `TOOL_CALL_START` (common with parallel lanes), the parent card is created early and updated in place. Select the `task` card by name, not by position.
- **A subagent error fails the run.** `04` is intentionally terminal: the lane error propagates through the `task` tool, so the parent turn ends in `RUN_ERROR` rather than continuing from the second queued response. Re-import the queue to replay it.
- **Blocking, not fire-and-forget.** The `task` tool awaits its subagent, so `TOOL_CALL_RESULT` always follows `SUBAGENT_FINISHED`. Parallelism only means the parent is waiting on a batch of tasks, never that results are injected later.
- **One nesting level.** The stock `general-purpose` subagent does not receive `task` itself, so a delegated run cannot delegate further.
