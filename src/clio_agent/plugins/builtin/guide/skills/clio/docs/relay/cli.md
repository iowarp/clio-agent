---
title: "CLI reference"
description: "Every clio-relay command, what it does and its options."
source: https://clio.iowarp.ai/docs/relay/cli/
---

# CLI reference

Every clio-relay command, what it does and its options.

`clio-relay` serves the relay to an MCP client and manages its endpoints, sign-ins
and rendezvous from a terminal. The CLI and the [Compute page](docs/compute.md) edit the
same files, so a change in one shows in the other.

The CLI calls endpoints *sites*. Run any command with `--help` for its options.

| Command | Does |
| --- | --- |
| `serve` | Serve the relay as an MCP server |
| `connect <handle>` | Forward a running service's ports to this machine and hold them open |
| `describe [site]` | Describe one site, or all of them, as the `describe` tool does |
| `cancel <operation>` | Cancel a job from `run`, or stop a service from `serve` |
| `shutdown --site <site>` or `--all` | Stop the relay's long-lived processes. Jobs keep running. |
| `adapters` | List the installed protocols and the tools each one takes |
| `site` | Add, edit, remove and clean sites |
| `rendezvous` | Where services meet the relay's forwards |
| `asks` | See and answer what the relay is asking, and sign in |
| `vault` | Deliver, list, or release shared CLIO vault credentials on a site |
| `worker` | The worker the relay places on a site. Nobody runs it by hand. |

## Where it keeps its files

| | Linux and macOS | Windows | Override |
| --- | --- | --- | --- |
| Config: your endpoints, `guard.yaml`, `credentials.json` | `~/.config/clio-relay` | `%APPDATA%\clio-relay` | `CLIO_RELAY_CONFIG_DIR` |
| State: operations, reviews, rendezvous, tokens | `~/.local/state/clio-relay` | `%LOCALAPPDATA%\clio-relay\state` | `CLIO_RELAY_STATE_DIR` |

`XDG_CONFIG_HOME` and `XDG_STATE_HOME` are honored. The CLIO plugin uses its own
folders; see [Install relay](docs/relay/install.md).

## serve

Serve relay as an MCP server. Over stdio unless `--http` is given.

