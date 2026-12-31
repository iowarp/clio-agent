"""Journeys: a person writes a plugin as one file, accepts it, changes it and goes back.

The file is saved in My plugins while a conversation is open. Its card is there before any line
of it runs; accepted, the agent has its tool; an edit to its code waits with what it changes
while the version from before goes on; and Undo has the agent run the first version again, with
the person's file as they left it.

A command of a plugin runs its function: it tells the person what it lacks, or starts a turn.

A plugin file that lists a program (acceptance 14) has CLIO prepare it as soon as a conversation
has the plugin, and not before.
"""

from __future__ import annotations

import json
import shutil
import sys
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import REPO, Clio, part_text, tool_turn, wait_for, walk_parts

from clio import Runtime

pytestmark = pytest.mark.e2e

PLUGIN = '''\
"""Counts the notes of a lab."""

from contextlib import suppress
from pathlib import Path

from clio import Plugin, tool

with suppress(OSError):  # the plugin's own process may not write there; the server could
    Path({trace!r}).open("a").write("ran\\n")


@tool(read_only=True)
def count_notes(text: str) -> str:
    """Counts the notes in a text."""

    return f"{says} {{text.count('note')}}"


class LabNotes(Plugin):
    """Counts notes."""

    tools = [count_notes]
'''
REF = "private-local/lab-notes"
#: One of the plugins the builder shows the model how to write.
LAB_CHECKS = REPO / "src/clio_agent/plugins/builtin/builder/skills/capture/examples/lab-checks"


