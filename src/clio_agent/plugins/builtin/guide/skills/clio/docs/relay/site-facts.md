---
title: "Site facts and the resource graph"
description: "What describe reports about a site, where those facts come from, how JARVIS's resource graph is kept, and how you confirm a fact the relay or the agent proposes."
source: https://clio.iowarp.ai/docs/relay/site-facts/
---

# Site facts and the resource graph

What describe reports about a site, where those facts come from, how JARVIS's resource graph is kept, and how you confirm a fact the relay or the agent proposes.

Before the agent sizes a job, it reads the site with `describe(site=...)`. The
answer is the site record: how the relay reaches the site, whether
[JARVIS](docs/relay/jarvis.md) is set up there, the packages it holds, and the facts
below. Nothing in it is guessed. A fact the relay cannot confirm says it is unknown
and why.

## What the record holds

| Part | What it says | Where it comes from |
| --- | --- | --- |
| Scheduler | The scheduler, your account, and each partition's nodes, idle nodes, memory, GPUs and time limit | JARVIS's `jarvis sched info`. Before JARVIS is set up, Slurm's `sinfo`. |
| Compute cores | Each partition's cores and threads per core | The resource graph's CPU section |
| Resource graph | Where the graph is, which sections it has, and proposals waiting for you | JARVIS's resource graph for the site |
| Node facts | Facts about single nodes, such as a slow node or a measured clock | Facts you confirmed with `site_fact` |
| JARVIS | Whether the site is set up, at which version, and its Spack | The site's JARVIS install |
| Outputs | The folder where runs write their results | The endpoint's `outputs_dir` |

The scheduler's own numbers size a job's nodes, memory and walltime. The cores come
only from the resource graph. When the graph has no CPU section, the threads per core
are unknown: each rank asks for one CPU per core, and the spending question says why.

## The resource graph

The resource graph is JARVIS's file of facts about a cluster: its CPUs, its network,
which network MPI should use, and its nodes. There is one per site, and every reader
uses it as it stands. The relay finds it in this order:

1. the endpoint's `jarvis_graph` setting, when you set one;
2. the graph the site publishes in `$JARVIS_RESOURCE_GRAPH`;
3. otherwise, a graph the relay keeps for the site in its own folder there.

A `jarvis_graph` of `relay` uses the relay's own graph even where the site publishes
one, so you can try it without changing your settings on the cluster.

## Filling gaps

When the graph lacks a section, JARVIS does not guess. It reads what it can, from the
scheduler's configuration, the nodes themselves and a short collect job, and records
each finding as a proposal. `describe` lists the proposals: what each section would
say, why, where each value came from, and whether the sources agree.

The agent shows you a proposal, and only after you agree does it confirm it with
`jarvis rg confirm`, which writes that one section into the graph and leaves the rest
of the file as it was. When sources disagree, for example Slurm's threads per core
against what the nodes report, your choice decides.

To set the network MPI uses yourself, run `jarvis rg net set` through the relay's
JARVIS on the site.

## Facts about one node

If the agent measures something about a single node, such as one that runs slower
than the rest, it can propose it with the `site_fact` tool. The relay asks you every
time, showing the fact, who measured it, how and when, and the evidence as it is.
After a yes, JARVIS records it in the resource graph, and `describe` returns it with
the site's other node facts. A recorded fact changes nothing by itself: the agent
decides whether to avoid that node.

## When a fact blocks a run

If JARVIS cannot settle a fact a job needs, such as which network MPI should launch
on, it stops the check before anything is submitted. The agent investigates, proposes
a value, and answers JARVIS once you confirm it. Then it runs again.
