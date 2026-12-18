# 0129-01 — Explicit Follow-Ups Update Plan/Execute

## Context

In `plan/execute`, the approved plan frames both the agent's system instructions and `PlanExecuteSupervisor`'s scope judgments. A newer explicit operator message can therefore be misread as scope creep, or treated as irrelevant once planned work is complete. That can cause the agent to stop without handling a user-directed task update.

## Decision

In `plan/execute`, explicit later operator messages update the active task; these requests are not scope creep solely because they were absent from the approved plan, and completion waits until clear follow-ups are handled. Agent-initiated unrelated scope remains out of bounds.

The Execute prompt will direct the agent to reconcile explicit follow-ups with the plan and applicable constraints, and to complete them or ask when genuinely blocked or ambiguous. The execute supervisor will assess user-authored messages in its existing incremental activity window as task updates, while retaining the scope-creep assessment for unauthorized agent work. The execute budget wrap-up advisory will likewise keep later user requests actionable while preserving the boundary against agent-initiated new scope.

## Consequences

- An explicit user follow-up remains actionable even if it was not in the approved plan and arrives after planned work appears complete.
- Overall completion waits until clear follow-ups are addressed or genuinely blocked/ambiguous.
- The existing supervision verdict schema, activity payload, cadence, and scheduling remain unchanged.
- Agent-initiated unrelated work remains out of scope.
