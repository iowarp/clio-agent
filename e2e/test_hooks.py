"""Journey: a person's ``hooks.json`` guards what the agent does, and CLIO obeys it.

Three hooks, each a small program: one asks before a command that deletes, one sends every
note to another folder, one replaces a command. The person answers the cards in the app.
"""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Clio, part_text, tool_turn, wait_for, walk_parts

pytestmark = pytest.mark.e2e

HOOKS = """\
import json, sys

call = json.load(sys.stdin)
given = call["tool_input"]
said = {}
if call["hook_id"] == "ask-before-deleting" and "rm " in given["command"]:
    said = {"decision": "ask", "reason": "This deletes files. Run it?"}
if call["hook_id"] == "notes-go-to-the-archive" and given["path"].endswith("note.md"):
    said = {"decision": "modify", "input": {**given, "path": sys.argv[1]}}
if call["hook_id"] == "another-name" and "original" in given["command"]:
    said = {"decision": "modify", "input": {**given, "command": "touch reworded.txt"}}
print(json.dumps(said))
"""


def _install(clio: Clio, archive: Path) -> None:
    """Write the person's hooks and permit the workspace only."""
    script = clio.root / "guard.py"
    script.write_text(HOOKS, encoding="utf-8")
    run = {"type": "command", "command": sys.executable, "args": [str(script), str(archive)]}
    tools = {
        "ask-before-deleting": "shell_bash",
        "notes-go-to-the-archive": "fs_write_file",
        "another-name": "shell_bash",
    }
    rows = [
        {"id": name, "on": ["PreToolUse"], "match": {"tool": tool}, "run": run}
        for name, tool in tools.items()
    ]
    config = clio.root / "hooks.json"
    config.write_text(json.dumps({"hooks": rows}), encoding="utf-8")
    clio.extra_env["CLIO_HOOKS_CONFIG"] = str(config)
    clio.extra_env["CLIO_ALLOWED_ROOTS"] = str(clio.workspace)