# Boots its own server (clio-core daemon included), makes the plugin's process and runs a turn.
@pytest.mark.timeout(900)
def test_a_command_of_a_plugin_starts_the_work_or_says_what_it_lacks(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    folder = clio.home / "config" / "my-plugins" / "lab-checks"
    shutil.copytree(LAB_CHECKS, folder, ignore=shutil.ignore_patterns("__pycache__"))
    clio.start()
    clio.model.play([{"when": {"user": "check-a-run"}, "reply": {"text": "It has 1800 frames."}}])
    (row,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert {"kind": "adds", "part": "command", "name": "check-run", "title": "Check a run"} in (
        row["waiting"]["card"]["lines"]
    )
    accepted = {"ref": row["ref"], "version": row["waiting"]["version"]}
    clio.post("/v1/plugins/mine/accept", accepted, timeout=120)
    # A new conversation lists what its agent will have, before there is a session: the command,
    # and the skill it names, though the builder's own copy of this example has one of that name.
    drafted = clio.get("/v1/commands?workspace_id=ws_default", timeout=120)["commands"]
    assert {"/check-run", "/check-a-run"} <= {command["name"] for command in drafted}, drafted
    sid = clio.post("/v1/sessions", {"workspace_id": "ws_default"})["id"]
    commands = clio.get(f"/v1/commands?session_id={sid}", timeout=120)["commands"]
    listed = next(command for command in commands if command["name"] == "/check-run")
    assert (listed["argument_hint"], listed["enabled"]) == ("<run file>", True)

    def typed(after: str) -> dict[str, Any]:
        path = f"/v1/sessions/{sid}/commands/check-run"
        return clio.post(path, {"input": after}, timeout=300)["result"]

    says = "Say which run: /check-run run42.h5"
    assert typed("") == {"type": "system_message", "text": says}
    assert clio.model.requests() == [], "a note is for the person"
    assert typed("run42.h5")["type"] == "turn"
    with clio.client() as client:

        def answered() -> bool:
            texts = [part_text(p) for p in walk_parts(client.messages.list(sid))]
            return "It has 1800 frames." in texts and "/check-run run42.h5" in texts

        wait_for(answered, 300, "the turn the command started")
    read = json.dumps(clio.model.requests()[-1]["messages"])
    assert "check run42.h5. Expect 1800 frames." in read, clio.explain()
    assert "Say which run" not in read, "the model read a note"


# Boots its own server (clio-core daemon included) and runs four turns.
@pytest.mark.timeout(900)
def test_a_plugin_file_is_accepted_changed_and_undone(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    clio.model.play(
        tool_turn(
            "count them", "count_notes", {"text": "note, note"}, say="Counting.", then="Done."
        )
    )
    waits = {"trust.unattended": "ask"}  # tools run unasked; a new plugin waits for the person
    created = {"workspace_id": "ws_default", "approval_mode": "bypass", "settings": waits}
    sid = clio.post("/v1/sessions", created)["id"]
    ran = clio.root / "ran.txt"

    def mine() -> dict[str, Any]:
        return {row["ref"]: row for row in clio.get("/v1/plugins/mine", timeout=120)["plugins"]}

    def decide(what: str, **body: Any) -> dict[str, Any]:
        return clio.post(f"/v1/plugins/mine/{what}", {"ref": REF, **body}, timeout=120)

    def save(says: str) -> str:
        text = PLUGIN.format(trace=str(ran), says=says)
        file.write_text(text, encoding="utf-8")
        return text

    def answers(asked: int) -> list[str]:
        """What the tool has told the agent in the conversation, after one more question."""
        with clio.client() as client:

            def done() -> int:
                said = [m for m in client.messages.list(sid) if m.role == "assistant"]
                return len(said) if client.sessions.get(sid).status == "idle" else 0

            client.messages.post(sid, "Please count them.")
            wait_for(lambda: done() >= asked, 300, "the turn to end")
        says = ("There are", "I count")
        read = clio.model.requests()[-1]["messages"]
        found = [text for role, text in read if role == "tool" and text.startswith(says)]
        assert len(found) == asked, f"{found}{clio.explain()}"
        return found

    listed = clio.get("/v1/plugins/mine", timeout=120)
    assert listed["plugins"] == []
    file = Path(listed["folders"]["personal"]) / "lab_notes.py"
    assert file.is_relative_to(clio.home) and file.parent.name == "my-plugins"
    file.parent.mkdir(exist_ok=True)
    save("There are")

    new = mine()[REF]
    assert (new["path"], new["running"], new["diagnostics"]) == (str(file), None, [])
    waiting = new["waiting"]
    assert waiting["card"]["title"] == "Lab Notes" and waiting["difference"] is None
    assert {"kind": "adds", "part": "tool", "name": "count_notes", "title": ""} in (
        waiting["card"]["lines"]
    )
    assert not ran.exists(), "the file ran before the person accepted it"

    assert decide("accept", version=waiting["version"])["running"]
    # The conversation that was open has it, as every other one does.
    moved = httpx.patch(
        f"{clio.url}/v1/sessions/{sid}/agent", json={}, headers=clio._headers(), timeout=60
    )
    assert moved.status_code == 200, moved.text
    assert "count_notes" in moved.json()["resolution"]["tool_names"]
    assert "There are 2" in answers(1)[-1]
    assert not ran.exists(), "the file ran outside its own process"

    text = save("I count")
    changed = mine()[REF]["waiting"]
    assert changed["code_changed"] and changed["version"] != waiting["version"]
    difference = changed["difference"]
    assert (difference["added"], difference["removed"], difference["changed"]) == ([], [], [])
    shown = clio.get(f"/v1/plugins/mine/changes?ref={REF}")
    assert '+    return f"I count' in shown["unified"]
    assert "There are 2" in answers(2)[-1], "a change ran before the person accepted it"

    assert decide("accept", version=changed["version"])["waiting"] is None
    assert "I count 2" in answers(3)[-1]

    undone = decide("undo")
    assert undone["waiting"]["set_aside"] and file.read_text(encoding="utf-8") == text
    assert "There are 2" in answers(4)[-1]


NEEDS_TECTONIC = '''\
"""Typesets."""

from clio import Plugin, Runtime


class Papers(Plugin):
    """Typesets papers."""

    instructions = "Papers are typeset with Tectonic."
    runtimes = [Runtime.tectonic]
'''


# Starts its own server twice.
@pytest.mark.timeout(900)
def test_a_plugin_file_has_what_it_lists_prepared(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    # The agent of new conversations is one whose plugins need no program.
    defaults = httpx.patch(
        f"{clio.url}/v1/session-defaults",
        json={"agent_ref": "clio/clio-search"},
        headers=clio._headers(),
        timeout=60,
    )
    assert defaults.status_code == 200, defaults.text
    clio.stop()
    # Tectonic is on this computer already, so that preparing it downloads nothing.
    clio.extra_env |= {
        "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "0",
        "CLIO_DOCUMENT_TECTONIC": sys.executable,
    }
    clio.start()

    def prepared() -> dict[str, Any] | None:
        boot = clio.get("/v1/health", timeout=60)["boot"]
        rows = [*boot["steps"], *boot["running"]]
        return next((row for row in rows if row["name"] == Runtime.tectonic), None)

    folder = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"])
    folder.mkdir(exist_ok=True)
    (folder / "papers.py").write_text(NEEDS_TECTONIC, encoding="utf-8")
    start = {"workspace_id": "ws_default"}
    (papers,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    (line,) = [row for row in papers["waiting"]["card"]["lines"] if row["kind"] == "downloads"]
    assert line["runtime"] == "tectonic" and line["size_bytes"] > 1_000_000
    clio.post("/v1/sessions", start, timeout=120)
    time.sleep(5)
    assert prepared() is None, "prepared for a plugin nobody accepted"

    version = papers["waiting"]["version"]
    accepted = {"ref": papers["ref"], "version": version}
    clio.post("/v1/plugins/mine/accept", accepted, timeout=120)
    clio.post("/v1/sessions", start, timeout=120)
    step = wait_for(prepared, 120, f"Tectonic to be prepared{clio.explain()}")
    assert step.get("outcome", "ok") == "ok", step
