# CLIO Cancellation Semantics

CLIO exposes session cancellation through `POST /v1/sessions/{sid}/cancel`.
The endpoint is intentionally truthful about what it can and cannot stop.

## Levels

`turn_boundary`

- Cancellation was requested before provider or tool work started: while the
  message was being admitted, or while the turn was being prepared (transcript
  persist, `turn.started`, enrichment/memory-search, context frame,
  `UserPromptSubmit` hooks).
- CLIO skips the agent turn, and settles it like any other cancelled one: the
  reply completes with `stop_reason="cancelled"`, `message.completed` is
  published and the session ends `cancelled`.
- The preparation checks the turn's cancel token before every step and stops
  immediately — no further semantic events, no further RPCs, and an
  already-running `UserPromptSubmit` hook subprocess is killed (its whole
  process tree). `error_info.details.reason` says how far it got:
  `turn_prologue_never_ran` or `turn_cancelled_during_prologue`.
- The model never read the message, and never will by itself. The person's next
  message withdraws it; their Resume or Restart, or a retry of it, runs it.

`cooperative`

- The active agent or MCP bridge observed CLIO's cancellation checker at a
  safe boundary and returned a structured cancelled turn.
- CLIO has evidence that the observed boundary stopped normal turn progress.

`best_effort`

- CLIO signaled the cooperative checker and cancelled the asyncio task wrapper,
  but provider or tool work may already be running inside an executor thread or
  upstream service that cannot be forcibly interrupted from CLIO.
- The GACT turn settles promptly as `error_info.error="cancelled"`.
- Clients must not treat this as proof that upstream provider/tool execution
  stopped.

`hard`

- Reserved for a future provider/tool path with proven upstream abort support.
- CLIO does not advertise this today.
- This is not a release blocker for the current backend: CLIO closes the issue
  by documenting and testing truthful best-effort semantics rather than claiming
  unproven upstream abort.

## Wire Evidence

Cancelled assistant messages include:

- `error_info.error` — `"cancelled"`
- `error_info.details.execution_cancellation`
- `error_info.details.reason`, when something other than the person's Stop
  cancelled the turn (`server_shutdown`, `run_limit_reached`) or it had not
  started (`turn_prologue_never_ran`, `turn_cancelled_during_prologue`)
- `error_info.details.error_after_stop` and `diagnostic`, when a model or tool
  error landed after the Stop

What the Stop reached is on its own records. The `session.status_changed` event
of the request carries `accepted_tasks_continue`, `composer_autostart`
(whether the future-message queue was paused) and, with `children: "stop"`,
`stopped_children` and `cancellations`. Each task it cancelled keeps
`cancellation_requested_at` and the reason `conversation_stop`. Already
submitted pending steers are not suspended: each starts with its accepted
identity after the cancelled turn releases its slot. The queue pause persists
across those feedback turns and restarts; an explicit idle send resumes the
queue. Stop never deletes either kind of message.

A turn that ran out of its no-progress time is a timeout
(`error_info.error="provider_timeout"`), not a cancellation, even when its
worker could not be ended (`details.worker_detached`).

The message and the task records stay, so a cancellation can be read after the
transient events are gone.

## Current Contract

`/v1/capabilities` advertises:

- `x_clio_cancellation="best_effort"`
- `x_clio_executor_cancellation=false`

That means CLIO can settle the user-visible GACT envelope as cancelled and can
prevent stale successful results from entering the session ledger, but it does
not claim proven hard upstream abort.

## Closure Evidence For Hard-Abort Follow-Up

Tracking issue: https://github.com/iowarp/clio-agent/issues/283

The final backend contract is intentionally **best-effort**, not hard abort:

- executor-thread work may continue after the visible GACT turn has settled as
  cancelled;
- late tool completions after cancellation are rewritten as unsuccessful
  cancellation telemetry, not stale success metadata;
- pre-turn cancellation skips provider/tool execution entirely, and still
  completes the message as cancelled;
- a cancel landing during the off-loop prologue stops it at its next
  cooperative checkpoint (never emitting a later step) and kills an
  already-running `UserPromptSubmit` hook subprocess outright;
- cooperative agents that accept a cancellation callback can stop at safe
  boundaries and report `execution_cancellation="cooperative"`;
- every task a Stop cancels keeps who asked and why on its own record.
