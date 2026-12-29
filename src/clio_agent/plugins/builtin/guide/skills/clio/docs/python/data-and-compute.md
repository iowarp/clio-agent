---
title: "Data and compute"
description: "Attach folders, buckets, repositories and accounts to a run from a Python script, and read the compute sites and jobs of the CLIO it runs on."
source: https://clio.iowarp.ai/docs/python/data-and-compute/
---

# Data and compute

Attach folders, buckets, repositories and accounts to a run from a Python script, and read the compute sites and jobs of the CLIO it runs on.

The data an agent needs is often not in its folder: it is in a bucket, in a repository, or on a cluster. A script names it, and CLIO attaches it before the agent starts.

Needs CLIO newer than 0.9.7.8.

## A complete agent

This agent answers questions about rainfall files that are in a folder of their own. It works in an empty folder and cannot change the data:

```python
class Surveyor(StandardAgent):
    """A data analyst who says what a collection of files holds."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    workspace = Scratch()  # an empty folder, removed when the script ends
    data = [data.folder(FOLDER, label="rain")]  # read only
```

One run can use other data:

```python
        result = Surveyor.run(
            "What is in this bucket? Look at one file and describe its columns.",
            data=[data.s3(args.bucket, region=args.region)],
            model=args.model,
        )
```

The whole script is [`survey_data.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/survey_data.py):

```bash
python survey_data.py
python survey_data.py --bucket s3://noaa-gsod-pds/1929 --region us-east-1
```

## Data sources

Import `data` from `clio`. `data = [...]` lists what the run's workspace must have. What is not there yet is attached, and what is there is used as it is. A run's list takes the place of the class's.

| Write | What it is | Needs |
| --- | --- | --- |
| `data.folder("/data/gauges")` | a folder on the machine CLIO runs on | nothing |
| `data.s3("s3://noaa-gsod-pds/1929", region="us-east-1")` | a bucket, or a folder of one; read only. Name a folder with at most 100,000 objects under it: CLIO lists a source before the agent can read it, and a larger one fails with `s3_listing_over_cap` | nothing when it is public; else `access_key` and `secret_key`, or a `profile` |
| `data.sftp("polaris:/lus/grand/runs")` | a folder over SSH | an SSH key that asks for nothing, or `password` or `private_key` |
| `data.github("https://github.com/acme/models", ref="v2.1")` | a repository | the GitHub sign-in when it is private |
| `data.globus(collection, "/runs")` | a folder of a Globus collection, by the collection's id | the Globus sign-in |
| `data.drive(folder)` | a Google Drive folder, by its address or id | the Google Drive sign-in |
| `data.ndp("dataset-name", ["daily-2023.parquet"])` | resources of a National Data Platform dataset | the NDP sign-in when they are protected |
| `data.obsidian("~/notes")` | an Obsidian vault | nothing |

- **Keys** are given as a [`Secret`](docs/python/setup-and-secrets.md#secrets). A sign-in is done once by a person, with `clio-agent setup` or in the app.
- **Read only** is the default. `access=Access.working_copy` lets the agent edit a copy, and `access=Access.write_enabled` the source itself. Sending edits back to a remote source is a separate step that a run does not take.
- **Attaching copies nothing.** The files of a folder are listed for the agent before it starts. From a bucket, a repository or an account, the agent downloads the files it needs.
- **A source belongs to the workspace,** so later conversations there have it too. `workspace=Scratch()` leaves none behind.
- **The agent needs the tools for it,** which `StandardAgent` and every agent built on it carry. `BareboneAgent` and a plain `Agent` do not.

For a file or two, [`files=[...]`](docs/python/run.md#files-and-images) is simpler.

## Compute

Work on a cluster goes through sites, which you add once in CLIO on [the Compute page](https://clio.iowarp.ai/docs/compute/). To let an agent use them, give it the `relay` plugin:

```py
from clio.marketplace.default import StandardAgent, relay

class Runner(StandardAgent):
    """Submits simulation studies and reports on their jobs."""

    plugins = [relay]
```

A script can read the sites and their jobs itself:

```python
    with clio.connect(banner=False) as client:
        sites = client.compute.sites().sites
        print("sites:", ", ".join(site["id"] for site in sites) or "none")
        if sites:
            for job in client.compute.jobs(live=True).jobs:
                print(f"  {job.label or job.job_id} on {job.site_id}: {job.state}")
```

- `jobs()` lists what CLIO knows. With `live=True` it asks the sites, which can take a minute; `.site_errors` names those that did not answer.
- `client.compute.pull_results(job)` reads a job's results, and `client.compute.cancel(job)` stops it.
- `client.compute.add_site("polaris", adapter="ssh", config={"host": "polaris"})` adds a site and keeps it for you. It works for a CLIO on the script's own machine and needs [uv](https://docs.astral.sh/uv/).

Nobody can approve anything during a script's run. A site whose policy is `guarded` refuses what it would ask about, and a site that wants a code at every connection cannot be used.

## Errors

| Error | What to do |
| --- | --- |
| `DataSourceUnavailable` | CLIO could not attach a source or list its files. The message says which and why |
| `SetupRequired` | A key or a sign-in for a source is missing. Run `clio-agent setup <script>` |
| `TypeError`: "is a secret" | A key was given as text. Give it as `Secret.env(...)` or `Secret(value)` |
| `ValueError` | The address is not one the source takes; the message shows one that is |
| `CannotChange` from `client.compute` | A site was not added, or a job not stopped; the message says why |

The first two are raised before the agent starts, so nothing was spent.
