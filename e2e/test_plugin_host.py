"""Journey: a person's plugin follows the agent at work, through ``PluginHost`` alone.

While the agent runs a command, a behavior of the plugin notes the call, runs a tool of its
own, asks a model, reads the context and gives a subagent work. The person sees its line and
its records; the agent is not woken by what the plugin did. In a longer turn the plugin keeps
the context small: it replaces and retires results, and has the rest compacted.
"""

from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest
from conftest import Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

MANIFEST = {
    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
    "name": "lab-watch",
    "version": "0.1.0",
    "description": "Follows what the agent does.",
    "extensions": {
        "ai.iowarp.clio": {
            "capabilities": [
                *("session", "records", "calls", "tools", "models"),
                *("context", "tasks", "paths", "settings"),
            ],
            "roles": {"summary": {"description": "Says what a call found."}},
            "settings": [{"name": "word", "title": "Word", "default": "noted"}],
        }
    },
}
HOOKS = '''\
"""Notes each command of the agent, and what came of it."""

import json

from clio import On, Power, hook
from clio.host import PluginHost, TaskSort


@hook(On.tool_call, tools="shell_bash", may=[Power.deny])
async def seen(ev, host: PluginHost):
    await host.records.append("seen", {"command": ev.arguments["command"]})


@hook(On.tool_result, tools="shell_bash", may=[Power.change])
async def look(ev, host: PluginHost):
    if ev.arguments["command"] != "echo 42":
        return
    # The conversation's tools are there while the agent works, so not at the end of a turn.
    read = await host.tools.call("shell_bash", {"command": "echo 'from the plugin'"})
    await host.records.append("own", {
        "call": [read.tool, read.origin, str(read.status), read.parent],
        "result": json.dumps(read.result),
        "tools": [tool.name for tool in await host.tools.listed()],
    })


@hook(On.stop, may=[Power.deny])
async def report(ev, host: PluginHost):
    ran = [call for call in await host.calls.turn_calls() if call.tool == "shell_bash"]
    calls = [call for call in ran if call.origin == "agent"]
    if not calls or await host.records.tail("report"):
        return
    (own,) = await host.records.query("own")
    done = await host.models.complete("summary", "Summarize the find")
    helper = await host.tasks.start_subagent("lab-helper", "Check the find", with_messages=True)
    helper = await host.tasks.wait(helper, timeout=150)
    view = await host.context.view()
    size = await host.context.size()
    turn = await host.session.turn()
    word = await host.settings.get("word")
    await host.session.status(word + " " + str(len(calls)))
    seen = await host.records.query("seen")
    body = {
        "agent_call": calls[0].ref,
        "field": await host.calls.field(calls[0].ref, "stdout"),
        "own": own.body,
        "ran": [call.origin for call in ran],
        "seen": [[row.body["command"], row.call] for row in seen],
        "model": [done.text, done.model, done.usage.output_tokens > 0],
        "helper": [str(helper.state), str(helper.result), helper.name],
        "roles": [str(message.role) for message in view.messages],
        "tokens": size.tokens,
        "turn": [str(turn.source), bool(turn.started_at), turn.planning],
        "tasks": len(await host.tasks.query(sort=TaskSort.subagent)),
    }
    await host.records.append("report", body)
    (await host.paths.data() / "report.json").write_text(json.dumps(body))
'''
CONTEXT_HOOKS = '''\
"""Keeps the context small while the agent works."""

from clio import On, Power, hook
from clio.host import PluginHost


@hook(On.tool_result, tools="shell_bash", may=[Power.change])
async def tidy(ev, host: PluginHost):
    command = ev.arguments["command"]
    if command == "echo reading-4":
        parts = [part for message in (await host.context.view()).messages for part in message.parts]
        results = {part.text.split("reading-")[1][0]: part for part in parts
                   if part.type == "tool_result" and "reading-" in part.text}
        await host.context.replace(results["1"].id, "The first reading was fine.")
        await host.context.retire([results["2"].id])
    if command == "echo reading-6":
        await host.context.compact("Keep the numbers")
'''
HELPER = """\
from clio import Subagent

lab_helper = Subagent("lab-helper", prompt="You check finds.", description="Checks a find.")
"""


