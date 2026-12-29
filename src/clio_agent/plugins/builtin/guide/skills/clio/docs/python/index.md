---
title: "CLIO SDK: start here"
description: "Install CLIO, define an agent in a Python script, run it, and read what it did."
source: https://clio.iowarp.ai/docs/python/
---

# CLIO SDK: start here

Install CLIO, define an agent in a Python script, run it, and read what it did.

A Python script can define a CLIO agent, give it work and read back the answer, the files it changed and what it cost. The agent is the same kind you use in the app: it works in a folder, with a shell, the web and CLIO's other tools, and on any model CLIO supports.

Needs CLIO newer than 0.9.7.8.

## Install

You need Python 3.12 or later. The package is `clio-agent`, and it provides the module `clio`. (The PyPI package named `clio` is unrelated.)

```bash
pip install "clio-agent[claude-code]"
```

Pydantic, which some examples use for the type of a result, comes with it. The `claude-code` extra is for the model used below, the Claude Code CLI signed in on your machine. Leave it out for a provider that takes a key.

## Define an agent

An agent is a class. This one is a bug triager:

```python
from clio import ClaudeCode, Provider
from clio.marketplace.default import StandardAgent

class Triage(StandardAgent):
    """A bug triager that reproduces a report, finds its root cause and fixes it with a test."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    max_turns = 60
```

- `StandardAgent` is CLIO's general agent. A subclass is a new agent with everything `StandardAgent` carries. Add a plugin with `plugins = [...]` and drop one with `without = [...]`; both take names imported from `clio.marketplace.default`.
- The docstring's first sentence tells the agent what it is.
- `model` is one class per provider: `ClaudeCode`, `Anthropic`, `OpenAI`, `Ollama` and [so on](docs/python/models-and-keys.md). One that takes a key reads it from its usual variable, such as `ANTHROPIC_API_KEY`.
- The other lines are [settings](docs/python/settings.md). `max_turns` limits how many steps a run may take.

## Run it

```python
    result = Triage.run(request, workspace=repo, model=args.model)
```

`run` waits for the agent to finish and returns a result. `workspace` is the folder the agent works in; without it, that is the folder you run the script from. A relative path starts from that folder too. A setting given to `run` applies to that run only, and `model=None` keeps the class's model.

A result says what happened:

```python
    for change in result.changes:
        print(f"{change.kind}: {change.path} (+{change.lines_added} -{change.lines_removed})")
```

| Read | To get |
|---|---|
| `result.status` | `completed`, `failed`, `cancelled`, or `input_required` / `auth_required` for a waiting peer. `result.raise_for_status()` raises unless completed |
| `result.text` | The agent's answer |
| `result.changes` | The files it changed, each with its diff and `revert()` |
| `result.artifacts` | The files it produced, each with `read_bytes()` and `save(folder)` |
| `result.usage.cost_usd` | What the run cost in US dollars, or `None` when no price is known. [On a subscription](docs/python/results.md#usage) it is what the work would have cost with a key |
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
clio: sandbox    on (codex)                             server
clio: nobody is asked: permissions are granted (deny rules apply), questions get "not available".
```

- **The server.** CLIO does the work in a server. If one already runs on your machine, such as the app's, the script attaches to it, and leaves it running. Otherwise the script starts one, which stops when the script ends.
- **Who chose each value.** The right-hand column is `run`, `instance`, `class:<name>`, or `server` for CLIO's own setting. The nearest wins, in that order.
- **The sandbox** is the fence around the agent's commands: they can write only the workspace and temporary folders. [You can change it](docs/python/sandbox-and-network.md).
- **Nobody is asked.** A script's run never waits for a person. Permissions are granted, but your own deny rules still apply, and a question the agent asks is answered "the user is not available". A script can also [answer the agent itself](docs/python/answer-the-agent.md).

`Triage.run(..., banner=False)` prints none of it.

## Where to go next

| To | Read |
|---|---|
| Say what an agent is and carries | [Define an agent](docs/python/define-an-agent.md), [Plugins and marketplaces](docs/python/plugins-and-marketplaces.md) |
| Give it your own instructions, skills, servers and functions | [Bring your own](docs/python/bring-your-own.md), [Tools and hooks](docs/python/tools-and-hooks.md) |
| Choose its model | [Models and keys](docs/python/models-and-keys.md) |
| Hold a conversation, follow it, limit it, stop it | [Run](docs/python/run.md) |
| Get a result as a Python object, and the files | [Results](docs/python/results.md) |
| Say what it may do | [Settings](docs/python/settings.md), [Sandbox and network](docs/python/sandbox-and-network.md) |
| Give it data, or a cluster | [Data and compute](docs/python/data-and-compute.md) |
| Let it hand work to the coder or to an agent somewhere else | [The coder and other peers](docs/python/peers.md) |
| Offer your agent to other programs, or to an editor | [Serve an agent to others](docs/python/serve.md) |
| Run it elsewhere, or in CI | [Where CLIO runs](docs/python/where-clio-runs.md), [Set-up, secrets and CI](docs/python/setup-and-secrets.md) |
| Answer its questions and permission requests from your code | [Answer the agent yourself](docs/python/answer-the-agent.md) |
| Understand an error | [Errors](docs/python/errors.md) |
| Look a name up | [Reference](docs/python/reference.md) |