| Option | Default | |
| --- | --- | --- |
| `--http` / `--no-http` | `--no-http` | Serve Streamable HTTP instead of stdio |
| `--host` | `127.0.0.1` | |
| `--port` | `8766` | |
| `--path` | `/mcp` | |
| `--token-file` | | File holding the HTTP bearer token |
| `--grant-file PROVIDER=PATH` | | A grant file an external host keeps current. Repeatable. See [Asks and sign-in](docs/relay/asks.md#sign-ins-shared-from-clio). |
| `--tls-cert`, `--tls-key` | | Certificate and key, for HTTPS |

## connect

```sh
clio-relay connect <handle>
```

Forward a running service's ports to this machine and hold them open. The handle is
in the serve result's `connect_command`. See
[Serve a service](docs/relay/serve.md#relay-on-another-machine).

## adapters

List the installed protocols and the tools each one takes, as JSON. An adapter is the
code behind a protocol; the CLI uses its short name, such as `ssh` or `sky`.

| Adapter | Tools |
| --- | --- |
| `local`, `ssh`, `worker` | describe, exec, files, run, serve |
| `tapis` | describe, exec, files, run |
| `globus`, `iri` | describe, files, run |
| `sky` | describe, run |

## site

| Command | Does |
| --- | --- |
| `site list` | List your endpoints |
| `site show <site>` | Show one endpoint and which protocol serves each tool |
| `site catalog` | List the endpoints relay ships |
| `site add-from-catalog <catalog id> [--site-id <id>]` | Copy a catalog endpoint into your endpoints, under another id if you give one |
| `site add <site> --adapter <name>` | Add an endpoint of your own |
| `site edit <site> <changes>` | Change an endpoint's top-level fields, given as JSON or YAML |
| `site switch <site> <adapter>` | Make one of the endpoint's other protocols the one in use |
| `site remove <site>` | Remove an endpoint. Its operations stay on record. |
| `site defaults [--adapter] [--policy] [--spend]` | Show or change what new endpoints start with |
| `site clean <site>` | Remove the relay's deployment on a site, after asking. See [Clean a site](docs/relay/running-a-study.md#clean-a-site). |

Each command prints the endpoints it touched as JSON.

`site add` options:

| Option | Default | |
| --- | --- | --- |
| `--adapter` | from `site defaults` | The protocol in use |
| `--config` | `{}` | The protocol's settings, as JSON or YAML |
| `--name` | | A display name |
| `--policy` | from `site defaults` (`guarded`) | `open` or `guarded`. See [Guardrails](docs/relay/guardrails.md). |
| `--spend` | from `site defaults` (`always`) | `always`, `never`, or a node-hour threshold |
| `--skill` | | A skill name, or the path of your own Markdown skill |

`site clean` options:

| Option | |
| --- | --- |
| `--remove-spack` | Delete the Spack store too. Rebuilding it takes hours. |
| `--forget-decisions` | Delete JARVIS's recorded install answers, so they are asked again |
| `--remove-outputs` | Delete what the relay's runs wrote outside its folders too |
| `--yes` | Approve here instead of answering an ask |

For example:

```sh
clio-relay site add-from-catalog ares
clio-relay site add mylab --adapter ssh --config '{ssh_profile: mylab}' --policy open --spend never
clio-relay site edit mylab '{name: My lab cluster}'
clio-relay site switch polaris iri
clio-relay site edit polaris '{config: {base_url: "https://api.alcf.anl.gov", resource_id: <id>}}'
```

After a switch, `config` holds the new protocol's settings, and the previous protocol
becomes an alternative with its settings kept. Check the result with `site show`: a
protocol whose settings are incomplete is listed under `skipped`, and another one
takes its tools.

## rendezvous

| Command | Does |
| --- | --- |
| `rendezvous show` | Show the rendezvous settings and the file they are in |
| `rendezvous set KEY=VALUE...` | Change them, for example `address=`, `port=`, `protocol=`, `token_file=`, `direct=` |

See [The rendezvous](docs/relay/serve.md#the-rendezvous).

## asks

| Command | Does |
| --- | --- |
| `asks list [--all]` | List what relay is waiting on you for. `--all` includes answered asks. |
| `asks show <ask>` | Show one ask, with what an approval approves |
| `asks answer <ask> [--value <choice>]` | Approve, choose, or say a sign-in is finished |
| `asks decline <ask>` | Say no. The operation waiting on it is cancelled. |
| `asks page <ask>` | Print a fresh address of relay's page for one ask |
| `asks identities` | Show each sign-in relay knows, and where its token comes from |
| `asks sign-in <provider>` | Sign in from this terminal: `globus`, `github` or `tacc` |
| `asks sign-out <provider>` | Forget relay's own sign-in. Sign-ins shared from CLIO are taken back in CLIO. |
| `asks probe <provider>` | Try every endpoint a sign-in unlocks, and say which work |

See [Asks and sign-in](docs/relay/asks.md).

## vault

CLIO uses `vault` to place, renew and remove shared credentials on a site; you can also
inspect or release them from a terminal. See [Sign-ins and other machines](docs/credentials.md).

| Command | Does |
| --- | --- |
| `vault where <site>` | Show where the site keeps its CLIO credential vault and whether it is supported |
| `vault list <site>` | List shared credential entries currently stored on the site (metadata only, never secrets) |
| `vault receive <site> [--handoff-file <path>]` | Deliver a delegated credential bundle to the site's vault |
| `vault release <site> --delegation <id>` | Delete a shared delegation's entries from the site's vault |

## worker

`worker site-serve` is the worker the [Worker](docs/relay/worker.md) protocol places on
a cluster. Signing in starts it, so you never run it yourself.
