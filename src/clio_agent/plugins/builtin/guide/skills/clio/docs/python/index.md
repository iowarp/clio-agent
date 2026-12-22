---
title: "CLIO from Python: start here"
description: "Install CLIO, define an agent in a Python script, run it, and read what it did."
source: https://clio.iowarp.ai/docs/python/
---

# CLIO from Python: start here

Install CLIO, define an agent in a Python script, run it, and read what it did.

A Python script can define a CLIO agent, give it work and read back the answer, the files it changed and what it cost. The agent is the same kind you use in the app: it works in a folder, with a shell, the web and CLIO's other tools, and on any model CLIO supports.

This needs a CLIO release later than 0.9.7. Until it is out, use a checkout of CLIO's `develop` branch, as the [examples' README](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/README.md) shows.

## Install

You need Python 3.12 or later. The package is `clio-agent`, and it provides the module `clio`. (The PyPI package named `clio` is unrelated.)

```bash
pip install "clio-agent[claude-code]"
```

The `claude-code` extra is for the model used below, the Claude Code CLI signed in on your machine. Leave it out for a provider that takes a key.

## Define an agent

An agent is a class. This one is a bug triager:

```python
from clio import ClaudeCode, Provider
from clio.marketplace.default import Standard

class Triage(Standard):
    """A bug triager that reproduces a report, finds its root cause and fixes it with a test."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = "coding"
    max_turns = 60
```

- `Standard` is CLIO's general agent. A subclass is a new agent with everything `Standard` carries. Add a plugin with `plugins = [...]` and drop one with `without = [...]`; both take names imported from `clio.marketplace.default`.
- The docstring's first sentence tells the agent what it is.
- `model` is one class per provider: `ClaudeCode`, `Anthropic`, `OpenAI`, `Ollama` and so on. One that takes a key reads it from its usual variable, such as `ANTHROPIC_API_KEY`.
- The other lines are settings. `conversation = "coding"` leaves out the scientific-method plugins, and `max_turns` limits how many steps a run may take.

## Run it

```python
    result = Triage.run(request, workspace=repo, model=args.model)
```

`run` waits for the agent to finish and returns a result. `workspace` is the folder the agent works in; without it, that is the folder you run the script from. A setting given to `run` applies to that run only, and `model=None` keeps the class's model.

A result says what happened:

```python
    for change in result.changes:
        print(f"{change.kind}: {change.path} (+{change.lines_added} -{change.lines_removed})")
```

| Read | To get |
|---|---|
| `result.status` | `completed`, `failed` or `cancelled`. A run that fails returns a result; `result.raise_for_status()` turns it into an exception |
| `result.text` | The agent's answer |
| `result.changes` | The files it changed, each with its diff and `revert()` |
| `result.artifacts` | The files it produced, each with `read_bytes()` and `save(folder)` |
| `result.usage.cost_usd` | What the run cost, or `None` when the provider reports no cost |
| `result.settings` | Every setting of the run, with its value and who gave it |
| `result.session_id` | The conversation, which you can open in CLIO |

## Try the whole script

The code above is from [`triage.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/triage.py), which makes a small repository with a real bug, runs the agent on the report, and then checks the fix itself:

```bash
python triage.py
```

It ends with a verdict and the cost, and its exit code is 0 only when the check passed. To use another model, or your own repository and report:

```bash
python triage.py --model anthropic/claude-sonnet-5-5
```

```bash
python triage.py --repo ~/src/app --issue "Export drops the last row" --tests "pytest -q"
```

## What the banner means

The first run prints what it is about to do, to stderr:

```text
clio: started a CLIO server on port 17800 (this script owns it) in 6.2 s.
clio: agent      script/triage  (standard)
clio: model      claude_code/claude-sonnet-5-5          class:Triage
clio: workspace  /tmp/clio-triage-x1y2                  run
clio: limits     60 turns                               class:Triage
clio: nobody is asked: permissions are granted (deny rules apply), questions get "not available".
```

- **The server.** CLIO does the work in a server. If one already runs on your machine, such as the app's, the script attaches to it, and leaves it running. Otherwise the script starts one, which stops when the script ends.
- **Who chose each value.** The right-hand column is `run`, `instance`, `class:<name>`, or `server` for CLIO's own setting. The nearest wins, in that order.
- **Nobody is asked.** A script's run never waits for a person. Permissions are granted, but your own deny rules still apply, and a question the agent asks is answered "the user is not available".

`Triage.run(..., banner=False)` prints none of it.

## Keep a conversation, or a configuration

Each `run` is a new conversation. A session keeps one, and `Triage(...)` makes a configured agent:

```text
careful = Triage(max_turns=20, workspace="~/src/app")

with careful.session() as chat:
    chat.run("Read durations.py and tell me what it does")
    chat.run("Fix the bug you found", timeout=600)
```

A run that is out of time is stopped, and its status is `cancelled`. `result.changes`, `result.artifacts` and `result.tasks` are read from the server when you first use them, so read them before the script lets go of it: they stay readable until the script exits, except for an agent with `workspace=Scratch()`, whose folder and sessions are removed when its `with` block ends.
