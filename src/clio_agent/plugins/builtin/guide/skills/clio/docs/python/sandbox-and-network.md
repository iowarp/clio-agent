---
title: "Sandbox and network"
description: "Choose the folders an agent's commands may write, the environment variables they see and the hosts they reach."
source: https://clio.iowarp.ai/docs/python/sandbox-and-network/
---

# Sandbox and network

Choose the folders an agent's commands may write, the environment variables they see and the hosts they reach.

An agent runs commands and scripts of its own. By default they can write only the workspace and temporary folders, see your environment without its credentials, and reach any host. `Sandbox` changes each of these for one agent or one run.

Needs CLIO newer than 0.9.7.8.

## A complete agent

```python
class Builder(StandardAgent):
    """Builds the project and reports what the build printed."""

    model = ClaudeCode("claude-sonnet-5-5")
    sandbox = Sandbox(
        write=[CACHE],  # besides the workspace
        env=["CI", "CARGO_*"],  # besides PATH, HOME and the other basic ones
        network=Network(allow=["pypi.org", "files.pythonhosted.org"]),
    )
```

The whole script is [`sandbox.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/sandbox.py). Its build fills a cache outside the workspace, then calls a host that is not on the list:

```bash
python sandbox.py
python sandbox.py --offline   # no network at all
```

## Give only what differs

Each part you leave out stays as it is. An instance or a run can change one part and keep the class's others:

```python
    # An instance or a run changes one part; the others stay the class's.
    limits = {"sandbox": Sandbox(network=Network.none())} if args.offline else {}
```

The sandbox belongs to one conversation and its subagents. It is fixed when the conversation starts and changes nothing in the app.

## Folders to write

`write` names folders the agent may write besides the workspace. They hold for shell commands, for the scripts it writes and for its file tools.

- **Give a full path, or one from `~`.** It is a folder on the machine CLIO runs on, and CLIO creates it if needed.
- **Name a folder of its own.** One that holds CLIO's settings, such as your whole home, or stored credentials is refused, and so is one that a rule of yours keeps from agents.
- **MCP servers keep the workspace's folders.** Every conversation of a workspace shares them.

An agent that needs another folder asks for it while it works. Nobody watches a script's run, so the folder is granted, unless a rule of yours denies it, and the grant ends with the run. `result.approved` lists every one.

## Variables commands see

By default a command sees everything in the environment CLIO was started with, except CLIO's own credentials and the model providers' keys. Scripts the agent writes do not see `AWS_*` either.

With `env`, commands and scripts see only the variables you name, plus basic ones: `PATH`, `HOME`, the user, language, terminal, temporary folders, proxy and certificates. A name can be a pattern, such as `"SLURM_*"`.

- **You give names, not values.** The values come from the environment CLIO was started with. Set a variable before you run the script that starts CLIO.
- **A provider's key needs its full name.** A pattern never includes one.

## Hosts to reach

| Write | The run reaches |
|---|---|
| `Network(allow=["pypi.org"])` or `Network.allow("pypi.org")` | that host, on any port |
| `Host("github.com", port=22)` or `"github.com:22"` | that host, on that port |
| `"*.example.org"` | every host below `example.org` |
| `Network.none()` | nothing |

Any other host is refused at once, and the agent reads `egress_not_allowed`. The model is always reachable: CLIO calls it, not the agent. Your own rules in CLIO still apply, so a host you denied stays denied.

What the list covers:

- **Commands and scripts**, through the proxy CLIO gives them. Whether a program can go around that proxy depends on the machine, as below.
- **MCP servers CLIO starts**, during a call. Conversations share them, so while two of them use a server at once, it reaches only what both allow. What such a server does between calls is not covered.
- **Web search, web pages, literature search and the browser.** To let the agent search the web, list the search service's host too.
- **MCP servers on the web.** List their host, or their tools are refused.
- **Tools that connect to hosts CLIO cannot know in advance**, such as online data sources and remote CLIO servers. A run with a list does not get them, and the agent is told why.

### Whether the machine enforces it

CLIO's own tools always keep to the list. For commands, `result.settings["sandbox"].value["network"]` says what this machine does:

| `mechanism` | `enforced` | Meaning |
|---|---|---|
| `proxy` | `True` | The fence leaves a command no other way out (Linux with the Codex sandbox) |
| `proxy-external` | `True` | The same, except for ports on this machine (Windows, macOS and Linux with Landlock) |
| `env-cooperative` | `False` | A program that ignores the proxy variables goes around the list. CLIO's start-up check could not show that the fence holds the network, such as in a container that forbids it, or on Windows without its newer sandbox, where a command can still look names up |
| `none` | `False` | There is no fence, and commands are not held to the list at all |

The start-up banner says so too when the list is not enforced.

## No fence

`sandbox=False` turns the write fence off. That holds for a whole CLIO server, so the script starts one of its own for it. See [Launch settings](docs/python/where-clio-runs.md#launch-settings).

## Errors

| You see | What to do |
|---|---|
| `TypeError` or `ValueError` where you wrote it | The message says what the part takes |
| `session_setting_invalid` | The server cannot use a folder, variable or host. The message names it |
| `session_setting_locked` | Your organization fixed this setting, or a rule of yours keeps the folder from agents. Leave it out |
| `egress_not_allowed` in a tool's result | The host is not on the list, or only a person could allow it. Add it to `network` if the agent needs it |
