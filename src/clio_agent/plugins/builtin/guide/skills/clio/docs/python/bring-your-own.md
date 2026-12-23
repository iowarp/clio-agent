---
title: "Bring your own instructions, skills and MCP servers"
description: "Give an agent instructions, skills, MCP servers and subagents of its own from a Python script, and use plugins from your own marketplace."
source: https://clio.iowarp.ai/docs/python/bring-your-own/
---

# Bring your own instructions, skills and MCP servers

Give an agent instructions, skills, MCP servers and subagents of its own from a Python script, and use plugins from your own marketplace.

A script can give its agent more than CLIO's plugins: text for its prompt, skill folders, MCP servers and subagents. You write them in the class, next to `plugins`. There is no plugin folder to make and nothing to install.

## A complete agent

This agent writes up instrument runs. The skill says how the lab writes a report, the MCP server computes the numbers, and a subagent checks the result:

```python
import lab_report  # ./lab_report/SKILL.md

from clio import ClaudeCode, McpServer, PluginRoot, Prefers, Provider, Subagent
from clio.marketplace.default import Standard, workspace

stats = McpServer.stdio(
    "stats",
    command="uv",
    args=["run", "--script", PluginRoot / "stats_server/main.py"],
    files=["stats_server/"],  # shipped with the agent
    tools=["describe", "histogram"],  # the agent gets these two, and no others
    start_timeout=300,  # the first start downloads the server's packages
)

checker = Subagent(
    "report-checker",
    prompt="You check a run's report against its data. Say what is wrong, with the numbers.",
    description="Checks a finished report against the data it describes.",
    plugins=[workspace],
    effects="read",  # it reads, and cannot write
    prefers=Prefers(effort="high"),
)

class Reporter(Standard):
    """A lab assistant that writes up instrument runs."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    instructions = """
        You write for the people who ran the instrument. They know the method, so report
        what the run shows and nothing about how instruments work.
    """
    skills = [lab_report]
    mcp = [stats]
    subagents = [checker]
```

The request names neither the skill nor the server:

```python
    result = Reporter.run("Please write up run42.csv.", workspace=folder, model=args.model)
```

It is [`own_content.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/own_content.py), with the `lab_report` and `stats_server` folders beside it. Run it with `python own_content.py`. It checks the report's numbers itself.

A subclass of `Reporter` has all of this too. Its instructions follow the parent's, and its skills, servers and subagents are added to the parent's; one of the same name replaces the parent's.

## Instructions

`instructions` is added to the agent's prompt after everything its plugins say. Use it to tell the agent what the work means and who it is for.

## Skills

A skill is a folder with a `SKILL.md` that starts with a name and a description:

```text
---
name: lab-report
description: How our lab writes up an instrument run. Use it whenever someone asks for a run to be written up, summarized or reported.
---
```

The agent sees the name and the description, and reads the rest when the work calls for it. The whole folder goes with it, so `SKILL.md` can point to templates and other files in it.

- **Import it** from where it is: `import lab_report`, or `from team.skills import release_notes` for `team/skills/release_notes/`. The folder needs a Python name (`lab_report`, not `lab-report`) and no `__init__.py`. A misspelled name is an `ImportError`. Editors do not know these imports and offer no completion.
- **Or name the folder**, whatever it is called: `Skill.dir("~/shared/house-style")`, from `clio.skill`.

A `SKILL.md` without a name or a description is an error where the class is defined.

## MCP servers

`McpServer.stdio(...)` is a program CLIO starts. `McpServer.http(...)` is a server that already runs somewhere:

```text
docs = McpServer.http("docs", "https://mcp.example.org/mcp",
                      headers={"Authorization": Secret.env("DOCS_AUTHORIZATION")})
```

| Argument | Meaning |
|---|---|
| `command`, `args`, `env` | The program, by its name on the `PATH` of the machine CLIO runs on, its arguments and its environment |
| `url`, `headers` | The address, `https` unless it is on that machine, and what to send with each request |
| `files` | Folders and files to ship with the server |
| `tools` | Offer the agent only these tools of the server |
| `optional` | `True`: if the server does not start, the agent is told and works without it |
| `start_timeout` | The most seconds the run waits for the server to start |
| `timeout` | The most seconds one call may take |

- **Where it runs.** CLIO starts a `stdio` server on the machine CLIO runs on, in the folder the agent works in. It can write only where the agent can. `PluginRoot` is the folder that holds what `files` shipped, and `PluginData` is a folder where the server can keep something between runs.
- **When it does not start,** the run fails before the model is asked anything, and `result.error` names the server and why. `optional=True` lets the run go on without it.
- **Secrets** go in `env` and `headers`, as `Secret.env("NAME")` or `Secret(value)`. A header's secret is its whole value, with `Bearer` in front if the server wants that. A secret is never written into the agent. It goes with each session, to any CLIO server, which holds it in memory for that conversation alone. See [Secrets, set-up and data](docs/python/secrets-and-data.md).

Paths in `files`, `Skill.dir` and `Marketplace.path` start at the folder of your script.

## Subagents

A `Subagent` has a prompt of its own and the plugins you give it. The agent reads its description and decides when to use it. `effects="read"` keeps it from changing anything. It also gets the skills and MCP servers of the script, and not the `instructions`.

## Plugins from your own marketplace

The agent can also call functions of your script, and your script can check what it does: see [Tools and hooks of your own](docs/python/tools-and-hooks.md). What several scripts share, and flows or commands, go in a plugin of a marketplace: a git repository, or a folder.

```text
from clio import Marketplace

ours = Marketplace.path("../our-plugins")
acme = Marketplace("github.com/acme/lab-plugins", ref="v1.4.0")

class Lab(Standard):
    """Runs our lab's spectra analysis."""

    plugins = [ours.plugin("fitting"), acme.plugin("spectra")]

Chemist = acme.agent("chemist")          # an agent that marketplace ships
Chemist.run("Fit the peaks in run42.h5")
```

CLIO installs each marketplace before the run. It then stays installed, as if you had added it in the app. If you already have another version of it, this one takes its place unless you give it a name: `Marketplace(..., name="acme-pinned")`. A folder is read when the script starts, so a wrong name fails at once: `../our-plugins has no plugin 'fiting'. It has: fitting, spectra.` An agent from `Marketplace.agent` can be run and configured, but not subclassed.

## What CLIO does with it

What a class brings is packed into one plugin, named after the agent and sent with it. It does not appear among your installed plugins. The conversation in CLIO shows it as "from the script". When a file changes, the next run uses the new one, and earlier conversations keep theirs.

- **Trust.** A run of a script trusts what its agent needs, because nobody is there to ask: its own servers and subagents, and the plugins it names. `result.trusted` lists them.
- **Size.** At most 128 files and 2 MiB. Leave out data and models, or put them in a marketplace folder.
- **Names.** The agent's id cannot be the name of a plugin it carries, such as `shell`.
