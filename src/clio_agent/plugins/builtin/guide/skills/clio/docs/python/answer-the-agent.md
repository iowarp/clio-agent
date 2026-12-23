---
title: "Answer the agent yourself"
description: "Let a script decide what its agent may do and answer its questions, through functions you write."
source: https://clio.iowarp.ai/docs/python/answer-the-agent/
---

# Answer the agent yourself

Let a script decide what its agent may do and answer its questions, through functions you write.

A script's run is unattended by default: the agent is allowed what it asks for, and its questions get "the user is not available". Give the run functions of your own when your program has rules about what the agent may touch, or knows the answers. CLIO calls them each time the agent asks, and the agent carries on with what they return.

Needs CLIO newer than 0.9.7.8.

## A complete script

This agent writes a migration. It may only change files in its own folder, and the script tells it which database to write for:

```python
import argparse
import sys
import tempfile
from pathlib import Path

from clio import (
    Allow,
    Approval,
    AskedPermission,
    AskedQuestion,
    Attended,
    ClaudeCode,
    Conversation,
    Deny,
    Provider,
)
from clio.marketplace.default import Standard

FOLDER = Path(tempfile.mkdtemp(prefix="clio-attended-")).resolve()

class Migrator(Standard):
    """A database engineer who writes schema migrations."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    conversation = Conversation.coding
    max_turns = 40

def on_question(question: AskedQuestion) -> str:
    print(f"The agent asks: {question.prompt}")
    return "Use the staging database, which runs PostgreSQL 16."

def on_permission(request: AskedPermission) -> Allow | Deny:
    print(f"The agent wants {request.tool} {request.path}")
    inside = (FOLDER / request.path).resolve().is_relative_to(FOLDER)
    if request.tool.startswith("fs_") and inside:
        return Allow()
    return Deny("This job may only change files in its own folder.")
```

Give the functions to the run:

```python
    result = Migrator.run(
        TASK.format(copy=copy),
        workspace=FOLDER,
        model=args.model,
        attended=Attended(question=on_question, permission=on_permission),
        approval=Approval.ask,
    )
```

The whole script is [`attended.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/attended.py). Its task asks for a copy outside the folder, so you can see a refusal.

`Attended` needs both functions. Without one of them it raises a `TypeError`, so a run never waits for an answer that nobody gives.

## What your functions get and return

| Function | Gets | Returns |
|---|---|---|
| `question` | `prompt`, `options`, `allow_text`, `session_id` | Text, or one of `options`. When `allow_text` is false, only an option counts. If the agent asks several questions at once, the function is called for each |
| `permission` | `tool`, `summary`, `path`, `host`, `input`, `session_id` | `Allow()`, `Allow(for_session=True)` for the rest of the session, or `Deny("why")` |
| `input` (optional) | `kind` (`form`, `url` or `connector`), `title`, `prompt`, `fields`, `url`, `tool`, `session_id` | The values as `{name: value}`, `Allow()` to accept without any, or `Deny("why")` |

- The agent reads the reason you give to `Deny`, so say what it may do instead.
- `path` and `host` are empty when the request is about neither. `input` holds the tool's arguments, such as the `command` of a shell command.
- `session_id` tells you who asks: your run's own agent, or one of its subagents.
- A folder outside the workspace that CLIO's file rules do not cover can only be allowed for the whole workspace. `Allow()` then does that, and later runs in the workspace may use the folder too.
- `input` answers a tool that asks for a form, or a connector that needs setting up. Without it, those requests are declined.

## Choose what is asked

`approval` says which requests reach `permission`:

| `approval` | What is asked |
|---|---|
| `Approval.ask` (default) | Every call that can change something |
| `Approval.auto_edits` | The same, except changes to files by the file tools |
| `Approval.ai_review` | Only what CLIO's own reviewer does not settle by itself |

`approval` works only together with `attended`; on its own it raises a `ValueError`. Your own deny rules in CLIO apply in every mode, and what they deny is not asked.

An attended run also does not trust plugins for you, as an unattended one does. Trust what the agent needs beforehand, in the app or with `clio-agent plugin trust`.

## When a function fails or is slow

The agent never waits forever. Each of these counts as a refusal: the agent is told why, and the run goes on.

| `reason` in `result.refused` | What happened |
|---|---|
| `attended_denied` | Your function returned `Deny` |
| `attended_callback_failed` | It raised an exception. The agent reads the exception's text |
| `attended_callback_timeout` | It took longer than `Attended(timeout=...)`, 60 seconds unless you change it |
| `attended_answer_invalid` | It returned something else, such as an option that was not offered |
| `attended_answer_rejected` | CLIO did not accept the answer, such as a form value of the wrong kind |
| `attended_no_input_callback` | A tool or a connector asked for input, and there is no `input` function |

Each entry of `result.refused` also has `what` was asked, `why` it was refused and the `session_id`.

## Rules for your functions

- They are plain functions, not async ones, and run one at a time on a thread of the CLIO client, not on the thread that called `run`. Guard what both threads change.
- They must not call `run` on the session that is asking: it is still busy with the run.
- A function that took too long is not stopped, because Python cannot stop it. Its late answer is ignored.

## Conversations and plans

`attended` and `approval` belong to a whole session, so give them to `session(...)`, not to a single `run` in it. A conversation you started in the app can be continued with `session(id=..., attended=...)`; it keeps the `approval` you give it. A session that a script made unattended stays that way, and giving it `attended` raises a `ValueError`.

With `mode=Mode.plan` the run ends with the agent's plan, and your functions are not asked to approve it. To carry it out, continue the session with `mode=Mode.edit`.

When the script closes the session or ends, the run is cancelled, so nothing is left waiting. Subagents still working when a run's session closes are stopped too, with a warning, because nobody is left to answer them.
