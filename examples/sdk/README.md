# Triage a bug from one Python script

[`triage.py`](triage.py) is one file that defines a CLIO agent and runs it. The `Triage`
agent gets a bug report and a repository. It reproduces the bug, finds the root cause,
decides whether the behavior is intended, fixes it and adds a regression test. The script
then checks the result itself: it runs the tests again outside the agent and prints a
verdict. It does not take the agent's word for it.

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

Run it. The script's `MODEL` is `ClaudeCode(model="claude-sonnet-5-5")`: the Claude
Code CLI signed in on this machine, so no API key is needed.

```bash
uv run python examples/sdk/triage.py
```

Any other provider in CLIO works the same way. Change `MODEL` in the script (for example
`Anthropic(model="claude-sonnet-5-5")`), or pick one on the command line:

```bash
export ANTHROPIC_API_KEY=sk-ant-...
```

```bash
uv run python examples/sdk/triage.py --provider anthropic --model claude-sonnet-5-5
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
Model: claude_code/claude-sonnet-5-5; tokens: 346566; cost: $0.16
== Independent check: python -m unittest -v
Ran 2 tests ... OK
parse_duration('1h30m') = 5400 (expected 5400)
VERDICT: fixed and verified
```

It takes under a minute with Sonnet. The exit code is 0 only when the agent finished
and the independent check passed.

## What happens underneath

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

## Compared with Flue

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

## Known issue

With `--provider claude_code --model claude-haiku-5-5`, the triage task twice stalled
for over ten minutes waiting on the model, while Sonnet finished in about 30 seconds.
Use Sonnet for this demo.
