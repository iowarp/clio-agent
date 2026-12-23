---
title: "Secrets, set-up and data"
description: "Give a Python agent keys, plugin inputs and data sources, set a machine up once with clio-agent setup, and read compute sites and jobs."
source: https://clio.iowarp.ai/docs/python/secrets-and-data/
---

# Secrets, set-up and data

Give a Python agent keys, plugin inputs and data sources, set a machine up once with clio-agent setup, and read compute sites and jobs.

A script runs with nobody there to ask, so what it needs from outside has to be in place before it starts: a model's key, a plugin's address and token, a folder or a bucket of data. You name each one in the agent's class. CLIO checks them all before a run starts, and `clio-agent setup` asks a person for whatever is missing, once per machine.

## A complete agent

This agent reads river gauges from a folder outside its workspace, and asks a registry that wants a key who looks after each gauge:

```python
class Hydrologist(Standard):
    """A hydrologist that reads river gauges and says what they show."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    workspace = Scratch()  # an empty folder, removed when the script ends
    data = [data.folder(GAUGES, label="gauges")]  # read only
    mcp = [
        McpServer.stdio(
            "registry",
            command="uv",
            args=["run", "--script", PluginRoot / "gauge_registry/main.py"],
            files=["gauge_registry/"],
            env={"REGISTRY_KEY": Secret.vault("gauge-registry")},
            start_timeout=300,  # the first start downloads the server's packages
        )
    ]
```

