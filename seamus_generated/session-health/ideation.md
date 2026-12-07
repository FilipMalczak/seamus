# Session Health Tracking & Seed-Segment Recovery — Brainstorm Notes

Status: DISCUSSION ONLY. No implementation, no plan yet.
Date started: 2026-12-07. Updated as the discussion evolves.

---

## 1. The Idea As Originally Anchored (user's words, summarized)

- Track session "health": arbitrary numeric score, e.g. start at 100.
- Penalties fire when the session "goes wrong": multiple tool failures close together,
  repeated identical tool calls, repeated identical tool outputs, etc.
- Health recovers over time, slower than penalties cost (e.g. −5 per penalty event,
  +1 per inference/turn).
- Below a threshold (e.g. 20) take a "correction action".
- Problem identified by user: the only obvious correction action is "retry", and if the
  agent is stuck calling the same tool repeatedly, retrying changes nothing.
- Proposed lever: sampling randomness. Derive seeds from the session/thread UUID.
  UUID = 128 bits → four independent 32-bit segments.
  - Config knob `seed_segment ∈ [1..4]` controls
    `session.seed = session.id[seed_segment*32 : (seed_segment+1)*32]`.
  - Send `seed` to the provider; it impacts output randomness.
- On crossing the low threshold: `seed_segment++`, continue forward reconfigured.
- If segments exhausted (>3): need another way to retry ("we're shit out of luck").
- Idea for deferred work: track health *per segment* so a segment that failed once can be
  reused after enough time/success elsewhere (avoid wasting segment 4 while 1–3 are cold).

## 2. Where This Already Lives In The Codebase (feasibility anchors)

### 2.1 Pre-existing backlog entry (important!)
`knowledge/backlog.md` **already contains** an entry nearly identical to the core idea:

> **Session Health Scoring and Automated Thrashing Safeguard** (TODO section)
> "Track a dynamic session health score that decays on repeated tool errors or rapid identical
> tool calls and recovers over successful turns; pause execution and prompt the operator if
> health falls below an operational threshold."
> Provenance: `runner.py`, `telemetry.py`, autocontinue daemon decisions (0070 SUPERSEDED,
> 0087 SUPERSEDED → session-attempt layer).

Key difference between backlog version and current proposal: backlog said the floor action is
"pause and prompt the operator"; current proposal escalates to "auto-reconfigure via new seed".
Either way this should become one coherent design under one decision entry eventually.

### 2.2 Existing machinery this would slot into
- **Attempt model** (`knowledge/threads_modes_personas.md`, `store.fork_attempt_async()`):
  Session → Attempt → Thread hierarchy already exists precisely for "new execution epoch within
  the same intent": triggers `RETRY`, `RECOVERY`, `RECONFIGURE`, crash recovery. A health-driven
  escalation is naturally a new Attempt trigger (or a parameter of RECONFIGURE).
- **Autocontinue daemon** (`src/seamus/harness/daemons/autocontinue.py`): currently consults an
  LLM supervisor only AFTER a fatal/unhandled failure to decide transient-vs-unrecoverable and
  fork a RECOVERY attempt from the last successful bubble (`find_last_successful_bubble_across_attempts`).
  Health tracking would cover the gap *before* unhandled crashes: in-turn non-fatal error spirals
  that never raise. These two mechanisms compose cleanly (deterministic fast detector upstream,
  LLM evaluator downstream), matching the backlog entry's own framing.
- **Config plumbing**: `AgentConfig.execution_fingerprint()` (`config/models.py`) distinguishes
  execution-relevant config changes from cosmetic ones and drives automatic D3-A
  RECONFIGURE attempts in `HarnessStore.update_session()`. Note: it dumps the full config minus
  `mode`/`daemons` — a `seed_segment` field inside config automatically participates in the
  fingerprint unless explicitly excluded. Decision needed whether a pure-segment change should
  fork an Attempt (probably yes — history must diverge; also keeps audit trail).
- **Model construction**: `ReasoningChatOpenAI` (subclass of `ChatOpenAI`) built in two places
  in `runner.py` (~lines 954 and 1363). `ChatOpenAI` supports `model_kwargs={"seed": ...}` /
  `default_params`; adding a seed is straightforward at construction/reload time.
  Ollama path (`_ensure_ollama_model`) and steerable provider bypass real sampling — seed is
  a no-op there (fine; steerable is deterministic scripted testing anyway).
- **Persistence**: per-attempt config snapshot means a seed recorded in config is automatically
  auditable, replayable, and branch/branch-safe (inference_history.md fidelity rules preserved —
  a reseed forks at a bubble cut point like any other retry).
- **Recursion limit**: `SystemSettings.recursion_limit` (default 5000) is the existing blunt
  instrument bounding runaway turns. Health scoring is the finer-grained sibling.
- **Inspector/UI**: inspector shows runtime state; a health readout could ride on the same surface.
  UI has ATTEMPT_TRANSITION markers already, so auto-segfault→new-attempt would render sanely.

