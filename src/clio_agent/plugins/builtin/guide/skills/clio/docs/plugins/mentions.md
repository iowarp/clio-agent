---
title: "Add to what @ can name"
description: "Type @ in the message box to point the agent at one of your samples, a flow, or a place inside a file. How a plugin adds a group to that menu."
source: https://clio.iowarp.ai/docs/plugins/mentions/
---

# Add to what @ can name

Type @ in the message box to point the agent at one of your samples, a flow, or a place inside a file. How a plugin adds a group to that menu.

Type `@` in the message box and CLIO lists what you can point the agent at: a file, a conversation, an agent. A plugin adds to that list. CLIO's own flows and the places inside an HDF5 file, such as `@run.h5::/entry/data`, come from plugins too.

This plugin keeps a log of samples and adds a group **Samples**:

```python title="sample_log.py"
class SampleLog(Plugin):
    """Keeps the lab's samples, and names one in a message with @."""

    tools = [log_sample]
    mentions = [Mention("sample", title="Samples", find=find_samples, describe=describe_sample)]
    data = [find_samples, describe_sample]
    capabilities = [Capability.records]
```

Its card says so before you accept it:

```text title="The card of sample_log.py"
Sample Log
  Runs without asking Log a sample (log_sample)
  Keeps records of its own
  Adds to what @ can name: Samples (sample)
  Adds a tool: Log a sample (log_sample)
  Goes online nowhere
  What the author says it does:
    Keeps the lab's samples, and names one in a message with @.
```

## List what fits

`find` gets what you typed after `@`, and gives what fits, best first:

```python title="sample_log.py"
@view_data("find-samples")
async def find_samples(request: dict, host: PluginHost) -> list[dict]:
    """The samples whose name has the typed text in it."""
    page = await host.records.query("sample", scope=RecordScope.workspace)
    typed = request["text"].lower()
    return [
        {"id": record.id, "title": record.body["name"], "detail": record.body["about"]}
        for record in page.records
        if typed in record.body["name"].lower()
    ]
```

Only `id` is needed. `title` is the name in the menu, and `detail` tells it from the others.

It runs each time you pause while typing, so it should look in an index and not read the data. After 10 seconds CLIO stops it. When it fails, the menu shows its message in place of the group.

## Say what it is

`describe` gets the `id` you picked. Its `text` is what the agent reads with your message:

```python title="sample_log.py"
@view_data("describe-sample")
async def describe_sample(request: dict, host: PluginHost) -> dict:
    """What the agent reads about the picked sample."""
    record = await host.records.get(request["id"])
    name, about = record.body["name"], record.body["about"]
    return {"title": name, "text": f"The sample {name}: {about}"}
```

Say what the thing is and how to use it, not all it holds: CLIO keeps the first 4,000 characters. To give the agent a file of the workspace with it, add its path as `"file"`.

CLIO asks once, when you send the message, and keeps the answer with it. So the message means the same later, also when the sample or the plugin is gone.

## Places inside a file

With `files`, a mention is about places inside those files. This one names a heading of a Markdown file, as in `@report.md::/Methods`:

```py
from clio import Mention, PluginHost, view_data

@view_data("find-headings")
async def find_headings(request: dict, host: PluginHost) -> list[dict]:
    """The headings of the file that have the typed text in them."""
    lines = (await host.file.read()).decode().splitlines()
    typed = request["text"].strip("/").lower()
    headings = [line.strip("# ") for line in lines if line.startswith("#")]
    return [{"id": f"/{name}"} for name in headings if typed in name.lower()]

@view_data("describe-heading")
async def describe_heading(request: dict, host: PluginHost) -> dict:
    """Which section is meant."""
    return {"text": f"The person means the section under the heading {request['id'][1:]!r}."}

headings = Mention(
    "heading", title="Headings", files=["*.md"], find=find_headings, describe=describe_heading
)
```

`host.file` is the file you named. The text and the ids start with `/`. A format with levels has one between them: `/raw/te` asks for what is in `/raw` and has `te` in its name, and `"inside": True` lets you press Tab on a row to look further in.

## What it may do

Both functions are [data functions](docs/plugins/tabs.md): they read, and change nothing. They never ask you anything either. A host the plugin does not list in `network` is refused.

A group is there in the conversations that have the plugin. Places in a file are there wherever the plugin applies, as its viewers are.
