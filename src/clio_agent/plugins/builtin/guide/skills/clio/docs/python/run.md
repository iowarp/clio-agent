---
title: "Run"
description: "Run an agent once or in a conversation, give it files and images, follow and steer it, limit it, and take a step back."
source: https://clio.iowarp.ai/docs/python/run/
---

# Run

Run an agent once or in a conversation, give it files and images, follow and steer it, limit it, and take a step back.

A run gives an agent a piece of work and brings back a result. This page covers one run, a conversation of several, and what you can do while one is going.

Needs CLIO newer than 0.9.7.8.

## A complete script

This agent writes a release note. The script follows the work as it happens, then asks for a shorter note while telling it what to keep:

```python
class Editor(StandardAgent):
    """An editor who writes release notes for the people who use the program."""

    model = ClaudeCode("claude-sonnet-5-5")  # the Claude Code CLI signed in on this machine
    max_turns = 40  # for the whole conversation
    max_budget_usd = 2.00
```

```python
    with Editor(workspace=folder, model=args.model).session(title="Release note") as chat:
        # Follow a run as it happens. A file from anywhere on this machine can go with it.
        first = None
        prompt = "Write NOTE.md, the release note for the attached changes."
        for event in chat.stream(prompt, files=[changes], timeout=600):
            match event:
                case MessagePartDelta():
                    print(event.text_append, end="", flush=True)
                case ToolCallStarted():
                    print(f"\n[{event.tool}]")
                case TaskStarted():
                    print(f"\n[subagent {event.label}]")
                case RunResult():
                    first = event  # always the last one
```

```python
        run = chat.start("Make the note half as long.")
        chat.steer("Keep the line about the --fast flag.")
        second = run.result(timeout=600).raise_for_status()
```

