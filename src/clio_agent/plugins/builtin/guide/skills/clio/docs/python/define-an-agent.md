---
title: "Define an agent"
description: "What an agent class says, how a subclass adds and drops plugins, the agents CLIO ships, and an agent with nothing added at all."
source: https://clio.iowarp.ai/docs/python/define-an-agent/
---

# Define an agent

What an agent class says, how a subclass adds and drops plugins, the agents CLIO ships, and an agent with nothing added at all.

An agent is a Python class: what it is called, what it is told it is, and which plugins it carries. You define it in your script, and CLIO runs it.

Needs CLIO newer than 0.9.7.8.

## A complete agent

This one answers a question with the model alone. It is from [`barebone.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/barebone.py):

```python
from clio import ClaudeCode, Provider
from clio.marketplace.default import BareboneAgent

class Explainer(BareboneAgent):
    """A patient explainer who answers in two sentences."""

    model = ClaudeCode("claude-haiku-5-5")  # the Claude Code CLI signed in on this machine
```

```python
    result = agent.run(args.question, model=args.model)
```

What an agent brings besides plugins (instructions, skills, tools, MCP servers, subagents and hooks) is in [Bring your own](docs/python/bring-your-own.md).

## What a class says

| Attribute | Default | Meaning |
|---|---|---|
| `id` | the class name in kebab case: `BugTriage` gives `bug-triage` | Its address on the server is `script/<id>`. Sending the same id again replaces the earlier definition |
| `role` | the docstring's first sentence | Completes `You are {name}, {role}.` at the top of the system prompt |
| `name` | the class name | Shown in CLIO, and used in that sentence |
| `description` | the whole docstring | Shown where you pick an agent |
| `version` | `"0.0.0"` | Matched when something names the agent with a version range |
| `flow` | `"react"` | What each message runs: the agent's own loop, or a [flow](docs/sdk/flows.md) from a plugin it carries |
| `plugins` | none of its own | Added to what the parent class carries |
| `without` | none | Dropped from what the parent class carries |
| `requires`, `prefers` | empty | What the agent needs of a model, and what it would like |

A class may also set how it runs, such as `model`, `max_turns` or `effort`. Those are settings: an instance or a single run can give another value. What an agent *is* takes a new class, so `Explainer(plugins=[...])` is a `TypeError` that says to subclass.

## Run a peer directly or delegate to it

`ClioCoder` runs the installed coding peer directly. It uses the usual `run`, `arun`,
`stream` and session methods, without asking another agent to plan the work. Use a trusted
Git repository: script runs are unattended by default. The peer works in a separate checkout.

Choose a model supported by CLIO Coder and sign in to its provider in CLIO if required.
The installed coding engine uses the sign-in saved in CLIO's vault and calls the provider
directly, without a model proxy. Other peers manage their own sign-in unless configured
to use CLIO's model proxy.

```py
from clio import CodeReport, CodeTask
from clio.marketplace.default import ClioCoder

task = CodeTask(task="Fix the duration parser", files=["durations.py"], acceptance=["pytest -q"])
result = ClioCoder.run(task, workspace="path/to/repository")
if result.completed:
    report: CodeReport = result.output
    print(report.link, report.files, report.commands)
```

`acceptance` lists requested checks. `commands` records observed commands; a missing exit
code is not a pass. `changes_unavailable` explains missing Git evidence. A missing or
invalid report fails the typed result rather than asking a model to reconstruct it.
If the sandbox isolates the peer from required CLIO services, session creation refuses
with `reason="peer_services_isolated"` before creating a worktree. A flow receives
`CallRefused` with that `reason_code` in its details.

To give an ordinary agent the choice to delegate, list the peer as in
[`coding_peer.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/coding_peer.py):

```py
class Maintainer(StandardAgent):
    """A maintainer who reviews every change and may hand the coding to the coder."""

    peers = [ClioCoder]
```

[The coder and other peers](docs/python/peers.md) has the rest for a script: the models the coder can use, what a peer takes, answering it, its report and landing its branch.

Import `StandardAgent` and `ClioCoder` from `clio.marketplace.default`. In a flow carried by that
agent, `result = await ctx.call(ClioCoder, task)` returns a `CallResult` with `result.handle`
and a typed `result.report`. `await ctx.start(ClioCoder, task)` returns the accepted handle
without waiting. Both select the same `coder` subagent as `spawn_agent_task`. Neither adds a
plugin to the caller. `ClaudeCodeAgent` is a separate, optional peer from `coding_claude`,
not a model provider or a target of the Code tab.

### Declare a peer in a plugin

