# CLIO from one Python script: an agent, a chain, a graph

Each script here is one file that defines its CLIO agents and runs them, on a demo it
builds itself, so it runs anywhere. Each then checks the result on its own, outside the
agents, and prints a verdict.

| Script | Pattern | What it does |
| --- | --- | --- |
| [`triage.py`](triage.py) | one agent ([Flue](https://github.com/withastro/flue)'s triage example) | reproduces a bug, finds the root cause, fixes it with a test |
| [`own_server.py`](own_server.py) | an agent on a server of its own | runs without the write fence, with its own settings, and leaves the server up for the next run |
| [`barebone.py`](barebone.py) | a model with nothing added | answers a question with no tools and no CLIO instructions, in one model call |
| [`own_content.py`](own_content.py) | one agent with its own instructions, [skill](lab_report/SKILL.md), [MCP server](stats_server/main.py) and subagent | writes up an instrument run the way the lab's skill says |
| [`own_tools.py`](own_tools.py) | one agent with tools and hooks that run in the script | the agent calls a function of the script, and the script's hook refuses one of the agent's commands |
| [`typed_result.py`](typed_result.py) | one agent with a typed result | returns a Python object checked against a type, and shows what a result that cannot be met looks like |
| [`settings.py`](settings.py) | one agent with its own tool and model settings | a reviewer that cannot run or change anything, and an analyst that works only by writing scripts; prints who chose each setting |
| [`sandbox.py`](sandbox.py) | one agent with its own sandbox | lets a build write one extra folder, see chosen variables and reach listed hosts, and shows a refused host |
| [`outside_world.py`](outside_world.py) | one agent with data and a key | reads an attached folder and calls [a server](gauge_registry/) with a key saved by `clio-agent setup` |
| [`attended.py`](attended.py) | one agent the script answers | answers the agent's questions and permission requests from two functions in the script |
| [`remote_ssh.py`](remote_ssh.py) | an agent on another machine | starts CLIO on a host over SSH, runs there, and stops it |
| [`manage_server.py`](manage_server.py) | no agent: the server itself | installs a marketplace, lists what the server can run, adds a schedule and a permission rule |
| [`chain.py`](chain.py) | a chain (LangChain's `a \| b \| c`) | survey, draft and edit agents write release notes from git history |
| [`graph.py`](graph.py) | a graph (LangGraph's `StateGraph`) | routes a request to a bug, feature or question branch, reviews in parallel, revises until approved |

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

Run one. Each script's model is `ClaudeCode("claude-sonnet-5-5")`: the Claude Code CLI
signed in on this machine, so no API key is needed.

```bash
uv run python examples/sdk/triage.py
```

```bash
uv run python examples/sdk/chain.py
```

```bash
uv run python examples/sdk/graph.py
```

Any other provider in CLIO works the same way. Change the model in a script, for example to
`Anthropic("claude-sonnet-5-5")`, which reads `ANTHROPIC_API_KEY` from the environment, or
pick one on the command line (all three take `--model`):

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

```python
class Triage(Standard):
    """A bug triager that reproduces a report, finds its root cause and fixes it with a test."""

    model = ClaudeCode("claude-sonnet-5-5")
    conversation = "coding"
    max_turns = 60

result = Triage.run(request, workspace=repo, model=args.model)
```

### What you will see

The banner, the agent's report, then the script's own check:

```text
clio: started a CLIO server on port 17800 (this script owns it) in 6.2 s.
clio: agent      script/triage  (standard)
clio: model      claude_code/claude-sonnet-5-5          class:Triage
clio: workspace  /tmp/clio-triage-x1y2                  run
clio: limits     60 turns                               class:Triage
clio: nobody is asked: permissions are granted (deny rules apply), questions get "not available".

== Agent report (completed)
...
modified: durations.py (+1 -1)

== Independent check: python -m unittest -v
...
parse_duration('1h30m') = 5400 (expected 5400)

VERDICT: fixed and verified (cost $...)
```

The agent gets the report and the test command, and nothing about how to go about it. The
exit code is 0 only when the agent finished and the independent check passed.

### What happens underneath

- **The agent** is the `Triage` class: CLIO's `Standard` agent under a new name and role.
  `plugins = [...]` adds to what `Standard` carries and `without = [...]` drops from it,
  with plugins imported from `clio.marketplace.default`. The class is sent to CLIO as data
  and runs there as `script/triage`. Change it and run again: the new definition replaces
  the old one.
- **The server.** If CLIO is already running (the desktop app), the script attaches to
  it, and the runs are sessions in that CLIO. Otherwise it starts a CLIO server, and that
  server stops when the script ends. `Triage(on=...)` chooses another
  (`clio.deploy`: `Local`, `Remote`).
- **The settings** (`model`, `conversation`, `max_turns`, ...) are attributes of the class,
  arguments of an instance, or arguments of one run; the nearest wins. The banner and
  `result.settings` say who gave each. The model chosen in the app stays the app's.
- **Nobody is asked anything.** Permissions are granted for the run, and a question the
  agent asks is answered "the user is not available". Your own deny rules still apply.

### Compared with Flue

| Flue | CLIO (`triage.py`) |
| --- | --- |
| `export function Triage()` | `class Triage(Standard)` |
| `useModel('anthropic/claude-sonnet-4-6')` | `model = Anthropic("claude-sonnet-5-5")` |
| `useSandbox(local())` | the workspace folder, under CLIO's OS write fence |
| `useSkill(...)`, `useTool(...)` | what `Standard` carries, plus `plugins = [...]` |
| the function's returned prompt | the docstring (the role) and the prompt given to `run` |
| run with the `flue` CLI | `python triage.py` |

## chain.py: a chain

LangChain composes steps with `|`, each fed the last one's output. In CLIO the chain is
a `Workflow`: its steps name the agent that runs them and the earlier results they read
(`$survey`, `$draft`; `$task` is the request).

```python
CHAIN = Workflow(steps=[
    Step("survey", ReleaseSurveyor, input="$task\n\nList every commit in that range ..."),
    Step("draft", ReleaseWriter, input="Draft release notes for users from these findings:\n\n$survey", after=["survey"]),
    Step("edit", ReleaseEditor, input="Edit these release notes to the house style ...\n\n$draft", after=["draft"]),
])
with clio.connect(workspace=repo) as client:
    for event in client.stream_workflow(CHAIN, "Release notes ...", model=MODEL, max_turns=40):
        ...
```

Unlike a LangChain chain, which runs in the script, the CLIO server runs the workflow as
one job, so the script needs a client: `clio.connect()` attaches to CLIO or starts it, and
`workspace=` is the folder the client's runs work in. Each step is a task you can watch in
CLIO, stop, or resume after a restart, and steps with no dependency between them run at
the same time. `run_workflow` returns the result. `stream_workflow` also yields each step
as it starts and finishes:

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
| `chain.invoke(input)` | `client.run_workflow(CHAIN, task)` |
| `chain.stream(input)` | `client.stream_workflow(CHAIN, task)` |
| `RunnableParallel` | steps that do not wait on each other run at the same time |

The demo cost $0.42 with Sonnet. For your own repository:
`chain.py --repo ~/src/app --since v2.3`, which writes RELEASE_NOTES.md there.

## graph.py: a graph that branches, fans out and loops

A chain runs the same steps every time. A graph decides its path while it runs, from
its state. `graph.py` takes a request about a small repository and routes it:

```text
                     +-> reproduce -> fix ---+
request -> classify -+-> design -> build ----+-> review: spec || code -+-> END
                     +-> answer -> END       ^                         | issues
                                             +-------- revise <--------+
```

- **A branch.** A classifier agent reads the request and returns its kind. A bug goes
  through reproduce and fix, a feature through design and build, and a question goes to
  an answer and stops without changing any code.
- **A fan-out and a join.** `review` runs two reviewers at the same time, one checking
  behavior and one checking the diff, and approves only when both approve.
- **A loop.** When a reviewer finds issues the code goes back to `revise` and is
  reviewed again, until both approve or `--rounds` (default 3) runs out.

LangGraph runs its graph in your Python process, and so does this script. The state is
a dataclass, each node is a function that runs a CLIO agent, and the edges are a dict
where a function marks a conditional edge:

```python
EDGES = {
    "classify": by_kind,        # conditional: bug | feature | question
    "reproduce": "fix", "fix": "review",
    "design": "build", "build": "review",
    "answer": END,
    "review": after_review,     # conditional: END | revise
    "revise": "review",
}

def by_kind(state, rt):
    return {"bug": "reproduce", "feature": "design", "question": "answer"}.get(state.kind, END)
```

The developer nodes share one CLIO session (`Developer.session(...)`), so a fix
or revision continues the conversation in which the bug was reproduced. The reviewers
start fresh each round and end with a JSON verdict, which `after_review` reads.

Two live runs on the same graph took different paths:

```text
$ python graph.py --demo bug
  node     classify
           kind: bug (... existing code misbehaves.)
  node     reproduce
  node     fix
  node     review
           spec review: approved
           code review: approved
== Path taken: classify -> reproduce -> fix -> review -> END
ok   count_words('') -> 0 (expected 0)
ok   count_words('Done.') -> 1 (expected 1)
...
VERDICT: done and checked                      (cost $0.23)

$ python graph.py --demo question
  node     classify
           kind: question (... without reporting a malfunction or requesting a change.)
  node     answer
== Path taken: classify -> answer -> END
**'well-known' is one word.** In textstats.py, line 7 ...
ok   no file changed
VERDICT: done and checked                      (cost $0.13)
```

`--demo feature` takes the third branch, and `--request "..."` routes your own request.
Each run ends with checks the agents never saw: hidden tests for a bug or a feature,
and for a question, that no file changed.

The loop matters when reviewers disagree. In an earlier version of this script the two
reviewers judged by different standards: one wanted a lone `-` to count as no word, and
the other called that change scope creep. The developer went back and forth, and the
graph stopped at its three-round limit, unapproved, after $1.37. Now both reviewers
judge against the request and the code's docstrings, and the script's verdict says
when the reviewers did not approve.

| LangGraph | CLIO (`graph.py`) |
| --- | --- |
| `StateGraph(State)` | the `State` dataclass |
| `add_node("review", review)` | `NODES`, each node a function that runs a CLIO agent |
| `add_edge`, `add_conditional_edges` | `EDGES`, a function for a conditional edge |
| `Send` to parallel nodes, then a join | `review` runs two agents at once and joins their verdicts |
| a node's model call | `Classifier.run(...)`: a whole agent, with tools |
| a thread's memory | a `Developer.session(...)` the nodes keep using |
| `graph.invoke(state)` | `run_graph(State(request=...), rt)` |

If the script stops, the graph stops, though each agent's session stays in CLIO. To make
the graph itself durable, write it as a `Flow` in a plugin. CLIO then runs it on the
server and resumes it after a restart: `async def forward(self, task, ctx)`, with
`ctx.call` for a node, `ctx.gather` for parallel nodes, and Python `if` and `while` for
the edges.

## How the chain and the graph differ

| | `chain.py` | `graph.py` |
| --- | --- | --- |
| Path | fixed before it runs: survey, draft, edit | chosen while it runs, from the state |
| Branches | none | the classifier picks one of three |
| Loops | impossible: a `Workflow` with a cycle is refused | revise and review again until approved |
| Parallel work | steps that do not wait on each other | two reviewers, joined |
| Who runs it | the CLIO server, as one durable job | this script, node by node |

## Known issue

With `--model claude_code/claude-haiku-5-5`, the triage task twice stalled
for over ten minutes waiting on the model, while Sonnet finished in about 30 seconds.
Use Sonnet for this demo.
