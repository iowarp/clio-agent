---
title: "Clusters, HPC facilities, and cloud"
description: "Configure SSH, Worker, DOE IRI, Tapis, Globus Compute, SkyPilot, and local compute endpoints in CLIO."
source: https://clio.iowarp.ai/docs/compute/hpc-and-cloud/
---

# Clusters, HPC facilities, and cloud

Configure SSH, Worker, DOE IRI, Tapis, Globus Compute, SkyPilot, and local compute endpoints in CLIO.

Each endpoint on the **Compute** page uses one primary protocol (and can keep a second protocol ready under **Edit → Also reach it this way**). Protocols expose different capabilities to the agent:

| Protocol | Capabilities | Typical target |
| --- | --- | --- |
| **SSH** (`ssh`) | `describe`, `exec`, `files`, `run`, `serve` | Campus Slurm/PBS clusters, lab servers, jump hosts |
| **Worker** (`worker`) | `describe`, `exec`, `files`, `run`, `serve` | Workstations or clusters reached via a persistent relay worker |
| **Tapis** (`tapis`) | `describe`, `exec`, `files`, `run` | TACC systems (Vista, Frontera, Stampede3, Lonestar6) |
| **Globus** (`globus`) | `describe`, `files`, `run` | Globus Compute endpoints (ALCF, NERSC, university endpoints) |
| **DOE IRI** (`iri`) | `describe`, `files`, `run` | Integrated Research Infrastructure REST APIs (ALCF, NERSC) |
| **SkyPilot** (`sky`) | `describe`, `run` | Cloud GPU/CPU fleets across AWS, GCP, Azure, Lambda, RunPod |
| **Local** (`local`) | `describe`, `exec`, `files`, `run`, `serve` | Same-machine testing or local job queue |

## SSH and Slurm clusters

SSH endpoints resolve `HostName`, `User`, `Port`, `ProxyJump`, and `IdentityFile` directly from your `~/.ssh/config` via `ssh -G`.

1. Verify `ssh <alias>` works in a terminal (and connect any required campus VPN first).
2. On the **Compute** page, pick the host under **From `~/.ssh/config`** or **Add endpoint → Saved**.
3. Run **Test** to detect the scheduler (Slurm, PBS, LSF, or Flux), partitions, and default allocation.

When SSH prompts for a password, passphrase, or one-time code during **Connect**, CLIO displays the prompt inside the Compute dialog and never stores the password.

![Ares Slurm cluster run in 50% split view beside the conversation, showing sinfo partition counts and Job 33204 convergence results](plugin-asset://guide/captures/compute-ares-50.webp)
*An interactive SSH + Slurm session on Ares (50% split view): CLIO checked `sinfo`, submitted Job 33204 to `ares-comp-10`, and returned the convergence benchmark.*

![Maximized 100% Ares HPC Slurm dashboard showing second-order L2 convergence (slope 2.01), wall times, and live Slurm partition breakdown](plugin-asset://guide/captures/compute-ares-100.webp)
*Full-width 100% dashboard of Ares Job 33204: observed second-order convergence (2.01), per-grid wall times, and live `compute`, `datacrumbs`, and `debug` partition availability.*

## Worker protocol

The **Worker** protocol places a lightweight worker process on the target host and holds an outbound link (over `ssh` by default, or via a configured rendezvous). Use it when you need persistent port forwarding or lower latency across many short operations on a login node.

## DOE Integrated Research Infrastructure (IRI)

For DOE facilities exposing the IRI REST API:

```sh
clio-relay site switch polaris iri
clio-relay site edit polaris '{config: {base_url: "https://api.alcf.anl.gov", resource_id: "<id>"}}'
```

Sign in through the row's **Connect** action when prompted.

## Tapis (TACC)

Select a TACC system from the **Catalog** (such as TACC Vista) or add a custom Tapis tenant URL. Choose **Connect** on the row to complete TACC web sign-in inside CLIO. You can also configure SSH as a secondary protocol on the same endpoint for interactive port forwarding.

## Globus Compute

Globus endpoints reuse CLIO's saved Globus sign-in. Pick a catalog facility or enter your Globus Compute endpoint UUID under **Your own → Globus**, then **Test** and **Save**.

## SkyPilot (cloud compute)

Add a **SkyPilot** endpoint to launch multi-cloud CPU or GPU jobs using your existing SkyPilot credentials on the host. Pair it with a **Spending** threshold on the Compute page so large GPU launches ask for confirmation before provisioning.

## Local

Use the **Local** protocol to test JARVIS packages or study workflows on your own machine with the same guardrails and operation log as a remote cluster.

## Next steps

- [Connecting remote machines](docs/compute/overview.md): Add and test endpoints on the Compute page.
- [Job approvals and resource guardrails](docs/compute/approvals-and-limits.md): Secure vs. Open endpoints, spending thresholds, and CLI reference.
