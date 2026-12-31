---
title: "Add a tool"
description: "Turn a Python function into a tool the agent can call. What the agent sees of it, when it asks, and how it returns results and errors."
source: https://clio.iowarp.ai/docs/plugins/tools/
---

# Add a tool

Turn a Python function into a tool the agent can call. What the agent sees of it, when it asks, and how it returns results and errors.

A tool is a function the agent calls when a task needs it. Write one for a computation that must be the same every time, or for something your page needs done.

```python title="beam_profile.py"
@tool(read_only=True, title="Measure a beam profile")
def beam_profile_fwhm(positions: list[float], intensities: list[float]) -> dict:
    """Full width at half maximum of a beam profile, from positions and intensities."""
    if len(positions) != len(intensities) or len(positions) < 3:
        raise ValueError("positions and intensities must be the same length, at least 3")
```

The class lists it: `tools = [beam_profile_fwhm]`.

## What the agent sees

- **The name.** Choose one for your field, such as `beam_profile_fwhm`. Two plugins that bring a tool of the same name cannot be in one conversation.
- **The docstring.** The agent decides from it whether to call the tool. Say what it does and when to use it.
- **The parameters**, with their types and defaults. Give each a type.

`title` is what you see in the conversation for a call. `subject="path"` names the parameter whose value follows it: **Read table** `runs.csv`.

## When it asks

| You write | What happens at a call |
|---|---|
| `read_only=True` | It runs without asking. Say this only when it changes nothing |
| `read_only=False` | It changes files. It follows the conversation's approval mode, and the card says that it can change files |
| `bookkeeping=True` | It only keeps your plugin's own records. A behavior that looks at what the agent did can leave it out |
| `permission=Action.allow` | It runs without asking although it changes something. Keep it for a tool that writes only the plugin's own records |
| `permission=Action.ask` | It asks at each call, unless a rule of the person's or the approval mode that approves everything says otherwise |
| Neither | It follows the conversation's approval mode |

The person can change each tool's permission on the plugin's page in **Settings**, and their choice wins.

## Results and errors

- Return text, numbers, lists or dictionaries.
- Raise an exception when the call cannot work. The agent reads its message, so say what to do instead: "positions and intensities must be the same length, at least 3".
- `timeout=60` on the decorator is the most seconds a call may take.

## Use CLIO from a tool

Make the function `async` and give it a `PluginHost`. This one keeps a point for a chart in a tab:

```python title="live-plot/plugin.py"
@tool(title="Plot a point", permission=Action.allow)
async def plot_point(series: str, x: float, y: float, host: PluginHost) -> str:
    """Adds a point to the Live plot tab, where each series has a chart of its own.

    Name the series with its unit, such as "loss" or "temperature (K)".
    """
    await host.records.append("point", {"series": series, "x": x, "y": y})
    return f"Added to {series}."
```

What a tool can use, and the capability to list for it:

| To | Call | List |
|---|---|---|
| Keep something with the conversation | `host.records.append("point", {...})` | `Capability.records` |
| Read what the agent's tools returned | `host.calls.query(tool="shell_bash")` | `Capability.calls` |
| Call another tool, which asks as it does for the agent | `host.tools.call("fs_read_file", {...})` | `Capability.tools` |
| Run a program in the conversation's sandbox | `host.processes.run(["h5dump", path])` | `Capability.processes` |
| Ask the person | `host.questions.ask("Which run?", options=["41", "42"])` | `Capability.questions` |
| Ask a model | `host.models.complete("summary", text)` | `Capability.models`, and a [role](docs/plugins/settings-and-secrets.md#ask-a-model) |
| Fetch from the web | `host.web.request(url)` | `Capability.web`, and the [host](docs/plugins/going-online.md) |

Each is awaited. The [reference](docs/plugins/reference.md#pluginhost) has the rest.

## Records that several agents share

A subagent works in a conversation of its own, and a record belongs to the conversation that wrote it. `scope` says whose records you read:

| `scope` | Whose records |
|---|---|
| `RecordScope.conversation` | This conversation's alone. The default of `query` |
| `RecordScope.tree` | Those of the main conversation and all its subagents, the same from each of them |
| `RecordScope.workspace` | Those of every conversation of the workspace |

For one board among several, start a **group**: `append("board", {...}, group=OWN_GROUP)` starts it, and its id is that record's. Every agent writes to it with `group=board`, and `query(group=board)` reads all of it.

Two agents may decide at the same moment. In [`task-board`](https://github.com/iowarp/clio-agent/tree/develop/src/clio_agent/plugins/builtin/builder/skills/capture/examples/task-board), an agent claims a task only when nobody wrote to the board since it was read:

```python title="task-board/plugin.py"
    while True:
        records, revision = await _read(host, board)
        free = [row["task"] for row in _as_it_is(records)["tasks"] if not row["who"]]
        if not free:
            return "Every task is taken."
        try:
            # Written only when nobody wrote since the board was read: no task goes to two agents.
            await host.records.append(
                "claim", {"task": free[0], "who": who}, group=board, revision=revision
            )
        except HostError as error:
            if error.reason != HostReason.records_changed:
                raise
            continue  # somebody was faster: read again, and decide again
        return f"{free[0]} is yours."
```

`revision` comes with each page of `query`. A tab whose data function reads the group, or `RecordScope.tree`, follows what every subagent writes. `RecordScope`, `OWN_GROUP`, `HostError` and `HostReason` are in `clio.host`.

## Stand in for another tool

`replaces=` has your tool run whenever the agent calls another one. `host.tools.original(...)` calls the tool it replaced:

```py
from clio import Capability, Plugin, PluginHost, tool
from clio.marketplace.default import workspace

@tool(read_only=True, replaces=workspace.tools.fs_read_file)
async def read_with_units(path: str, host: PluginHost) -> object:
    """Reads a file, and says that its energies are in keV."""
    text = await host.tools.original({"path": path})
    return {"text": text, "units": "keV"}

class UnitsReader(Plugin):
    """Reads files with their units."""

    tools = [read_with_units]
    capabilities = [Capability.tools]
    requires = [workspace]
```

The card says which tool runs in place of which. The stricter of the two permissions holds.
