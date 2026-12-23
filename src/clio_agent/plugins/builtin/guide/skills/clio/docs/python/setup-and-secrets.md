---
title: "Set-up, secrets and CI"
description: "Give a Python agent its keys without writing them down, set a machine up once with clio-agent setup, and run where nobody is there, such as in CI."
source: https://clio.iowarp.ai/docs/python/setup-and-secrets/
---

# Set-up, secrets and CI

Give a Python agent its keys without writing them down, set a machine up once with clio-agent setup, and run where nobody is there, such as in CI.

A script runs with nobody there to ask, so the keys and sign-ins it needs must be in place before it starts. You name each one in the agent's class. CLIO checks them all before a run, and `clio-agent setup` asks a person for what is missing, once per machine.

Needs CLIO newer than 0.9.7.8 ([check your version](docs/versions.md)).

## A complete agent

This agent reads river gauges, and asks a registry that wants a key who looks after each gauge:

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

Set it up once, in a terminal. After that it runs by itself:

```bash
clio-agent setup outside_world.py
python outside_world.py
```

## Secrets

A `Secret` says where a key is. It is read when it is needed, and never printed.

| Write | The value is |
| --- | --- |
| `Secret.env("TEAM_KEY")` | in a variable of the script's environment |
| `Secret.vault("gauge-registry")` | in CLIO's vault on the script's machine, saved there by `clio-agent setup` under a name you choose |
| `Secret.file("/run/secrets/key")` | the text of a file, as containers get theirs |
| `Secret(value)` | one the script already has |

It can be [a model's key](docs/python/models-and-keys.md#keys), [a plugin's input](docs/python/plugins-and-marketplaces.md#give-a-plugin-its-inputs), an `env` or `headers` value of an [MCP server](docs/python/bring-your-own.md#mcp-servers), a [data source's](docs/python/data-and-compute.md) credential, or the token of [a CLIO elsewhere](docs/python/where-clio-runs.md#on-another-machine).

A secret goes to the conversations of its own agent and to no other. CLIO holds it in memory for that conversation, and it is in no record, agent definition or log. When CLIO restarts it is gone, and continuing the conversation from the script gives it again.

## Set a machine up

`clio-agent setup <script.py>` loads the script without running it, checks every agent it defines, and asks for each missing thing. Keys are typed hidden and saved in CLIO's vault. For a sign-in it prints the address to open, and takes the code or the address the browser ends at.

| Command | What it does |
| --- | --- |
| `clio-agent setup triage.py` | asks for what is missing |
| `clio-agent setup triage.py --check` | lists it, and exits with 1 when something is |
| `clio-agent setup triage.py --from-env` | takes each answer from the environment; without a value it names the variable |

Put `if __name__ == "__main__":` around the code that runs your agent, as the examples do. Without it, set-up stops at the script's first run and checks only what came before.

A program with its own interface can do the same with `check` and `setup`:

```py
from clio import check, setup

for item in check(Hydrologist):          # what is missing, as a list
    print(item)
setup(Hydrologist, on_prompt=ask)        # calls ask(question) for each
```

Some things need a person at a browser, once:

- Codex, Globus, Google Drive and a plugin's account are signed in to with a browser, which can be on any machine.
- `ClaudeCode` needs the Claude CLI to be signed in on the machine CLIO runs on.
- A plugin whose own server asks for a sign-in is turned on and signed in to in CLIO, under Extensions.

## Run in CI

Use a provider that takes a key, give the key as a variable, and let the script start its own CLIO:

```yaml
name: Nightly report
on:
  schedule:
    - cron: "0 5 * * *"

jobs:
  report:
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v4
      - uses: actions/setup-python@v5
        with:
          python-version: "3.12"
      - run: pip install clio-agent
      - run: python nightly_job.py . --model anthropic/claude-sonnet-5-5
        env:
          ANTHROPIC_API_KEY: ${{ secrets.ANTHROPIC_API_KEY }}
```

- **Secrets named with `Secret.env`** need nothing more. For those named with `Secret.vault`, run `clio-agent setup job.py --from-env` first, with the variable it names for each.
- **The first start** downloads CLIO's plugins, so a fresh runner takes longer to begin and needs the network.
- **Set limits.** [`max_budget_usd` and `timeout`](docs/python/run.md#limits) keep a run that goes wrong from going on.
- **Let the exit code speak.** [`nightly_job.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/nightly_job.py) ends with another code for work not done, a machine not set up, and a CLIO that could not run. [Errors](docs/python/errors.md) explains it.

Nobody is asked anything during the run. The agent is allowed what it asks for, within [its sandbox](docs/python/sandbox-and-network.md) and your deny rules, and a question it asks is answered "the user is not available". To decide yourself, [give the run functions that answer](docs/python/answer-the-agent.md).

## Errors

| Error | What it means | What to do |
| --- | --- | --- |
| `SetupRequired` | Keys, sign-ins or secrets are missing; `.missing` lists all of them | Run `clio-agent setup` |
| `MissingSetting` | Only inputs of the agent's plugins are missing; it is a `SetupRequired` too | Give them in the script, or run `clio-agent setup` |
| `SecretUnavailable` | A `Secret` was read, and what it names is not there | Set the variable, save the secret, or write the file |

All of them come before the agent starts, so nothing has run and nothing was spent.
