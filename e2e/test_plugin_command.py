"""Journey: a command of a plugin runs its function, before and after the model is asked.

The person accepts a plugin file that brings a command and types it. Without what it needs, the
command tells them so, and the model is not asked; with it, the command starts a turn.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
from conftest import REPO, Clio, part_text, wait_for, walk_parts

pytestmark = pytest.mark.e2e

#: One of the plugins the builder shows the model how to write.
LAB_CHECKS = REPO / "src/clio_agent/plugins/builtin/builder/skills/capture/examples/lab-checks"


@pytest.mark.timeout(900)
def test_a_command_of_a_plugin_starts_the_work_or_says_what_it_lacks(
    clio: Clio, my_plugins: Path
) -> None:
    folder = my_plugins / "lab-checks"
    shutil.copytree(LAB_CHECKS, folder, ignore=shutil.ignore_patterns("__pycache__"))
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
    asked = len(clio.model.requests())
    assert typed("") == {"type": "system_message", "text": says}
    assert len(clio.model.requests()) == asked, "a note is for the person"
    assert typed("run42.h5")["type"] == "turn"
    with clio.client() as client:

        def answered() -> bool:
            texts = [part_text(p) for p in walk_parts(client.messages.list(sid))]
            return "It has 1800 frames." in texts and "/check-run run42.h5" in texts

        wait_for(answered, 300, "the turn the command started")
    read = json.dumps(clio.model.requests()[-1]["messages"])
    assert "check run42.h5. Expect 1800 frames." in read, clio.explain()
    assert "Say which run" not in read, "the model read a note"
