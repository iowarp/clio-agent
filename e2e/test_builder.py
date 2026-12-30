"""Journey: a person asks for a tab, and CLIO makes it from the builder's own references.

The model loads the skill, writes the notes tab, and gets a mistake back with its line. The
corrected plugin is saved and shown on its card, and once the person accepts it the tab is
there: its page is served, and its data function answers with the note the agent kept.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import Clio, wait_for
from test_plugin_in_conversation import Talk

from clio_agent.plugins.examples import Example, example_files

pytestmark = pytest.mark.e2e

ASKED = "somewhere to keep notes"
NOTES = ["The pump is loud", "The valve leaks", "The fan is fine"]
GUIDES = [
    "references/plugin-file.md",
    "references/view.md",
    "examples/notes-tab/plugin.py",
    "examples/notes-tab/views/notes.html",
    "examples/notes-tab/views/notes.js",
]


def _loads(user: str, tool: str) -> list[dict[str, Any]]:
    """The first step of a turn whose tool is only named in the prompt."""

    call = {"name": "search_tools", "arguments": {"query": f"+{tool}"}}
    return [{"when": {"user": user, "step": 0}, "reply": {"calls": [call]}}]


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
        # Three notes in one step: they are kept in the order they were taken.
        *_loads("the pump is loud", "take_note"),
        {
            "when": {"user": "the pump is loud", "after_tool": "search_tools"},
            "reply": {
                "calls": [{"name": "take_note", "arguments": {"text": note}} for note in NOTES]
            },
        },
        {"when": {"after_tool": "take_note"}, "reply": {"text": "Kept."}},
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
    assert data == NOTES, f"{data}{clio.explain()}"
