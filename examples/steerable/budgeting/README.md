# Spend Budgets — Steerable Showcase Queues


Ready-to-import `steerable` provider response queues that demonstrate spend budgets
deterministically and without LLM API cost.

The queues declare `input_tokens` / `output_tokens` on scripted responses. Those numbers are
the only usage signal a `steerable` model emits, so the whole budget pipeline (advisories,
meters, pause, inspector, chip) can be exercised without a live provider.


## How to Run in the Web UI


1. Create an Agent with **Model & Inference → Format** set to `steerable`.
2. Open **Config → Spend Budgets** and add one rule matching the queue you intend to run:

   | Queue | Rule |
   | :--- | :--- |
   | `01-threshold-advisory.json` | `session` scope, `token_limit` **10000**, `token_kind` `total`, report at `50, 80`, exhaustion policy **pause**, over-budget policy **nothing** |
   | `02-pause-at-limit.json` | `session` scope, `token_limit` **10000**, `token_kind` `total`, report at `80`, exhaustion policy **pause**, over-budget policy **nothing** |
   | `03-grace-then-pause.json` | `session` scope, `token_limit` **10000**, `token_kind` `total`, exhaustion policy **grace, then pause** with grace inferences **1** |

3. Open **Inspector → Steerable** and import the queue onto the `session:...:agent` card
   (**Import Queue (JSON)**), or paste it through **Replace** in the same card.
4. Send any prompt in chat and step through the scripted turns.

Budget state is visible in three places at once:

- the **Budget chip** next to the cost chip in the chat toolbar (tightest rule's percentage;
  hovering shows the true cumulative spend),
- a **Supervisor** advisory bubble whenever a report-at threshold is crossed,
- **Inspector → Inference → Spend Budgets**, with per-rule meters plus **Extend 2x / Reset /
  Disable**.


## Included Scenarios


| File | What it shows |
| :--- | :--- |
| `01-threshold-advisory.json` | Walks a 10,000-token session allowance through the 50 % and 80 % report-at thresholds. Each crossing produces exactly one coalesced advisory before the next call; the last turn stays under the limit, so nothing pauses and no threshold fires twice. |
| `02-pause-at-limit.json` | Crosses the whole allowance on the second call. The runner drains the graph, records `BUDGET_EXHAUSTED`, and persists the session pause without scheduling an automatic wake. Sending a chat message afterwards resumes the session and clears the latch, so it does not immediately re-pause. |
| `03-grace-then-pause.json` | Uses the `grace_then_pause` policy: the crossing call arms a wrap-up directive and lets the configured grace call finish, then drains and pauses. Because the policy is applied per *inference* rather than per clock interval, the sequence is fully deterministic. |


## Notes and Limitations


- **Token limits only.** `steerable` responses declare token counts but no provider cost, so a
  `usd_limit` rule stays advisory for them (`unavailable_cost_calls` is reported in the
  inspector). Use a real provider to exercise USD limits.
- **Daemons consume queue slots only when enabled.** The naming and chat-supervision daemons
  use their own steerable instance IDs, but if they are enabled in the config, queue a
  response for them too or disable them for a clean demo.
- **Limits are seeded from persisted usage.** Re-running a queue on the same session starts
  from the spend already recorded there; use **Reset** in the inspector, or a fresh session,
  to replay from zero.
- **Budget edits never fork an Attempt**, so changing a limit, resetting, or disabling is a
  live operation and leaves the Attempt history untouched.
