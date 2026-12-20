---
title: "Connecting remote machines"
description: "Add clusters, supercomputers, cloud accounts, and lab workstations on the Compute page, install the relay plugin, and run remote studies from CLIO."
source: https://clio.iowarp.ai/docs/compute/overview/
---

# Connecting remote machines

Add clusters, supercomputers, cloud accounts, and lab workstations on the Compute page, install the relay plugin, and run remote studies from CLIO.

CLIO can run jobs, inspect files, and forward services on remote machines — lab workstations, campus Slurm clusters, national supercomputers, and cloud GPU nodes — through a lightweight **relay** (`clio-relay`).

The agent only uses the endpoints you configure on the **Compute** page. It never adds, modifies, or removes an endpoint on its own.

## Install the relay plugin

1. Open **Settings → Extensions and connectors** and choose **Plugins**.
2. Install **clio-relay** from **Discover**.
3. **Compute** appears in the left rail. Open it to add your first endpoint.

Installing the plugin does not attach the relay to every conversation. When you ask about a remote machine, CLIO offers to add the relay (and the **Spack** plugin for cluster software lookup) to that conversation.

![CLIO running a real Slurm batch job on the Ares cluster in 50% split view beside the conversation, showing partition status and convergence results](plugin-asset://guide/captures/compute-ares-50.webp)
*A real Slurm batch run on the Ares HPC cluster (Job 33204 on ares-comp-10), with partition status and convergence metrics beside the conversation.*

![CLIO Infrastructure Overview showing connected client, local CLIO host, active Claude Code model, computers, clusters, and storage](plugin-asset://guide/captures/compute-infrastructure-100.webp)
*The Infrastructure overview maps your connected CLIO host, active inference providers, remote computers, clusters, and storage in one view.*

You can also run `clio-relay` standalone as an MCP server from another client (`clio-relay serve`, or `clio-relay serve --http --port 8766`).

## The Compute page

Each row in the **Compute** table is one endpoint:

| Column | Meaning |
| --- | --- |
| **Protocol** | How the relay reaches the host: **SSH**, **Worker**, **Tapis**, **Globus**, **IRI**, **SkyPilot**, or **Local**. |
| **Security** | **Secure** (`guarded`) runs only reviewed JARVIS packages and read-only commands; **Open** (`open`) runs scripts the agent writes. |
| **Spending** | **Ask every time**, **Ask above a limit** (node-hours = nodes × walltime), or **Always allow**. |
| **Status** | **Ready**, **Sign-in needed**, **Unavailable**, or **Checking**. |

The **Defaults for new endpoints** row at the bottom sets the starting protocol (**SSH**), security (**Secure**), and spending (**Ask every time**). Below the table, **From `~/.ssh/config`** lists unadded SSH hosts you can promote with one click.

## Add and test an endpoint

1. Choose **Add endpoint** and pick a site from **Catalog** (known facilities such as TACC Vista, ALCF Polaris, or Ares), **Saved** (`~/.ssh/config` hosts resolved via `ssh -G`), or **Your own** (name, address, and protocol).
2. Choose a protocol and fill in any required settings.
3. Choose **Test**. The relay connects and reports the scheduler, partitions, and account status. If the host is on a private network, approve it in the dialog so CLIO's network fence allows it.
4. Choose **Save endpoint**. Endpoints that need sign-in save as **Sign-in needed**; use **Connect** in the row menu to authenticate.

From each row's menu you can **Connect**, **Test**, **Edit** (including enabling a secondary protocol such as SSH alongside Tapis), or **Remove** (keeping past operation records).

## Files, services, and studies

- **Files:** The relay transfers inputs and outputs between your workspace and the remote host. Overwrites and deletes always ask first.
- **Serving a remote service:** When a job starts a web interface (such as ParaView, Jupyter, or TensorBoard) on a compute node, the relay forwards its port to your machine. From another computer, run `clio-relay connect <handle>` using the handle returned by the job.
- **Running a study & JARVIS:** On **Secure** endpoints, multi-step cluster studies run as reviewed JARVIS packages (`clio_jarvis.*`), with site facts (queues, scratch paths, modules, Spack stores) read automatically via `describe` before submission.
- **Bringing your own machine:** Install `clio-relay` on a workstation or use the **Worker** protocol (`Link mode: ssh` by default) to bridge a machine behind a jump host without opening inbound firewall ports.

## Using CLIO's endpoints from a terminal

The Compute page and `clio-relay site` read and write the same configuration. To point the CLI at CLIO's plugin store:

**macOS and Linux**

```sh
# Linux
export CLIO_RELAY_CONFIG_DIR="$HOME/.config/clio-agent/plugins/data/clio-relay/config"
export CLIO_RELAY_STATE_DIR="$HOME/.config/clio-agent/plugins/data/clio-relay/state"
clio-relay site list
```
**Windows**

```powershell
$p = "$env:APPDATA\clio-agent\config\plugins\data\clio-relay"
$env:CLIO_RELAY_CONFIG_DIR = "$p\config"
$env:CLIO_RELAY_STATE_DIR  = "$p\state"
clio-relay site list
```

## Next steps

- [Clusters, HPC facilities, and cloud](docs/compute/hpc-and-cloud.md): Protocol setup for SSH, Slurm, DOE IRI, Tapis, Globus Compute, SkyPilot, and local hosts.
- [Job approvals and resource guardrails](docs/compute/approvals-and-limits.md): Secure vs. Open endpoints, spending limits, CLI reference, and troubleshooting.
