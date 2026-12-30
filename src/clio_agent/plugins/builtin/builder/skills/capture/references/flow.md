# Flow

A fixed sequence with fan-out, checks or loops: a pattern that decides its next call
from earlier results (a check-and-retry loop, a debate, a tournament). When the steps
can be listed as data (step, target, inputs, dependencies), a **workflow**
(`run_workflow`) is simpler and needs no code; write a flow when the pattern needs its
own logic.

## Format

`flows = [Debate]` lists a `Flow` class:

- `id`: how it is started (`run_flow(flow="<id>", input=..., options=...)`).
- `description`: what it does, in one sentence a non-specialist understands, then
  `Options:` naming every option.
- `shape`: the steps drawn as a railroad (`sequence`, `choice` for parallel parts,
  `oneOrMore` for a repeat, `optional`, `terminal`). Keep it short and faithful to
  `forward`: it is what the person reads before trusting the plugin.
- class attributes are its options (sizes, which agent plays each part: `self`, an
  installed agent, a subagent, another flow); the caller overrides them with `options`.
- `async def forward(self, task, ctx)` receives the caller's input. Return text, or a
  mapping whose `answer` is what the caller reads.

Each `ctx` call is a task the person can see, stop and cancel: `ctx.call(target, input)`
and `ctx.start(...)` run a subagent, `self`, an installed agent, another flow or a tool;
`ctx.gather([...])` and `ctx.as_completed([...])` run calls together; `ctx.ask(question)`
asks the person; `ctx.step(fn, *args)` records any other side effect; `ctx.workspace` is
the session's folder. Reach nothing else directly (files, network, commands): the person
is shown whatever the code reaches. A failed or cancelled call raises a typed outcome;
catch it to decide what to do.

Decide what happens next from results (a judge's verdict), not a fixed count, when the
pattern calls for it. Leave sizes and bounds open by default: Clio's own limits (subagent
depth and concurrency in the person's settings) and the person's Stop bound every run.
Keep `forward` deterministic given its results: no clock, randomness or I/O outside
`ctx`. After a restart it runs again from the top and re-attaches to the calls it made.

A flow is in a module of its own beside `plugin.py`, because CLIO imports that module alone in
its own process: it may not import the plugin's `requirements`, and every change to it is asked
about. Load `examples/debate-flow/plugin.py` and `examples/debate-flow/debate.py`.
