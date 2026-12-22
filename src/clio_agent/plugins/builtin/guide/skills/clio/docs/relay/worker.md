---
title: "Worker"
description: "Sign in to a cluster once over ssh and leave a small relay worker there. Every later call travels over a link to it, so the cluster needs no open port and you answer one-time codes once."
source: https://clio.iowarp.ai/docs/relay/worker/
---

# Worker

Sign in to a cluster once over ssh and leave a small relay worker there. Every later call travels over a link to it, so the cluster needs no open port and you answer one-time codes once.

The **Worker** protocol is for a cluster you reach over ssh but would rather not log
in to on every call, for example one that asks for a one-time code each time. You sign
in once. Relay places a small relay worker on the cluster's login node, and from then
on every call goes over a link to that worker.

The worker runs the same code on the cluster that the [SSH](docs/relay/ssh.md)
protocol runs over ssh, so a job, a [JARVIS package](docs/relay/jarvis.md) or a file
behaves the same on either. Both find the same JARVIS, installs and results, so you
can switch an endpoint between them.

It takes every tool, and runs JARVIS packages.

## What you need

- A `Host` for the cluster in your `~/.ssh/config`, with the user name, keys and jump
  hosts ssh needs.
- For the `stcp` and `xtcp` links, a rendezvous: an [frp](https://github.com/fatedier/frp)
  server (frps) that both your computer and the cluster can reach. See
  [Serve a service](docs/relay/serve.md#the-rendezvous) for how to set one up. The
  `ssh` link needs none.

## The link

**Link mode** picks how calls reach the worker. Every link carries the same calls,
so the tools behave the same on each.

| Link mode | How calls travel |
| --- | --- |
| `ssh` (default when no rendezvous is set) | Over an ssh port forward to the login node. Needs no rendezvous. |
| `stcp` (default when a rendezvous is set) | Through the rendezvous. Works wherever both ends reach it. |
| `xtcp` | Straight to the cluster, through a path the rendezvous helps open. Until that path opens, and whenever it fails, calls go through the rendezvous. |

When `xtcp` falls back to the rendezvous, `describe` says so in the endpoint's `link`
record, with the reason. It also shows when a link is down and since when. Changing
the link mode asks for a new sign-in, which places the worker again.

## Add a Worker endpoint

1. On the [Compute page](docs/compute.md), choose **Add endpoint**, pick a cluster
   from **Catalog**, **Saved** or **Your own** (**Name**, **Address** and **Protocol**),
   and pick **Worker** as the protocol.
2. Set the ssh host to the cluster's `Host`, and choose a **Link mode** (`ssh` needs
   no rendezvous).
3. For `stcp` or `xtcp`, fill in the **Rendezvous** fields: address, port, protocol,
   and the frps token (pasted directly in the dialog so relay stores it as a secret,
   or read from a token file or environment variable).
4. Choose **Save endpoint**. The row reads **Sign-in needed**.
5. Choose **Connect** from the row's menu. Sign-in runs inside the Compute dialog;
   if ssh asks for a password, passphrase or one-time code, answer it there.

In `sites.yaml`:

```yaml
- id: ares
  name: Ares
  adapter: worker
  config:
    ssh_profile: ares
    scheduler: slurm
    link_mode: stcp
    rendezvous:
      address: frps.example.org
      port: 443
      protocol: wss
      token_env: RELAY_FRP_TOKEN
  policy: guarded
```

An endpoint can keep Worker beside another protocol. In the catalog, Ares, Polaris,
Vista and Stampede3 list Worker as a second way in.

## What the sign-in does

In one ssh pass, relay:

1. installs `uv` on the cluster if it is missing;
2. installs `clio-relay` into the worker's folder;
3. for a rendezvous link, downloads `frpc` on the cluster and checks its SHA-256,
   unless the cluster has its own;
4. writes the worker's settings and starts it in the background;
5. waits for the worker to say it is ready, then closes ssh.

Nothing you type reaches relay's logs. Each sign-in places a fresh worker with new
secrets and stops the one before it. Jobs and files on the cluster stay. A worker
placed by an older relay is replaced through the running one, with no new sign-in,
while it still answers.

## On the cluster

The worker runs on the login node, so it stays light:

- It runs at the lowest CPU and I/O priority.
- Where the cluster allows it, it runs in a systemd scope capped at 25% of a CPU and
  512 MB of memory. Elsewhere it runs under ulimits.
- It exits after 30 minutes with no calls (`idle_exit_s`). The next call asks for a
  sign-in, which places it again. Jobs keep running meanwhile: JARVIS submitted them,
  not the worker.

It lives in `~/.local/share/clio-relay/worker/<key>` on the cluster. To stop it and
remove what relay placed, use [`clio-relay site clean`](docs/relay/running-a-study.md#clean-a-site).

## Settings

| Setting | Default | What it does |
| --- | --- | --- |
| `ssh_profile` | required | The ssh `Host` that signs in to the cluster |
| `ssh_config_file` | `~/.ssh/config` | Another ssh config file |
| `link_mode` | `ssh` (`stcp` when a rendezvous is set) | `ssh`, `stcp` or `xtcp` |
| `scheduler` | `auto` | `slurm`, `pbs`, `lsf`, `cobalt`, `none`, or `auto` |
| `work_dir` | `.clio-relay` | Relay's folder on the cluster: JARVIS, Spack, jobs. The same folder SSH uses. |
| `outputs_dir` | relay's own | Where runs write their results, as on [SSH](docs/relay/ssh.md#settings) |
| `rendezvous` | none | Optional frps server settings for `stcp` and `xtcp`, as below |
| `remote_dir` | `~/.local/share/clio-relay/worker/<key>` | The worker's own folder |
| `jarvis_graph` | the site's own | The cluster's published JARVIS resource graph |
| `install_walltime_s` | JARVIS's estimate | The time limit of the job that builds a package's software |
| `relay_requirement`, `relay_wheel` | this relay's version | What `uv` installs on the cluster |
| `site_frpc`, `frpc_url`, `frpc_binary` | relay's pinned frp | Another `frpc`, for a cluster with no internet access |
| `python` | `3.12` | The Python the worker runs on |
| `idle_exit_s` | 1800 | Seconds with no calls before the worker exits. 0 for never. |

`rendezvous` takes:

| Setting | What it does |
| --- | --- |
| `address`, `port` | The frps server, as your computer reaches it |
| `protocol` | `wss` (default), `websocket` or `tcp` |
| `site_address`, `site_port` | The frps server as the cluster reaches it, when that differs |
| `token` | The frps token pasted in the Compute dialog (stored as a secret in relay's state) |
| `token_file` or `token_env` | A file path or environment variable where relay reads the frps token |
| `direct_wait_s` | With `xtcp`, how long a call waits for the direct path. 10 seconds. |
