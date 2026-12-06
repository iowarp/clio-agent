# Triage a bug from one Python script

[`triage.py`](triage.py) gives a CLIO agent a bug report and a repository. The agent
reproduces the bug, finds the root cause, decides whether the behavior is intended,
fixes it and adds a regression test. The script then checks the result itself: it runs
the tests again outside the agent and prints a verdict. It does not take the agent's
word for it.

With no arguments it builds a small demo repository with a real bug, so it runs anywhere.

## Run it

You need Python 3.12 or later, [uv](https://docs.astral.sh/uv/) and git. The `clio`
module used here is on the `develop` branch; until the next release, run it from a
checkout:

```bash
git clone --branch develop --recurse-submodules https://github.com/iowarp/clio-agent.git
```

```bash
cd clio-agent && uv sync --extra claude-code
```

Then pick how the agent reaches a model.

**Claude Code, already signed in on this machine** (no API key needed):

```bash
uv run python examples/sdk/triage.py --provider claude_code --model claude-sonnet-5-5
```

**The Anthropic API:**

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

```bash
uv run python examples/sdk/triage.py --provider anthropic --model claude-sonnet-5-5
```

**The model already chosen in CLIO** (Desktop or Web set up on this machine): leave out
`--provider` and `--model`.

```bash
uv run python examples/sdk/triage.py
```

To triage your own repository, give it the repository, the report and its test command:

```bash
uv run python examples/sdk/triage.py --repo ~/src/myapp --issue "Export drops the last row" --tests "pytest -q"
```

The script edits that repository's working tree and leaves the changes uncommitted.

## What you will see

```text
clio: started a CLIO server on port 17800 (model provider: claude_code, claude-sonnet-5-5).
clio: nothing will be asked: every permission is granted ...
== Agent report (completed)
**Root cause.** durations.py line 11 ... `total = ...` overwrote the sum instead of adding to it.
**Fix.** total += int(amount) * UNITS[unit], plus test_compound_units_are_summed ...
Model: claude_code/claude-sonnet-5-5; tokens: 511288; cost: $0.12
== Independent check: python -m unittest -v
Ran 2 tests ... OK
parse_duration('1h30m') = 5400 (expected 5400)
VERDICT: fixed and verified
```

It takes about 30 seconds with Sonnet. The exit code is 0 only when the agent finished
and the independent check passed.

## What happens underneath

- **The server.** If CLIO is already running (the desktop app), the script attaches to
  it, and the runs are sessions in that CLIO. Otherwise it starts a CLIO server, and that server
  stops when the script ends.
- **The model.** `Provider(id, model)` in `ClioOptions` is the model the script's runs
  use. A server the script starts gets it, with its key, in that server's environment
  only. The model chosen in the app stays the app's default.
- **Nobody is asked anything.** Permissions are granted for the run, and a question the
  agent asks is answered "the user is not available". Your own deny rules still apply.
- **The agent** is `standard`, CLIO's shipped general agent: workspace files, a shell,
  the web, documents, subagents. `--agent` picks another agent from an installed
  marketplace.

## Compared with Flue

[Flue](https://github.com/withastro/flue)'s triage example defines the agent and its
prompt in one TypeScript function: model, sandbox, skills and tools. The script above is
the CLIO equivalent:

| Flue | CLIO |
| --- | --- |
| `useModel('anthropic/claude-sonnet-4-6')` | `Provider("anthropic", model="claude-sonnet-5-5")` |
| `useSandbox(local())` | the workspace folder, under CLIO's OS write fence |
| `useSkill(...)`, `useTool(...)` | plugins carried by the agent (`shell`, `workspace`, ...) |
| the function's returned prompt | `TASK` in the script |
| run with the `flue` CLI | `python triage.py` |

One difference: in CLIO an agent's identity and plugins are defined in a marketplace,
not inline in the script. `standard` is
[`agents/standard.py`](https://github.com/iowarp/clio-agent-marketplace/blob/develop/agents/standard.py)
in the default marketplace:

```python
class StandardAgent(Agent):
    id = "standard"
    role = "an autonomous scientific coding and data assistant working in the user's workspace"
    plugins = Agent.plugins + ["workspace", "shell", "web", "literature", "documents",
                               "visuals", "connected-data", "delegation", "orchestration",
                               "browser"]
```

A custom triage agent is the same kind of class in your own marketplace. The script then
names it with `--agent`.

## Known issue

With `--provider claude_code --model claude-haiku-5-5`, the triage task twice stalled
for over ten minutes waiting on the model, while Sonnet finished in about 30 seconds.
Use Sonnet for this demo.