### 2.3 Technical realities of "seed" that affect the design (verify later, flagged)
- OpenAI-compatible APIs accept `seed` as a *best-effort determinism hint*, not a guarantee
  ("large-scale determinism not guaranteed; systems may sample differently even with same seed").
  It is NOT a true RNG control channel: no documented guarantee that different seeds produce
  meaningfully different behavior quality-wise, merely different samples. Fine for our purpose
  (escape local attractors) but temper expectations: a seed change does not fix a systematically
  confused trajectory — it only decorrelates the next sample.
- Anthropic (and some providers/routers) historically ignore/error on `seed`. Seamus defaults to
  OpenRouter-format OpenAI-compatible endpoints (`inference.base_url` default), which pass it
  through; but a capability question per provider/base_url is worth handling gracefully
  (send only when accepted; log when ignored).
- Deterministic-decoding interplay: if temperature is ever set to 0, seeds become inert. Verified:
  current config has **no temperature field anywhere** (`grep temperature` across `src/seamus/config`
  is empty) — requests run at provider defaults (usually temperature=1 for OpenRouter models), so
  seeds are currently meaningful. Adding temperature later would need the same fingerprint discipline.
- Bit-slicing a UUIDv4 into 32-bit segments gives 4 pseudo-independent samples; each is uniform in
  `[0, 2^32)` — usable directly as a seed int, or hashed down. Edge: some providers require seeds
  ≤ 2^31−1 or similar; clamp/mod accordingly (design detail).

## 3. Health Signal Design — Beyond "HP Points"

The single-number score is intuitive but has known weaknesses: it collapses heterogeneous signals
into one scalar (irreversible information loss), hides *why* health dropped (no explainability for
recovery policy selection), and requires constant calibration of penalties/recovery rates (magic
numbers everywhere). Alternatives / complements:

### 3.1 Circuit breakers instead of a score (strongest alternative candidate)
Classical resilience pattern: per-signal trip counters with sliding windows. Examples:
- ≥N tool errors within window W consecutive-ish events → trip "tool-error breaker".
- ≥K identical (tool, args-hash) pairs in window → trip "loop breaker".
- Identical normalized output M times consecutively → trip "stuck breaker".
Trip → escalate. Recover by decay/reset on success. Pros: debuggable (you know exactly which
breaker tripped), each signal gets its own tuned threshold, no global HP calibration, composes
with existing daemon/pause UX. Cons: less "one number to rule them all" for UI display and
for deciding among multiple recovery actions. These two are complementary: breakers detect and
label, score ranks severity.

### 3.2 Loop/stuck detectors specifically (often sufficient on their own)
Real-world agent failure modes are dominated by loops, and loops are *cheaper to detect
directly* than via generic health decay:
- Exact-repeat detection: hash `(tool_name, canonical_args)`; count repeats in recent window.
- Near-repeat detection: fuzzy/diff similarity on args (e.g. sed-like retries with tiny changes),
  or on results (identical stdout/stderr across differing invocations).
- No-progress detection: workspace diff empty over N consecutive tool turns; todo list unchanged;
  test suite failing identically across N fix attempts. These are *higher-order progress signals*
  and arguably more faithful to "session health" than error counts alone — an agent can thrash
  without any tool error succeeding-to-fail cycle (it just edits the same file wrongly forever).
- Provider-side signals: refusal/empty completions, reasoning-only spins, immediate `GraphDrained`.

### 3.3 EWMA / EMA score (if keeping a number)
Instead of ± fixed HP, exponential moving average of per-event health judgments:
`h ← α·event_health + (1−α)·h`. Same "recovers over time" property falls out mathematically with
zero extra timers or bookkeeping (decay is per-inference simply because events arrive per
inference); no "recover 1 HP per turn" scheduling code; naturally bounded; asymmetric α for
penalties vs recoveries expresses "slower recovery" cheaply. Still one scalar, but far fewer
arbitrary parameters and trivially testable. Could feed both UI meter and breaker thresholds.

### 3.4 Cost/token burn rate as the primary signal
Health ≈ "are we spending tokens without advancing?" A direct proxy: tokens (or $) consumed since
last observable progress event (file mtime change, git commit, todo update, artifact write, user
message). Threshold on burn-without-progress is brutally simple and hard to game. Downside: slow
progress that *is* happening reads as healthy when it's actually wasted effort; needs the loop
detectors anyway. Good secondary/complementary signal, weak primary.

### 3.5 Failure-class taxonomies rather than scalar
Map each anomaly to a class with its own counter and recovery playbook:
TRANSIENT_INFRA (network/429/timeout) → backoff + retry; MODEL_CONFUSION (reasoning loops,
contradictory tool args) → context repair / reseed / temperature bump; ENV_BROKEN (sandbox dead,
missing binary) → environment repair (restart sandbox, reconcile toolchains); WRONG_STRATEGY
(errors are "working as intended" but wrong approach — e.g. test keeps failing) → plan-level
intervention, possibly ask user. The interesting insight: **different diagnoses demand different
cures, and "reseed" is only a cure for one class (sampling noise / model-side quirks)**. A pure
scalar cannot select among cures. The existing autocontinue daemon already gestures at this
taxonomy (transient vs unrecoverable) but only post-crash; health detection could run live.

