---
title: "Write a plugin file"
description: "The smallest plugin, where to save it, what CLIO reads from it, when it needs a folder, and what happens when you change it."
source: https://clio.iowarp.ai/docs/plugins/write-a-file/
---

# Write a plugin file

The smallest plugin, where to save it, what CLIO reads from it, when it needs a folder, and what happens when you change it.

A plugin file is Python. It has a class that inherits from `Plugin`, and the class lists what the plugin adds. This is a whole one:

```python title="beam_profile.py"
"""A tool: the same computation every time, with nothing to rewrite."""

from clio import Plugin, tool

@tool(read_only=True, title="Measure a beam profile")
def beam_profile_fwhm(positions: list[float], intensities: list[float]) -> dict:
    """Full width at half maximum of a beam profile, from positions and intensities."""
    if len(positions) != len(intensities) or len(positions) < 3:
        raise ValueError("positions and intensities must be the same length, at least 3")
    peak = max(intensities)
    above = [x for x, y in zip(positions, intensities, strict=True) if y >= peak / 2]
    return {"peak": peak, "fwhm": max(above) - min(above)}

class BeamProfile(Plugin):
    """Measures a beam profile the same way every time."""

    tools = [beam_profile_fwhm]
```

- The class name gives the plugin its id, `beam-profile`, and its title, "Beam Profile".
- The first sentence of the docstring is its description.
- `tools` is one of the [lists a class can have](docs/plugins/reference.md#the-class). A misspelled list is an error, not a plugin without tools.

## Use it

1. Start from one that works. On the machine that runs CLIO:

   ```console
   $ clio-agent plugin new beam-width
   ```

   It writes `beam_width.py` into **My plugins**, a folder of your CLIO configuration, and prints the path. `--tab`, `--behavior` and `--viewer .cif` start from another example.

2. Change the file in your editor, then have it checked:

   ```console
   $ clio-agent plugin check beam_width.py
   ```

   It prints the plugin's card and every mistake with its line. Nothing of the plugin runs. [Check and test](docs/plugins/check-and-test.md) explains what it says.

3. Go to a conversation. CLIO has seen the file and shows its card. Accept it, and ask for something the tool does:

   ```text
   What is the width of the profile in beam_04.csv?
   ```

You installed nothing and restarted nothing.

## Where files go

| Place | Applies to |
|---|---|
| **My plugins**: `my-plugins/` in [CLIO's configuration folder](docs/configuration.md) | All your conversations, unless you narrow it on the plugin's page |
| **A project**: `.clio-agent/shared/plugins/` in the workspace | Conversations in that workspace, for everyone who works in it |

Both are on the machine where the agent runs, which may not be the one in front of you. Commit a project's folder to Git, and everyone who clones the project is asked about its plugins. Nothing of them runs before that.

CLIO ignores a file whose name starts with `.` or `_`.

## CLIO reads the class, and does not run it

The card describes a plugin that has never run. So CLIO reads the class and the decorators from the text of the file, and each value must be written out:

- a literal, such as `"views/notes.html"`;
- a call to one of the names of `clio`, such as `Tab(...)`;
- a name the file binds once to one of these, or to a decorated function.

```py
from clio import Plugin, tool

names = ["a", "b"]

@tool
def first(text: str) -> str:
    """The first word of a text."""
    return text.split()[0]

class Words(Plugin):
    """Counts words."""

    tools = [first]                     # read
    keywords = [n for n in names]       # refused: a loop has to run
```

The rest of the file is ordinary Python, and what is inside your functions is yours. Three more rules follow from the reading:

- Every decorated function is in a list of the class. One you forgot is reported.
- A word from a fixed set is a name: `Power.ask`, not `"ask"`.
- An attribute of your own starts with an underscore.

## When one file is not enough

A plugin with pages, skill folders or modules of its own is a folder, with the class in `plugin.py`:

```text
notes-tab/
  plugin.py the class
  views/
    notes.html
    notes.js
```

Paths in the class start at this folder, and none may leave it. Import your own modules with `from .fitting import fit`.

A [flow](docs/sdk/flows.md) needs a module of its own beside `plugin.py`, because CLIO loads that module alone. It cannot use the plugin's Python packages.

## What your functions can use

Your code runs in a process of its own, not in CLIO's. It has the Python standard library, the packages in `requirements`, `clio`, and the plugin's files.

For anything of CLIO, give the function a parameter annotated `PluginHost`:

```python title="notes-tab/plugin.py"
@tool(title="Take a note", permission=Action.allow)
async def take_note(text: str, host: PluginHost) -> str:
    """Keeps a note in the Notes tab. Use it when the person asks to note something down."""
    await host.records.append("note", {"text": text})
    return "Kept."
```

The agent does not see this parameter: CLIO fills it in. The class lists the part it uses, here `capabilities = [Capability.records]`, and the card says so. The [reference](docs/plugins/reference.md#pluginhost) has every call.

A variable of your module does not keep its value. The process ends when it is idle and starts again for the next call, so keep what must last in `host.records`, or in a file in `await host.paths.data()`.

## Change it

Save the file. CLIO notices, and asks you about the new version in the conversation. Until you answer, the version you accepted goes on. With a mistake in the file, the conversation shows what is wrong, the file and the line, until you fix it. A change to text alone, such as a skill in My plugins, applies without a question.

A file with a mistake changes nothing: the version from before stays in use, and CLIO names the line.

## The parts, one page each

- [A tool](docs/plugins/tools.md): A function the agent calls.
- [A behavior](docs/plugins/behaviors.md): Refuse, ask first, change or add, at a moment of the work.
- [A tab](docs/plugins/tabs.md): A page beside the conversation, and the data it follows.
- [A viewer](docs/plugins/viewers.md): A page that opens a type of file.
- [Commands, skills and reminders](docs/plugins/commands-and-skills.md): Ways to start work, and what the agent reads.
- [What @ can name](docs/plugins/mentions.md): Point the agent at a sample, a run or a place inside a file.
- [Settings and secrets](docs/plugins/settings-and-secrets.md): Values the person chooses, and keys your code never has.
- [Packages and programs](docs/plugins/packages-and-programs.md): Python packages, and what CLIO installs for you.
- [Going online](docs/plugins/going-online.md): Name the hosts, and what happens with another.
