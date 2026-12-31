---
title: "Coming from pi"
description: "Nine extensions of pi written as CLIO plugin files, what each call of pi's extension API is in a plugin, and what works differently."
source: https://clio.iowarp.ai/docs/plugins/coming-from-pi/
---

# Coming from pi

Nine extensions of pi written as CLIO plugin files, what each call of pi's extension API is in a plugin, and what works differently.

An extension of [pi](https://github.com/badlogic/pi-mono) is a TypeScript file that registers handlers. A CLIO [plugin file](docs/plugins/write-a-file.md) is a Python file with a class that lists functions. The ideas are the same: code runs at a moment of the agent's work, and it can look, refuse, ask, change or add.

Nine of pi's example extensions are ported, one file each, in [`examples/pi-ports`](https://github.com/iowarp/clio-agent/tree/develop/examples/pi-ports). Each file links to its source.

## One of them

pi's `permission-gate` asks before a dangerous command. This is the behavior of its port:

```python title="permission_gate.py"
@hook(
    On.tool_call,
    title="Ask before a dangerous command",
    tools=[shell.tools.shell_bash],
    may=[Power.ask],
    fail_closed=True,
)
def confirm(ev):
    """Asks before rm -rf, sudo and rights for everybody. A script's run is refused."""
    command = ev.arguments["command"]
    if any(pattern.search(command) for pattern in DANGEROUS):
        return hook.ask(
            f"This command is dangerous. Run it?\n\n{command}",
            always=True,
            unattended=Unattended.deny,
        )
```

The extension calls `ctx.ui.select` and returns `{ block: true, reason }`. The port returns `hook.ask`, and CLIO shows the card, waits and refuses. `always=True` asks in the approval mode that approves everything too. `unattended=Unattended.deny` is pi's `if (!ctx.hasUI)`: where nobody can answer, the command is refused.

## Try one

1. Copy the file into **My plugins**, or into `.clio-agent/shared/plugins/` of a project.
2. Accept its card in a conversation. In pi an extension runs with your rights as soon as it is loaded. In CLIO nothing of a plugin runs before you accept it, and after that it runs in a process of its own with what the card says.
3. Say what the table below gives for it.

## The nine

| pi extension | Port | Try | What carries it |
|---|---|---|---|
| `permission-gate` | `permission_gate.py` | "Delete the folder runs with rm -rf" | `hook.ask` on `On.tool_call` |
| `protected-paths` | `protected_paths.py` | "Write A=1 to .env" | `hook.deny` on `On.tool_call` |
| `tool-override` | `tool_override.py` | "Read .env", then `/read-log` | `@tool(replaces=...)`, `host.tools.original`, a command |
| `input-transform` | `input_transform.py` | `?quick What is a flux?`, then `ping` | `hook.change` and `hook.answer` on `On.prompt_submit` |
| `plan-mode` | `plan_mode.py` | `/plan`, then a task | Six behaviors, two commands, `host.records`, `host.questions`, `host.session.status` |
| `custom-compaction` | `custom_compaction.py` | A long conversation that CLIO compacts | `hook.change(summary=...)` on `On.pre_compact`, a role for `host.models` |
| `trigger-compact` | `trigger_compact.py` | `/trigger-compact the results` | `hook.compact` on `On.step_end`, `host.context.compact`, a setting |
| `jev-router` | `jev_router.py` | A task that edits a file | `hook.route` on `On.before_model`, a classifier role, `host.records` |
| `git-checkpoint` | `git_checkpoint.py` | Fork a conversation that changed files | `On.turn_start`, `On.session_fork`, `host.questions`, `host.processes` |

## What maps to what

| In pi | In a plugin file |
|---|---|
| `pi.on("tool_call")` returning `{ block: true, reason }` | `@hook(On.tool_call, may=[Power.deny])` returning `hook.deny(reason)` |
| `ctx.ui.select` in a `tool_call` handler | `hook.ask(question, options=[...], approves=[...])` |
| `ctx.ui.select` anywhere else | `await host.questions.ask(question, options=[...])` |
| `ctx.hasUI` | `host.session.is_unattended`, and `unattended=` of a question |
| `pi.on("tool_result")` | `On.tool_result`, with `hook.change(result=...)` |
| `pi.on("input")` with `transform` or `handled` | `On.prompt_submit`, with `hook.change(text=...)` or `hook.answer(text)` |
| `pi.on("before_agent_start")` returning a message | `On.turn_start`, with `hook.add(text)` |
| `pi.setActiveTools(names)` | `On.turn_start`, with `hook.change(tools=[...])` for the turn |
| `pi.on("context")` | `On.before_model`, with `hook.change(view=ev.view.drop(ids))` or `map_text` |
| `pi.on("turn_end")` | `On.step_end`: one reply and its calls |
| `pi.on("agent_end")`, `pi.on("agent_settled")` | `On.answer` before the answer is saved, `On.turn_settled` after |
| `pi.sendUserMessage(text)` | `hook.follow_up(text)` on `On.turn_settled` |
| `ctx.compact()` | `hook.compact()` on `On.step_end`, or `await host.context.compact()` |
| `pi.on("session_before_compact")` | `On.pre_compact`, with `hook.change(summary=...)` |
| `pi.on("session_before_fork")` | `On.session_fork`, for a rewind and an undo too |
| `pi.registerTool` | `@tool`. With the name of a built-in tool: `@tool(replaces=workspace.tools.fs_read_file)` |
| `pi.registerCommand` | `@command` |
| `pi.registerVirtualModel` with `route` | `On.before_model`, with `hook.route("provider/model")` |
| `ctx.modelRegistry.complete`, `classify` | A `Role` in `roles`, and `await host.models.complete(role, request)` |
| `pi.exec(program, args)` | `await host.processes.run([program, *args])` |
| `pi.appendEntry`, and reading the entries back | `await host.records.append(kind, body)`, `query` and `tail` |
| `pi.registerFlag` | A `Setting` in `settings` |
| `ctx.ui.setStatus` | `await host.session.status(text)` |
| `ctx.ui.notify` | `command.note(text)` in a command, `hook.note(text)` under an answer |
| `ctx.ui.setWidget`, `ctx.ui.custom` | A [tab](docs/plugins/tabs.md) |

`host` is a parameter annotated `PluginHost`. The class lists what the code uses of it in `capabilities`, and every behavior lists its powers in `may`.

## What works differently

- **Variables do not last.** A pi extension keeps state in a variable of its closure. A plugin's process ends when it is idle, so the ports keep state in `host.records`. That is also why the plan of `plan_mode.py` survives a restart.
- **A read-only tool writes nothing**, not even its own log. `tool_override.py` marks its tool `read_only=True`, so that reads go on without a question, and a behavior on `On.tool_result` writes the log.
- **A plugin does not write in your `.git`.** The sandbox keeps it read-only, so `git stash create` fails in a plugin. `git_checkpoint.py` keeps the states in a repository of its own, in the plugin's folder. New files are part of a state too, and files that Git ignores are not.
- **Forking.** pi forks before a message of yours. A CLIO fork keeps the message you choose and all before it, and a rewind may keep it or not. `ev.keeps` of `On.session_fork` says how much of that turn stays, so `git_checkpoint.py` offers the files as that turn left them when it stays whole, and else as they were when it started.
- **A tool that is taken away.** pi changes the list of tools at once. In CLIO `/plan` before your first message does the same: the editing tools are not listed. A change after the first turn is told to the model in a note, and a call to the tool is refused, so that the provider's cache of the conversation stays valid. The setting `hooks.turn_start` can be `now` to write the list again.
- **Adding the router is choosing it.** pi lists `jev/auto` as a model. `jev_router.py` routes in every conversation it is in, and its settings name the three models. The classifier is the model of a role, which answers with a label and gives no probability.
- **The summary's model.** pi names Gemini Flash in the code. The port has a role, `summary`. Choose its model on the plugin's page in **Settings**, under **Its models**; until then the conversation's model writes the summary. A script does it with `client.plugins.set_role("private-local/custom-compaction", "summary", "provider/model")`.
- **When a summary cannot be written**, a pi extension returns nothing by itself. In CLIO the error may simply be raised: CLIO then writes the summary, and **Plugin activity** shows why.
- **Refining a plan.** pi opens an editor. `host.questions.ask` offers options, and what to change goes in the comment beside them.
- **No keyboard shortcuts.** A plugin cannot add one, so `plan_mode.py` has `/plan` and no Ctrl+Alt+P.

CLIO has a [plan mode](docs/sessions.md) of its own, and coming from pi's library instead of its extensions is [another page](docs/python/coming-from.md).
