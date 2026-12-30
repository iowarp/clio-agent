---
title: "Settings"
description: "Every setting of a run, where to give it, which tools an agent may call, its memory, and how settings change during a conversation."
source: https://clio.iowarp.ai/docs/python/settings/
---

# Settings

Every setting of a run, where to give it, which tools an agent may call, its memory, and how settings change during a conversation.

Settings say how an agent runs: on which model, with which tools, within which limits. You state the ones you care about, and CLIO's own values apply to the rest.

Needs CLIO newer than 0.9.7.8.

## A complete agent

```python
class Reviewer(StandardAgent):
    """Reviews code by reading it."""

    model = ClaudeCode("claude-sonnet-5-5")
    fast_model = ClaudeCode("claude-haiku-5-5")  # titles and other helper work
    subagent_models = {delegation.subagents.explore: Main}  # the model above, not the fast one

    tool_policy = ToolPolicy(deny=[shell.tools.shell_bash, core.tools.run_python])  # runs nothing
    mode = Mode.plan  # and changes no file: it reads and proposes
    effort = Effort.high
```

The whole script is [`settings.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/settings.py). It runs this reviewer on a demo folder and prints who chose each setting:

```bash
python settings.py
```

## Where to give a setting

Give it on the class, on an instance (`Reviewer(effort=Effort.low)`), or for one run (`Reviewer.run("...", effort=Effort.low)`). The nearest wins. `result.settings` holds every value and who gave it:

```python
        setting = result.settings[name]
        print(f"{name}: {setting.value}  ({setting.source})")
```

| Source | Who gave it |
|---|---|
| `run`, `instance`, `class:<name>` | your script |
| `session` | the conversation has it from elsewhere: you set it in the app, or an earlier script did |
| `server` | CLIO's own settings |
| `default` | the script's side filled it in, such as the folder you run it from |

## Every setting

| Setting | What it says | Read |
|---|---|---|
| `model`, `effort`, `sampling` | Which model, how hard it thinks, how it picks its words | [Models and keys](docs/python/models-and-keys.md) |
| `fast_model`, `subagent_models` | The models of the other work | [Models and keys](docs/python/models-and-keys.md#models-for-the-other-work) |
| `workspace` | The folder it works in | [Run](docs/python/run.md#the-folder-it-works-in) |
| `max_turns`, `max_budget_usd`, `timeout`, `turn_timeout` | How much work, money and time it may take | [Run](docs/python/run.md#limits) |
| `tool_policy`, `mode` | Which tools it may call | below |
| `sandbox` | What its commands may write, see and reach | [Sandbox and network](docs/python/sandbox-and-network.md) |
| `memory`, `context` | What it remembers, and when a long conversation is shortened | below |
| `output_schema`, `output_retries` | The type of its result | [Results](docs/python/results.md#a-typed-result) |
| `configure` | Inputs of its plugins | [Plugins and marketplaces](docs/python/plugins-and-marketplaces.md#give-a-plugin-its-inputs) |
| `data` | Data it must have | [Data and compute](docs/python/data-and-compute.md) |
| `attended`, `approval` | Who answers it, and what it asks | [Answer the agent yourself](docs/python/answer-the-agent.md) |
| `unattended_trust` | What may be trusted with nobody there | [below](#what-may-be-trusted-with-nobody-there) |
| `on` | Where CLIO runs | [Where CLIO runs](docs/python/where-clio-runs.md) |
| `title`, `metadata` | The conversation's name in CLIO, and keys of your own kept with it | |
| `banner` | `False`: print nothing at the start | [Start here](docs/python/index.md#what-the-banner-means) |
| `traceparent` | The trace of the program that runs the agent | [Where CLIO runs](docs/python/where-clio-runs.md#launch-settings) |

## What may be trusted with nobody there

In the app CLIO asks before it trusts something new in a plugin: the plugin itself, a host it did not name, what one of its hooks asks. It also asks before the agent reads CLIO's own files. Nobody is there during a script's run, so `unattended_trust` answers.

| Value | A question of trust |
|---|---|
| `UnattendedTrust.accept` | is accepted, and `result.unattended_answers` lists it. This holds when you say nothing |
| `UnattendedTrust.refuse` | is refused. The agent reads why and goes on without it |
| `UnattendedTrust.ask` | waits until a person answers it in CLIO |

Give it as any setting: `Triage.run("...", unattended_trust=UnattendedTrust.refuse)`. Each entry of `result.unattended_answers` has `answer`, `about` (such as `plugin` or `host`), `subject` and `question`.

- **Your deny rules hold on every value.** So do two limits nothing lifts: your saved sign-ins are never readable, and no plugin reaches CLIO's own server.
- **What your class names is trusted on every value** when it is the script's own: its tools, hooks and plugins. A plugin of a marketplace that nobody trusted yet needs `accept`, or trust it once beforehand.
- **It does not open the sandbox.** A command that asks to leave the sandbox, a host your network rules ask about and work on another model account are refused in a script's run, whatever this setting is.
- **A hook can be stricter.** `hook.ask(..., unattended=Unattended.deny)` is refused in a script's run even with `accept`.
- **Your own plugin files do not join a script's agent.** It has what its class names.

## Which tools the agent may call

A tool can be called in two ways: by the model directly, or by a script the model writes and runs. `ToolPolicy` says who may use which.

| Policy | The model |
|---|---|
| `ToolPolicy(deny=[web.tools.web_fetch])` | has every tool as usual, without this one |
| `ToolPolicy(model=All, code=None)` | calls each tool itself; its scripts cannot |
| `ToolPolicy(model=None, code=All)` | only writes scripts, and the scripts call the tools |
| `ToolPolicy(model=All.except_(a), code=[a, b])` | calls every tool but `a` itself, and `a` and `b` from scripts |

Letting scripts call the tools suits work with many calls or large results, such as reading a data file: the model sees what the script prints, not every value.

```python
class Analyst(StandardAgent):
    """Answers questions about data files with scripts, not one call at a time."""

    model = ClaudeCode("claude-sonnet-5-5")
    tool_policy = ToolPolicy(model=None, code=All)
    sampling = Sampling(max_tokens=8000)
```

- **A denied tool is not there.** The model is not told of it and cannot call it. `deny` wins over the other two.
- **With `model` or `code`, the policy covers every tool.** One you list on neither is denied, for example with `ToolPolicy(model=[workspace.tools.fs_read_file])`.
- **`deny` takes tools, not patterns or plugins.** `"shell_*"` is refused as an unknown tool. For all the tools of a plugin, write `deny=shell.tools`, and to add others, `deny=[*shell.tools, core.tools.run_python]`.
- **To see a plugin's tools**, print it: `print(shell.tools)`. `client.tools()` lists those [a server](docs/python/manage-a-server.md) has loaded, with a description of each.
- **Subagents follow the same policy.** One that cannot run scripts gets the tools meant for scripts directly.
- **Prefer imported tools to names.** A misspelled `shell.tools.shell_bash` stops the script. A name in quotes is checked when the conversation starts: one the agent has no tool for is refused, with the nearest names. Only a tool of an MCP server whose tools CLIO cannot know yet is taken as you wrote it.
- **There is no "ask".** Nobody watches a script's run, so a tool is allowed or denied. Your own deny rules in CLIO always hold.

### Keep the agent from running programs

Two tools run what the agent writes: `shell_bash` runs shell commands, and `run_python` runs Python scripts. A script can start any program, so denying `shell_bash` alone does not stop the agent from running one. The other tool of the `shell` plugin, `prepare_execution_runtime`, only reports what is installed.

| You write | What it stops |
|---|---|
| `deny=[shell.tools.shell_bash]` | Shell commands. The agent can still write a script that starts a program |
| `deny=[shell.tools.shell_bash, core.tools.run_python]` | Commands and scripts. One way is left: the agent can write a plugin and add it, and CLIO starts the plugin's server |
| the same with `mode=Mode.plan` | That too, and changes to files. This is the reviewer above |
| `ToolPolicy(model=[...])` | Every tool that is not in the list |

For an agent that writes files and must run nothing, list what it may call:

```py
from clio import ToolPolicy
from clio.marketplace.default import workspace

files = workspace.tools
ToolPolicy(model=[files.fs_read_file, files.fs_glob, files.fs_search_text, files.fs_edit_file])
```

`ToolPolicy(model=All, code=None)` does not stop scripts. It stops them from calling the agent's tools. Whatever the agent does run is held by [the sandbox](docs/python/sandbox-and-network.md).

### Plan mode

With `mode = Mode.plan` the agent reads, searches the web and proposes. File tools and `shell_bash` are refused, for its subagents too. Scripts still run: they can start programs, but write only in temporary folders. A workspace inside the temporary folder is therefore not protected from them, unless you deny `run_python` too. Where the machine has no working sandbox, scripts are refused.

An agent in plan mode may write a plan, and `result.text` is then that plan. An `output_schema` works as in any run.

### Deny a tool, or drop its plugin?

- **`deny` is for what must not happen.** It holds for the whole run: subagents, and plugins added on the way.
- **`without = [shell]` is for what the agent does not need.** It takes the plugin's tools, instructions and skills out of the agent, and out of the subagents that work with the agent's plugins. [What needs the plugin](docs/python/define-an-agent.md#add-and-drop-plugins) goes with it. But it forbids nothing: the agent can still start a subagent that has the plugin, or add the plugin again, and in a script's run nobody is there to refuse.

## Memory and long conversations

```py
from clio import Context
from clio.marketplace.default import StandardAgent

class Batch(StandardAgent):
    """Processes one file per run."""

    memory = False                      # no long-term memory, and no recall of earlier conversations
    context = Context(compact_at=0.7)   # shorten the conversation when the window is 70% full
```

- **By default** an agent reads and adds to [CLIO's memory](https://clio.iowarp.ai/docs/long-term-memory/) of its workspace, as in the app. `memory=False` turns that off for the conversation and its subagents, for good. Use it for a job whose result must not depend on earlier ones. (`without = [memory]` only takes the memory tools from the agent.)
- **Instruction files are not read by themselves.** CLIO does not load an `AGENTS.md`, a `CLAUDE.md` or a skills folder of the workspace, whatever `memory` says. The agent can open one like any other file. To have it followed, say so in the request, or give it as [instructions](docs/python/bring-your-own.md).
- **`context`** says when CLIO replaces the older messages by a summary. `Context(auto_compact=False)` never does it by itself; `chat.compact()` does it now.

## Change settings in a conversation

Settings belong to one conversation and its subagents. They never change your settings in the app.

`tool_policy`, `unattended_trust`, `fast_model`, `subagent_models`, `sampling` and `turn_timeout` can change during a conversation: `chat.change(tool_policy=ToolPolicy(deny=["web_search"]))`. The new value replaces the old one whole, and `None` leaves the setting to CLIO again. The model and the effort need no `change`: give them with a message, as in `chat.run("...", effort=Effort.max)`. `session(id=...)`, which continues an earlier conversation, applies those your agent gives and leaves the others as the conversation has them.

While a run is going, the models and the denied tools can change, and the agent's next step has them. The others are read when a turn starts, so they wait for the run to end. `sandbox`, `max_turns`, `max_budget_usd` and `memory` stay as they were when the conversation was made; giving `sandbox` to `session(id=...)` is an error.

## The same settings in the app

A conversation has one set of settings, whoever gave them. Open the conversation in the app and choose **Agent**: the window shows the agent's plugins first, then these settings, each with its value and where it comes from: this conversation, CLIO's own settings, or your organization, whose values you can read but not change.

- **What a script gave shows there.** A tool your `ToolPolicy` denies reads "Blocked" and "This conversation".
- **What you change there reaches the script.** The next `result.settings`, and `chat.settings`, show the new value with the source `session`.

## Errors

| You see | What to do |
|---|---|
| `TypeError` or `ValueError` where you wrote it | The message says what the setting takes |
| `session_setting_tool_unknown` | `tool_policy` names a tool the agent does not have. Use one of the nearest names in the message, or add the plugin that brings the tool |
| `session_setting_turn_running` | The agent is working and this setting is read when a turn starts. Wait for the run to end, or cancel it, then change it |
| `session_setting_locked` | Your organization fixed this setting. Leave it out; the message gives the reason |
