---
title: "Check and test a plugin"
description: "Read what clio-agent plugin check says, test a plugin's functions without a server, and try the plugin in a conversation."
source: https://clio.iowarp.ai/docs/plugins/check-and-test/
---

# Check and test a plugin

Read what clio-agent plugin check says, test a plugin's functions without a server, and try the plugin in a conversation.

There are three steps: read the check, test the code, try it in a conversation. The first two need no running CLIO.

## Check

```console
$ clio-agent plugin check lab_safety.py
```

It takes a plugin file, a folder or a package, and runs nothing of the plugin. It prints the [card](docs/plugins/ask-clio.md#read-the-card), then the mistakes. For a file with a misspelled list, the end is this:

```text
FAIL plugin lab-safety@0.0.0
     error: `tolls` is not something a plugin can have. [plugin_attribute_unknown]
       lab_safety.py:13: Did you mean `tools`?
     error: `list_runs` has @tool, and `LabSafety` does not list it. [plugin_part_not_listed]
       lab_safety.py:5: Add it: tools = [list_runs].
0/1 passed -- check failed
```

Each finding has three parts: what is wrong and its code, then the file and line, then what to write. Two findings can have one cause, as here: correct the first and check again.

- An **error** keeps the plugin from being used. The command then exits with 1, which suits a CI job.
- A **warning** does not, but the plugin may not do what you expect.

The [reference](docs/plugins/reference.md#findings) lists every code. These are the ones people meet first:

| Code | Usual cause |
|---|---|
| `plugin_part_not_listed` | You wrote a function with `@tool` or `@hook` and did not add it to the class |
| `plugin_not_readable` | A list is built by a loop or a helper function. Write its entries out |
| `capability_not_listed` | The code uses `host.records` or another part, and `capabilities` does not list it |
| `page_script_inline` | The page has code between `<script>` tags, or an `onclick`. Put it in a file |
| `page_file_missing` | The page loads a file that is not in its folder |

The check reads your functions but does not run them. A mistake inside one shows when it is called.

## Test

`clio.testing` runs a plugin's code with CLIO's own rules and no server. This is a whole test file, beside the two plugins it tests:

```python title="test_plugins.py"
import asyncio
import runpy

from ask_first import confirm_delete

from clio import Capability
from clio.hooks.actions import Ask
from clio.hooks.events import ToolCallEvent
from clio.testing import FakeHost, run_hook

def test_it_asks_before_a_delete():
    event = ToolCallEvent(tool_name="shell_bash", tool_input={"command": "rm -r run_04"})
    _after, actions = asyncio.run(run_hook(confirm_delete, event))
    assert isinstance(actions[0], Ask)

def test_it_lets_the_rest_go_on():
    event = ToolCallEvent(tool_name="shell_bash", tool_input={"command": "ls"})
    assert asyncio.run(run_hook(confirm_delete, event)) == (event, ())

def test_a_note_is_kept_and_shown():
    plugin = runpy.run_path("notes-tab/plugin.py")
    host = FakeHost(plugin="notes-tab", capabilities=[Capability.records])

    async def take_one():
        await plugin["take_note"]("The pump is loud", host)
        return await plugin["notes"]({}, host)

    assert asyncio.run(take_one()) == ["The pump is loud"]
```

Run it with `pytest`, in an environment that has the `clio-agent` package.

`run_hook(behavior, event)` gives the event as it is afterwards, with a change already made, and the actions that count. It raises `HookDidNotCount` where CLIO would ignore what the behavior did, for example because `may` does not list the power.

`FakeHost` is a `PluginHost` in memory. Give it what the conversation should hold:

| Argument | What it stands for |
|---|---|
| `capabilities=[...]` | What the class lists. Using another part fails, as it does in CLIO |
| `questions=["Yes"]` | The person's answers, in order. With none left, nobody is there |
| `models={"summary": "Two issues."}` | What each role answers |
| `settings={"frames": 1800}` | The value of each setting |
| `tools={"fs_read_file": function}` | The tools the plugin may call |
| `web={"api.example.org": function}` | What each host answers. Any other host is refused |
| `file={"run.csv": b"..."}` | The file a viewer has open |

A program your code starts with `host.processes` really runs, in the test's folder and without a sandbox.

## Try it from a script

List the class in the `plugins` of an agent. Nothing is installed, and an edit is in the next run:

```py title="report.py"
from read_only_folder import ReadOnlyFolder

from clio.marketplace.default import StandardAgent

class Reporter(StandardAgent):
    """Writes up instrument runs."""

    plugins = [ReadOnlyFolder]

if __name__ == "__main__":
    print(Reporter.run("Write up the newest run."))
```

- CLIO reads the plugin's file as it does in **My plugins**, and runs its code in a process of its own with the same limits. What works here works once it is installed.
- A class with the id of an installed plugin takes its place in that run. You can try a changed copy of a plugin this way.
- The run accepts the plugin by itself and lists that in `result.unattended_answers`. With `unattended_trust=UnattendedTrust.refuse` it does not start.
- `Secret.env("DOCS_TOKEN")` of an MCP server reads the script's environment.
- A plugin with a flow, or with a secret a person gives in CLIO, has to be installed.

A class written in the script's own file is for first attempts. The script runs its tools and behaviors itself, so they can use its objects, and they have no `PluginHost`. Commands, tabs and viewers need the class in a file of its own.

## Try it in a conversation

1. Save the plugin in **My plugins** or in the project's folder, and accept its card.
2. Ask for something it does, in the words you would use. If the agent does not use your tool or your skill, its description is the place to look: that is all the agent has read.
3. Look at the tab or the viewer in a narrow pane, in the light and the dark theme, with nothing to show, and with a file or a value that is wrong.
4. Change the file and answer the card. The next message uses the new version.

To see what your behaviors would do before you let them act, start CLIO with `CLIO_HOOKS=watch` in its environment. They run, nothing they return is applied, and the conversation's trace records what they would have done.
