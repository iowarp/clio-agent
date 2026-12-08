---
title: "Guardrails"
description: "What a Secure endpoint lets the agent do, how a JARVIS package is reviewed before it runs, what the relay shows before it spends an allocation, and how to tune each endpoint."
source: https://clio.iowarp.ai/docs/relay/guardrails/
---

# Guardrails

What a Secure endpoint lets the agent do, how a JARVIS package is reviewed before it runs, what the relay shows before it spends an allocation, and how to tune each endpoint.

Every endpoint has a security setting. On the [Compute page](docs/compute.md) it is
**Secure** or **Open**; in the relay's own files and command line it is `guarded` or
`open`.

| The agent asks for | Secure (`guarded`) | Open (`open`) |
| --- | --- | --- |
| `run` of a command or script | Refused. The agent is told to write or pick a JARVIS package instead. | Runs |
| `run` of a JARVIS package | Runs once you have reviewed it on this endpoint | Runs |
| `exec` | Commands that only read. Anything else runs only as a plan you approve. | Any command |
| `files` delete, or a write that replaces a file | Asks you first | Asks you first |
| Spending | Asks according to the endpoint's **Spending** | Asks according to the endpoint's **Spending** |

Use Secure for machines where your account and allocation are on the line, such as
national lab systems. New endpoints are Secure unless you choose otherwise. The
catalog's Ares endpoints are Open, since Ares is a lab cluster.

## CLIO's approvals

CLIO adds its own check in front of the relay. `describe` only reads, so the agent
calls it freely. Before the agent first calls a tool that changes something, such as
`exec`, `files`, `run` or `serve`, CLIO shows what the call is for and asks you:
**Allow once**, **This session**, **This workspace** or **Deny**. **Technical
details** shows the exact arguments.

This happens on Open endpoints too. The relay's own guardrails, below, come after it.

![CLIO's approval card titled 'Run a job on a site', with the reason 'Run a one-minute Slurm job reporting its compute hostname and allocated CPU count' and the buttons Allow once, This session, This workspace and Deny](plugin-asset://guide/captures/convo-approve-run.webp)
*CLIO asks before the agent's first job on a site.*

![The same approval card on a phone, with the four choices stacked](plugin-asset://guide/captures/convo-approve-run-phone.webp)

## Reviewing a package

On a Secure endpoint, work runs as a [JARVIS package](docs/relay/jarvis.md#packages),
such as `clio_jarvis.gray_scott`. The first time a package runs there, the relay
[asks you](docs/relay/asks.md) to review it. The question shows:

- the package's name and version, and its digest in the site's JARVIS root;
- where it came from: the git repository and commit, or its folder on the site;
- every file, with its own hash, size and whether it is executable;
- the Python requirements its repository declares, which the relay installs only
  after your yes;
- the parameters of this run.

A yes records the review for that endpoint and that digest, and the same package runs
again without a question. A changed file changes the digest, so an edited package is
reviewed again. A review on one endpoint does not count on another. The relay checks
the review again just before it submits.

Reviews are files in the relay's state folder, under `guard/reviews/<endpoint>/`.
Delete a file to withdraw that review.

## What exec may run on a Secure endpoint

`exec` takes a list of arguments, never a shell string. On a Secure endpoint it runs
only commands that read:

- files: `ls`, `cat`, `head`, `tail`, `grep`, `wc`, `stat`, `du`, `df`,
  `sha256sum`, and `find` without `-exec`, `-delete` or other actions;
- the scheduler's queries, for Slurm, PBS, LSF and Flux, such as `squeue`, `sinfo`,
  `sacct`, `scontrol show`, `qstat` and `bjobs`;
- the machine: `hostname`, `uname`, `nproc`, `whoami`, `id`, `lscpu`, `free`, and
  `cat` of `/proc` and `/sys`;
- modules and quotas: `module avail`, `module list`, `module spider`, `quota`,
  `lfs quota`;
- JARVIS reads, such as `jarvis ppl list`, `jarvis ppl status` and
  `jarvis sched info +json`;
- Spack queries: `spack find`, `spack info` and `spack spec`.

The program must be named bare, so `/tmp/x/ls` does not pass as `ls`. Anything else,
such as `rm`, `sh -c` or `scancel`, is refused with `policy_refused`, and the refusal
lists what is allowed. The `exec_read` tool runs the same list on every endpoint and
never asks.

A command that changes the site, such as preparing a Spack checkout, can run as a
plan: the agent sends the exact argument list with a short summary, and the relay asks
you once. A yes runs that list once, at low priority, for at most 15 minutes.

## Spending

Each endpoint's **Spending** setting (`spend` in the command line) decides when the
relay asks before it submits a job:

| On the Compute page | In the command line | The relay asks |
| --- | --- | --- |
| **Ask every time** | `always` | Before every job |
| **Ask above a limit** | a number of node-hours | When a job may use more than that, or sets no walltime |
| **Always allow** | `never` | Never |

For a JARVIS package job, JARVIS plans the job and seals it before the relay asks.
The question shows:

- the nodes, ranks per node, cores per rank, and whether the job takes whole nodes;
- the walltime and the most the job may use, in node-hours;
- the queue and account;
- JARVIS's sealed plan: the Slurm CPUs per rank, the job text it hands the
  scheduler, and that text's SHA-256.

A yes submits exactly that plan. If anything changes the plan afterwards, the relay
asks again and says what changed. On SkyPilot the cost is in US dollars.

The relay never sets a walltime itself. A package takes its walltime, queue and layout
from its own defaults, then the endpoint's defaults. A job with no walltime has an
unknown cost, so the relay asks unless the endpoint is **Always allow**.

A no submits nothing. An unanswered question leaves the job waiting, with nothing
submitted. A site you must sign in to asks for the sign-in first. See
[Run a study](docs/relay/running-a-study.md) for how the agent sizes a job before it
asks.

### Services still running

A service, such as a live view, keeps its nodes while it is up. When a new job starts
on a site where one of the relay's services still runs, the relay asks once whether to
end those services when the new job is submitted, or keep them. It never ends one on
its own.

## Warm allocations

For a few quick checks on compute nodes, the agent can hold an allocation instead of
queuing a job for each check. It runs `clio-relay-warm`:

```json
{"site": "polaris", "spec": {"executable": "clio-relay-warm", "resources": {"node_count": 1}, "attributes": {"queue_name": "debug"}}}
```

It goes through the spending question like any job. Then `exec` reaches it with
`srun --jobid=<job id> --overlap <command>`; on a Secure endpoint the command must
itself be one that reads. The same works on the nodes of any job the relay holds
there, so the agent can look at a slow run while it runs. A warm allocation releases
itself 10 minutes after the last command in it ends. The agent can cancel it sooner.

## Per-endpoint settings

`guard.yaml` in the relay's config folder holds settings for each endpoint. It is
optional and read on every check, so an edit takes effect at once.

```yaml
sites:
  polaris:
    jarvis: ~/venvs/jarvis/bin/jarvis    # the jarvis command on the machine
    read_only: [myquota]                 # more read-only programs, by exact name
    spack: [.clio-relay/spack/bin/spack] # Spacks whose find, info and spec exec runs
    warm_idle_s: 600                     # idle seconds before a warm allocation is released
```

> **Caution: The approval page on your own computer**
>
> When the relay runs on your own computer over stdio, its approval page is on
> `127.0.0.1`. An agent with a shell on that computer could reach it. For Secure
> endpoints, use an MCP client that asks you directly, as CLIO does, or a relay
> [served over HTTPS](docs/relay/install.md#over-http), where the page needs the operator
> token.