### 3.6 Hybrid recommendation sketch (for later design)
Per-breaker trip counters (3.1) + loop/progress detectors (3.2) + optional single display-score
(EWMA, 3.3) + classification feeding the recovery ladder (3.5). Keeps every component individually
testable and tunable; UI gets both the meter and the reason chips.

## 4. Recovery Actions Ladder (beyond reseed)

Ordered roughly by cost/invasiveness; each level should have exit criteria ("if this didn't help
within X attempts, go up a level"):

1. **Backoff / jittered wait** — cheapest; fixes rate-limit and flaky-network spirals. Zero
   harness surgery. Currently missing entirely (tools presumably retry hot).
2. **Inject a corrective steering message** (self-correction nudge via existing middleware or a
   synthetic system/user note): "You have called X with identical arguments 4 times. Do not repeat
   this; either vary the approach or report the blocker." Often breaks mild loops without touching
   state. Cheapest semantic intervention; also improves the audit trail (reason visible in history).
   Risk: prompt injection of panic can destabilize otherwise-fine sessions; gate on confidence.
3. **Context repair / compaction** — the spiral itself may be the poison: the conversation history
   is now saturated with failure noise, biasing the model to keep repeating it. Options: trigger
   summarization early (DeepAgents SummarizationMiddleware exists), trim failed-tool-message soup,
   or fork a retry at an earlier clean bubble (autocontinue's `find_last_successful_bubble` logic)
   *without* waiting for a crash. Retries-from-clean-points are strictly more promising than blind
   retries and reuse battle-tested machinery.
4. **Reseed / resample** (user's anchor): change sampling seed → new token stream for same prompt.
   Best applied *combined with* level 2 or 3, because a fresh sample conditioned on the same
   poisoned context mostly re-derives the same mistake.
5. **Parameter perturbation**: temperature↑, top_p↑, reasoning_effort change, max_tokens change.
   All flow through `execution_fingerprint` → automatic RECONFIGURE attempt. More expressive than
   seed (temperature genuinely widens the sample distribution instead of just shifting it) but
   risks degrading quality when it does help.
6. **Tool-set perturbation**: temporarily disable the offending tool (`disabled_tools` exists!) or
   mount a skill that offers an alternative approach. Blunt but occasionally the right answer when
   the tool itself is the trap (e.g. infinite-test-loop tool).
7. **Escalate to human** (A2UI questionnaire artifact is an existing perfect vehicle): present the
   diagnosed pattern + options ("keep retrying / reseed / switch strategy / abort"), let operator
   choose. Matches backlog's original "pause and prompt the operator" formulation and respects
   Plan-mode discipline ("Review is not approval"). Should remain reachable at the top of the
   ladder regardless of autonomy level.
8. **Give up cleanly**: mark FAILED with a rich diagnostic (which detectors fired, what was tried),
   hand off to autocontinue/RECOVERY-or-die evaluation. Never silent death.

Cross-cutting: every action should be *recorded* (attempt provenance + trigger_reason + a small
structured "intervention record") so the ladder can learn/adapt and the UI can show why the agent
did something weird. Also define **anti-thrash on the ladder itself**: escalating levels must be
cooldown-gated, else health oscillation causes action ping-pong.

## 5. Alternatives To (And Refinements Of) The Seed-Segment Scheme

### 5.1 What seed segments get right
- Cheap, zero-state-loss escape from a sampling attractor; provider-native; works mid-conversation
  without rewriting history.
- UUID-derived = deterministic, reproducible, session-scoped (same session replays same sequence
  of samples — nice for debugging/benchmarks).
- Fits existing Attempt/fingerprint machinery with minimal new concepts.

### 5.2 Weaknesses to weigh
- **Seed ≠ guarantee.** Provider docs treat `seed` as best-effort. Two "different segments" may
  yield statistically similar behavior; there's no contract that segment k+1 is better than k.
  So "run out of segments = shit out of luck" overstates scarcity (segments rarely truly exhaust)
  but also understates reliability (even segment 1 isn't promised diversity).
- Exclusion boundary problem: seeding *changes future samples* but the *poisoned prefix* (history
  full of failures) stays in context. Without paired context intervention (§4 levels 2–3), reseeding
  alone likely yields correlated failures — exactly the user's own objection ("what will the retry
  help?") applies with equal force to seeds. **Design conclusion: reseed must be one rung of a
  ladder, not the whole correction.**
- Bit-slicing a UUIDv4 is fine but arbitrary: segment 0 unused? Why segments 1..4 vs 0..3? Also
  UUID v4 bits are uniformly random, but slicing means segments share nothing — good — however
  any scheme where segments are *fixed slices* makes segment identity meaningful across sessions
  only insofar as UUIDs are unique (they are). OK.
- Interacts with reproducibility philosophy: if we ever want exact reruns (benchmarks! tests use
  steerable models anyway), a mutated-but-recorded seed must be snapshotted in attempt config —
  otherwise replays diverge silently. (Fingerprint-based attempt snapshots likely handle this.)
- Steerable/Ollama paths ignore seeds → feature is provider-dependent; UI/docs must say so.

### 5.3 Alternative diversification levers (ranked-ish)
- **Hash-chain derivation instead of slices**: `seed_k = H(session_id || k)` (sha256→int mod range).
  Pros: unlimited segments (kill the exhaustion cliff entirely), uniform usage of the whole hash,
  no arbitrary segment-count cap, still fully deterministic. Strictly dominates fixed 4-way
  slicing IMO. The "only 4 tries" constraint dissolves.
- **Counter-based seed offset**: keep one integer `seed_offset` per attempt; effective seed =
  base_seed + offset or H(base‖offset). Simplest state; incrementing is monotonic and self-documenting.
- **Temperature/top-p laddering** (see §5.2 weakness above): wider distribution shift than seed;
  natural fit with existing RECONFIGURE plumbing; downside is quality risk and provider variance.
- **Retry-at-earlier-cutpoint** (leveraging Attempt DAG): instead of changing randomness, change
  *where the timeline diverges*. Fork at the last clean bubble and let the model approach the
  problem from a healthier prefix. Machinery already exists (autocontinue). Arguably the most
  powerful recovery available today — and orthogonal to seeds (combine: earlier cutpoint + new seed).
- **Prompt-space divergence**: inject a strategy-nudge (level 2 above) or a compact "previous
  attempts summary" note ("you tried X three times, it failed; here is what changed"). Changes the
  conditional distribution more meaningfully than a seed tweak in many cases.
- **Provider rotation** (long-term, if multi-provider configs land): switching endpoint/model family
  is the ultimate decorrelation; probably out of scope now but the fingerprint/RECONFIGURE path
  already supports swapping `inference.*` fields, so it comes almost free later.
- **Model-name perturbation** within same family/version pinning: cute, but likely violates the
  "execution epoch = config change" spirit less honestly than explicit knobs; skip.

### 5.4 On the deferred "per-segment health / segment reuse" idea
Restated generically: maintain a small table of *(segment, outcome-history)*; don't permanently
blacklist segments that failed once during a bad era; prefer reusing segments that have been idle /
historically productive. Generalizations worth considering:
- **Bandit formulation**: each segment is an arm; health-outcome is the reward; use ε-greedy or
  Thompson-ish selection instead of a linear scan order. Probably overkill for 4 arms, but the
  framing scales to more arms (hash-chain gives unlimited).
- **Cooldown + eviction**: segment k used at time t fails → mark unavailable until t + cooldown(k),
  cooldown growing with consecutive failures (exponential-ish), resetting on long successful spans.
  Simple, matches the user's intuition exactly ("long successful session → old segments cold again →
  reuse them before burning the 4th").
- **Persist globally per-session** (not per-thread): attempts snapshot config, so segment choice is
  auditable; but "recent segment performance" is runtime state → belongs in the Attempt/session
  runtime store, maybe surfaced via inspector. If we adopt hash-chain seeds, "exhaustion" vanishes
  and this deferred item shrinks to just anti-thrash bookkeeping (don't re-hit the same failing
  seed twice in quick succession) — much simpler.

## 6. Open Questions To Settle Before Any Implementation

1. Scope of "session goes wrong" detectors v1: how many signals ship first? (Proposal: start with
   tool-error clustering + exact-arg-repeat + identical-output-repeat; defer fuzzy/no-progress.)
2. One scalar displayed to users, or detectors+breakers with reasons? (Affects UI investment.)
3. Does health trigger fork an Attempt (execution epoch, full audit) or mutate in-run state?
   Strong lean: every *corrective action* = new Attempt via existing trigger machinery; the
   detector itself mutates nothing outside runtime metrics.
4. Seed support matrix: which providers/base_urls get `seed` sent? Omit silently when unsupported?
5. Interaction with autocontinue daemon: does health-escalation pre-empt it, or does it run
   strictly below it (health handles non-fatal; autocontinue stays fatal-only)? Likely latter.
6. Autonomy boundary: in Plan/chat modes is auto-reseed acceptable, or should low-health always
   surface a questionnaire first (human-in-the-loop floor)? User's stated vision leans autonomous.
7. Where do metrics live: in-memory runner state + inspector? Persisted per attempt for cross-restart
   survival (sessions resume after crash — lost health state on restart = amnesia bug)?
8. Backlog consolidation: fold the existing "Session Health Scoring" backlog TODO into this
   design's decision entry; retire or rewrite it once designed.
9. Naming/vocabulary: add terms (thrash, breaker, intervention ladder?) to `knowledge/vocabulary.md`
   when designing.
10. Test strategy: steerable provider makes detector/ladder unit tests easy (scripted failure
    spirals); e2e with stub sandbox already exists. Seed-effect tests can't assert provider
    behavior — test the *plumbing* (seed appears in request params, attempt config records it).

## 7. Quick Verdict On Viability (as discussed)

- Detection half: highly viable, low-risk, slots into existing runner/event plumbing; mirrors a
  backlog TODO and complements autocontinue without overlap.
- Seed-segment half: viable as *one* intervention, mechanically easy (ChatOpenAI model_kwargs +
  fingerprint-driven RECONFIGURE), but weak as the *sole* correction — must sit in a ladder with
  context-intervention and clean-point retry; replace fixed 4-slices with hash-chain seeds to kill
  the exhaustion cliff.
- Per-segment health bookkeeping: worth doing only in the reduced form (anti-repeat cooldown);
  full bandit-style tracking is speculative until detectors prove which signals carry weight.

---

# PART B — Seamus-Specific Recovery System Design (my proposal)

> Author: Seamus (agent). Kept separate from Part A per user request. Goal stated by user: make
> Seamus maximally **unblocking** — harness performs actions a good human operator would perform
> when facing common agentic stoppers ("continue", "you're misusing this tool, use --offset",
> network retries). Solve the issue class, don't clone Claude/Cursor features.

## B0. Design Frame

**The unblocking contract.** For every stall class there is: (1) a named detector with evidence,
(2) an autonomous first-responder action executed inside seconds-to-turns, (3) an escalation
ladder ending at the human, who is always informed after-the-fact and consulted before-the-fact
only when autonomy boundaries say so. Health score = optional display projection of the machinery,
never the trigger itself.

**Key architectural bets:**

1. **Signals, not scalar** — detectors emit typed `StallSignal`s; triage maps signal classes →
   responders. Explainable triggers beat calibration-sensitive HP meters.
2. **Replay over fork wherever possible** — Seamus checkpoints *every superstep* (`AsyncSqlCheckpointSaver`)
   and has monotonic `rewind:` commits (G1). This means we can surgically undo recent history
   cheaply WITHOUT burning an Attempt epoch or workspace state. The Attempt DAG stays reserved for
   genuinely divergent epochs (crash recovery, config reconfiguration). This split (cheap replay vs
   expensive fork) is the central Seamus-specific insight of this design.
3. **Evidence-carrying corrective messages** — interventions are injected as structured notes
   derived from observed facts ("`execute` called 5× with identical args since event X; last result
   was error Y"). Not vibes, not panic-injection.
4. **Anti-thrash economy** — responder cooldowns + attempt-level intervention budgets; every
   intervention recorded; exhausted budget → human questionnaire (A2UI already exists).
5. **Observation bus placement** — wrap `_handle_stream_events` / add a deepagents middleware so
   ALL signal extraction happens from one place (events + inference stream), independent of what
   triggered it (user message, timer, resume-after-crash).

## B1. Signal Layer — the stall taxonomy

Signals fall into five families. Each has a v1 detector sketch using ONLY data Seamus already has
(`thread_events`, resolved message stream, todos store, artifacts dir mtimes/git state, sandbox exec
results):

### Family 1: Infra transients (harness-side, zero model involvement)
- `InfraTransient{tool_or_call, kind: timeout|connection_reset|rate_limit|container_unavailable}`
- Detector: classify failed tool/exec results + provider exceptions by pattern (existing steerable
  presets give us a ready vocabulary: network timeout, quota, rate limit, auth, 5xx).
- Distinguishing feature vs generic health systems: Seamus knows infra state precisely — sandbox
  lifecycle events, container recreate, ollama pre-load/probe, Gitea/outbox failures are all
  observable locally. We don't have to guess from LLM-visible symptoms.

### Family 2: Model-side loops (the classic thrash)
- `IdenticalCallLoop{name, args_hash, count, window}` — exact `(tool, canonical_args)` repeat ≥N.
- `NearRepeatLoop{name, delta_evidence}` — same tool, near-identical args (token/edit-distance
  similarity) M times — catches "tiny variation, same failure" sed-like cycling.
- `IdenticalOutputCycle{n_consecutive_same_output, hash}` — different calls, byte-identical results.
- `EmptyOrRefusalSpin{k consecutive empty/reasoning-only/no-tool-call completions}` — visible via
  the non-event/synthetic-message table in knowledge/inference_history.md (empty-content AIMessages,
  reasoning-only spans). Cheap to detect from AG-UI event gaps.
- `ToollessSilenceTurn` — completion produced nothing actionable where progress expected.

### Family 3: Progress stagnation (Seamus-unique strength — filesystem truth)
Most agent frameworks see only text. Seamus sees the WORKSPACE and the SANDBOX:
- `WorkspaceStagnation{n_turns_no_diff}` — no mtime/content change under session `data/`, `artifacts/`,
  `/workspace`, mounted project repos across N productive-looking turns. Uses git status/diff cache
  (`diff_cache` table exists!) — near-zero cost.
- `SameMistakeSignature[K attempts_same_failing_test]` — test/build command rerun producing
  semantically identical failure output K times (normalize: strip paths/timestamps/line numbers).
  This is the #1 real-world unblocker: agents loop on compile/test errors forever. Detecting
  "same error signature" directly is cheaper and truer than counting tool errors.
- `TodoPlanStall` — plan phase stuck: same todo WIP'd repeatedly without completion; discuss→make
  transition spinning on questionnaire churn. Todos are persisted per-thread already.
- `ArtifactChurn` — make_artifact/questionnaire regenerated many times without proceed/click
  interaction (plan review loops burning tokens). Artifacts have manifests + interactions dir.

### Family 4: User-intent stalls (literally the definition of "unblocking")
- `ContinueNeeded` — run ended waiting-but-nothing-waited-for: graph drained mid-task, or final
  bubble was a question/clarification that blocks progress while user is AFK. Harness answers
  "continue" itself by resuming with a bounded synthetic continuation nudge (see R-Nudge).
- `AmbiguityBlockedOnUser` — agent explicitly asks user something AND session would idle; policy
  decides answer-it-myself-vs-wait based on reversibility + mode (chat: conservative wait + gentle
  prompt; execute-phase: auto-answer from repo conventions when safe).
- `PausedComposerDrain` — paused-state semantics already exist (`_cancel_pending_tool_calls_for_interruption`);
  recovery-after-pause is another stall class (resume cleanly, don't double-execute tools).

### Family 5: Environment drift (sandbox/repo specific)
- `EnvBroken{kind}` — binary missing post-recreate, toolchain reconciliation lagged, stale git lock
  (recovery decision 0067 exists!), external repo mount broken, credentials rotated/expired
  (vault watch exists — wire its failure events INTO the signal bus).
- `ProviderDowntime` — sustained 5xx/auth from provider endpoint; backoff+hold, not model thrash.

v1 cut suggestion: ship F1 fully (cheap, deterministic), F2 identical+output+empty-spin, F3
stagnation + same-mistake-signature, F4 ContinueNeeded. Defer fuzzy near-repeat and artifact-churn
to v2 once base rates are known.

## B2. Responder Catalogue (ordered by invasiveness; each = one named unit)

Naming convention below; details per responder in B3.

| ID | Responder | Acts on | Invasiveness | Cost |
|----|-----------|---------|--------------|------|
| R0 | `BackoffHold` | F1 infra, F5 provider | none to conversation | ~0 |
| R1 | `EnvRepair` | F5 env drift | none to conversation | low |
| R2 | `EvidenceNote` | F2 loops, F3 mistakes | inject note into next inference context | ~0 |
| R3 | `HistoryPrune` | poisoned-prefix spirals | rewrite recent thread tail at checkpoint level | medium |
| R4 | `CleanPointRetry` | proven-poisoned span | fork/replay from earlier cut point | high-ish |
| R5 | `ResampleKick` | sampling attractor | new seed / temperature bump → RECONFIGURE attempt | high |
| R6 | `ToolkitSwap` | the tool IS the trap | disable offending tool temporarily | high |
| R7 | `ConsultHuman` | everything above failed | A2UI questionnaire + pause | UX hit |
| R8 | `FailClean` | unrecoverable | FAILED + rich diagnostic → autocontinue handoff | terminal |

Design rules:
- Every responder declares `{signals_it_answers, success_metric, budget_per_attempt, cooldown}`.
- Triage runs cheapest-first within the matched family; escalates only on measured non-improvement
  (success metric evaluated at NEXT observation boundary, e.g. did diff appear? did error signature change?).
- All interventions emit events into `thread_events` so they render in UI and survive branching/replays.
  Synthetic indicator follows existing `SYNTHETIC_MESSAGE_INDICATOR` conventions.

### R0 BackoffHold
Exponential+jitter hold before retrying transient-class failures; holds session in AWAITING state
without consuming inference. Fixes rate-limit spirals invisibly. Needs no new persistence.

### R1 EnvRepair
Deterministic repair playbook keyed by `EnvBroken.kind`: restart/recycle sandbox container, re-run
toolchain reconciliation, clear stale git locks (mirror 0067 logic), re-probe ollama, refresh vault
tokens. NO model involvement — pure ops. Then re-dispatch the interrupted turn. This category alone
probably eliminates a large share of "session went weird" reports because environments rot silently.

### R2 EvidenceNote (the workhorse)
Compose a short structured note from the triggering signal's evidence fields and inject it into the
inference context ahead of the next call (via existing middleware layering — DynamicSystemPrompt or
a dedicated InjectionMiddleware writing through update_state like `_seed_thread_overlap` does, so it
lands correctly in checkpoint history and honors INV-078 fidelity rules). Template discipline:
FACTS (what happened, counts, hashes) + CONSTRAINT (do not repeat this exact action) + OPTIONS
(one concrete alternative derived from actual API surface, e.g. "use offset parameter"; generated
by cheap templating over tool schema, NOT by asking the LLM — determinism + speed). Optionally a
micro-daemon variant later (gpt-oss-20b style) IF templated options prove too dumb; start templated.

### R3 HistoryPrune (checkpoint surgery without epoch burn) ★ Seamus-specific
When the same failing pattern saturated recent context (e.g. 15 near-identical error ToolMessages),
the prefix itself biases repetition. Use `update_state`/checkpointer primitives (already used for
overlap seeding) to REPLACE the noisy tail segment with a compact summary placeholder ("[5 failed
attempts at `pytest tests/x` omitted — see attempt log]") preserving tool-call balance rules
(every surviving AIMessage(tool_calls) keeps its ToolMessage — atomic boundary rule from
inference_history.md §2). No Attempt fork, no rewind commit, no timeline divergence marker — the
conversation just gets healthier mid-flight. Riskiest responder → gate behind confidence threshold +
budget; always paired with R2 note explaining what was pruned and why. Must respect REQ-063/INV-078
auditability: original bytes remain recoverable from prior checkpoints (they're immutable rows!).

### R4 CleanPointRetry ★ two modes thanks to checkpointing
Mode A (**replay**, default): roll thread state back to last clean superstep BEFORE the bad
segment (LangGraph checkpoints make this a read-old-checkpoint operation; optionally prune forward
writes via update_state chain). Same Attempt, same epoch — feels like the model simply forgot its
mistakes. Mode B (**fork**, escalation): if replay repeats the failure identically, escalate to a
real `RETRY` Attempt fork at the autocontinue-style cut point (new ATTEMPT_TRANSITION marker, full
provenance). Replay-first/fork-second minimizes epoch proliferation while keeping audit honesty.

### R5 ResampleKick (evolved seed idea)
Config field grows from `seed_segment:int∈[1..4]` to `resample_k:int≥0` per-attempt counter;
effective `seed = int(H(session_id ‖ "resample" ‖ k)) % RANGE`. Unbounded, deterministic, auditable
via attempt config snapshot; combined WITH R2/R3 (never standalone) since same-context resampling
correlates. Temperature/top_p bump available as alternate lever through the same fingerprint path
if providers ignore seeds. Sent only when format/provider supports (steerable: no-op; record
capability matrix in knowledge doc).

### R6 ToolkitSwap
Temporarily add offending tool name to runtime-effective `disabled_tools` for the remainder of the
attempt (config overlay, restored on success/new attempt), plus R2 note naming the ban and nudging
alternative tools/skills. Blast radius contained to one attempt; UI shows active bans via inspector.

### R7 ConsultHuman
Generate A2UI questionnaire artifact: diagnosis chips (which signals fired, evidence), tried-actions
log with outcomes, enumerated choices ("keep going", "retry from here", "I'll fix the env myself",
"abort"). Session pauses awaiting click (wait_for_click exists). Policy gates when this fires
automatically vs only-on-budget-exhaustion (B4).

### R8 FailClean
Mark attempt FAILED w/ structured `failure_reason` including full signal/intervention history;
invoke existing autocontinue evaluation as designed (fatal-only lane untouched). Never silent.

## B3. Orchestration: the Stall Supervisor

One component owning triage+lifecycle (runner-side service, mirroring how daemons attach today but
LIVE during turns rather than post-mortem):

```
observation bus ──► classifier(rules, synchronous, <1ms) ──► StallCase{signals[], severity}
      ▲                                                        │
      │                                                 triage table (per-class ordered responders)
  event/tool/todo/                                                          │
  checkpoint taps                                                   responder dispatch (w/ budget check)
                                                                           │
                                                                   outcome watcher ──► success? resolve
                                                                                       else escalate/cooldown
```

State model: `StallCase` objects live in-memory per active run; resolved cases archived into attempt
metadata (persisted lightly — JSON column or dedicated small table; restart-safety requirement from
Part A open-question #7 → persist OPEN cases + intervention ledger only, recompute rest lazily).

Concurrency notes: supervisor reacts between supersteps (never mid-graph-node); respects pause/kill
semantics (pause drains pending tools first — reuse interruption pipeline); multiple simultaneous
StallCases merged when same family (avoid duplicate competing interventions).

Budget/economy defaults (tunable constants, documented in decisions entry):
- Per attempt: max ~3 interventions total, per-responder caps (R2≤4, R3≤1, R4-A≤2, R4-B≤1, R5≤3...).
- Cooldowns: identical signal re-fire requires intervening success OR different responder.
- Global session cap before forced R7 consult (prevents infinite auto-ladder across attempts).
- Success metrics per family: F2→action variety changes/error clears; F3→diff appears OR error signature
  changes OR todo completes; F1/F5→next op succeeds; F4→turn produces substantive output.

## B4. Autonomy Boundary Policy (answers Part A Q6 concretely)

Tiered by action reversibility & blast radius:
- **Always-auto**: R0, R1, R2 (+ informational UI badges). Invisible-to-rarely-visible wins.
- **Auto-with-visibility**: R3, R4-A(replay), R5, R6 — execute autonomously, render markers,
  reversible by user ("Undo intervention?" button could pop the pre-intervention checkpoint).
- **Ask-first**: R4-B fork (creates visible epoch), R7 obviously. But ALSO allow session/user-level
  override `autonomy: {auto_forks: bool}` in system settings for power users wanting full autonomy.
- Plan-mode discipline preserved: in `plan/discuss|make`, prefer ask-first for anything touching
  plan artifacts; in `plan/execute` and chat, lean autonomous (execution intent already granted).

## B5. Why This Beats Generic Approaches For Seamus Specifically

1. **Every-superstep checkpoints + monotonic rewinds** → mid-flight healing (R3/R4-A) without epoch
   spam. Frameworks lacking durable fine-grained snapshots can only offer blunt full-retry.
2. **Filesystem-as-truth** (workspace dirs, git cache, artifacts manifests) gives progress signals
   text-only harnesses cannot compute (F3). An agent editing files wrongly forever reads "healthy"
   to error-counters; reads "dead" to us.
3. **Local ops visibility** (sandbox lifecycle, toolchain reconcile, vault, outbox, gitea) makes
   infra-vs-model attribution reliable instead of inferential (F1/F5 + R1).
4. **Attempt DAG + fingerprint/RECONFIGURE + UI markers** give free audited execution of R5/R6/B-mode.
5. **Steerable provider + scripted e2e stubs** mean the ENTIRE detector/responder suite is testable
   deterministically offline — build spiral scenarios as fixtures, assert correct escalations.
6. **A2UI artifacts** give a purpose-built consultation channel (R7) instead of bolting on custom UI.
7. **LMXML middleware stack** provides principled injection points for EvidenceNotes respecting
   prompt architecture decision 0018 (dynamic system prompt composition) rather than raw string-spam.

Explicitly NOT copying: no proprietary "computer-use reflexes", no cloud telemetry dependency
(logfire optional/local-friendly), no opaque learned policies — everything here is inspectable rules
with typed evidence, fitting Seamus's ownership philosophy ("fully own and can customize").

## B6. Staged Rollout Sketch (for future planning, NOT committing now)

- **Stage 0 (observability only)**: signal bus + classifiers + inspector display + logging. Zero
  interventions. Collect base rates on real sessions. Ship first behind no flag risk-wise.
- **Stage 1 (passive responders)**: R0, R1, R2, ContinueNeeded handling. Biggest unblock-per-effort.
- **Stage 2 (active healing)**: R3 prune, R4-A replay w/ tight budgets + undo affordance.
- **Stage 3 (epoch-aware)**: R4-B forks, R5 resample kick, R6 toolkit swap; fold health-score UI if
  still wanted after seeing Stage-0 data.
- **Stage 4 (policy tuning + deferred items)**: autonomy overrides, near-repeat fuzziness,
  per-segment/per-k performance memory (Part A §5.4 reduced form), possible micro-daemon option-gen.

Each stage independently shippable and revertible; stages gated on measured precision/recall from
prior stage logs (prevents deploying detectors nobody trusts).

## B7. Risks & Honest Unknowns

- False positives waste tokens/user patience badly → precision matters more than recall early;
  hence Stage-0 measurement culture + conservative thresholds initially.
- Checkpoint surgery correctness (R3/R4-A) brushes against REQ-063/INV-078 invariants → needs
  dedicated invariant-tests before enabling by default; worst case drop to fork-always (R4-B).
- Providers may mutate behavior unpredictably around injected notes (prompt sensitivity varies);
  mitigated by templated minimal notes + measurement.
- Budget arithmetic could still ping-pong across attempts (session-wide counters mitigate);
  empirical tuning expected.
- Some stalls are CORRECT behaviors (legitimately blocked awaiting user input ≠ bug). Taxonomy must
  encode "waiting-by-design" states distinctly from stalls — pause/wait statuses already exist and
  must be excluded from signal windows.

## Changelog (Part B)

- 2026-12-07: Full design draft captured after user requested independent Seamus-targeted design
  prioritizing unblocking goal. Open for iteration.

---

# PART C — Cross-Cutting Integration (how A and B compose)

Key decisions this section commits to for future planning:

1. **Adopt Part B taxonomy + responders as the target architecture**, folding seed-segment idea
   into R5 (ResampleKick with hash-chain derivation per §B3/R5 above). Retire fixed [1..4] slices.
2. **Health score becomes optional projection**, not trigger. UI can show EWMA-derived meter fed
   by signal severities if desired post-Stage-0 data.
3. **Checkpoint surgery first, epoch fork second**: replay-based healing minimizes Attempt clutter
   while preserving auditability through event logging + prior checkpoints.
4. **Filesystem truth drives progress detection** uniquely for Seamus; don't copy text-only frameworks.
5. **Autonomy tiers**: auto-invisible wins vs auto-with-visibility vs ask-first mapped to reversibility.
6. **All interventions visible in UI via existing synthetic markers**; user undo affordance planned.
7. **Measurement culture**: Stage-0 observability before any active intervention ships.

Open question refined from Part A: "does low health pause-and-prompt or act?" → Answer depends on
responder class (§B4); see tier table there. Default posture leans autonomous for reversible actions,
consultative for destructive ones.