A script defines a peer of its own in a few lines, with its address on the class: see [A peer of your own](docs/python/peers.md#a-peer-of-your-own). This section is for the author of a plugin that brings a peer to every agent that carries the plugin.

Put one concrete `AcpExternalAgent` or `A2aExternalAgent` in a trusted plugin's
`ai.iowarp.clio/peers/` directory, not in `plugin.json`. For example, in the `station-forecast`
plugin's `peers/weather.py`:

```py
from clio import A2aExternalAgent

class Weather(A2aExternalAgent):
    id = "weather"
    plugins = ["station-forecast"]
    subagent = "weather"
    description = "Get a city forecast."
    required_skills = ("forecast",)
```

The class can run directly. Set `plugins` explicitly if the plugin id differs from the
peer id. For a local ACP peer, declare `command` and `args` or a trusted `launcher` with
`module` and `attr`. A command needs both a visible executable and active OS write
protection on the host. If CLIO is still checking protection, retry after startup.
Otherwise the availability response gives the reason and how to fix it.

If a launcher relies on CLIO for OS write protection, include `"requires_host_fence": True`
in the `details` mapping of its successful `check_availability()` result. CLIO then checks
the host before offering the peer. This flag does not change launch-time enforcement.

A plugin's A2A peer names no address: a plugin must not decide where a server sends text. The person sets the address and token in the app, under **Settings, Peers**, or the server's operator writes them in the **user** configuration, with the token in the named environment variable:

```yaml
peers:
  weather:
    card: https://weather.example.org/.well-known/agent-card.json
    auth:
      bearer_env: CLIO_PEER_WEATHER
```

## Add and drop plugins

A subclass carries everything its parent does. `plugins` adds to that, and `without` drops from it:

```py
from clio import Agent
from clio.marketplace.default import ScienceAgent, browser, hdf5, pandas, shell, web, workspace

class Fixer(Agent):
    """A developer that fixes one bug at a time."""

    plugins = [workspace, shell]          # added to what every Agent carries

class Reader(ScienceAgent):
    """Reads HDF5 files and reports what they hold."""

    plugins = [hdf5, pandas]              # added to everything ScienceAgent carries
    without = [browser, web]              # dropped from what ScienceAgent carries
```

Every plugin of CLIO's marketplace is a name in `clio.marketplace.default`. [Plugins and marketplaces](docs/python/plugins-and-marketplaces.md) covers versions, plugins from elsewhere, and plugins that need an address or a key.

Some plugins need others: `builder` needs `guide`, and `document-runtime` needs `shell`. Dropping a plugin also drops the ones that need it, and the banner says which. With `without = [guide]`:

```text
clio: agent      script/fixer  (core agent + workspace, shell - guide)
clio: left out   builder (it requires guide)
```

Dropping `shell` from `StandardAgent` takes the document plugins with it in the same way. To forbid a tool rather than drop a plugin, [deny it](docs/python/settings.md#deny-a-tool-or-drop-its-plugin).

An agent has one plugin of a name. Adding `other-market/shell` to an agent that carries CLIO's `shell` is refused, and the error names both.

A plain `Agent` carries four plugins:

| Plugin | What it brings |
|---|---|
| `core` | CLIO's working guidelines, tasks, questions, planning, and the facts CLIO adds to a conversation |
| `memory` | Long-term memory and searching earlier conversations |
| `guide` | CLIO's own documentation |
| `builder` | Turning a conversation into a plugin of yours |

## Start from an agent CLIO ships

| Class | For |
|---|---|
| `StandardAgent` | General work: files, a shell, the web, documents, charts, a browser, delegation |
| `ScienceAgent` | `StandardAgent` plus the scientific method and a science log |
| `Ndp`, `Earthscope`, `ClioData`, `Alembic`, `Factorio`, ... | One domain or data source each |
| `BareboneAgent` | The model alone, described below |

`StandardAgent` works as you would at a computer. It reads, searches and edits files, runs shell commands, and writes and runs Python scripts. It searches the web and the literature, opens pages in a browser, makes documents and charts, and hands work to subagents. It reads data with the same means: a script or a command for a CSV or JSON file. For a scientific format, add its plugin, such as `hdf5` or `parquet`. A plain `Agent` has scripts, but no file tools and no shell. [Settings](docs/python/settings.md#keep-the-agent-from-running-programs) says how to take any of this away.

They are classes like yours, so you can run one as it is (`StandardAgent.run("...")`) or subclass it. A subclass is sent to the server as the shipped agent plus your changes. If the server has a newer `StandardAgent`, yours gains its improvements.

## An agent that does science

An agent has the plugins of its class and no others. The scientific method and the science log come with `ScienceAgent`, so subclass it when your agent runs studies:

```py
from clio.marketplace.default import ScienceAgent, hdf5

class Beamline(ScienceAgent):
    """A beamline scientist who reads detector files and records what each run shows."""

    plugins = [hdf5]
```

The app shows a conversation in science or coding mode. That is how the app presents it: a script's conversation is shown as science when its agent carries the science plugins, and as coding otherwise. It changes nothing the agent can do, and a script does not set it.

## An agent without `core`

`core` can be dropped like any other plugin. An agent without it still runs in the same loop and keeps the tools of the plugins it does carry, but it gets none of CLIO's guidelines, tasks, questions or planning. CLIO also stops adding its own notes to the conversation: the workspace's facts, the plan, the to-do list, memory. That includes the note that says a tool result was too long and where the rest of it is, so keep `core` on an agent that reads large results.

`BareboneAgent` is `Agent` without all four plugins. It has no tools and its system prompt is its role alone, so it answers like a chat model, in one model call. That suits a plain question, a small local model with little room for instructions, and experiments on the model itself.

With an empty role there is no system message either, and the model sees only the person's text:

```python
class Raw(Explainer):
    """For attention attribution: the model sees only the person's text."""

    role = ""  # no system message at all
```

`BareboneAgent` cannot read a file or run a command. Give it plugins, or start from `StandardAgent`, when the work needs that.

Only a class can leave `core` out. In the app, taking `core` out of a conversation or a saved agent is refused with `core_not_removable`.

## When a class is wrong

A mistake that can be seen without a server fails at the `class` statement, with an `AgentDefinitionError`:

```text
AgentDefinitionError: Fixer.without names 'browser', which Fixer does not inherit.
It inherits: core, memory, guide, builder.
```

| Message | Fix |
|---|---|
| `... which Fixer does not inherit` | Drop only what the parent carries; the message lists it |
| `... in both plugins and without; keep it in one` | Remove one of the two |
| `... an agent id is lowercase letters and digits` | Write an `id`, or leave it out and take the one from the class name |
| `... sets bare, which is gone` | Subclass `BareboneAgent`, with `role = ""` for a model that sees only the conversation |

Whether a plugin named by a string exists is known only to the server. A run with one that does not stops before any model call, with an `AgentNotAvailable` that names it.
