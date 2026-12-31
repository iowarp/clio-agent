---
title: "Add commands, skills and reminders"
description: "A command starts work when you type its name. A skill, instructions and reminders are text the agent reads. Which one to use, and a plugin that has them all."
source: https://clio.iowarp.ai/docs/plugins/commands-and-skills/
---

# Add commands, skills and reminders

A command starts work when you type its name. A skill, instructions and reminders are text the agent reads. Which one to use, and a plugin that has them all.

A command is for you: you type it. The rest of this page is text for the agent. They differ in when the agent reads it.

| Part | When the agent reads it | Use it for |
|---|---|---|
| Instructions | In every request | One to three sentences it could not know, such as the units of your files |
| Reminder | At one moment, such as the start of each turn | Something it forgets in a long conversation |
| Skill | When a task calls for it | A procedure of several steps |

One plugin can have all of them. This one tells CLIO how a lab checks a beamline run:

```python title="lab-checks/plugin.py"
class LabChecks(Plugin):
    """How this lab checks a beamline run before analysis."""

    instructions = "Energies in this lab's files are in keV, even where an axis has no units."
    skills = [
        Skill.dir("skills/check-a-run"),
        Skill.text(
            "name-a-run",
            "How this lab names run files. Use when a run is saved or renamed.",
            "Write `<date>_<sample>_<number>.h5`, with the date as YYYYMMDD.",
        ),
    ]
    commands = [check_run]
    reminders = [
        Reminder("raw-data", On.turn_start, "raw/ holds the only copy of the instrument's files."),
    ]
    settings = [Setting("frames", "Frames in a run", 1800)]
```

## Commands

You type `/check-run run42.h5`, and CLIO calls the function with what follows the name:

```python title="lab-checks/plugin.py"
@command("check-run", title="Check a run", arguments="<run file>")
async def check_run(args: str, host: PluginHost):
    """Checks a beamline run before it is analysed."""
    if not args:
        return command.note("Say which run: /check-run run42.h5")
    frames = await host.settings.get("frames")
    return command.prompt(f"Load the check-a-run skill and check {args}. Expect {frames} frames.")
```

| Return | What happens |
|---|---|
| `command.prompt(text)` | The text starts a turn, as if you had sent it |
| `command.note(text)` | The text is shown to you. The agent does not read it |
| `command.draft(text)` | The text is put in the message box, for you to change and send |
| Nothing | The function did its work, and there is nothing to say |

Keep the prompt short and name the skill that does the work. The procedure is then in one place.

If two plugins have a command of the same name, type `/lab-checks:check-run`.

The function works between turns too: it can read the conversation, ask the person and keep records. When it fails, the person reads the exception's text and the line it came from.

A command that is only a text for the agent needs no function. Put it in `commands/check-run.md` beside `plugin.py`, with `$ARGUMENTS` where the rest of the line goes.

## Skills

The agent always sees a skill's name and description, and reads the rest when it decides to. So the description decides whether the skill is ever used. Write when to use it, in the words a person would use: "Use when a run is saved or renamed."

- `Skill.text(name, description, text)` keeps a short one in the file.
- `Skill.dir("skills/check-a-run")` is a folder with a `SKILL.md`. Tables, templates and small scripts beside it travel with it.

The name has lowercase letters, digits and hyphens, and is the same as the folder. Two plugins with a skill of the same name cannot be in one conversation.

## Instructions

They are in every request, so each sentence costs something at every step. Write facts: "Energies are in keV". A rule that must hold is a [behavior](docs/plugins/behaviors.md), because a model can overlook a sentence.

## Reminders

A reminder is for `On.turn_start`, the start of each turn, or `On.tool_result`, with a tool's result. The text is a [Jinja](https://jinja.palletsprojects.com/) template, and one that comes out empty is not sent:

```py
from clio import On, Reminder

after_export = Reminder(
    "after-export",
    On.tool_result,
    "{% if tool == 'cad_export' %}Check the export before you go on.{% endif %}",
)
```

## Subagents

A subagent does one kind of work with a prompt of its own, in a conversation of its own. The same plugin has one that checks units:

```python title="lab-checks/plugin.py"
    subagents = [
        Subagent(
            "units-reviewer",
            prompt="Find the unit of every quantity in the text you are given. Report each one "
            "that is missing or converted wrongly, with its line and the fix. Say so when all "
            "are consistent.",
            description="Checks the units of an analysis before it is reported. Give it the "
            "text and the data's unit conventions.",
            effects=Effects.read,
        )
    ]
```

The agent reads `description` to decide when to hand work over. `effects=Effects.read` keeps the subagent from changing anything. For a long prompt, put it in a file and write `prompt=PromptFile("prompts/units.md")`.

For steps in a fixed order, with checks between them, [write a flow](docs/sdk/flows.md) and list it in `flows`.