The whole script is [`conversation.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/conversation.py). At the end it takes the second note back and checks that the first is there again.

## Once, or in a conversation

```py
Editor.run("Summarize README.md")                  # one run, with the class's settings

careful = Editor(max_turns=80, workspace="~/src/app")      # the same agent, other settings
careful.run("Summarize README.md")

with careful.session() as chat:                    # one conversation
    chat.run("Read durations.py and tell me what it does")
    chat.run("Fix the bug you found")
```

- **Each `run` of an agent is a new conversation.** It knows nothing of the one before. `session()` keeps one going.
- **`run` waits** until the agent has finished, and returns a [result](docs/python/results.md), also when the run failed or was stopped.
- **A setting** given to `run` or `session` holds for that run or conversation. A run inside a conversation takes only `model`, `effort`, `timeout`, `output_schema`, `output_retries` and `traceparent`; the others belong to the conversation. [Settings](docs/python/settings.md) lists them all.
- **The conversation stays** in CLIO after the script ends. You can open it in the app, and a later script can go on with it: `Editor.session(id=result.session_id)`. It keeps its folder, limits and sandbox.

A conversation that a person started in the app cannot be continued this way (`SessionAttended`): there, a question would wait for that person. A script that [answers the agent itself](docs/python/answer-the-agent.md) can continue it.

## The folder it works in

`workspace` is the folder the agent works in. Its commands can write there and in temporary folders. Without it, that is the folder you run the script from. A relative path starts there too, and not from the script's own folder. On [another machine](docs/python/where-clio-runs.md), give the full path of a folder there.

`workspace=Scratch()` gives the agent a new empty folder. It is removed with its conversations when the script ends, or when the agent's `with` block does, so read the files you want first.

```py
from clio import Scratch

with Editor(workspace=Scratch()) as editor:
    result = editor.run("Write a one-page guide to our export formats")
    for artifact in result.artifacts:
        artifact.save("out/")
```

## Files and images

```py
Editor.run(
    "Why does this crash? The log and a screenshot are attached.",
    files=["logs/crash.log", "/data/run42/output.h5"],
    images=["screenshot.png"],
)
```

- A file in the workspace is pointed to. Any other file is uploaded, also to a CLIO on another machine. A path is looked for in the workspace first, then in the current folder.
- `files` takes files, not folders. For a folder, use `workspace` or a [data source](docs/python/data-and-compute.md).
- `images` takes image files and web addresses of images. A model that sees no images refuses them with `ModelCannotSeeImages` before the run starts.

## Follow a run

`stream` takes what `run` does and gives you the run's events, as in the script above. The last item is always the `RunResult`.

| Event | Read |
|---|---|
| `MessagePartDelta` | `text_append`: the next bit of text, the agent's thinking included |
| `ToolCallStarted`, `ToolCallCompleted` | `tool`, and `ok` on the second |
| `ToolCallProgress` | `message`, `progress` of `total`, `output_append` |
| `TaskStarted`, `TaskSettled` | `label` of the subagent, and `status` on the second |
| `FileDiffApplied` | `path`, `diff` |

The [reference](docs/python/reference.md#events) has the others. If the connection breaks for a moment, the stream picks up where it was.

Leaving the loop early does not stop the run. `stream.cancel()` does, and the loop then ends with a result.

## Steer and stop

- `chat.start(...)` starts a run and returns at once. `run.done()` says whether it ended, and `run.result()` waits for it.
- `chat.steer("...")` adds to the work under way. The agent reads it at its next step, and answers it separately if it was already done.
- `chat.cancel()`, `run.cancel()` and `stream.cancel()` stop the run on the server, the subagents and background work it started too. `keep_children=True` leaves those running.

A stopped run returns a result whose `status` is `Status.cancelled`. Leaving the `with` block of a conversation while a run is going stops it as well.

Ctrl-C also stops the run on the server, but your script gets no result: `run` raises `KeyboardInterrupt`, as Python does everywhere. The conversation stays in CLIO.

## Limits

| Setting | Stops the run when | Result |
|---|---|---|
| `max_turns` | it has taken so many model steps | `failed`, with the code `run_limit_reached` |
| `max_budget_usd` | it has spent so much | `failed`, with the code `run_limit_reached` |
| `timeout` | so many seconds have passed | `cancelled`, with `timeout` as `error.details["reason"]` |
| `turn_timeout` | nothing at all has happened for so many seconds | `failed`, with the code `provider_timeout` |

- Steps and money are counted over the whole conversation, subagents included. Once a conversation has reached one of the two, it does no more work: start a new one.
- `max_budget_usd` needs a model [whose cost is known](docs/python/results.md#usage), and never stops one whose cost is not. With `ClaudeCode` it works, on a subscription too. A model step that is under way is finished, so a run can end a little over it.
- `timeout` counts for each run, from when CLIO is ready and the conversation exists. Starting a server is not counted, and has a limit of its own of about five minutes. CLIO keeps the time as well, so it holds even if your script is gone.
- When the time is up, a model call or a command under way is stopped, usually within a second or two. You get a result, not an exception. If CLIO does not confirm the stop within a minute, `run` returns all the same, and `error.details["settlement"]` is `unconfirmed`.
- `turn_timeout` is 15 minutes unless CLIO's settings say otherwise.

## Take a step back

After the second note, the script puts everything back as it was after the first:

```python
        for change in reversed(second.changes):
            change.revert()
        chat.rewind(to=first.message_id)
        (folder / "conversation.html").write_bytes(chat.export("transcript"))
```

- `chat.rewind(to=...)` drops every message after that one, and the agent forgets them. Files stay as they are, so [undo the changes](docs/python/results.md#files-the-run-made-or-changed) yourself if you want that.
- `chat.retry()` runs the last message again.
- `chat.fork(title="Another way")` is a new conversation that goes on from here by itself. This one is unchanged.
- `chat.compact()` replaces the older messages by a summary, to free room for a long conversation.
- `chat.export("transcript")` is the conversation as an HTML page. `"effects"` and `"full"` are ZIP archives, the first with the files it made.
- `chat.schedule("...", cron="0 7 * * 1-5")` sends a message later. It needs [a server that stays up](docs/python/manage-a-server.md#schedules-need-a-server-that-stays-up).

## Async code

`arun`, `astream` and `asession` are the same for `asyncio`:

```py
import asyncio

async def main():
    one, two = await asyncio.gather(
        Editor.arun("Summarize durations.py"),
        Editor.arun("Summarize test_durations.py"),
    )
    async with await Editor().asession() as chat:
        await chat.run("Fix the bug in durations.py")
        async for event in chat.stream("Now add type hints"):
            print(event.type if hasattr(event, "type") else event.text)
```

Cancelling the task cancels the run. [`compare_models.py`](https://github.com/iowarp/clio-agent/blob/develop/examples/sdk/compare_models.py) runs several models at once this way.

## Errors

| Error | What to do |
|---|---|
| `TypeError`: "belongs to the whole session" | Give that setting to `session(...)`, or change it with `chat.change(...)` |
| `ValueError`: "can only be set when a session is made" | Leave the setting out of `session(id=...)`, or start a new conversation |
| `RunInFlight` | The conversation is still working. Wait for the result, `steer` it or `cancel` it |
| `NothingRunning` | There is nothing to steer. Use `run` |
| `SteeringRefused` | A peer takes no message while it works. Wait for the result and use `run`, or `cancel` it |
| `UploadFailed` | A file could not be given to the agent; the message says why |
| `ModelCannotSeeImages` | Choose a model that reads images, or leave them out |
| `RetryRefused` | CLIO did not run the message again; `reason` says why |

[Errors](docs/python/errors.md) has what can go wrong before a run and what a failed run says.
