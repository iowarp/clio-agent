# CLIO SDK: the examples

Each script here is one file that defines its agents and runs them. Most build a small demo
to work on, check the result themselves, outside the agent, and end with a verdict. Their exit
code is 0 only when that went well. The
[website](https://clio.iowarp.ai/docs/python/) explains the features they show.

## The scripts

Run each from the root of a checkout, as [below](#run-them). The commands here leave out
`uv run`.

| Script | What it shows | Run it | What it needs besides a model | Cost it printed |
| --- | --- | --- | --- | --- |
| [`quickstart.py`](quickstart.py) | the README's first script: a tool of the script's own and a typed result | `python examples/sdk/quickstart.py` | nothing | not printed |
| [`coding_peer.py`](coding_peer.py) | have the coder change a repository in a checkout of its own, read what it ran and changed, and land its branch; with `--delegate`, let a general agent decide whether the coder does the work | `python examples/sdk/coding_peer.py ~/src/app "Fix the duration parser" --model ollama/qwen3` | a trusted Git repository, the coder's engine (`clio-coder-fx`), and a model the coder can use: not Claude Code | not printed |
| [`triage.py`](triage.py) | one agent that reproduces a bug, finds the root cause and fixes it with a test | `python examples/sdk/triage.py` | git | $0.22 |
| [`own_marketplace.py`](own_marketplace.py) | plugins: CLIO's by import, and yours from [a marketplace of your own](our_plugins/) | `python examples/sdk/own_marketplace.py` | uv, for the plugin's MCP server | not printed |
| [`compare_models.py`](compare_models.py) | the same question to several models at once, with each one's time and usage | `python examples/sdk/compare_models.py` | nothing | printed per model |
| [`conversation.py`](conversation.py) | a conversation: follow it as it works, steer it, take a step back, try again | `python examples/sdk/conversation.py` | nothing | not printed |
| [`survey_data.py`](survey_data.py) | data that is not in the agent's folder, and the compute sites this CLIO reaches | `python examples/sdk/survey_data.py` | nothing for the demo folder | not printed |
| [`nightly_job.py`](nightly_job.py) | an agent run from a scheduler, with an exit code that says who has to act | `python examples/sdk/nightly_job.py ~/src/app` | a project folder | not printed |
| [`barebone.py`](barebone.py) | a model with nothing added: no tools, no CLIO instructions, one model call | `python examples/sdk/barebone.py` | nothing | not printed |
| [`own_content.py`](own_content.py) | an agent with its own instructions, [skill](lab_report/SKILL.md), [MCP server](stats_server/main.py) and subagent writes up an instrument run | `python examples/sdk/own_content.py` | uv, and network for the MCP server's packages | not printed |
| [`own_tools.py`](own_tools.py) | the agent calls functions of the script, and the script's hooks refuse a command and send the agent back to work | `python examples/sdk/own_tools.py` | nothing | not printed |
| [`typed_result.py`](typed_result.py) | a result as a Pydantic object, then a list from the same conversation | `python examples/sdk/typed_result.py` | nothing | not printed |
| [`settings.py`](settings.py) | a reviewer that cannot run or change anything, or with `--code-mode` an analyst that works only by writing scripts; prints who chose each setting | `python examples/sdk/settings.py` | nothing | not printed |
| [`sandbox.py`](sandbox.py) | a build that may write one extra folder, see chosen variables and reach listed hosts; `--offline` allows no host | `python examples/sdk/sandbox.py` | a system with a [write fence](https://clio.iowarp.ai/docs/python/sandbox-and-network/), to enforce the limits | not printed |
| [`outside_world.py`](outside_world.py) | an attached data folder, and a key saved once for [a server](gauge_registry/) the agent calls | `clio-agent setup examples/sdk/outside_world.py`, then `python examples/sdk/outside_world.py` | uv, and network for the server's packages; any text as the demo's key | not printed |
| [`attended.py`](attended.py) | two functions of the script answer the agent's questions and permission requests | `python examples/sdk/attended.py` | nothing | not printed |
| [`serve_agent.py`](serve_agent.py) | offers an agent to any A2A client at an address, or to an editor over ACP | `TRIAGE_TOKEN=... python examples/sdk/serve_agent.py --port 9100`, or `--acp` as an editor's command | nothing | not printed |
| [`own_peers.py`](own_peers.py) | defines an agent at an address as a peer in the script itself, asks it directly, and with `--delegate` lets a general agent decide whether to hand the report to it | `TRIAGE_TOKEN=... python examples/sdk/own_peers.py "parse_duration('90') returns 0"`, with `serve_agent.py` running | an A2A agent to talk to, such as `serve_agent.py --port 9100` | not printed |
| [`own_server.py`](own_server.py) | an agent on a server of its own, without the write fence, that stays up for the next run | `python examples/sdk/own_server.py` | nothing | not printed |
| [`remote_ssh.py`](remote_ssh.py) | starts CLIO on another machine over SSH, runs an agent there on a folder of that machine, and stops it | `python examples/sdk/remote_ssh.py HOST FOLDER` | `ssh HOST` that works without a prompt; `ANTHROPIC_API_KEY` here, unless you give `--model` | not printed |
| [`manage_server.py`](manage_server.py) | no agent: installs a marketplace, lists what the server can run, adds a schedule and a permission rule; `--undo` removes them | `python examples/sdk/manage_server.py MARKETPLACE --workspace FOLDER` | a marketplace's folder; no model | none: it runs no agent |
| [`chain.py`](chain.py) | a chain: survey, draft and edit agents write release notes from git history | `python examples/sdk/chain.py` | git | $0.42 |
| [`graph.py`](graph.py) | a graph: routes a request to a bug, feature or question branch, reviews in parallel, revises until approved | `python examples/sdk/graph.py` | git | $0.13 for a question, $0.23 for a bug |

- **The model.** `coding_peer.py` uses the server's model unless given `--model`; with `--delegate`, `--coder-model` is the coder's.
  Choose a provider that CLIO Coder supports directly and sign in through CLIO if required.
  The coding engine uses that sign-in, not CLIO's model proxy.
  `remote_ssh.py` uses Claude Sonnet with a key. The others that run an agent
  use the Claude Code CLI signed in on this machine: `barebone.py` runs Haiku, the rest Sonnet.
- **The costs** are what the script printed in one of our runs, on the Claude Code CLI with
  Sonnet. Yours will differ, and a graph that keeps revising costs more: one run of `graph.py`
  reached $1.37. Any script can print its own with `result.usage.cost_usd`.
- **Chains and graphs.** Orchestrating agents from a script is not part of the script SDK yet.
  `chain.py` uses CLIO's workflow API as it stands today, and `graph.py` is plain Python around
  separate runs.

## Run them

You need Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and git. The scripts are in
this repository, so run them from a checkout of it:

```bash
git clone --recurse-submodules https://github.com/iowarp/clio-agent.git
```

```bash
cd clio-agent && uv sync --extra claude-code
```

```bash
uv run python examples/sdk/triage.py
```

Any other provider works the same way. Every script that runs an agent, except
`quickstart.py`, takes `--model`; in `quickstart.py`, change the `model` line. A provider that
takes a key reads it from its usual variable:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

```bash
uv run python examples/sdk/triage.py --model anthropic/claude-sonnet-5-5
```

To triage your own repository, give it the repository, the report and its test command. The
agent edits the working tree and leaves the changes uncommitted:

```bash
uv run python examples/sdk/triage.py --repo ~/src/myapp --issue "Export drops the last row" --tests "pytest -q"
```

With `--model claude_code/claude-haiku-5-5`, the triage task twice stalled for over ten minutes
waiting on the model, while Sonnet finished in about 30 seconds. Use Sonnet for that one.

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
start fresh each round and return a typed verdict (`output_schema=Verdict`), which
`after_review` reads. The classifier returns its decision the same way.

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
