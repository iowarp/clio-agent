"""Journey: a person asks for a tab, and CLIO makes it from the builder's own references.

The model loads the skill, writes the notes tab, and gets a mistake back with its line. The
corrected plugin is saved and shown on its card, and once the person accepts it the tab is
there: its page is served, and its data function answers with the note the agent kept. The
page's button keeps a note too, and the agent reads what the tab shows with the next message.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import Clio, tool_turn, wait_for
from test_plugin_in_conversation import Talk

from clio_agent.plugins.examples import Example, example_files

pytestmark = pytest.mark.e2e

ASKED = "somewhere to keep notes"
GUIDES = [
    "references/plugin-file.md",
    "references/view.md",
    "examples/notes-tab/plugin.py",
    "examples/notes-tab/views/notes.html",
    "examples/notes-tab/views/notes.js",
]


def _rules() -> list[dict[str, Any]]:
    """What the model does: read how, write it with two mistakes, correct them, answer."""

    right = example_files(Example.tab)
    wrong = {
        **right,
        "plugin.py": right["plugin.py"].replace("    capabilities = [Capability.records]\n", ""),
        "views/notes.html": right["views/notes.html"].replace(
            '<ul id="notes">', '<ul id="notes" onclick="pick()">'
        ),
    }

    def makes(files: dict[str, str]) -> list[dict[str, Any]]:
        return [{"name": "make_plugin", "arguments": {"name": "notes-tab", "files": files}}]

    def then(tools: int, reply: dict[str, Any]) -> dict[str, Any]:
        return {"when": {"user": ASKED, "step": tools}, "reply": reply}

    skill = {"skill_id": "capture"}
    return [
        then(0, {"text": "One moment.", "calls": [{"name": "load_skill", "arguments": skill}]}),
        then(
            1,
            {"calls": [{"name": "load_skill", "arguments": {**skill, "files": GUIDES}}]},
        ),
        then(
            2,
            {"calls": [{"name": "search_tools", "arguments": {"query": "+make_plugin"}}]},
        ),
        then(3, {"calls": makes(wrong)}),
        then(4, {"calls": makes(right)}),
        then(5, {"text": "{{tool_json:state}}: {{tool_json:message}}"}),
        *tool_turn(
            "the pump is loud", "take_note", {"text": "The pump is loud"}, say="", then="Kept."
        ),
    ]


# Boots its own server (clio-core daemon included) and runs two turns.
@pytest.mark.timeout(900)
def test_a_tab_asked_for_is_made_from_the_references(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    clio.model.play(_rules())
    talk = Talk(clio)

    talk.say(f"I need {ASKED} beside the chat.")
    row = talk.question()
    card = row["tool_call"]["input"]["card"]
    lines = {(line["kind"], line.get("name")) for line in card["lines"]}
    assert ("view", "notes") in lines and card["title"] == "Notes", card
    # Two mistakes came back, each where it is, and nothing of that attempt was saved.
    rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
    parts = [json.dumps(part) for message in rows for part in message["parts"]]
    said = next(part for part in parts if "check_failed" in part)
    for part in ("capability_not_listed", "host.records", "views/notes.html", "onclick"):
        assert part in said, said
    assert "Nothing was saved" in said
    mine = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert [(it["plugin"], bool(it["running"])) for it in mine] == [("notes-tab", False)], mine

    talk.answer(row, action="allow")
    talk.ended()

    def tab() -> bool:
        rows = clio.get(f"/v1/sessions/{talk.id}/plugin-tabs", timeout=120)["tabs"]
        return "notes-tab/notes" in [it["id"] for it in rows]

    # No message was needed for the tab to be there.
    wait_for(tab, 60, f"the tab{clio.explain()}")
    talk.say("Note that the pump is loud.")
    talk.ended()

    views = "/v1/workspaces/ws_default/views/openings"
    opening = clio.post(
        views,
        {
            "engine": {"name": "chromium", "version": "158.0.8127.88"},
            "view": "notes-tab/notes",
            "placement": "tab",
            "session_id": talk.id,
        },
        timeout=120,
    )
    page = f"{clio.url}/v1/views/{opening['id']}/page/"
    files = example_files(Example.tab)
    assert httpx.get(f"{page}notes.html").text == files["views/notes.html"]
    assert httpx.get(f"{page}notes.js").text == files["views/notes.js"]
    assert httpx.get(f"{page}@clio/view-kit.js").status_code == 200
    data = clio.post(f"{views}/{opening['id']}/data/notes", {"args": {}}, timeout=120)
    assert data == ["The pump is loud"], f"{data}{clio.explain()}"

    # The page's button runs the plugin's tool. The page has the result, and the conversation
    # has the call, made on that page.
    said = {"arguments": {"text": "Oil it"}}
    kept = clio.post(f"{views}/{opening['id']}/tools/take_note", said, timeout=120)
    assert kept["content"] == [{"type": "text", "text": "Kept."}], f"{kept}{clio.explain()}"
    data = clio.post(f"{views}/{opening['id']}/data/notes", {"args": {}}, timeout=120)
    assert data == ["The pump is loud", "Oil it"], f"{data}{clio.explain()}"
    rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
    calls = [part for row in rows for part in row["parts"] if part["type"] == "tool_call"]
    pages = {
        part["input"]["text"]: part["metadata"].get("page")
        for part in calls
        if part["tool_name"] == "take_note"
    }
    assert pages["The pump is loud"] is None, pages
    assert pages["Oil it"]["title"] == "Notes" and pages["Oil it"]["plugin"] == "notes-tab"

    # What the tab shows is beside the person's next message.
    shown = {"view": "notes-tab/notes", "name": "Notes", "kind": "tab of the plugin Notes"}
    held = {
        "holder": "window",
        "shown": True,
        "file": {"workspace_id": "ws_default", "path": "", **shown},
        "state": ["2 notes are listed", "Oil it"],
    }
    address = f"{clio.url}/v1/sessions/{talk.id}/file-views/tab_1"
    httpx.put(address, json=held, headers=clio._headers(), timeout=60).raise_for_status()
    talk.say("What do you see?")
    talk.ended()
    read = "\n".join(text for _role, text in clio.model.requests()[-1]["messages"])
    assert "has the tab Notes open on screen" in read and "2 notes are listed" in read, read
