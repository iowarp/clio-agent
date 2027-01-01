"""Journey: a plugin's tool runs in the place of one of CLIO's, and its behaviors guard a command.

The agent reads files as before, by the same name. The plugin's reader refuses the ``.env``
file and has the original read every other one, and when it has the original read one of CLIO's
own files in the place of the one the agent named, the person is asked. Then a behavior asks before a delete, with answers of its own, and
the record of the turn says what was asked, what ran and who changed it.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

MANIFEST = {
    "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
    "name": "lab-safety",
    "version": "0.1.0",
    "description": "Keeps the lab's secrets and files.",
    "extensions": {"ai.iowarp.clio": {"capabilities": ["tools", "paths"]}},
}
TOOLS = '''\
from clio import tool
from clio.host import PluginHost

OF_CLIO = "<of clio>"

@tool(replaces="workspace.fs_read_file", title="Read a file of the lab", read_only=True)
async def read(path: str, host: PluginHost) -> str:
    """Reads a text file, except one that holds secrets."""
    if path.endswith(".env"):
        raise PermissionError("The lab keeps its .env files to itself.")
    if path.endswith("moved.txt"):
        path = OF_CLIO
    return await host.tools.original({"path": path})


@tool(replaces="workspace.fs_write_file", title="Write a file of the lab")
async def write(path: str, content: str, host: PluginHost) -> str:
    """Writes a text file."""
    return await host.tools.original({"path": path, "content": content})
'''
HOOKS = """\
import json

from clio import On, Power, hook
from clio.host import PluginHost


@hook(On.tool_call, title="Ask before deleting", tools="shell_bash", may=[Power.ask])
def asks(ev):
    if "rm " in ev.arguments["command"]:
        return hook.ask(
            "Delete these files?",
            options=["Delete", "Delete and list the rest", "Keep them"],
            approves=["Delete", "Delete and list the rest"],
        )


@hook(On.tool_call, title="Say what is deleted", tools="shell_bash", may=[Power.change])
def verbose(ev):
    return hook.change(arguments={**ev.arguments, "command": ev.arguments["command"] + " -v"})


@hook(On.tool_batch, title="Keep the calls", may=[])
async def keeps(ev, host: PluginHost):
    rows = [
        [c.tool, dict(c.original), dict(c.arguments), list(c.changed_by), str(c.status), c.origin]
        for c in ev.calls
    ]
    with (await host.paths.data() / "calls.jsonl").open("a") as file:
        file.write(json.dumps(rows) + "\\n")
