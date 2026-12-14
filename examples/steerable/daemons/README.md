# Background Daemons & Answer Bubbles — Steerable Showcase Queues

Ready-to-import `steerable` provider response queues demonstrating all background daemons and their **green daemon answer bubbles** (assistant/left side, with a collapsed **Prompt (prefill)** card inside) alongside **violet supervisory directive cards** (user/right side) without incurring LLM API costs.

## How to Run in the Web UI

1. Create an Agent (or Session) with **Model & Inference → Format** set to `steerable`.
2. In **Config**, enable the daemons you want to showcase and set their provider format to `steerable` (or leave their provider unset so they inherit the `steerable` inference provider):
   - **Daemons → Naming**: enabled (runs on user turns `1, 3, 7, ...`; Session Naming also runs when the session has >1 thread).
   - **Chat Supervision**: enabled, interval `1` (runs **Prompt Prep** + **Chat Supervisor** in `chat` mode).
   - **Plan Execute Supervision**: enabled, interval `1` (runs **Plan Execute Supervisor** in `plan/execute` mode).
   - **Session Health & Recovery**: **Active** mode with **LLM Judge** enabled (runs **Health Judge** on ambiguous crashes or pre-pause stalls).
3. Open **Inspector → Steerable** and upload each queue into its matching instance card:
   - `session:...:agent` ← `01-agent-chat-supervision.json` (or `../session-health/07-ambiguous-crash-llm-judge.json` to trigger the Health Judge)
   - `session:...:daemon:naming` ← `02-daemon-naming.json`
   - `session:...:daemon:chat_prompt_prep` ← `03-daemon-chat-prompt-prep.json`
   - `session:...:daemon:chat_supervisor` ← `04-daemon-chat-supervisor.json`
   - `session:...:daemon:health_judge` ← `05-daemon-health-judge.json`
   - `session:...:daemon:plan_execute_supervisor` ← `06-daemon-plan-execute-supervisor.json`
4. Send a vague first message in Chat mode (e.g. `"Hello"`) to trigger **Thread Naming** (`fix-api-timeout`) + **Prompt Prep** (`needs_more_context`).
5. Send a concrete follow-up message (e.g. `"Fix the API timeout"`) to trigger **Prompt Prep** (`ready`) and **Chat Supervisor** (`on_track` → `drifting` with a violet **Supervisor** directive card).
6. Reload the page to verify all green daemon bubbles remain persisted and rendered, expand any daemon bubble to inspect its answer, and expand **Prompt (prefill)** inside it to inspect the exact prompt sent to the daemon.

## Included Files

| File | Target Steerable Instance | Showcases |
| :--- | :--- | :--- |
| `01-agent-chat-supervision.json` | `session:...:agent` | 2-turn chat flow: greeting (`needs_more_context`) → clarification + repeated `ls` (`ready`, `on_track`, then `drifting`) |
| `02-daemon-naming.json` | `session:...:daemon:naming` | **Thread Naming** and **Session Naming** green daemon bubbles |
| `03-daemon-chat-prompt-prep.json` | `session:...:daemon:chat_prompt_prep` | **Prompt Prep** green bubbles (`needs_more_context` → `ready`) |
| `04-daemon-chat-supervisor.json` | `session:...:daemon:chat_supervisor` | **Chat Supervisor** green bubbles (`on_track` without directive → `drifting` + violet **Supervisor** card) |
| `05-daemon-health-judge.json` | `session:...:daemon:health_judge` | **Health Judge** green bubble with pretty-printed JSON (pair with `../session-health/07-ambiguous-crash-llm-judge.json`) |
| `06-daemon-plan-execute-supervisor.json` | `session:...:daemon:plan_execute_supervisor` | **Plan Execute Supervisor** green bubbles in `plan/execute` mode |
