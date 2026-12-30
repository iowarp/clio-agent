"""Tests of two plugins with no server. Put it beside them, and run ``pytest``.

``ask_first.py`` and ``notes-tab/`` are among the examples of CLIO's builder:
``src/clio_agent/plugins/builtin/builder/skills/capture/examples/``.
"""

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
