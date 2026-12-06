# CLIO from one Python script: an agent, a chain, a graph

Each script here is one file that defines its CLIO agents and runs them, on a demo it
builds itself, so it runs anywhere. Each then checks the result on its own, outside the
agents, and prints a verdict.

| Script | Pattern | What it does |
| --- | --- | --- |
| [`triage.py`](triage.py) | one agent ([Flue](https://github.com/withastro/flue)'s triage example) | reproduces a bug, finds the root cause, fixes it with a test |
| [`chain.py`](chain.py) | a chain (LangChain's `a \| b \| c`) | survey, draft and edit agents write release notes from git history |
| [`graph.py`](graph.py) | a graph with a loop (LangGraph's `StateGraph`) | implement, review, revise until a reviewer approves |

## Run them

You need Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and git. The `clio`
module used here is on the `develop` branch; until the next release, run it from a
checkout:

```bash
git clone --branch develop --recurse-submodules https://github.com/iowarp/clio-agent.git
```

```bash
cd clio-agent && uv sync --extra claude-code
```

Run one. Each script's `MODEL` is `ClaudeCode(model="claude-sonnet-5-5")`: the Claude
Code CLI signed in on this machine, so no API key is needed.

```bash
uv run python examples/sdk/triage.py
```

```bash
uv run python examples/sdk/chain.py
```

```bash
uv run python examples/sdk/graph.py
```

Any other provider in CLIO works the same way. Change `MODEL` in a script, for example
`Anthropic(model="claude-sonnet-5-5", api_key="sk-ant-...")` (leave out `api_key` to read
`ANTHROPIC_API_KEY` from the environment), or pick one on the command line (all three
take `--model`):

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

```bash
uv run python examples/sdk/triage.py --model anthropic/claude-sonnet-5-5
```

To triage your own repository, give it the repository, the report and its test command:

```bash
uv run python examples/sdk/triage.py --repo ~/src/myapp --issue "Export drops the last row" --tests "pytest -q"
```

The script edits that repository's working tree and leaves the changes uncommitted.

## triage.py: one agent

### What you will see

```text
clio: started a CLIO server on port 17800 (model provider: claude_code, claude-sonnet-5-5).
clio: nothing will be asked: every permission is granted ...
== Agent report (completed)
**Root cause.** durations.py line 11 ... `total = ...` overwrote the sum instead of adding to it.
**Fix.** total += int(amount) * UNITS[unit], plus test_compound_units_are_summed ...
Model: claude_code/claude-sonnet-5-5; tokens: 346566; cost: $0.16
== Independent check: python -m unittest -v
Ran 2 tests ... OK
parse_duration('1h30m') = 5400 (expected 5400)
VERDICT: fixed and verified
```

It takes under a minute with Sonnet. The exit code is 0 only when the agent finished
and the independent check passed.

### What happens underneath

- **The agent** is the `Triage` class at the top of the script: an identity (`role`) and
  the plugins it carries, named by id (`workspace`, `shell`, `web`, `delegation`). The
  client sends that definition, as data, to CLIO, which checks that every plugin
  resolves and runs it as `script/triage`. It then also shows in CLIO's agent list.
  Change the class and run again: the new definition replaces the old one.
- **The server.** If CLIO is already running (the desktop app), the script attaches to
  it, and the runs are sessions in that CLIO. Otherwise it starts a CLIO server, and that
  server stops when the script ends.
- **The model.** `MODEL` is the model the script's runs use. `clio` has one class per
  provider in CLIO's catalog (`ClaudeCode`, `Anthropic`, `OpenAI`, `OpenRouter`,
  `LMStudio`, `Ollama`, ...), each taking only what that provider needs: `ClaudeCode`
  takes just the model, `Anthropic` also an `api_key` (else `ANTHROPIC_API_KEY`). A
  server the script starts gets it, with its key, in that server's environment only.
  The model chosen in the app stays the app's default.
- **Nobody is asked anything.** Permissions are granted for the run, and a question the
  agent asks is answered "the user is not available". Your own deny rules still apply.

### Compared with Flue

[Flue](https://github.com/withastro/flue)'s triage example defines the agent and its
prompt in one TypeScript function: model, sandbox, skills and tools. `triage.py` is the
CLIO equivalent, also in one file:

| Flue | CLIO (`triage.py`) |
| --- | --- |
| `import { ... } from '@flue/runtime'` | `from clio import Agent, ClaudeCode, ClioClient, ClioOptions` |
| `export function Triage()` | `class Triage(Agent)` |
| `useModel('anthropic/claude-sonnet-4-6')` | `Anthropic(model="claude-sonnet-5-5")` |
| `useSandbox(local())` | the workspace folder, under CLIO's OS write fence |
| `useSkill(...)`, `useTool(...)` | `plugins = Agent.plugins + ["workspace", "shell", ...]` |
| the function's returned prompt | `TASK` |
| run with the `flue` CLI | `python triage.py` |

Plugins are named, not written, in the script: the class picks from what CLIO has
installed (the + menu in CLIO lists them). A new tool or skill is written as a plugin.

## chain.py: a chain

LangChain composes steps with `|`, each fed the last one's output. In CLIO the chain is
a `Workflow`: its steps name the agent that runs them and the earlier results they read
(`$survey`, `$draft`; `$task` is the request).

```python
CHAIN = Workflow(steps=[
    Step("survey", Surveyor, input="$task\n\nList every commit in that range ..."),
    Step("draft", Writer, input="Draft release notes for users from these findings:\n\n$survey", after=["survey"]),
    Step("edit", Editor, input="Edit these release notes to the house style ...\n\n$draft", after=["draft"]),
])
for event in clio.stream_workflow(CHAIN, "Release notes for the changes since tag v1.0."):
    ...
```

Unlike a LangChain chain, which runs in the script, the CLIO server runs the workflow as
one job. Each step is a task you can watch in CLIO, stop, or resume after a restart, and
steps with no dependency between them run at the same time. `run_workflow` returns the
result. `stream_workflow` also yields each step as it starts and finishes:

```text
  started  survey
  done     survey (completed)
  started  draft
  done     draft (completed)
  started  edit
  done     edit (completed)
== Independent check: RELEASE_NOTES.md
ok   at most 120 words (50)
ok   cites 70b11ed (fix)
ok   leaves out d589826 (refactor)
ok   cites e51e670 (feat)
VERDICT: release notes written to the house style
```

| LangChain | CLIO (`chain.py`) |
| --- | --- |
| a runnable per link (prompt, model, parser) | an `Agent` class per link, with its own plugins |
| `survey \| draft \| edit` | `Workflow(steps=[Step(...), ...])`, `$step` for an earlier result |
| `chain.invoke(input)` | `clio.run_workflow(CHAIN, task)` |
| `chain.stream(input)` | `clio.stream_workflow(CHAIN, task)` |
| `RunnableParallel` | steps that do not wait on each other run at the same time |

The demo cost $0.42 with Sonnet. For your own repository:
`chain.py --repo ~/src/app --since v2.3`, which writes RELEASE_NOTES.md there.

## graph.py: a graph with a loop

LangGraph builds a `StateGraph` of nodes and edges, with conditional edges for branches
and loops, and runs it in the script. `graph.py` does the same in plain Python. The
state is a dataclass, the nodes are functions that run a CLIO agent, and the edges are a
dict, where a function marks a conditional edge:

```python
NODES = {"implement": implement, "review": review, "revise": revise}
EDGES = {"implement": "review", "revise": "review", "review": after_review}

def after_review(state, rt):
    if state.approved or state.round >= rt.max_rounds:
        return END
    return "revise"
```

The implementer keeps one CLIO session across the loop (`clio.session(agent=...)`), so a
revision continues its own conversation. The reviewer starts fresh each round, writes
its own checks from the spec, and ends with a JSON verdict that the conditional edge
reads. In a live run the first review found five spec violations (`x²` kept as `x2`,
fullwidth letters, a ligature), the implementer fixed them, and the second review
approved:

```text
  node     implement
  node     review
  verdict  5 issue(s)
           - Rule 3: slugify('x²') expected 'x' (² is not a-z or 0-9), actual 'x2'; ...
  node     revise
  node     review
  verdict  approved
== Graph ended after 2 review round(s): approved
== Independent check: acceptance tests the agents never saw
ok   slugify('Straße',) -> 'strasse' (expected 'strasse')
...
VERDICT: implemented to spec
```

| LangGraph | CLIO (`graph.py`) |
| --- | --- |
| `StateGraph(State)` | the `State` dataclass |
| `add_node("review", review)` | `NODES`, each node a function that runs a CLIO agent |
| `add_edge`, `add_conditional_edges` | `EDGES`, a function for a conditional edge |
| a node's model call | `clio.run(..., agent=Reviewer)`: a whole agent, with tools |
| a thread's memory | a `clio.session(...)` the node keeps using |
| `graph.invoke(state)` | `run_graph(State(), rt)` |

That run cost $0.57. `--rounds N` sets the loop's limit.

The graph runs in the script, as LangGraph's does. If the script stops, the loop
stops, though each agent's session stays in CLIO. To make the loop itself durable, write it as a
`Flow` in a plugin. CLIO then runs it on the server and resumes it after a restart:
`async def forward(self, task, ctx)` with `await ctx.call("reviewer", ...)` in a
`while` loop.

## Known issue

With `--model claude_code/claude-haiku-5-5`, the triage task twice stalled
for over ten minutes waiting on the model, while Sonnet finished in about 30 seconds.
Use Sonnet for this demo.