It is [`outside_world.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/outside_world.py), with the `gauge_registry` folder beside it. On a new machine it stops before it does anything, and says what is missing:

```text
outside_world.py cannot run on this machine yet:
  - MCP server registry: needs REGISTRY_KEY: no secret is saved as 'gauge-registry'
Run: clio-agent setup outside_world.py     (or give what is missing in the script)
```

Set it up once, in a terminal, and run it as often as you like:

```bash
clio-agent setup outside_world.py
```

```bash
python outside_world.py
```

## Secrets

A `Secret` says where a key is. It is read when it is needed, and never printed.

| Write | The value is |
| --- | --- |
| `Secret.env("TEAM_KEY")` | in a variable of the script's environment |
| `Secret.vault("gauge-registry")` | in CLIO's vault on the script's machine, where `clio-agent setup` saves it under that name |
| `Secret.file("/run/secrets/key")` | the text of a file, as containers get theirs |
| `Secret(value)` | one the script already has |

It can be a model's key, a plugin's secret input, an `env` or `headers` value of an `McpServer`, or a data source's credential. A secret reaches the conversations of its own agent and no other. The server holds it in memory for that conversation, and it is in no session record, agent definition or log. When the server restarts it is gone; continuing the session from the script gives it again.

## Give a plugin its inputs

A plugin that needs an address or a token is called with them:

```python
    house = home_assistant(url=Url(address), token=Secret.env("HA_TOKEN"))
```

The plugin then works for this agent's runs, even if you never turned its connector on in CLIO, and nothing changes in the app. An input you saved in CLIO is used where the script gives none. A wrong name fails when the script loads and lists the right ones. A key has to be a `Secret`; an address or a path is text, a `Path` or a `Url`.

Inputs are settings, so an instance or a run can give others with `configure=`, such as `Chemist.run("...", configure=[ase(orca=Path("/opt/orca_6/orca"))])`. The rest of the class's inputs stay.

## A model's key

A provider reads its usual variable, such as `ANTHROPIC_API_KEY`, or takes the key you name: `Anthropic("claude-sonnet-5-5", api_key=Secret.env("TEAM_KEY"))`. A key you name is used for that run's conversation before any key saved in CLIO, also on a server that was already running.

`ClaudeCode`, `Codex`, `Copilot` and the ALCF gateways take no key: a person signs in to them once.

## Set a machine up

`clio-agent setup <script.py>` loads the script without running it, checks every agent it defines, and asks for each missing thing. Keys and inputs are typed hidden and saved in the vault of the CLIO server the script uses. For a sign-in it prints the address to open, and takes the code or the address the browser ends at.

| Command | What it does |
| --- | --- |
| `clio-agent setup triage.py` | asks for what is missing |
| `clio-agent setup triage.py --check` | lists it, and exits with 1 when something is |
| `clio-agent setup triage.py --from-env` | takes each answer from the environment, for CI; without a value it names the variable |

A program with its own interface can do the same: `check(Triage)` from `clio.setup_check` returns the list, and `setup(Triage, on_prompt=ask)` calls `ask` with each question. Put `if __name__ == "__main__":` around the code that runs your agent, as the examples do; without it, set-up stops at the script's first run and checks only what came before.

Some things need a person at a browser. No script and no terminal alone can finish them:

- Signing in to Codex, Globus, Google Drive or a plugin's account needs a browser once, on any machine.
- `ClaudeCode` needs the Claude CLI on the server's machine to be signed in.
- A plugin whose own server asks for a sign-in is turned on and signed in to in CLIO, under Extensions.

## Data sources

`data` lists what the run's workspace must have. Each source that is not there yet is attached before the first message; one that is there is used as it is. `run(..., data=[...])` replaces the class's list.

| Write | What it is | Needs |
| --- | --- | --- |
| `data.folder("/data/gauges")` | a folder on CLIO's machine | nothing |
| `data.s3("s3://noaa-goes16", region="us-east-1")` | a bucket, read only | nothing when it is public; else `access_key` and `secret_key`, or a `profile` |
| `data.sftp("polaris:/lus/grand/runs")` | a folder over SSH | a key that asks for nothing, or `password` or `private_key` |
| `data.github("https://github.com/acme/models", ref="v2.1")` | a repository | the GitHub sign-in when it is private |
| `data.globus(collection, "/runs")` | a Globus collection | the Globus sign-in |
| `data.drive(folder)` | a Google Drive folder | the Google Drive sign-in |
| `data.ndp("dataset-name", ["daily-2023.parquet"])` | resources of a National Data Platform dataset | the NDP sign-in when they are protected |
| `data.obsidian("~/notes")` | an Obsidian vault | nothing |

- A source is read only unless you give `mode="working_copy"` (edits stay in a copy) or `mode="write_enabled"`. Publishing edits back to a source is always a separate step that a run does not take.
- A source belongs to the workspace, so later sessions there have it too. Use `workspace=Scratch()` to leave none behind.
- Attaching copies nothing. A folder's files are listed for the agent before the first message. Of a bucket, a repository or an account, the agent downloads the files it needs.

## Compute

An agent that carries the `relay` plugin can use the compute sites of the CLIO it runs on. A script can read them as well:

```text
with clio.connect() as client:
    client.compute.sites().sites          # each site's id, name and state
    client.compute.jobs(live=True).jobs   # what is running, asked of the sites now
    client.compute.pull_results(job)      # a finished job's results
```

Sites are added in CLIO, on relay's Compute page. For a CLIO on the script's own machine, `client.compute.add_site("polaris", adapter="ssh", config={...})` adds one with relay's own command, and keeps it for you. A site that asks for a code at every connection cannot be used by a script.

## Errors

| Error | What it means | What to do |
| --- | --- | --- |
| `SetupRequired` | keys, sign-ins or secrets are missing; `.missing` lists all of them | run `clio-agent setup` |
| `MissingSetting` | only inputs of the agent's plugins are missing; it is a `SetupRequired` too | give them in the script, or run `clio-agent setup` |
| `DataSourceUnavailable` | CLIO could not attach a source or list its files | the message says why |
| `ModelNotReachable` | the model cannot be reached, for a reason other than a missing key | the message says why |
| `TypeError` | a plugin has no such input, or a secret was given as text | fix it where the script calls the plugin |

All but `TypeError` are raised before the session exists, so nothing has run and nothing was spent.
