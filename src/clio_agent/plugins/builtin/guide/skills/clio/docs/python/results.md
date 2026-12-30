---
title: "Results"
description: "Get a run's result as a Python object of your own type, and read the files, changes, cost and trace of a run."
source: https://clio.iowarp.ai/docs/python/results/
---

# Results

Get a run's result as a Python object of your own type, and read the files, changes, cost and trace of a run.

A run returns its answer as text. When the next line of your script needs data instead, give the run a type: the agent returns a value of that type, and CLIO has it correct one that does not fit.

Needs CLIO newer than 0.9.7.8.

## A typed result

```python
from typing import Literal

from pydantic import BaseModel

from clio import ClaudeCode, Provider
from clio.marketplace.default import StandardAgent

class Report(BaseModel):
    """What was found out about a bug report."""

    reproduced: bool
    root_cause: str
    file: str
    line: int
    severity: Literal["low", "medium", "high"]
    tests_passed: bool = False  # a default makes the field optional

class Triage(StandardAgent):
    """A bug triager that reproduces a report and finds its root cause without fixing it."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    output_schema = Report  # every run returns a Report
    output_retries = 5  # default 3; 0 fails on the first mismatch
```

```python
        report = result.output  # a Report
        print(f"{report.file}:{report.line} ({report.severity}) {report.root_cause}")
        print(result.text)  # the answer in prose, unchanged
```

