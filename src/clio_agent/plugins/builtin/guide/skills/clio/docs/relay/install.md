---
title: "Install relay"
description: "Install relay in CLIO as a plugin, or run it as an MCP server in Claude Code, Codex, GitHub Copilot CLI or another MCP client."
source: https://clio.iowarp.ai/docs/relay/install/
---

# Install relay

Install relay in CLIO as a plugin, or run it as an MCP server in Claude Code, Codex, GitHub Copilot CLI or another MCP client.

Relay runs the same way everywhere: as an MCP server, started by the program that
uses it. In CLIO the relay plugin starts it for you. Anywhere else you install the
`clio-relay` command and point your MCP client at it.

## In CLIO

1. Open **Settings → Extensions** and choose **Plugins**.
2. Find **clio-relay** under **Discover** and install it.
3. A **Compute** entry appears in CLIO's left bar. Open it to add your first
   endpoint. See [The Compute page](docs/compute.md).

Installing the plugin does not put relay in every conversation. When you ask about a
machine in a conversation that does not have relay yet, CLIO offers to add it. Choose
**Add**, and relay's tools and skill join that conversation.

![CLIO asking 'Add Clio relay to this conversation?', saying it brings 1 skill, 1 MCP server and 1 UI catalog, with Add, Not now and View plugin buttons](plugin-asset://guide/captures/convo-relay-offer.webp)
*CLIO offers relay when a request needs a remote machine.*

![The same offer to add Clio relay to the conversation, on a phone](plugin-asset://guide/captures/convo-relay-offer-phone.webp)

The plugin gives CLIO:

- relay's MCP server, with its [tools](docs/relay/index.md#the-tools);
- the **Compute** page;
- a Globus account, so a Globus endpoint uses CLIO's own Globus sign-in;
- sign-in pages, shown inside CLIO, for relay's own loopback pages and for TACC;
- the `use-relay` skill, which tells the agent to call `describe` first, to read
  each endpoint's skill before it works there, and how to size a run.

Adding relay to a conversation also adds CLIO's **Spack** plugin, which relay
needs, so the agent can look up and plan a cluster's software.

The plugin carries relay as a locked project with a pinned release, and CLIO starts
it with `uv`, so you do not install anything else. The first start downloads relay
and takes a little longer.

### Reaching your machines through CLIO's network fence

CLIO checks where the programs it starts connect. A shipped rule, **relay-sites**,
lets relay reach every endpoint you added: its host and port, and any jump host
your ssh config names for it. It is an ordinary [permission rule](docs/permissions.md),
so you can see and change it with the others. A private address that no endpoint
names still asks you first. When you test a new endpoint on the Compute page, that
question appears in the **Add endpoint** dialog.

### Use CLIO's endpoints from a terminal

CLIO lets a plugin's server write only inside its own data folder, so relay keeps
its endpoints and state there, in CLIO's plugin store:

| System | CLIO's plugin store |
| --- | --- |
| Linux | `~/.config/clio-agent/plugins` |
| macOS | `~/Library/Application Support/clio-agent/config/plugins` |
| Windows | `%APPDATA%\clio-agent\config\plugins` |
| With `CLIO_AGENT_HOME` set | `$CLIO_AGENT_HOME/config/plugins` |

On Windows, when that path would be too long for a plugin, CLIO puts a new store
under `%LOCALAPPDATA%\clio-p\` instead; its `owner.txt` names the folder it stands in
for. Inside the store, relay's endpoints (`sites.yaml`) and your own skills are in
`data/clio-relay/config`, and its operations, asks and content store are in
`data/clio-relay/state`.

To work with the same endpoints from a terminal, set the two variables before you
run `clio-relay`:

**Linux**

```sh
export CLIO_RELAY_CONFIG_DIR="$HOME/.config/clio-agent/plugins/data/clio-relay/config"
export CLIO_RELAY_STATE_DIR="$HOME/.config/clio-agent/plugins/data/clio-relay/state"
clio-relay site list
```
**macOS**

```sh
P="$HOME/Library/Application Support/clio-agent/config/plugins/data/clio-relay"
export CLIO_RELAY_CONFIG_DIR="$P/config" CLIO_RELAY_STATE_DIR="$P/state"
clio-relay site list
```
**Windows**

```powershell
$P = "$env:APPDATA\clio-agent\config\plugins\data\clio-relay"
$env:CLIO_RELAY_CONFIG_DIR = "$P\config"; $env:CLIO_RELAY_STATE_DIR = "$P\state"
clio-relay site list
```

Changes you make from the terminal show on the Compute page within a few seconds.

## What your computer needs

CLIO's installer already provides `uv`, which starts relay. For the SSH and Worker
protocols, relay also needs the OpenSSH client, because it reads your ssh settings
with `ssh -G`.

**Linux**

Install the OpenSSH client from your distribution, for example
`sudo apt install openssh-client`. Your keys and `~/.ssh/config` apply as they are.
**macOS**

macOS ships the OpenSSH client. Keys in the macOS keychain work through your ssh
agent, as in a terminal.
**Windows**

Windows 10 and 11 ship the OpenSSH client (**Settings → System → Optional features**).
Relay reads `%USERPROFILE%\.ssh\config` and signs in with your keys and ssh agent.
Relay holds its own connections, so it works the same as on Linux and macOS.

Nothing needs installing on a cluster by hand. Relay sets up
[JARVIS](docs/relay/jarvis.md) there the first time it is needed, after you agree.

## In another MCP client

1. Install the command with [uv](https://docs.astral.sh/uv/):

   ```sh
   uv tool install --python 3.12 --no-config clio-relay
   ```

   Add the extras for the protocols you need. Tapis and Globus have their own:

   ```sh
   uv tool install --python 3.12 --no-config "clio-relay[tapis,globus]"
   ```

   SSH, Worker, IRI and Local need no extra. SkyPilot goes in its own environment;
   see [SkyPilot](docs/relay/skypilot.md).

2. Add an endpoint. Pick one from the catalog, or describe your own:

   ```sh
   clio-relay site catalog
   clio-relay site add-from-catalog ares
   clio-relay site add my-cluster --adapter ssh --config '{"ssh_profile": "my-cluster"}' --policy open
   clio-relay site list
   ```

3. Point your client at `clio-relay serve`:

   **Claude Code**

```sh
claude mcp add relay -- clio-relay serve
```
**Codex**

In `~/.codex/config.toml`:

```toml
[mcp_servers.relay]
command = "clio-relay"
args = ["serve"]
```
**Any other client**

Most clients read an `mcpServers` block, for example GitHub Copilot CLI's
`~/.copilot/mcp-config.json` or Claude Desktop's configuration:

```json
{"mcpServers": {"relay": {"command": "clio-relay", "args": ["serve"]}}}
```

Without CLIO, relay keeps its files in the usual places for your system:

| What | Linux and macOS | Windows |
| --- | --- | --- |
| Endpoints (`sites.yaml`) | `~/.config/clio-relay` | `%APPDATA%\clio-relay` |
| Operations, asks, content store | `~/.local/state/clio-relay` | `%LOCALAPPDATA%\clio-relay\state` |

`CLIO_RELAY_CONFIG_DIR` and `CLIO_RELAY_STATE_DIR` move them.

A client that supports MCP tasks and elicitation shows relay's questions, such as a
one-time code or a spend approval, inside the conversation. One that does not gets a
refusal that names a page to open, and you can answer from the terminal with
`clio-relay asks`. See [Asks and sign-in](docs/relay/asks.md).

## Over HTTP

To serve relay to a client on another machine, or to several clients at once, run
it over Streamable HTTP:

```sh
clio-relay serve --http
```

It listens on `127.0.0.1:8766/mcp` and needs a bearer token. The first time, relay
writes a token to its state folder; set `CLIO_RELAY_TOKEN` to choose your own, or
pass `--token-file`. For HTTPS, pass `--tls-cert` and `--tls-key`. `--host`, `--port`
and `--path` change where it listens.

> **Caution: Two tokens**
>
> The bearer token lets a client call relay's tools. Relay's approval pages need a
> second, separate operator token, so that a client cannot approve its own charges.
> See [Asks and sign-in](docs/relay/asks.md#over-http).

![The output of clio-relay serve --help, with the --http, --host, --port, --path, --token-file, --grant-file, --tls-cert and --tls-key options](plugin-asset://guide/captures/install-serve-help.webp)
*clio-relay serve speaks stdio by default; --http and its options serve Streamable HTTP.*

![The output of clio-relay serve --help, with the --http, --host, --port, --path, --token-file, --grant-file, --tls-cert and --tls-key options, on a phone-width terminal](plugin-asset://guide/captures/install-serve-help-phone.webp)

## Check it works

Ask the agent to describe relay, or call `describe` with no arguments. It lists your
endpoints, each with its status. A plain MCP client sees relay's
[tools](docs/relay/index.md#the-tools), starting with `describe`, `run`, `exec`, `files` and
`serve`.