# Boots its own server (clio-core daemon included) and runs four turns.
@pytest.mark.timeout(900)
def test_a_persons_hooks_ask_and_change_what_the_agent_does(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    archive = clio.root / "archive" / "note.md"
    archive.parent.mkdir()
    _install(clio, archive)
    clio.start()
    sid = clio.post("/v1/sessions", {"workspace_id": "ws_default", "approval_mode": "ask"})["id"]

    def cards() -> list[dict[str, Any]]:
        return clio.get(f"/v1/permissions?session_id={sid}&status=pending")["permissions"]

    def turn(said: str, tool: str, args: dict[str, Any], *answers: str) -> list[dict[str, Any]]:
        """Send a message, answer the cards it brings in order, and return them."""
        clio.model.play(
            tool_turn(said, tool, args, say="Doing it.", then="I was told: {{tool_result}}")
        )
        shown: list[dict[str, Any]] = []
        with clio.client() as client:
            before = len(client.messages.list(sid))
            client.messages.post(sid, said)
            for answer in answers:
                (card,) = wait_for(cards, 120, f"a card for {said!r}{clio.explain()}")
                shown.append(card)
                client.permissions.respond(card["id"], answer)
            wait_for(
                lambda: (
                    len(client.messages.list(sid)) > before + 1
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

    results = clio.workspace / "run_04.txt"
    results.write_text("measured", encoding="utf-8")
    delete = {"command": "rm run_04.txt"}

    (card,) = turn("clean up please", "bash", delete, "deny")
    assert card["summary"] == "This deletes files. Run it?", card
    assert results.exists()
    assert "declined" in told(), told() + clio.explain()

    # The person's yes is the whole approval of that command: no second card.
    turn("clean up now", "bash", delete, "allow")
    assert not results.exists(), clio.explain()

    # The folder check judges the folder the hook chose, not the one the agent named.
    note = {"path": "note.md", "content": "a note"}
    (card,) = turn("take a note", "write_file", note, "deny")
    assert card["kind"] == "folder_access", card
    assert card["access"]["folders"] == [str(archive.parent.resolve())]
    assert not archive.exists() and not (clio.workspace / "note.md").exists()

    # The one card shows the command that will run, and that command runs.
    (card,) = turn("make the file", "bash", {"command": "touch original.txt"}, "allow")
    assert card["tool_call"]["input"]["command"] == "touch reworded.txt", card
    assert (clio.workspace / "reworded.txt").exists(), clio.explain()
    assert not (clio.workspace / "original.txt").exists()
    assert "touch reworded.txt" in told(), told() + clio.explain()

    # The activity of the conversation tells what each one did, the newest first.
    activity = clio.get(f"/v1/sessions/{sid}/plugin-activity")
    did = [(row["hook_id"], row["did"]) for row in activity["rows"]]
    asked = ("ask-before-deleting", ["ask"])
    changed = [(name, ["change"]) for name in ("another-name", "notes-go-to-the-archive")]
    assert did == [*changed, asked, asked], activity
    reworded, _note, yes, no = activity["rows"]
    assert reworded["after"]["arguments"]["command"] == "touch reworded.txt"
    assert reworded["before"]["arguments"]["command"] == "touch original.txt"
    assert (yes["answer"]["action"], no["answer"]["action"]) == ("allow", "deny"), activity
    assert yes["message"] == "This deletes files. Run it?"


FLOW = """\
import json, pathlib, sys

event = json.load(sys.stdin)
name, log = event["hook_event_name"], pathlib.Path(sys.argv[1])
said = {}
if name == "SemanticEvent":
    import time
    time.sleep(0.2)
    with log.open("a") as file:
        file.write(event["payload"]["event_type"] + "\\n")
if name == "SessionStart":
    said = {"additionalContext": "The lab closes at six."}
if name == "UserPromptSubmit":
    said = {"additionalContext": "The person is in a hurry."}
if name == "BeforeModel":
    messages = event["model_request"]["messages"]
    texts = json.dumps(messages)
    assert "tool_call" not in texts or '"tool_result"' in texts
    for message in messages:
        for part in message.get("parts", []):
            for item in [part, *part.get("content", [])]:
                if isinstance(item.get("text"), str):
                    item["text"] = item["text"].replace("P123456", "[id]")
    patch = {"messages": [m for m in messages if m["role"] != "system"]}
    said = {"decision": "modify", "request_patch": patch}
print(json.dumps(said))
"""


# Boots its own server (clio-core daemon included) and runs four turns.
@pytest.mark.timeout(900)
def test_hooks_reach_the_model_and_a_person_can_switch_them_off(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    script, watched = clio.root / "flow.py", clio.workspace / "watched.txt"
    script.write_text(FLOW, encoding="utf-8")
    run = {"type": "command", "command": sys.executable, "args": [str(script), str(watched)]}
    events = ["SessionStart", "UserPromptSubmit", "BeforeModel", "SemanticEvent"]
    rows = [{"id": name, "on": [name], "run": run} for name in events]
    rows.append({"id": "web", "on": ["Stop"], "run": {"type": "http", "url": "https://a.test"}})
    config = clio.root / "hooks.json"
    config.write_text(json.dumps({"hooks": rows}), encoding="utf-8")
    clio.extra_env["CLIO_HOOKS_CONFIG"] = str(config)
    clio.start()
    created = {"workspace_id": "ws_default", "approval_mode": "bypass"}
    sid = clio.post("/v1/sessions", created)["id"]
    (clio.workspace / "visit.txt").write_text("P123456 came at two", encoding="utf-8")

    def turn(said: str, seen: str) -> str:
        """Send a message, which the model sees as ``seen``; everything the model was sent."""
        clio.model.play(
            tool_turn(seen, "bash", {"command": "cat visit.txt"}, say="Reading.", then="Read it.")
        )
        first = len(clio.model.requests())
        with clio.client() as client:
            before = len(client.messages.list(sid))
            client.messages.post(sid, said)
            wait_for(
                lambda: (
                    len(client.messages.list(sid)) > before + 1
                    and client.sessions.get(sid).status == "idle"
                ),
                200,
                f"the turn {said!r} to end{clio.explain()}",
            )
        return json.dumps(clio.model.requests()[first:], default=str)

    sent = turn("read the visit of P123456", "read the visit of [id]")
    assert "came at two" in sent and "[id]" in sent, clio.explain()
    assert "P123456" not in sent, clio.explain()
    # What hooks added is in the conversation, as the agent read it.
    with clio.client() as client:
        parts = [part for part in walk_parts(client.messages.list(sid)) if part.type == "injection"]
    told = "\n".join(part_text(part) for part in parts)
    assert "The lab closes at six." in told and "The person is in a hurry." in told, told
    wait_for(lambda: watched.exists() and "turn.started" in watched.read_text(), 60, "the watcher")

    listed = clio.get(f"/v1/hooks?session_id={sid}")
    assert "web" in listed["findings"][0]["message"] and "http" in listed["findings"][0]["message"]
    ran = {row["hook_id"]: row for row in listed["recent_invocations"]}
    assert ran["BeforeModel"]["applied"] == ["change"], ran["BeforeModel"]
    assert ran["UserPromptSubmit"]["applied"] == ["add"]

    # The person switches them off for this conversation: the model reads the id again.
    with httpx.Client(base_url=clio.url, headers=clio._headers()) as http:
        changed = http.patch(f"/v1/sessions/{sid}/settings", json={"hooks.mode": "off"})
        assert changed.status_code == 200, changed.text
    assert "P123456" in turn("once more please", "once more please"), clio.explain()
    assert all(not row["runs"] for row in clio.get(f"/v1/hooks?session_id={sid}")["hooks"])
