---
title: "Run a study"
description: "How the agent takes a simulation from a short pilot to a sized run on a cluster through the relay and JARVIS - spending approval, queue moves, a live ParaView view, results back on your computer, cancelling, and cleaning a site."
source: https://clio.iowarp.ai/docs/relay/running-a-study/
---

# Run a study

How the agent takes a simulation from a short pilot to a sized run on a cluster through the relay and JARVIS - spending approval, queue moves, a live ParaView view, results back on your computer, cancelling, and cleaning a site.

This page follows one study from start to finish: you ask for a simulation on a
cluster, and the agent uses [the relay](docs/relay/index.md) and
[JARVIS](docs/relay/jarvis.md) to run it. For example: *Run Gray-Scott on Ares for
20,000 steps and show it to me while it runs.*

## 1. Read the site

The agent calls `describe(site=...)` for the site's partitions, limits, packages and
[facts](docs/relay/site-facts.md). If JARVIS is not set up there, or software is
missing, the relay asks you first. See
[Installing software](docs/relay/jarvis.md#installing-software).

## 2. A pilot run

The agent does not guess how long a run takes. Unless an earlier run of the same
setup exists, it starts a pilot: a short run at the same grid and the same number of
ranks and nodes as the real one. The pilot's card says it ends once its rate
settles. Because your yes to the pilot already covered that, the agent can stop it
without asking you again.

While a run goes, `describe(job=...)` shows its latest step and its pace in seconds
per step.

## 3. Size the real run

From the pilot, the agent projects the time: the startup it measured, plus steps
times seconds per step, plus time to write outputs. It never scales a figure measured
at one grid or rank count to another. It then asks for at least 1.5 times that, or 2
times when it rests on one short pilot. Slurm charges the time a job uses, not the
time it asks for, so a job that ends early costs nothing for the rest.

If the padded time is over the partition's limit, the agent offers choices: another
partition, a shorter run, or more nodes.

## 4. Approve the spending

The relay checks the layout against the partition, and JARVIS checks and seals the
plan. Then, depending on the endpoint's **Spending** setting, the relay asks you. The
question shows the nodes, ranks, cores, walltime, most node-hours, queue, account
and the agent's reasons for this size, with up to four alternatives. A yes submits
exactly that plan. See [Spending](docs/relay/guardrails.md#spending).

If the job will wait a long time in the queue and another partition could start it
sooner, the relay asks whether to keep waiting or move it. JARVIS moves the same job
on your answer.

## 5. Watch it live

To watch a run, the agent serves ParaView's server, `pvserver`, beside the solver in
one pipeline, each on its own nodes: for example `pvserver` on the first two nodes
and the solver on the next four. The `serve` task finishes as soon as `pvserver` is
ready, with its address on your computer, while the run goes on.

CLIO's [ParaView plugin](docs/connectors.md#paraview) joins that address and shows the
data in a live view in a tab. If you reopen the view later, CLIO looks the address up
again. After the run ends, `pvserver` stays up for 10 minutes so you can look at the
final output.

The port is bound to `127.0.0.1` on the computer the relay runs on. If the relay runs
on another machine, `clio-relay connect <handle>` brings it to yours. See
[Serve a service](docs/relay/serve.md).

## 6. Get the results

Runs write under the site's outputs folder, which `describe` reports. By default it
is `~/clio-relay-runs/<id>` on the site, outside the relay's own folders, so cleaning
a site never deletes results. A job that names a path inside the relay's folders is
refused.

The agent brings results to your computer with `files` `download`, at any size. The
relay streams the file and checks its SHA-256. `files` `upload` sends inputs the
same way.

## 7. Cancel

Ask the agent to stop a run, or run `clio-relay cancel <operation id>`. The relay asks
JARVIS to stop the run, so its packages can end cleanly and write a final checkpoint
if they have one. After two minutes, or the time the package says it needs, the job
is cancelled. A service such as `pvserver` is stopped the same way.

Cancelling a running job asks you once, except for a pilot. On a Secure endpoint the
question says how long the job has run and the node-hours used so far, since those
are not given back.

## Clean a site

To remove the relay's deployment from a site, so the next use sets it up again:

```sh
clio-relay site clean <endpoint>
```

Over MCP, the `site_clean` tool does the same. It always asks first, and the question
lists what it deletes and what it keeps. It removes the relay's folder on the site:
the worker, scripts, job folders and the JARVIS install. It keeps:

- the Spack store, since rebuilding software such as ParaView takes hours
  (`--remove-spack` deletes it);
- JARVIS's recorded answers, such as which MPI (`--forget-decisions` deletes them);
- the runs' outputs (`--remove-outputs` deletes them).

Clean refuses while one of the relay's jobs still runs on the site, and names it.
Cancel it first.

## Stop the relay's processes

`clio-relay shutdown --site <endpoint>`, or `--all`, stops the relay's worker,
tunnels and served processes for a site. It never cancels a job.
