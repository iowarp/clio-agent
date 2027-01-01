---
title: "Add a behavior"
description: "Code that CLIO runs at a moment of the agent's work. Ask before something happens, refuse it, change it or add to it, with the powers listed on the card, and what happens when nobody is there."
source: https://clio.iowarp.ai/docs/plugins/behaviors/
---

# Add a behavior

Code that CLIO runs at a moment of the agent's work. Ask before something happens, refuse it, change it or add to it, with the powers listed on the card, and what happens when nobody is there.

A behavior is something CLIO does by itself at a moment of the work. Text that tells the agent "never write to raw/" is advice, and a model can overlook it. A behavior is code that runs every time.

## Ask first

This one asks you before a command that deletes files:

```python title="ask_first.py"
DANGEROUS = re.compile(r"\brm\s+-|\bsudo\b|\bmkfs\b|\bdd\s+if=")

@hook(
    On.tool_call,
    title="Ask before deleting files",
    tools=[shell.tools.shell_bash],
    may=[Power.ask],
    fail_closed=True,
)
def confirm_delete(ev):
    """Asks before a command that deletes files or runs as administrator."""
    if DANGEROUS.search(ev.arguments["command"]):
        return hook.ask("This command deletes files or runs as administrator. Run it?")

class AskFirst(Plugin):
    """Asks before a command that deletes files or runs as administrator."""

    hooks = [confirm_delete]
```

