---
title: "Settings"
description: "Every setting of a run, where to give it, which tools an agent may call, its memory, and how settings change during a conversation."
source: https://clio.iowarp.ai/docs/python/settings/
---

# Settings

Every setting of a run, where to give it, which tools an agent may call, its memory, and how settings change during a conversation.

Settings say how an agent runs: on which model, with which tools, within which limits. You state the ones you care about, and CLIO's own values apply to the rest.

Needs CLIO newer than 0.9.7.8 ([check your version](docs/versions.md)).

## A complete agent

```python
class Reviewer(Standard):
    """Reviews code without running anything."""

    model = ClaudeCode("claude-sonnet-5-5")
    fast_model = ClaudeCode("claude-haiku-5-5")  # titles and other helper work
    subagent_models = {delegation.subagents.explore: Main}  # the model above, not the fast one

    tool_policy = ToolPolicy(deny=[shell.tools.shell_bash])
    mode = Mode.plan  # reads and proposes, changes no file
    effort = Effort.high
```

The whole script is [`settings.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/settings.py). It runs this reviewer on a demo folder and prints who chose each setting:

```bash
python settings.py
```

## Where to give a setting

Give it on the class, on an instance (`Reviewer(effort="low")`), or for one run (`Reviewer.run("...", effort="low")`). The nearest wins. `result.settings` holds every value and who gave it:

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
| `conversation` | `"science"` or `"coding"` | [Define an agent](docs/python/define-an-agent.md#science-or-coding) |
| `output_schema`, `output_retries` | The type of its result | [Results](docs/python/results.md#a-typed-result) |
| `configure` | Inputs of its plugins | [Plugins and marketplaces](docs/python/plugins-and-marketplaces.md#give-a-plugin-its-inputs) |
| `data` | Data it must have | [Data and compute](docs/python/data-and-compute.md) |
| `attended`, `approval` | Who answers it, and what it asks | [Answer the agent yourself](docs/python/answer-the-agent.md) |
| `on` | Where CLIO runs | [Where CLIO runs](docs/python/where-clio-runs.md) |
| `title`, `metadata` | The conversation's name in CLIO, and keys of your own kept with it | |
| `banner` | `False`: print nothing at the start | [Start here](docs/python/index.md#what-the-banner-means) |
| `traceparent` | The trace of the program that runs the agent | [Where CLIO runs](docs/python/where-clio-runs.md#launch-settings) |

## Which tools the agent may call

A tool can be called in two ways: by the model directly, or by a script the model writes and runs. `ToolPolicy` says who may use which.

| Policy | The model |
|---|---|
| `ToolPolicy(deny=[shell.tools.shell_bash])` | has every tool as usual, without this one |
| `ToolPolicy(model=All, code=None)` | calls each tool itself; its scripts cannot |
| `ToolPolicy(model=None, code=All)` | only writes scripts, and the scripts call the tools |
| `ToolPolicy(model=All.except_(a), code=[a, b])` | calls every tool but `a` itself, and `a` and `b` from scripts |

Letting scripts call the tools suits work with many calls or large results, such as reading a data file: the model sees what the script prints, not every value.

```python
class Analyst(Standard):
    """Answers questions about data files with scripts, not one call at a time."""

    model = ClaudeCode("claude-sonnet-5-5")
    tool_policy = ToolPolicy(model=None, code=All)
    sampling = Sampling(max_tokens=8000)
```

- **A denied tool is not there.** The model is not told of it and cannot call it. `deny` wins over the other two.
- **With `model` or `code`, the policy covers every tool.** One you list on neither is denied, for example with `ToolPolicy(model=[workspace.tools.fs_read_file])`.
- **Subagents follow the same policy.** One that cannot run scripts gets the tools meant for scripts directly.
- **Prefer imported tools to names.** A misspelled `shell.tools.shell_bash` stops the script. A name in quotes is checked when the conversation starts: one the agent has no tool for is refused, with the nearest names. Only a tool of an MCP server whose tools CLIO cannot know yet is taken as you wrote it.
- **There is no "ask".** Nobody watches a script's run, so a tool is allowed or denied. Your own deny rules in CLIO always hold.

`mode = Mode.plan` is broader: the agent reads and proposes, and cannot change files.

## Memory and long conversations

```py
from clio import Context
from clio.marketplace.default import Standard

class Batch(Standard):
    """Processes one file per run."""

    memory = False                      # no long-term memory, and no recall of earlier conversations
    context = Context(compact_at=0.7)   # shorten the conversation when the window is 70% full
```

- **By default** an agent reads and adds to [CLIO's memory](docs/long-term-memory.md) of its workspace, as in the app. `memory=False` turns that off for the conversation and its subagents, for good. Use it for a job whose result must not depend on earlier ones. (`without = [memory]` only takes the memory tools from the agent.)
- **`context`** says when CLIO replaces the older messages by a summary. `Context(auto_compact=False)` never does it by itself; `chat.compact()` does it now.

## Change settings in a conversation

Settings belong to one conversation and its subagents. They never change your settings in the app.

`tool_policy`, `fast_model`, `subagent_models`, `sampling` and `turn_timeout` can change during a conversation: `chat.change(tool_policy=ToolPolicy(deny=["web_search"]))`. The new value replaces the old one whole, and `None` leaves the setting to CLIO again. The model and the effort need no `change`: give them with a message, as in `chat.run("...", effort="max")`. `session(id=...)`, which continues an earlier conversation, applies those your agent gives and leaves the others as the conversation has them.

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
