---
title: "JARVIS on a cluster"
description: "What JARVIS does on a site for the relay - its setup, software installs with Spack, the questions it asks you, pipelines, its checks, and how each pipeline is submitted to the scheduler as one job."
source: https://clio.iowarp.ai/docs/relay/jarvis/
---

# JARVIS on a cluster

What JARVIS does on a site for the relay - its setup, software installs with Spack, the questions it asks you, pipelines, its checks, and how each pipeline is submitted to the scheduler as one job.

The relay carries messages between CLIO and a site. [JARVIS](https://github.com/grc-iit/jarvis-cd)
does the work on the site: it installs software, knows the scheduler and MPI, and runs
each job as a pipeline of packages. The relay runs its own copy of JARVIS on each site.
Your own JARVIS setup there, if you have one, is not touched.

This applies to the SSH, Worker, Tapis and Local protocols. Globus, IRI and SkyPilot
do not run JARVIS packages, and the relay says so before it asks you anything.

## Setting up a site

The first time the agent runs, serves or installs something on a site, the relay asks
you to set JARVIS up there. After a yes it runs one script on the site that:

1. installs `uv` if the site has none, then JARVIS at the version the relay pins;
2. creates the site's JARVIS root, `<site home>/jarvis`;
3. adds clio-jarvis, CLIO's package collection, at a pinned version;
4. installs clio-jarvis's Python requirements.

The site needs access to github.com for this. Nothing else needs installing by hand,
and the site needs no Python of its own. Each pinned version is kept in its own
folder, `<site home>/jarvis-cd/installs/<key>`, so relays of different versions can
share a site, and a running job keeps the JARVIS it started with.
`describe(site=...)` reports whether the site is set up.

## Packages

A JARVIS package is one program with its parameters, such as
`clio_jarvis.gray_scott` or `clio_jarvis.pvserver`. The agent finds the packages a
site holds with `describe(site=...)`, each with its parameters, outputs and whether
you have reviewed it there.

The agent can also write a package. It copies the package's repository to the site
with `files`, then registers it with the `packages` tool. Registering runs nothing;
on a [Secure endpoint](docs/relay/guardrails.md#reviewing-a-package) you review the
package before its first run.

## Installing software

When a package needs software the site lacks, JARVIS checks first and the relay asks
you before anything is built. The install runs as its own step before the run. The
agent can also install ahead of time with the `install` tool, which lists everything
a later run needs, so you answer once.

JARVIS asks what it cannot decide alone. The relay passes each question to you as it
is, with JARVIS's recommendation and evidence:

- **Which MPI**, when the site has several.
- **Where checks and builds run**: on the login node under JARVIS's limits, in a
  compute job, or asked each time. A long build can go to a compute job while the
  rest stays on the login node.
- **Which Spack**: one of the site's own Spack installs, or a JARVIS Spack prepared
  alongside it that reuses what the site already built. The second helps when you
  cannot write to the site's Spack.
- **Which compiler**, when the choice is not clear.

JARVIS keeps your answers in `<site home>/jarvis-cd/site/decisions.yaml`, so later
installs do not ask again. To change one answer, run
`jarvis ppl install --forget <selector>` on the site. Built software stays in the
site's Spack store, which [cleaning a site](docs/relay/running-a-study.md#clean-a-site)
keeps.

If an install fails, the agent gets the reason and the install's log.

## Pipelines and submission

Every run is a JARVIS pipeline: one package, or several in order that share one
allocation. Each package's `host_slice` parameter says which of the job's nodes it
gets, for example a viewer on the first node and the solver on the rest.

Before anything is asked or submitted:

1. The relay checks the job's layout against the partition: the node count, ranks
   per node times cores per rank against the CPUs per node, memory up to 90% of a
   node, and the walltime limit. A job that does not fit is refused with the limits.
2. JARVIS checks the pipeline (`jarvis ppl check`) and refuses one it cannot run, with
   a reason such as overlapping node slices, a port two services both want, or a
   package that does not load.
3. JARVIS plans the job and seals the plan, and the relay shows it in the
   [spending question](docs/relay/guardrails.md#spending).

After your yes, JARVIS submits the pipeline as one job (`jarvis ppl submit`).
[PSI/J](https://exaworks.org/psij) turns it into the scheduler's job, such as a Slurm
batch script; on a computer with no scheduler, PSI/J runs it directly. The relay never
calls `sbatch` itself. The job, its record and its node list are JARVIS's own, and
`describe(job=...)` shows the batch script that was submitted.

While the job runs, `describe(job=...)` shows the latest step the package reported,
its measured pace, and whether it will finish inside its walltime.