- `On.tool_call` is the moment: before a tool runs.
- `tools` limits it to some tools. Take them from a marketplace module (`from clio.marketplace.default import shell`), or give a regular expression over whole names, such as `r"fs_(write|edit)_file"`. Without it, the behavior sees every tool.
- `may` lists the powers it uses. The card shows them. Anything else the function returns is refused.
- `fail_closed=True` stops the call when the [behavior itself fails](#when-the-behavior-fails). Without it, the call goes on.
- Returning nothing lets the call go on.

Its card:

```text title="The card of ask_first.py"
Ask First
  Can see the tool calls it makes (shell_bash)
  Can ask you about the tool calls it makes (shell_bash)
  Goes online nowhere
  What the author says it does:
    Asks before a command that deletes files or runs as administrator.
    Ask before deleting files: Asks before a command that deletes files or runs as administrator.
```

The question can have answers of its own:

```py
from clio import On, Power, hook

@hook(On.tool_call, title="Confirm a long job", tools=r"slurm_submit", may=[Power.ask])
def confirm_job(ev):
    """Asks which queue a job goes to."""
    return hook.ask(
        "This job may run for a day. Submit it?",
        options=["Submit", "Only this once", "No"],
        approves=["Submit", "Only this once"],
    )
```

`approves` names the answers that mean yes. The agent reads the answer that was chosen.

## Refuse

`hook.deny` refuses, and the agent reads the reason. Say what to do instead:

```python title="read_only_folder.py"
@hook(
    On.tool_call,
    title="Keep raw/ as it is",
    tools=[workspace.tools.fs_write_file, workspace.tools.fs_edit_file],
    may=[Power.deny],
    fail_closed=True,
)
def keep_raw(ev):
    """Refuses to write a file in a folder called raw."""
    if "raw" in PurePath(ev.arguments["path"]).parts:
        return hook.deny("raw/ holds the instrument's own files. Write to processed/ instead.")
```

A shell command can write to `raw/` too, and this behavior does not see it. A rule about files needs a second behavior for `shell.tools.shell_bash`, which looks at `ev.arguments["command"]`.

## The moments you will use most

| Moment | When | What it is good for |
|---|---|---|
| `On.tool_call` | Before a tool runs | Refuse, ask, correct the arguments |
| `On.tool_result` | Before the agent reads a result | Shorten it, add a unit or a warning |
| `On.prompt_submit` | When you send a message | Refuse it, take an id out, or add what the agent should know with it |
| `On.turn_start` | Before the agent starts on a message | Give it a rule with `hook.add(text, section="House rules")`, or leave tools out |
| `On.before_model` | Before every request to a model | Hide something from the model: it sees what this leaves |
| `On.step_end` | After each reply and its tool calls | End the turn: `hook.finish("Two tries are enough.")` |
| `On.stop` | When the agent wants to finish | Send it back to work: `hook.deny("There is no figure yet.")` |
| `On.answer` | Before the answer is saved | Add a note or a check under it |
| `On.turn_settled` | When the turn is over and saved | Keep a record, or start another with `hook.follow_up(text)` |

A behavior cannot allow what one of your rules denies: CLIO's own checks come after it.

These are all of them, in the order an agent meets them:

| Moment | When | Powers | What `hook.change` takes |
|---|---|---|---|
| `On.session_start` | A conversation is created | `add` |  |
| `On.session_fork` | Before a fork or rewind | `deny`, `ask` |  |
| `On.session_end` | A conversation is closed | it only looks |  |
| `On.prompt_submit` | A message is accepted, before anything is added to it | `deny`, `ask`, `change`, `answer`, `add` | `text` |
| `On.prompt_expansion` | A command became its prompt | `deny`, `ask`, `change`, `add` | `text` |
| `On.turn_start` | Before the prompt and tools of the turn are built | `change`, `add` | `tools` |
| `On.before_model` | Every model request | `deny`, `change`, `answer`, `route` | `view`, `params` |
| `On.after_model` | Every reply, before it is shown or recorded | `change`, `again` | `text`, `calls` |
| `On.model_failed` | A request failed after the provider's own retries | `route`, `again` |  |
| `On.tool_call` | Every tool call | `deny`, `ask`, `change`, `answer` | `arguments` |
| `On.tool_result` | Every result, raised errors included | `change`, `add` | `result`, `failed` |
| `On.step_end` | A step is recorded, before the next request | `add`, `compact`, `finish` |  |
| `On.pre_compact` | Before a compaction | `deny`, `change`, `add` | `focus`, `keep`, `summary` |
| `On.post_compact` | After a compaction succeeded or failed | `add` |  |
| `On.subagent_start` | Before a child starts | `deny`, `ask`, `change`, `add` | `task` |
| `On.subagent_stop` | A child finished, before its caller reads the answer | `deny`, `change`, `add` | `result` |
| `On.stop` | The agent wants to end the turn | `deny` |  |
| `On.answer` | The final answer, before it is saved | `note`, `check`, `revise` |  |
| `On.turn_settled` | After the turn is published | `follow_up` |  |

The function gets the event, here `ev`. It has what the moment is about: `ev.tool` and `ev.arguments` for a call, `ev.text` for a message, `ev.answer` for the final answer. The [reference](docs/plugins/reference.md#moments-of-a-behavior) lists what is in each.

## Return an action

| Return | Power in `may` | What happens |
|---|---|---|
| `hook.ask(question)` | `Power.ask` | You are asked before it goes on |
| `hook.deny(reason)` | `Power.deny` | It does not happen. The agent reads the reason |
| `hook.change(arguments={...})` | `Power.change` | It goes on with other arguments. `result=`, `text=` and `view=` replace the others |
| `hook.add(text)` | `Power.add` | The agent reads the text too |
| `hook.answer(value)` | `Power.answer` | The value stands in for the tool's result, the model's reply, or the whole answer to a message |
| `hook.route("provider/model")` | `Power.route` | The request goes to another model |
| `hook.compact()`, `hook.finish(reason)` | `Power.compact`, `Power.finish` | After a step, the conversation is compacted or the turn ends |
| `hook.follow_up(text)` | `Power.follow_up` | Another turn starts with the text |
| `hook.note(text)`, `hook.check(passed, text)` | `Power.note`, `Power.check` | A line under the final answer |

## When the behavior fails

Your code can raise an error, take too long, or return something its `may` does not list. The behavior has then said nothing: the work goes on, and **Plugin activity** shows the failure. Write `fail_closed=True` for one that guards something. For one that may refuse, say which you want: with neither `True` nor `False`, `clio-agent plugin check` asks you to choose. What a failure does then depends on the moment:

- What was asked about does not happen: `session_fork`, `prompt_submit`, `prompt_expansion`, `turn_start`, `before_model`, `tool_call`, `pre_compact`, `subagent_start`.
- It has happened already, so the agent reads that the content was withheld: `after_model`, `tool_result`, `subagent_stop`.
- There is nothing to stop, and the work goes on: `session_start`, `model_failed`, `step_end`, `post_compact`, `stop`, `answer`, `turn_settled`.

Python code has no time limit unless `timeout=` gives it one, in seconds. A program of `hooks.json` has 30 seconds, or what its entry says in `timeoutMs`. One that passes its limit has failed.

## When nobody is there

In a script, and in the approval mode that approves everything, nobody answers a question. By default the answer is then yes, and CLIO records it with the run. Two arguments make a question stricter:

- `hook.ask(..., always=True)` asks in the approval mode that approves everything too.
- `hook.ask(..., unattended=Unattended.deny)` refuses in a script's run.

A script, or the person who starts it, can set every such question to be refused. [Trust and safety](docs/plugins/trust.md#when-nobody-is-there) has that setting.

## When several apply

Behaviors that change something run first, each on what the one before left. Those that refuse or ask run after them, on the final form. One that may do both is asked again when something changed after it ran, so let it return nothing when there is nothing left to change. All questions about one call are on one card, and the call runs when each has a yes.

> **Tip**
>
> Make a behavior exactly as wide as the rule. One that asks about every command is turned off within a day.

## Remember something

A variable of your module does not last from one run to the next. Keep what must last in the plugin's records. This behavior counts the calls that failed, and ends the turn after three:

```py
from clio import Capability, On, Plugin, PluginHost, Power, hook
from clio.hooks import CallStatus

@hook(On.step_end, title="Stop after three failures", may=[Power.finish])
async def stop_failing(ev, host: PluginHost):
    """Ends a turn in which three calls failed."""
    for call in ev.calls:
        if call.status is CallStatus.failed:
            await host.records.append("failure", {"turn": ev.turn_id, "tool": call.tool})
    failed = await host.records.query("failure", where={"turn": ev.turn_id})
    if len(failed) >= 3:
        return hook.finish("Three calls failed. Tell me how to go on.")

class ThreeFailures(Plugin):
    """Ends a turn in which three calls failed."""

    hooks = [stop_failing]
    capabilities = [Capability.records]
```

## Whole behaviors to start from

[Coming from pi](docs/plugins/coming-from-pi.md) lists nine plugins of one file each: a gate before dangerous commands, protected paths, a plan mode, a model router, a checkpoint of your code and more. [Check and test](docs/plugins/check-and-test.md) shows how to try yours without a server.