Pydantic comes with `clio-agent`. The code is from [`typed_result.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/typed_result.py), which runs on a bug it makes itself:

```bash
python typed_result.py
```

### Which types

`output_schema` takes a Pydantic model, a dataclass, a `TypedDict`, an `Enum`, or a plain type such as `list[Row]` or `Literal["bug", "feature"]`. The agent sees the type as a JSON Schema: its field names, their types, and any description you give. A field that may be empty is `str | None`; give it a default, `= None`, if the agent may also leave it out. Name the fields well, and use Pydantic's `Field(description="...")` where a name is not enough.

It is a setting like any other, so it can sit on the class, on an instance or on one run. The nearest wins:

```python
        names = chat.run("Which functions does that file define?", output_schema=list[str]).output
```

`output_schema=None` on a run lifts the class's type, and that run returns prose only.

### When the output does not match

The agent is told what does not match and tries again, up to `output_retries` times. It is also sent back when it ends without giving a result at all. After the last try the run fails, and `result.error` says why:

```python
        if not result.completed:
            print(f"{result.error.code}: {result.error.message}\n{result.text}")
            return 1
```

```text
output_schema_unmet: The agent did not return a valid output after 3 retries: line: 'forty' is not of type 'integer'
```

In all three cases `result.status` is `Status.failed`, so a completed run with an `output_schema` always has its `output`.

| `result.error.code` | What happened |
|---|---|
| `output_schema_unmet` | The agent gave no valid output in all its tries. `result.error.details` has the count (`retries`) and the last errors (`last_errors`) |
| `output_invalid` | The value fits the JSON Schema, but your type refused it. A rule that only Python checks, such as a Pydantic validator, is not in the schema, so the agent never saw it. The value is in `details["value"]` |
| `output_missing` | The agent finished its work and the server returned no value for it |

In each case `result.text` still has the answer in prose, and reading `result.output` raises `OutputUnavailable` with the same error. So does reading it on a run without an `output_schema`.

A type that cannot be written as a JSON Schema is a `TypeError` before anything runs.

An agent that runs a flow of its own, such as deep research, returns what its flow returns. If that has no typed output, the run fails with `output_schema_unmet` at once, because trying again would repeat the whole flow.

## Files the run made or changed

`result.artifacts` lists the files the agent registered as its products, and the data, report, image and similar files its commands wrote, newest first. They are read over the network, so this works with a CLIO on another machine:

```py
for artifact in result.artifacts:
    artifact.save("out/")          # a folder, or a file path
```

Each has a `name`, a `path` on the machine where CLIO runs, a `version`, a `media_type` and `read_bytes()`.

`result.changes` lists the files it created, modified or deleted, oldest first, subagents' changes included:

```py
for change in result.changes:
    print(change.kind, change.path, change.lines_added, change.lines_removed)
    print(change.diff)
result.changes[-1].revert()        # undo it on disk
```

Each change also has a `tool` (`fs_edit_file`, `shell_bash`, ...) and `detected_by`. CLIO compares a file's content before and after a call (`content_hash`). For a file over 64 MB it compares the size and modification time instead (`metadata_hash`).

CLIO does not scan the workspace. A change is in the list when:

- a file tool or a shell command **named** the file. Patterns such as `*.tmp`, and a file moved into a named folder, count too
- or the session already **knew** the file, because the agent wrote, read or registered it earlier. Then any command or program that changes or deletes it is seen

So a new file that a program writes without its name in the command is not listed until the agent registers it as an artifact, and `rm -r folder` lists only the files the session knew. A command moved to the background is checked once it has ended, at the session's next tool call or the end of the turn that is then running, and the change belongs to that run.

Changes nobody can attribute, such as your own edit of a file between two runs, are left out. The server's record keeps them, marked `made_by: "unknown"`.

`revert()` puts back what the file held, a deleted file included, or deletes a file the change created. It is refused with a reason when:

| Reason | Meaning |
|---|---|
| `file_changed_since_write` | The file changed again since. Of several changes to one file, undo the last one first |
| `undo_unavailable` | The earlier content was not kept: it was over 256 KiB, or the file is not of a type CLIO keeps as an artifact |

The list is part of the session's record, so it is the same after the server restarts.

## The answer, and how it ended

| Read | To get |
|---|---|
| `result.completed` | `True` when the run completed |
| `result.status` | `Status.completed`, `Status.failed`, `Status.cancelled`, or, for a paused peer, `Status.input_required` or `Status.auth_required` |
| `result.text` | The agent's final answer. `transcript_text` also has what it said on the way there |
| `result.error` | `None` when completed or waiting. For failure or cancellation, `code`, `message` and `details`, which is always a dict. [Errors](docs/python/errors.md#in-the-result) lists the codes |
| `result.raise_for_status()` | A `RunFailed` exception unless the run completed; else the result itself |
| `result.settings` | Every setting of the run, with its value and who gave it |
| `result.unattended_answers` | What was [trusted with nobody there](docs/python/settings.md#what-may-be-trusted-with-nobody-there), or refused: plugins, their hosts and what they ask |
| `result.trusted`, `.approved`, `.refused` | The plugins trusted for the run, what was allowed without a person, and what was refused |
| `result.session_id` | The conversation, which you can open in CLIO or [go on with](docs/python/run.md#once-or-in-a-conversation) |

## Usage

`result.usage` counts the run's whole tree, subagents included: `tokens_input`, `tokens_output`, `tokens_cached`, `turns`, `sessions`, and the same per model in `by_model`. `result.duration_s` is how long the run took, without the time to start CLIO.

`usage.cost_usd` is in US dollars. Where it comes from depends on the provider:

| Provider | `cost_usd` |
|---|---|
| `ClaudeCode` | The figure the Claude Code CLI gives. On a subscription it is what the work would have cost with a key, not a charge |
| Others that report a cost | That cost |
| Others | An estimate: the tokens at the model's list price. This includes subscriptions such as `Codex` |
| A model with no known price, such as a local one | `None` |

A run can use several models, some without a known cost. `cost_usd` is then the sum of the known ones, so it is too low, and `usage["turns_without_cost"]` counts the turns it leaves out. It is `None` only when no turn had a known cost.

## Tasks

`result.tasks` lists the subagents and background work the run started. Each has a `kind`, `label`, `status`, `activity` and `result()`. A parent can finish its reply while a peer is still `active` with `activity == "waiting_for_input"`. Continue the child's `session_id` with the answer; the original `handle` identifies the task through completion.

An approval is different from a reply. While a tool is waiting for permission, `client.tasks.query()` shows `activity == "waiting_permission"` on the owning conversation task. Open **Activity → Needs you → Review** to approve or decline in that conversation. If several calls need approval, the task stays there until the last request is resolved.

Use `client.tasks.query(order=TaskOrder.finished, limit=30)` across sessions to get the 30 most recently ended tasks, including failures and cancellations. This uses `GET /v1/tasks/query?order=finished` and orders by `terminal_at`, then `handle`, both descending, before applying the limit. An older task that just finished can appear first. The default and `newest_first=True` still order by creation time.

## What happened, step by step

| Read | To get |
|---|---|
| `result.trace()` | The newest 500 events of the session, oldest first. `scope="tool."` keeps one kind, and `limit` takes up to 2000 |
| `result.provenance()` | What ran, on what, with what, over the whole tree |
| `result.trace_id` | The run's trace at your OpenTelemetry collector, empty when CLIO [sends none](docs/python/where-clio-runs.md#launch-settings) |
| `result.context_frames()` | What the model was given on each turn |

Artifacts, changes, tasks and the trace are fetched when you read them, so read them while the script is still connected. Once the connection is closed, reading them raises `ResultUnavailable`.
