---
title: "Plugins and marketplaces"
description: "Give a Python agent CLIO's plugins, plugins from a marketplace of your own, and the addresses and keys they need."
source: https://clio.iowarp.ai/docs/python/plugins-and-marketplaces/
---

# Plugins and marketplaces

Give a Python agent CLIO's plugins, plugins from a marketplace of your own, and the addresses and keys they need.

A plugin is a ready-made ability: tools, know-how and helpers for one kind of work, such as reading HDF5 files or controlling a Home Assistant. This page shows how an agent gets CLIO's plugins, plugins of your own, and what a plugin needs to work.

Needs CLIO newer than 0.9.7.8.

## A complete agent

This lab assistant corrects sensor readings. It has one plugin of CLIO's more than `StandardAgent`, one fewer, and one from the lab's own marketplace, which needs to know where the calibration table is:

```python
from clio import ClaudeCode, Marketplace, Provider
from clio.marketplace.default import StandardAgent, browser, pandas

ours = Marketplace.path("our_plugins")  # a folder beside this script
calibration = ours.plugin("calibration")

DEMO = Path(tempfile.gettempdir()) / "clio-demo-readings"

class Calibrator(StandardAgent):
    """A lab assistant that reports what the sensors measured."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    plugins = [pandas, calibration(OFFSETS=DEMO / "offsets.csv")]  # added to StandardAgent's
    without = [browser]  # dropped from StandardAgent's
```

The question does not mention the plugin. The agent finds it by what it is for:

```python
    result = Calibrator.run(
        "What did sensor s2 measure in readings.csv?", workspace=DEMO, model=args.model, **other
    )
```

The whole script is [`own_marketplace.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/own_marketplace.py), with its marketplace in [`our_plugins/`](https://github.com/iowarp/clio-agent/tree/develop/examples/sdk/our_plugins). It needs [uv](https://docs.astral.sh/uv/), which runs the plugin's server:

```bash
python own_marketplace.py
```

## CLIO's plugins

Every plugin of CLIO's marketplace is a name in `clio.marketplace.default`. Your editor completes it, and a wrong name fails as an import. A name with a hyphen is written with an underscore: `deep-research` is `deep_research`.

An imported plugin also holds the names of its tools and subagents, for [settings](docs/python/settings.md) that take them:

```py
from clio.marketplace.default import delegation, shell

shell.tools.shell_bash          # a tool
delegation.subagents.explore    # a subagent
```

To hold a plugin to a version, write `hdf5 >= "2.1"` or `hdf5.at("^2")`. [What's available](docs/sdk/available.md) lists the plugins, and [Define an agent](docs/python/define-an-agent.md#add-and-drop-plugins) says how a subclass adds and drops them.

## Another marketplace

What several scripts share goes in a marketplace: a git repository, or a folder.

```py
from clio import Marketplace
from clio.marketplace.default import StandardAgent

acme = Marketplace("github.com/acme/lab-plugins", ref="v1.4.0")   # git, at a tag

class Lab(StandardAgent):
    """Runs our lab's spectra analysis."""

    plugins = [acme.plugin("spectra")]

Chemist = acme.agent("chemist")      # an agent that marketplace ships
Chemist.run("Fit the peaks in run42.h5")
```

- **Pin it.** `ref` is a branch or a tag, and `commit` an exact commit. Without either you get the repository's default branch as it is when the script runs.
- **A folder** (`Marketplace.path`) is read when the script starts, so a wrong name fails at once: `our_plugins has no plugin 'calibraton'. It has: calibration.` An edit reaches the next run. The folder must be on the machine CLIO runs on.
- **It is installed** on the CLIO the script uses, before the run, and stays there, as if you had added it in the app. If you already have another version of it, this one takes its place, unless you give it a name: `Marketplace(..., name="acme-pinned")`.
- **An agent from `Marketplace.agent`** can be run and given settings, but not subclassed. To build on a marketplace's work, add its plugins to an agent of CLIO's.

[Share a plugin](docs/plugins/share.md#a-marketplace-of-your-own) shows what goes in the folder. A folder with skills alone also works.

## Give a plugin its inputs

Some plugins need an address, a program or a key. Call the plugin with them:

```python
    house = home_assistant(url=Url(address), token=Secret.env("HA_TOKEN"))
```

The code is from [`outside_world.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/outside_world.py), which asks an agent about the lights in a house.

- **They are this agent's alone.** The plugin works for its runs even if its connector is off in CLIO, and nothing changes in the app.
- **What you leave out** comes from CLIO, if you saved it there. If it is nowhere, the run stops before it starts, with [`MissingSetting`](docs/python/errors.md#before-a-run).
- **A key must be a `Secret`**; an address or a path is text, a `Path` or a `Url`. The other way round is a `TypeError`, and so is a wrong name, which lists the right ones. See [Set-up, secrets and CI](docs/python/setup-and-secrets.md).
- **A plugin of your own** takes the variables its servers read: `${OFFSETS}` in its `mcp.json` is `calibration(OFFSETS=...)`.
- **A sign-in is not an input.** A person does it once, with `clio-agent setup` or in the app.

Inputs are a setting too. `configure` gives an instance or one run others, and the rest of the class's stay:

```python
    other = {"configure": [calibration(OFFSETS=args.offsets.resolve())]} if args.offsets else {}
```

## Trust

In the app, a person reviews a plugin's code before CLIO runs it. Nobody is there during a script's run, so CLIO trusts the plugins the agent needs, because you named them in your code. It trusts those plugins and no others of their marketplace, and only until the run ends; the next run trusts them again. In the app they still wait for a person's review. `result.trusted` lists what a run trusted, and so does the banner.

While it works, an agent can also add a plugin that CLIO has, which `result.approved` lists, or one that it wrote itself in that conversation, which `result.unattended_answers` lists. To prevent both, [say which tools it may call](docs/python/settings.md#keep-the-agent-from-running-programs).

An update of a plugin that nobody has reviewed waits, and the version before it is used. The exception is a plugin you name with its marketplace, as `acme.plugin("spectra")` does: you asked for that marketplace as it is now.

A run whose questions [your script answers](docs/python/answer-the-agent.md) trusts nothing by itself.
