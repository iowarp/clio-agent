---
title: "Settings"
description: "Choose which tools an agent may call, the models of its helpers and subagents, and how long it may take."
source: https://clio.iowarp.ai/docs/python/settings/
---

# Settings

Choose which tools an agent may call, the models of its helpers and subagents, and how long it may take.

Settings say how an agent runs: on which model, with which tools, within which limits. You state the ones you care about, and CLIO's own values apply to the rest.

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

Give it on the class, on an instance (`Reviewer(effort="low")`), or for one run (`Reviewer.run("...", effort="low")`). The nearest wins. `result.settings` holds every value and its source: `run`, `instance`, `class:<name>`, `session` for a value the conversation has from elsewhere (you set it in the app, or an earlier script did), or `server` for CLIO's own.

```python
        setting = result.settings[name]
        print(f"{name}: {setting.value}  ({setting.source})")
```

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

## Models for the other work

- **`fast_model`** does CLIO's helper work, such as conversation titles and judging a goal. Without it, CLIO uses the fast model you chose in its settings, else the small model of the same account.
- **`subagent_models`** gives a subagent its model when the agent starts one without naming a model. `Main` means the agent's own model, so it follows a run that changes `model`. A run's dict adds to the class's, key by key.

Both must be on an account CLIO already has. A key passed as `api_key=` reaches a server only with the agent's own `model`, so set the provider's variable in the environment for these.

If that model is unavailable, or lacks something the subagent needs, when the subagent starts, the subagent runs on its usual model, and its `model_choice` record says why.

## Thinking, sampling and time

| Setting | What it does |
|---|---|
| `effort` | How hard the model thinks. It can also change for one message: `chat.run("...", effort="max")` |
| `sampling` | `Sampling(temperature=, top_p=, top_k=, min_p=, seed=, max_tokens=, ...)`. A provider that does not take one of them runs without it |
| `turn_timeout` | The most seconds the agent may go without any progress; `None` for no limit |
| `timeout` | The most seconds a whole run may take |
| `max_turns`, `max_budget_usd` | The most model steps, and the most money, a run may use |
| `traceparent` | The trace of the program that runs the agent, when CLIO [exports telemetry](docs/python/where-clio-runs.md#launch-settings) |

## The sandbox and the network

`sandbox` says which folders the agent's commands may write, which environment variables they see and which hosts they reach. [Sandbox and network](docs/python/sandbox-and-network.md) shows how.

## Where settings are kept

The settings on this page belong to one conversation. CLIO keeps them with it, and they apply to its subagents. They never change your settings in the app.

`tool_policy`, `fast_model`, `subagent_models`, `sampling` and `turn_timeout` can change during a conversation: `chat.change(tool_policy=ToolPolicy(deny=["web_search"]))`. The new value replaces the old one whole, and `None` leaves the setting to CLIO again. `session(id=...)`, which continues an earlier conversation, applies those your agent gives and leaves the others as the conversation has them.

While a run is going, the models and the denied tools can change, and the agent's next step has them. The others are read when a turn starts, so they wait for the run to end. `sandbox`, `max_turns`, `max_budget_usd` and `memory` stay as they were when the conversation was made; giving `sandbox` to `session(id=...)` is an error.

## The same settings in the app

A conversation has one set of settings, whoever gave them. Open the conversation in the app and choose **Agent**: the window shows the agent's plugins first, then these settings, each with its value and where it comes from: this conversation, CLIO's own settings, or your organization, whose values you can read but not change.

- **What a script gave shows there.** A tool your `ToolPolicy` denies reads "Blocked" and "This conversation".
- **What you change there reaches the script.** The next `result.settings`, and `chat.settings`, show the new value with the source `session`.

## When a setting is refused

| You see | What to do |
|---|---|
| `TypeError` or `ValueError` where you wrote it | The message says what the setting takes |
| `ModelNotReachable` | CLIO has no sign-in or key for that model. Add it in CLIO's provider settings, or set the provider's variable |
| `session_setting_tool_unknown` | `tool_policy` names a tool the agent does not have. Use one of the nearest names in the message, or add the plugin that brings the tool |
| `session_setting_turn_running` | The agent is working and this setting is read when a turn starts. Wait for the run to end, or cancel it, then change it |
| `session_setting_locked` | Your organization fixed this setting. Leave it out; the message gives the reason |
