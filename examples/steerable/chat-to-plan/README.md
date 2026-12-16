# Chat → Plan Demo — Steerable Showcase Queue

A ready-to-import `steerable` provider queue that starts in **Chat** and escalates into the Plan
workflow through the `enter_plan_mode()` tool, so the chat → plan handoff
([0125](../../../decisions/0125-chat-to-plan-transition-and-resume-discussing-tool.md)) can be
exercised by hand.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`. The session
   must start in **Chat** mode — use the mode switch before the first message if the default agent
   template is on Plan mode.
2. Open the **Inspector → Steerable** sub-tab.
3. Click **Import Queue (JSON)** and pick `01-chat-to-plan.json`. Use **replace**, not extend, when
   replaying.
4. Send an initial chat message (for example, `"Add a notes file"`).

## What to Look For

- The first scripted turn calls **`enter_plan_mode`**. The UI must open a **new `plan/discuss`
  thread** whose transcript is seeded with the tail of the chat conversation, and the run continues
  there without waiting for another user message.
- The `plan/discuss` turn `ls`es `/workspace`, writes self-sufficient notes as prose, then calls
  `plan()` — a second new thread in `plan/make`.
- The `plan/make` turn calls `make_plan`, which opens the **Plan** tab and awaits **Proceed**.
- Click **Proceed**. The `plan/execute` turn writes `/workspace/NOTES.md` and stops after the
  approved step.

The queue deliberately touches only `/workspace`, so no mounted project repository is modified.

## Caveats

- **The plan is intentionally trivial.** The demo proves the *handoff*, not a real planning session;
  every step is reversible by deleting `/workspace/NOTES.md`.
- **One approval click.** `make_plan` blocks until the user clicks **Proceed**, so the queue stalls
  in `plan/make` if nobody approves it. With `artifacts_implementation = none` the same handoff uses
  `start_executing` instead; this queue targets the default artifacts (`seamus`) configuration.
- **Session must start in chat.** Calling `enter_plan_mode` from a Plan thread raises, so a queue
  imported into an already-planning session fails on the first response.