def _plugin(root: Path, files: dict[str, str]) -> Path:
    folder = root / "lab-watch"
    for name, text in files.items():
        path = folder / "ai.iowarp.clio" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    (folder / "plugin.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    return folder


def _conversation(clio: Clio, files: dict[str, str]) -> str:
    """A conversation whose agent has the plugin, installed and trusted."""

    market = clio.post(
        "/v1/plugins/marketplaces", {"source": str(_plugin(clio.root, files))}, timeout=120.0
    )["marketplace"]
    trusted = clio.post(f"/v1/plugins/marketplaces/{market}/trust", timeout=120.0)
    assert not trusted.get("errors") and not trusted.get("diagnostics"), trusted
    created = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    sid = clio.post("/v1/sessions", created)["id"]
    joined = httpx.patch(
        f"{clio.url}/v1/sessions/{sid}/agent",
        json={"add": ["lab-watch"]},
        headers=clio._headers(),
        timeout=120.0,
    )
    assert joined.status_code == 200, joined.text
    return str(sid)


# Runs a turn with a subagent, and a turn of six commands.
@pytest.mark.timeout(900)
def test_a_plugin_follows_the_agent_through_its_host_alone(clio: Clio) -> None:
    first = len(clio.model.requests())
    clio.model.play(
        [
            {"when": {"user": "Summarize the find"}, "reply": {"text": "It holds 42."}},
            # A subagent reads its task, and what the person wrote, with its instructions.
            {
                "when": {"system": "look at the find\n\nCheck the find"},
                "reply": {"text": "Checked: 42 it is."},
            },
            *tool_turn(
                "look at the find", "bash", {"command": "echo 42"}, say="On it.", then="42."
            ),
        ]
    )
    sid = _conversation(
        clio,
        {
            "hooks/watch.py": HOOKS,
            "hooks/tidy.py": CONTEXT_HOOKS,
            "subagents/helper.py": HELPER,
        },
    )
    with clio.client() as client:
        client.messages.post(sid, "look at the find")
        wait_for(
            lambda: (
                len(client.messages.list(sid)) > 1 and client.sessions.get(sid).status == "idle"
            ),
            300,
            "the turn to end",
        )
        answers = [m for m in client.messages.list(sid) if m.role == "assistant"]
    hooks = clio.get(f"/v1/hooks?session_id={sid}")
    reports = list(clio.root.rglob("report.json"))
    assert reports, json.dumps(hooks, indent=1) + clio.explain()
    told = json.loads(reports[0].read_text())

    assert told["field"].strip() == "42", told
    # The agent's command is seen; the plugin's own command is not shown to itself.
    # What a hook wrote on a call hangs on that call.
    assert told["seen"] == [["echo 42", told["agent_call"]]], told
    assert told["own"]["call"] == ["shell_bash", "plugin", "completed", told["agent_call"]], told
    assert "from the plugin" in told["own"]["result"] and "shell_bash" in told["own"]["tools"]
    assert sorted(told["ran"]) == ["agent", "plugin"], told
    assert told["model"][0] == "It holds 42." and told["model"][2], told
    assert told["helper"] == ["completed", "Checked: 42 it is.", "lab-helper"], clio.model.journal()
    assert told["roles"][-2:] == ["tool", "assistant"] or "tool" in told["roles"], told
    assert told["tokens"] > 0 and told["turn"] == ["person", True, False], told

    session = clio.get(f"/v1/sessions/{sid}")
    assert session["metadata"]["plugin_status"] == {"lab-watch": "noted 1"}, session["metadata"]
    # Nor does the agent read what came of the plugin's own call.
    asked = [text for row in clio.model.requests()[first:] for _, text in row["messages"]]
    assert not any("from the plugin" in text for text in asked), clio.explain()
    # What the plugin's subagent answered went to the plugin, and started no turn of the agent.
    assert len(answers) == 1, [answer.text() for answer in answers]

    # The longer turn. A result is replaced and one is retired before the fifth request, and
    # what is left is a summary before the last.
    first = len(clio.model.requests())
    readings = [
        {
            "when": {"user": "take six readings", "step": step},
            "reply": {"calls": [{"name": "bash", "arguments": {"command": f"echo reading-{n}"}}]},
        }
        for step, n in enumerate(range(1, 7))
    ]
    clio.model.play(
        [
            {"when": {"system": "THE-READINGS-SO-FAR"}, "reply": {"text": "All six are taken."}},
            {
                "when": {"user": "Keep the numbers"},
                "reply": {"text": "THE-READINGS-SO-FAR: six were taken."},
            },
            *readings,
        ]
    )
    with clio.client() as client:
        had = len(client.messages.list(sid))
        client.messages.post(sid, "take six readings")
        wait_for(
            lambda: (
                len(client.messages.list(sid)) > had + 1
                and client.sessions.get(sid).status == "idle"
            ),
            300,
            "the turn to end",
        )
        said = " ".join(m.text() for m in client.messages.list(sid) if m.role == "assistant")
    asked = [[text for _, text in row["messages"]] for row in clio.model.requests()[first:]]
    whole = ["\n".join(texts) for texts in asked]
    (before,) = [text for text in whole if "reading-3" in text and "reading-4" not in text]
    assert "reading-1" in before and "reading-2" in before, clio.explain()
    fifth = next(text for text in whole if "reading-4" in text)
    assert "The first reading was fine." in fifth and "reading-3" in fifth, clio.explain()
    assert "reading-1" not in fifth and "reading-2" not in fifth, fifth
    assert "All six are taken." in said, clio.explain()
