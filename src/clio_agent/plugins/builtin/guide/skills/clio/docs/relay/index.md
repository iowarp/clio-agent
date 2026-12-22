---
title: "Relay"
description: "Relay is an MCP server that carries an agent's work to the clusters and computers you use, where JARVIS installs software and runs it. CLIO, Claude Code, Codex or any other MCP client can use it."
source: https://clio.iowarp.ai/docs/relay/
---

# Relay

Relay is an MCP server that carries an agent's work to the clusters and computers you use, where JARVIS installs software and runs it. CLIO, Claude Code, Codex or any other MCP client can use it.

Relay lets an agent work on computers other than the one it runs on: a cluster you
reach over SSH, a TACC system through Tapis, an ALCF system through Globus Compute,
cloud machines from SkyPilot, or the computer relay itself runs on.

Relay is a standard [MCP](https://modelcontextprotocol.io) server. It carries
messages between the agent and each machine: a job to run, a command, a file, a
question for you. On a cluster, [JARVIS](docs/relay/jarvis.md) does the work at the
other end: it installs the software, builds it with Spack, picks the MPI and submits
each pipeline to the scheduler.

CLIO uses relay through its relay plugin, which adds a **Compute** page to CLIO's
left bar. Claude Code, GitHub Copilot CLI, Codex or any other MCP client can run it
with one line of configuration, and gets the same tools.

## Endpoints and sites

Each computer you add is an **endpoint**. Relay's own files and command line call
it a **site**; the two words mean the same thing. You keep your endpoints on the
[Compute page](docs/compute.md) or with `clio-relay site`. The agent uses the ones you
added. It never adds, changes or removes one itself.

Each endpoint has a **protocol**, the way relay reaches it, and a **security**
setting:

- **Secure** runs only packages someone has reviewed, and asks before it spends an
  allocation. In relay's files this is `guarded`, and it is the default.
- **Open** runs what the agent writes. In relay's files this is `open`.

See [Guardrails](docs/relay/guardrails.md) for what Secure checks.

## The tools

Five tools do the work, and mean the same on every protocol:

| Tool | What it does |
| --- | --- |
| `describe` | With no arguments, lists your endpoints. With `site`, returns that endpoint's record: whether it answers, what it needs from you, its queues and nodes, its JARVIS packages, and which protocol takes each tool. With `job`, reports on one operation. |
| `run` | Submits a job, written as a [PSI/J](https://exaworks.org/psij) job spec or as a JARVIS package, and follows it to the end. |
| `exec` | Runs one command on the login side, without a shell, and returns its output. |
| `files` | Lists, reads, writes, deletes and copies files of any size. See [Files](docs/relay/files.md). |
| `serve` | Starts a long-running service, such as a ParaView server, a Jupyter server or an MCP server, and forwards its ports to you. See [Serve a service](docs/relay/serve.md). |

Others support them:

| Tool | What it does |
| --- | --- |
| `cancel` | Cancels a run or stops a service |
| `install` | Installs a package's software on a machine ahead of any run, and sets up JARVIS there the first time |
| `packages` | Adds a JARVIS package the agent wrote to a machine |
| `site_fact` | Records a fact about a machine's nodes, after you agree |
| `site_clean` | Removes what relay placed on a machine. See [Clean a site](docs/relay/running-a-study.md#clean-a-site). |
| `shutdown` | Stops relay's own processes for one machine or all of them. Jobs keep running. |
| `exec_read`, `files_read`, `packages_read` | Read-only forms of `exec`, `files` and `packages`. They never ask you anything. |

`run`, `serve` and `install` can take a long time. A client that supports the MCP
tasks extension gets them as tasks: it sees progress, can leave and come back, and
answers questions, such as a one-time code or a spend approval, through the task. A
client without tasks gets an operation id instead and follows it with
`describe(job=...)`. CLIO supports tasks.

## In a conversation

You ask in plain words. Here CLIO was asked "What is Ares, and what can I run on
it?". The agent described the Ares endpoint, read the scheduler and the module list
on the login node, and answered with what it found.

![A CLIO conversation answering what Ares is: 28 nodes with 40 CPUs and about 47 GiB of RAM each, no GPUs, the software found on the login node, and a table of the compute, debug and datacrumbs Slurm partitions](plugin-asset://guide/captures/convo-ares-describe.webp)
*The answer comes from Ares itself: its nodes, its software and its Slurm partitions.*

![The same answer about Ares on a phone, with the partition table](plugin-asset://guide/captures/convo-ares-describe-phone.webp)

Asked to "Run a short job on Ares that reports which compute node it ran on and how
many CPUs it was given", the agent wrote a one-minute Slurm job, ran it and read
its output.

![A CLIO conversation reporting that Slurm job 27846 completed on Ares in one second, on compute node ares-comp-10 with 2 CPUs](plugin-asset://guide/captures/convo-run-result.webp)
*A real job on Ares: the node it ran on and the CPUs Slurm gave it.*

![The job result on a phone: Slurm job 27846 on ares-comp-10 with 2 CPUs](plugin-asset://guide/captures/convo-run-result-phone.webp)

## Protocols

Each protocol is an adapter inside relay. They all answer the same tools, so the
agent works the same way on each.

| Protocol | Reaches | Tools | JARVIS packages |
| --- | --- | --- | --- |
| [SSH](docs/relay/ssh.md) | A login node, with your own ssh settings and keys | All | Yes |
| [Worker](docs/relay/worker.md) | A login node, through a small relay worker | All | Yes |
| [Tapis](docs/relay/tapis.md) | TACC systems, and your own host registered with Tapis | describe, run, exec, files | Yes |
| [Globus](docs/relay/globus.md) | A Globus Compute endpoint, such as ALCF Polaris or NCSA DeltaAI | describe, run, files | No |
| [IRI](docs/relay/iri.md) | A facility's IRI API | describe, run, files | No |
| [SkyPilot](docs/relay/skypilot.md) | Cloud machines SkyPilot launches | describe, run | No |
| [Local](docs/relay/local.md) | The computer relay runs on | All | Yes |

The SSH and Worker protocols can carry their calls over different links: one ssh
connection, or a rendezvous server through frp, either relayed (`stcp`) or direct
(`xtcp`). The link changes only how bytes travel. Every tool behaves the same on
each, and `describe` says which link is in use.

An endpoint can also list **alternatives**: other protocols that reach the same
machine. When the protocol in use does not take a tool, the first alternative that
does takes it. An alternative whose settings are incomplete is skipped, and the
answer says why. A tool that no protocol on the endpoint takes answers with the
refusal `verb_not_implemented`.

## The catalog

Relay ships a catalog of the facilities it already knows. Adding one from the catalog
fills in its address, protocol and defaults, and links a skill that tells the agent
how that machine works. An entry describes the facility only. It never names your
login or lists the site's queues: the site's own `describe` reports its queues. When
the protocol is SSH or Worker, the dialog uses your own host for the site, the one in
your `~/.ssh/config` or CLIO's saved hosts whose `HostName` is the site's address. If
you have none, it asks you for one.

| ID | Name | Protocol | Also reached by |
| --- | --- | --- | --- |
| `ares` | Ares | SSH | Worker |
| `ares-tapis` | Ares (through Tapis) | Tapis | SSH |
| `aurora` | ALCF Aurora | Globus | |
| `chameleon-tapis` | Chameleon node (through Tapis) | Tapis | SSH |
| `deltaai` | NCSA DeltaAI | Globus | |
| `local` | This computer | Local | |
| `polaris` | ALCF Polaris | Globus | IRI, Worker |
| `stampede3` | TACC Stampede3 | Tapis | Worker |
| `vista` | TACC Vista | Tapis | Worker |

A machine that is not in the catalog can still be added on any protocol. See
[Bring your own machine](docs/relay/bring-your-own-machine.md).

## Next steps

- [Install relay](docs/relay/install.md): In CLIO, or in another MCP client, on each system.
- [The Compute page](docs/compute.md): Add, test, connect, edit and remove endpoints in CLIO.
- [JARVIS on a cluster](docs/relay/jarvis.md): What JARVIS sets up and runs on a machine.
- [Run a study](docs/relay/running-a-study.md): Pilots, sized runs, approvals, the live view and results.
