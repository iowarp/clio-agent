---
title: "SSH"
description: "Reach a cluster or server with the ssh settings and keys already on your computer. Relay holds one connection to each machine and opens no port there."
source: https://clio.iowarp.ai/docs/relay/ssh/
---

# SSH

Reach a cluster or server with the ssh settings and keys already on your computer. Relay holds one connection to each machine and opens no port there.

The **SSH** protocol reaches a machine you already log in to with `ssh`. Relay reads
your `~/.ssh/config`, so your host names, user names, keys, ssh agent and jump hosts
all apply. No port is opened on the machine.

It takes every tool, and runs [JARVIS packages](docs/relay/jarvis.md).

Use it when `ssh <host>` already works from a terminal. A machine that asks for a code
on every login works too; see [Machines that ask for a code](#machines-that-ask-for-a-code).

## Add an SSH endpoint

1. Check that `ssh ares hostname` works in a terminal, with your own host name.
2. On the [Compute page](docs/compute.md), choose **Add endpoint** and pick your host
   on the **Saved** tab, which lists the hosts in your `~/.ssh/config`. The dialog
   shows where it connects, as `ssh -G` resolves it.
3. Choose **Test**. It shows the scheduler and queues it found. When the test passes,
   choose **Save endpoint**. **Ready** in the Status column means relay can log in.

From a terminal:

```sh
clio-relay site add-from-catalog ares
clio-relay site add my-cluster --adapter ssh --config '{"ssh_profile": "my-cluster"}' --policy open
```

In `sites.yaml` the entry reads:

```yaml
- id: ares
  name: Ares
  adapter: ssh
  config:
    ssh_profile: ares
  policy: open
  spend: {ask: never}
```

![The output of clio-relay site add-from-catalog ares: an ssh endpoint at ares.cs.iit.edu with ssh_profile ares, policy open and queue compute](plugin-asset://guide/captures/ssh-add-ares.webp)
*Adding Ares from the catalog. The endpoint uses the ares host from your SSH config.*

![The output of clio-relay site add-from-catalog ares: an ssh endpoint at ares.cs.iit.edu with ssh_profile ares, policy open and queue compute, on a phone-width terminal](plugin-asset://guide/captures/ssh-add-ares-phone.webp)

## How relay connects

Relay holds one ssh connection to each machine, the same way on Windows, macOS and
Linux, and runs every call, file copy and port forward over it. Your ssh still
decides where and how to connect: relay asks it with `ssh -G <host>` for the host,
user, port, keys, agent, `ProxyJump`, `ProxyCommand` and known hosts. A machine that
signs in with a key connects again by itself after a drop.

Without a `ProxyJump` or `ProxyCommand`, relay goes through the proxy your
environment names (`HTTPS_PROXY`, `ALL_PROXY` or `HTTP_PROXY`, with `NO_PROXY`
exempting hosts), as most network programs do.

A few setups need your system's `ssh` program for every call instead: a
`ssh_command` that is not OpenSSH, a PKCS#11 token, Kerberos, or a FIDO security key
that no agent holds. Those machines cannot sign in with a code.

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `ssh_profile` | required | A `Host` from `~/.ssh/config`, or `user@host` |
| `ssh_config` | `~/.ssh/config` | Another ssh config file |
| `ssh_options` | none | Extra `Key=Value` options, passed with `-o` |
| `remote_dir` | `.clio-relay` | Relay's own folder on the machine, under your home unless absolute. [Cleaning the site](docs/relay/running-a-study.md#clean-a-site) deletes it, so results do not belong there. |
| `outputs_dir` | relay's own | Where runs write their results. Unset, it is `~/clio-relay-runs/<id>`, one folder for each relay. Cleaning the site keeps it. |
| `scheduler` | `auto` | `auto`, `none`, `slurm`, `pbs`, `lsf` or `cobalt` |
| `jarvis` | relay's pinned JARVIS | Another JARVIS, by path |
| `jarvis_graph` | the site's own | The machine's published JARVIS resource graph. See [Site facts](docs/relay/site-facts.md). |
| `install_walltime_s` | JARVIS's estimate | The time limit of the job that builds a package's software |
| `interactive_sign_in` | off | The machine asks for a code on every connection |
| `askpass` | relay's own | The program that answers ssh's prompts |
| `ssh_command`, `scp_command` | `ssh`, `scp` | The ssh relay reads your config with. Anything but OpenSSH's `ssh` is run for every call. |
| `connect_timeout_s` | 30 | ssh's `ConnectTimeout` |
| `command_timeout_s` | 300 | When a `describe`, status or cancel call counts as stalled. The next poll tries again. |
| `retries` | 5 | How often a call whose connection failed or dropped is repeated |

Jobs, copies and `exec` have no time limit unless the call sets one. A job that runs
for days is allowed to finish.

## How a job runs

A [JARVIS package](docs/relay/jarvis.md) is submitted by JARVIS on the machine, with
`jarvis ppl submit`. Relay writes the pipeline with the job's nodes, ranks, time
limit, queue and account, and JARVIS writes the batch script and submits it. Relay
never runs `sbatch` for a package.

A plain command, on an Open endpoint, runs this way:

1. Relay writes a batch script for the machine's scheduler, which it finds when
   `scheduler` is `auto`.
2. It copies the job's inputs into `<remote_dir>/content/cas/` by their content. An
   input already there is not sent again.
3. It writes the script into `<remote_dir>/jobs/<operation id>/` and submits it.
   That folder holds the script, `stdout`, `stderr` and the exit code.
4. Relay follows the job through the scheduler, and reads the exit code when it ends.

Relay asks for no time limit of its own. A job's time limit is its `duration`, then
the one its package gives, then the endpoint's default. With none, the scheduler's
default applies. A retried `run` never submits a second copy.

On a machine with no scheduler, the job runs detached in its own session and keeps
running after ssh disconnects. `auto` never falls back to that on a login node that
shows a batch system: `run` refuses with `invalid_config` and names what it found.
Set `scheduler` to the right one, or to `none` on purpose.

## Machines that ask for a code

Some machines ask for a one-time code or a password on every connection. Relay never
types into ssh itself.

- Without `interactive_sign_in`, a machine that asks is refused with
  `interactive_auth_required`, and the refusal points to the
  [Worker](docs/relay/worker.md) protocol.
- With `interactive_sign_in: true`, the endpoint shows **Sign-in needed**. Choose
  **Connect** from its row and answer each prompt on relay's page: a password and a
  code, or just the code when your key is offered first. Every later call uses that
  connection, so you are asked once. Relay's other processes on this computer share
  it. When it closes, calls refuse with `needs_sign_in` until you sign in again.

`askpass` replaces the program that shows the prompts, for example with your own
program that reads codes from a hardware token. Relay then signs in by itself and asks
you only if that program fails.

## Serving a port

`serve` forwards a port from the machine over the same connection, through the login
node when the service runs on a compute node. On a machine that signs in with a key,
the forward lives through relay restarting. See [Serve a service](docs/relay/serve.md).

## When the connection drops

A drop costs only the calls it hit. Relay connects again and repeats each one up to
`retries` times, waiting 2, 4, 8, 16, then 30 seconds. A copy skips what already
arrived, and a submit first looks for the job it may have sent. `exec` and some file
writes and deletes are repeated only when the connection never opened, since the
command may already have run. A job keeps running on the machine while the link is
down.

## Refusals you may see

| Refusal | What it means |
| --- | --- |
| `unreachable` | ssh could not connect or log in. `cause` says why (below). |
| `timeout` | A `describe`, status or cancel call stalled. The next poll tries again. |
| `interactive_auth_required` | The machine asks for a code. Turn on `interactive_sign_in`, or use Worker. |
| `needs_sign_in` | The signed-in connection closed. Choose **Connect** again. |
| `adapter_unavailable` | `ssh` is not on this computer's PATH |

| `cause` | What to do |
| --- | --- |
| `host_key_unknown` | Connect once with `ssh <host>`, check the fingerprint and accept it. Relay never accepts a host key it cannot check. |
| `host_key_changed` | Ask the site whether its key changed. If it did, remove the old line with `ssh-keygen -R <host>`. |
| `key_refused` | Add the key to your agent with `ssh-add`, or name it with `IdentityFile` |
| `unknown_host` | The host name does not resolve. Check the name and your VPN. |

> **Tip: Ares from off campus**
>
> Ares accepts ssh from the IIT network or the IIT VPN. Off campus, connect the VPN
> first, or **Test** reports it **Unavailable**.