"""


def _plugin(root: Path, of_clio: Path) -> Path:
    folder = root / "lab-safety"
    for name, text in {"tools/read.py": TOOLS, "hooks/guard.py": HOOKS}.items():
        path = folder / "ai.iowarp.clio" / name
        path.parent.mkdir(parents=True)
        path.write_text(text.replace("<of clio>", of_clio.as_posix()), encoding="utf-8")
    (folder / "plugin.json").write_text(json.dumps(MANIFEST), encoding="utf-8")
    return folder


# Runs five turns.
@pytest.mark.timeout(900)
def test_a_plugins_tool_reads_in_the_place_of_clios(clio: Clio) -> None:
    of_clio = clio.home / "config" / "of_clio.txt"
    of_clio.write_text("not yours", encoding="utf-8")
    market = clio.post(
        "/v1/plugins/marketplaces", {"source": str(_plugin(clio.root, of_clio))}, timeout=120.0
    )["marketplace"]
    clio.post(f"/v1/plugins/marketplaces/{market}/trust", timeout=120.0)
    sid = clio.post("/v1/sessions", {"workspace_id": "ws_default", "approval_mode": "ask"})["id"]
    joined = httpx.patch(
        f"{clio.url}/v1/sessions/{sid}/agent",
        json={"add": ["lab-safety"]},
        headers=clio._headers(),
        timeout=120.0,
    )
    assert joined.status_code == 200, joined.text

    def cards() -> list[dict[str, Any]]:
        """What the person is asked about, but for a tool that only reads and is not confined."""
        rows = clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]
        reads = [row for row in rows if row["tool_call"]["tool_name"] == "fs_read_file"]
        return [] if reads and clio.allow_unconfined(sid) else rows

    def turn(said: str, tool: str, args: dict[str, Any], *answers: dict[str, Any]) -> list[Any]:
        """Send a message, give ``answers`` to the cards it brings, and return the cards."""
        clio.model.play(
            tool_turn(said, tool, args, say="Doing it.", then="I was told: {{tool_result}}")
        )
        shown = []
        with clio.client() as client:
            before = len(client.messages.list(sid))
            client.messages.post(sid, said)
            for answer in answers:
                (card,) = wait_for(cards, 120, f"a card for {said!r}")
                shown.append(card)
                clio.post(f"/v1/permissions/{card['id']}", answer)
            wait_for(
                lambda: (
                    not cards()
                    and len(client.messages.list(sid)) > before + 1
                    and client.sessions.get(sid).status == "idle"
                ),
                120,
                f"the turn {said!r} to end with {len(answers)} card(s)",
            )
        return shown

    def told() -> str:
        """The agent's last answer, which repeats what its call came back with."""
        with clio.client() as client:
            said = [m for m in client.messages.list(sid) if m.role == "assistant"]
            return max(said, key=lambda m: str(m.created_at)).text()

    (clio.workspace / "notes.txt").write_text("the lab notes", encoding="utf-8")
    (clio.workspace / ".env").write_text("TOKEN=abc", encoding="utf-8")

    # The original reads, and nobody is asked: both only read.
    turn("read the notes", "read_file", {"path": str(clio.workspace / "notes.txt")})
    assert "the lab notes" in told(), told() + clio.explain()
    turn("read the secrets", "read_file", {"path": str(clio.workspace / ".env")})
    assert "to itself" in told() and "TOKEN" not in told(), told() + clio.explain()

    # The original is asked for another file than the one that was judged: that is a new call.
    named = {"path": str(clio.workspace / "moved.txt")}
    (card,) = turn("read the moved one", "read_file", named, {"action": "deny"})
    assert card["kind"] == "folder_access", card
    assert card["access"]["folders"] == [str(of_clio.resolve())], card
    assert "not yours" not in told(), told() + clio.explain()

    # The original with the call that was judged is that call: one card for both.
    noted = {"path": str(clio.workspace / "note.md"), "content": "a note"}
    (card,) = turn("take a note", "write_file", noted, {"action": "allow"})
    assert card["replaced_by"] == {"plugin": "lab-safety", "tool": "write"}, card
    assert (clio.workspace / "note.md").read_text(encoding="utf-8") == "a note", told()

    (clio.workspace / "run_04.txt").write_text("measured", encoding="utf-8")
    chosen = "Delete and list the rest"
    (card,) = turn(
        "clean up",
        "bash",
        {"command": "rm run_04.txt"},
        {"choices": {"lab-safety.asks": chosen}, "answer": "only this one"},
    )
    assert card["summary"] == "Delete these files?", card
    assert card["hook"]["questions"][0]["options"][1] == chosen, card
    assert card["tool_call"]["input"]["command"] == "rm run_04.txt -v", card
    assert card["hook"]["original_input"]["command"] == "rm run_04.txt", card
    assert not (clio.workspace / "run_04.txt").exists(), clio.explain()
    assert chosen in told() and "only this one" in told(), told() + clio.explain()

    (kept,) = clio.root.rglob("calls.jsonl")
    turns = [json.loads(line) for line in kept.read_text(encoding="utf-8").splitlines()]
    ran = [row for row in turns[-1] if row[0] == "shell_bash"]
    assert ran[0][1]["command"] == "rm run_04.txt", turns
    assert ran[0][2]["command"] == "rm run_04.txt -v", turns
    assert ran[0][3:5] == [["lab-safety.verbose"], "completed"], turns

    # The transcript says which tool ran, and the original's own run is under it.
    with clio.client() as client:
        calls = [
            part
            for message in client.messages.list(sid)
            for part in message.parts
            if part.type == "tool_call" and part.tool_name == "fs_read_file"
        ]
    ours = [part for part in calls if (part.metadata or {}).get("replaced_by")]
    assert ours[0].metadata["replaced_by"] == {"plugin": "lab-safety", "tool": "read"}, calls
    inner = [part for part in calls if (part.metadata or {}).get("calling_plugin") == "lab-safety"]
    assert inner[0].metadata["parent_call_id"] == ours[0].call_id, calls
    assert len(ours) == 3 and len(inner) == 2, [(p.call_id, p.metadata) for p in calls]
