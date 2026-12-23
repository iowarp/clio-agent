---
title: "Where CLIO runs"
description: "Run your script's agents on the CLIO you have open, on a server of their own, inside your script, or on another machine."
source: https://clio.iowarp.ai/docs/python/where-clio-runs/
---

# Where CLIO runs

Run your script's agents on the CLIO you have open, on a server of their own, inside your script, or on another machine.

An agent runs on a CLIO server. If you say nothing, your script uses the one on this machine: the CLIO you have open, or one the script starts and stops. This page is for when you want something else: other settings, no write fence, a clean home, or another machine.

Needs CLIO newer than 0.9.7.8 ([check your version](docs/versions.md)).

## A complete script

This script gives its agent a server of its own and leaves it up for the next run:

```python
from clio import ClaudeCode, Provider
from clio.deploy import Local
from clio.marketplace.default import Standard

class Installer(Standard):
    """An installer that sets up a project's tools on this machine."""

    model = ClaudeCode("claude-sonnet-5-5")
    conversation = "coding"
    sandbox = False  # its commands may write anywhere this account can
```

```python
    server = Local(
        settings={"limits.lm_call_s": 3600},  # wait up to an hour for one model answer
        linger=args.linger,  # stay up this long after the script, for the next run
    )
    result = Installer(on=server, model=args.model).run(args.prompt, timeout=900)
```

The whole script is [`own_server.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/own_server.py). Run it twice: the second run skips the start.

## Choose a place

Give `on=` to an agent, or call `clio.use(...)` once for every agent in the script.

| `on=` | Where the agent runs |
|---|---|
| `Local()` | On this machine. CLIO's own server when one runs, else one the script starts. This is the default |
| `Local(port=17811)` | The same, on another port |
| `Local(home="~/.clio-ci")` | A server that keeps its settings, sessions and plugins in that folder. It still uses your saved keys and sign-ins; `own_vault=True` leaves those out too |
| `Local(isolated=True)` | A server with a temporary home, removed when the script ends |
| `Local(in_process=True)` | Inside your script: no second process and no port |
| `Remote("https://clio.example.org", token=...)` | A CLIO that already runs on another machine |
| `Remote(Ssh("polaris"))` | A machine you [reach with `ssh`](docs/python/remote-ssh.md), where one is started if none runs |

The first line your script prints says which one it got, and whether the script owns it. A server the script started stops when the last script using it ends. One that was already running is never stopped.

The script and the server must be the same CLIO version. Otherwise connecting raises `VersionMismatch`.

### Inside your script

`Local(in_process=True)` suits a program that embeds CLIO and wants one process. CLIO's own start-up takes as long as before, nothing else can share the server, and an agent that is still working when your script exits stops with it. A process can run one such server, once.

### On another machine

```py
from clio import Secret
from clio.deploy import Remote

lab = Remote("https://clio.example.org", token=Secret.env("CLIO_TOKEN"))
```

This connects to a CLIO that runs there already. To reach a machine with `ssh`, and start one when there is none, use `Remote(Ssh(...))`: see [Another machine over SSH](docs/python/remote-ssh.md).

`workspace=` is then a folder on that machine. Files you give a run are uploaded, and `result.artifacts` are downloaded when you read them.

## Launch settings

Some settings belong to the server and not to one run. CLIO reads them when it starts, so only a server your script starts can have them:

- `sandbox=False` on an agent or a run turns off the write fence, which keeps the agent's commands inside the workspace. Use it when the work has to write elsewhere, and only with a request you trust. `sandbox=True` insists on the fence, and the run stops with an error on a machine that cannot enforce it.
- `Local(settings={...})` sets any key of CLIO's `config.yaml` for that server. Your own `config.yaml` is not changed.
- `Local(telemetry=Telemetry("https://otel.example.org", headers={"x-team": "infra"}))` sends the server's OpenTelemetry spans and metrics to your collector. Prompts and answers are never sent. It is off unless you ask for it. `result.trace_id` is the run's trace at the collector. If your script runs the agent inside an OpenTelemetry span, the run's spans go under yours, its subagents' too. Without OpenTelemetry in your script, give the parent yourself: `run(..., traceparent="00-...")`.

CLIO starts one server for each different set of launch settings, on a free port beside the CLIO you have open. Agents with the same set share a server.

If you point such an agent at a server that already runs, CLIO checks it. A server with the same values is used. Otherwise nothing starts, and you get `SettingRefused`:

```text
Builder asks for sandbox=False. The CLIO server at http://127.0.0.1:17800 was not started by this script with that setting, and its sandbox is on. A script can set it only on a server it starts: leave out on=, or give on=Local().
```

You get the same error when the organization that manages the machine has fixed the setting. A script cannot override that.

`result.settings["sandbox"].value["state"]` says whether the fence was on, and `source` who chose it. A sandbox can also [allow more folders, choose the variables commands see and list the hosts they reach](docs/python/sandbox-and-network.md).

## Keep the server up between runs

Starting a server takes a few seconds, and longer the first time. `Local(linger=300)` leaves it up for five minutes after the last script that used it ends. A script that asks for the same launch settings and home in that time attaches to it at once. When the time passes with nobody attached, the server stops by itself.

A lingering server keeps the environment of the script that started it, including model keys it was given. `linger` does not go with `isolated=True` or `in_process=True`, which end with your script.

## Errors

| Error | What to do |
|---|---|
| `ServerUnavailable` | No CLIO answers there, or it refused your token. Check the address and the token, or leave out `launch=False` |
| `ServerStartFailed` | The server could not start. The message names its log |
| `VersionMismatch` | Install the server's version of `clio-agent`, or update the server |
| `SettingRefused` | The server does not have the launch setting you asked for. Leave out `on=`, or give `on=Local()` |

All of them are a `ServerSetupError`, and all of them are raised before the agent starts.
