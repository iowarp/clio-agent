---
title: "Manage a server"
description: "Install plugins, list models, schedule work, set rules and reach every other part of a CLIO server from a script."
source: https://clio.iowarp.ai/docs/python/manage-a-server/
---

# Manage a server

Install plugins, list models, schedule work, set rules and reach every other part of a CLIO server from a script.

A script can do more with a CLIO server than run agents. Its client has one namespace for each area of the server: models, plugins, schedules, permission rules, data sources and the rest. Use it to set up a server for a group, to check on one, or to give an agent what it needs before a run.

Needs CLIO newer than 0.9.7.8.

## A complete script

[`manage_server.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/manage_server.py) installs a marketplace from a folder, lists what the server can run, schedules a check for every weekday morning, and forbids shell commands in one workspace. This is its main part:

```python
def set_up(client: clio.ClioClient, source: Path, folder: Path, timezone: str) -> bool:
    """Install, schedule and restrict; returns whether the server says it did."""

    lab = client.marketplaces.install(source, trust=True)
    print(f"installed {lab.marketplace}: {', '.join(lab.plugins)}")
    for problem in lab.diagnostics:
        print("problem:", problem["message"])

    for account in client.models.list():
        print(account.provider, [model.id for model in account.models], account.signed_in)
    print("agents:", [agent.id for agent in client.agents.list()])

    workspace = client.workspaces.create(folder.name, root_path=str(folder))
    session = client.sessions.create(title="Nightly checks", workspace_id=workspace.id)
    client.schedules.add(
        session.id,
        "Check last night's runs and summarize the failures.",
        cron="0 7 * * 1-5",
        timezone=timezone,
    )
    client.policies.add(tool="shell_*", action=Action.deny, workspace=workspace.id)
```

Run it with the marketplace's folder and the folder to watch:

```bash
python manage_server.py ~/src/lab-plugins --workspace ~/data/gauges
```

## Get a client

`clio.connect()` gives a client for the server on your machine, and starts one when none runs. `connect(on=Remote(url))` gives one for a server elsewhere. What you run with the client works in the folder your script runs from; `connect(workspace="~/src/app")` names another. Use it in a `with` block:

```python
    with clio.connect() as client:
```

An agent instance has a client too, so `Triage().client.models.list()` works beside `Triage().run(...)`. `AsyncClioClient` has the same namespaces, with every method awaited.

## What each namespace is for

| Namespace | What you can do |
|---|---|
| `sessions` | Find conversations (`list(search=...)`, `page`), including those waiting for a person (`list(waiting_on_person=True)`); move, share, copy with `transcript` and `import_transcript` |
| `messages` | Read page by page, search, delete; queue a message, reorder the queue, send one now |
| `workspaces` | Create and delete; list and read files; `grant` and `revoke` a folder or a host |
| `artifacts` | List what agents made, find one by name and version, download it, see its lineage, query a table without downloading it |
| `tasks` | Find the work under way, wait for it, read its result, cancel, pause, resume |
| `schedules` | Send a prompt to a conversation on a cron schedule, at a time or after a delay; run one now, turn it off, delete it |
| `agents` | List, preview what an agent would run with (`resolve`), save and delete your own |
| `plugins`, `marketplaces` | List and inspect; install, review, trust, update, pin and uninstall |
| `models` | Accounts and their models; the fast model and the models of CLIO's helper roles |
| `auth` | Sign in and out, give a key, look at the vault |
| `connectors`, `mcp` | Set and enable a connector; save an MCP server, read its log, call one of its tools |
| `sources` | Attach data to a workspace, browse, link and download it |
| `compute` | Sites and jobs on clusters; cancel a job, read its results |
| `policies`, `tools` | Permission rules; a tool's default permission and callers |
| `peers` | The coder and other outside agents: availability, their conversations and settings, the diff, landing the branch ([The coder and other peers](docs/python/peers.md)) |
| `memory` | Read, add, search and delete what CLIO remembers; switch it off for a workspace or a conversation |
| `interactions` | See what a conversation waits for, and answer it |
| `telemetry`, `health` | Turns, cost and failures over time; whether the server and its parts work |

`client.request(method, path, ...)` reaches any other route of the server, with the same sign-in and the same errors. It returns the response, and `path` is always a path on this server:

```py
client.request("GET", "/v1/metrics").json()
```

## Schedules need a server that stays up

A schedule belongs to a conversation. When its time comes, the conversation gets the prompt and runs a turn, and `client.schedules.runs(...)` lists the times it fired. It fires only while its server runs. A server that a script started stops with the script, so schedule on one that stays up, such as the one `clio start` runs.

Give one of `cron`, `at` and `after`. A `cron` is read in `timezone`, and so is an `at` that has no zone of its own.

## Permission rules

`client.policies.add` adds one rule and leaves the others as they are, even when someone changes a rule in the app at the same moment. A rule says what it is about (`tool`, `path` or `host`), what happens (`allow`, `ask` or `deny`), and where: a workspace's id, `workspace="*"` for every workspace, or `session` for one conversation.

Adding a rule never loosens what is in force. A `deny` goes above every other rule. An `allow` or an `ask` goes below every other rule, so it does not override a `deny` that is there. Give `priority` to place a rule elsewhere: the highest that matches decides.

Rules are the person's, not the script's. They apply to every agent on the server and stay until they are removed. `deny` rules apply to a script's own runs too.

## Marketplaces and trust

Installing a marketplace does not run its code. Its plugins are listed with `trusted` false, and none of their code is loaded, until you trust the marketplace. `client.marketplaces.review(name)` shows what they contain. `install(..., trust=True)` does both steps, for a source you know. `trust` covers the code as it is now: when an update changes a plugin's code, the new version waits in `pending_trust` until you trust it.

A plugin CLIO cannot read is left out, and `.diagnostics` says why. The rest of the marketplace is installed.

## Keys and other secrets

Pass a key as `Secret.env("NAME")`, so it is not printed or logged by the script. The server keeps it in its vault and never sends it back:

```py
client.auth.complete("model:anthropic:default", api_key=Secret.env("ANTHROPIC_API_KEY"))
client.connectors.set("home-assistant", token=Secret.env("HA_TOKEN"))
```

A sign-in that needs a browser takes a person: `client.auth.start(...)` returns the page to open in `.pending_flow`.

## Errors

A method that the server refuses raises an exception whose message says why. `.error` is a short code to test for, and `.details` has the rest.

| Exception | Means |
|---|---|
| `NotFoundError` | There is no such conversation, rule, plugin, artifact and so on |
| `InvalidRequestError` | The server does not accept the values, such as a cron it cannot read |
| `ConflictError` | Something changed, or is busy: a conversation that runs a turn cannot be moved |
| `PermissionDeniedError` | A permission rule, or the server's sign-in, refuses it |
| `ServiceUnavailableError` | A part of the server, or a service it uses, is not there now |
| `TaskRefused` | A task could not be cancelled; `.errors` lists each one |
| `CannotChange` | There is nothing to change, such as a grant the workspace does not have |
| `ClioConnectionError` | The server did not answer |

`TaskRefused` and `CannotChange` are in `clio_agent.client.api`; the others are in `clio`.
