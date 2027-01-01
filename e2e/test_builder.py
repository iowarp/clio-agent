"""Journey: a person asks for a tab, and CLIO makes it from the builder's own references.

The model loads the skill, writes the notes tab once, and gets two mistakes back with their
lines. It corrects them with changes, tries the page in CLIO's own browser, which shows a third one,
and corrects that. Only then is the person asked, on one card, and a last fix after their yes, which
changes nothing of what the card says, asks no second time. One that would reach a host does, and
they say no to that. The tab is there: its page is served, and its data function answers with the notes the agent kept. The
page's button keeps a note too, and the agent reads what the tab shows with the next message. It
is in that conversation alone, until the person asks for it in another or has it in all of theirs.

A viewer for a kind of file is tried and handed over from the folder it was written to. After the yes
the model looks at another file while the person reads one: nothing on their screen changes, and
its last fix shows them no second card.
"""

from __future__ import annotations

import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Clio, tool_turn, wait_for
from test_plugin_in_conversation import Talk

from clio_agent.gact.browser import install
from clio_agent.plugins.examples import Example, example_files, started, write_started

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


def _chromium(clio: Clio) -> bool:
    """Give CLIO the Chromium this computer has, if any: no journey downloads one."""

    named = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/opt/pw-browsers")
    found = install.chromium_executable()
    folders = sorted(named.glob("chromium-*/INSTALLATION_COMPLETE"))
    folder = found.parents[1] if found else folders[-1].parent if folders else None
    if folder is None:
        return False
    browsers = clio.home / "cache" / "browser" / install.browsers_root().name
    browsers.mkdir(parents=True, exist_ok=True)
    (browsers / f"chromium-{install.chromium_revision()}").symlink_to(folder)
    return True


RIGHT = example_files(Example.tab)
#: The page's script with a mistake that only running it shows.
SLIP = RIGHT["views/notes.js"].replace("value.map(row)", "value.map(line)")
WRONG = {
    "plugin.py": RIGHT["plugin.py"].replace("    capabilities = [Capability.records]\n", ""),
    "views/notes.html": RIGHT["views/notes.html"].replace(
        '<ul id="notes">', '<ul id="notes" onclick="pick()">'
    ),
    "views/notes.js": SLIP,
}
LISTED = "    tools = ["


def _edit(path: str, old: str, new: str) -> dict[str, str]:
    return {"path": path, "old_string": old, "new_string": new}


def _rules(tries: bool) -> list[dict[str, Any]]:
    """What the model does: read how, write it with mistakes, correct them, try it, ask."""

    def makes(**more: Any) -> dict[str, Any]:
        arguments = {"name": "notes-tab", **more}
        return {"calls": [{"name": "make_plugin", "arguments": arguments}]}

    def tried() -> dict[str, Any]:
        arguments = {
            "plugin": "notes-tab",
            "data": {"notes": NOTES, "take_note": "Kept."},
            "steps": [
                {"action": "fill", "selector": "#text", "text": "Oil it"},
                {"action": "click", "selector": "#add"},
            ],
        }
        return {"calls": [{"name": "try_plugin_page", "arguments": arguments}]}

    skill = {"skill_id": "capture"}
    listed = _edit("plugin.py", LISTED, f"    capabilities = [Capability.records]\n{LISTED}")
    unhook = _edit("views/notes.html", ' onclick="pick()"', "")
    found = _edit("views/notes.js", "value.map(line)", "value.map(row)")
    after = _edit("views/notes.js", "No notes yet.", "There are no notes yet.")
    online = _edit("plugin.py", LISTED, f'    network = ["api.example.org"]\n{LISTED}')
    looks = [tried(), makes(changes=[found]), tried()] if tries else [makes(changes=[found])]
    replies: list[dict[str, Any]] = [
        {"text": "One moment.", "calls": [{"name": "load_skill", "arguments": skill}]},
        {"calls": [{"name": "load_skill", "arguments": {**skill, "files": GUIDES}}]},
        {
            "calls": [
                {"name": "search_tools", "arguments": {"query": f"+{name}"}}
                for name in ("make_plugin", "try_plugin_page")
            ]
        },
        makes(files=WRONG),
        makes(changes=[listed, unhook]),
        *looks,
        makes(ask=True, use_in="every_conversation"),
        makes(changes=[after]),
        makes(changes=[online], ask=True),
        {"text": "{{tool_json:state}}: {{tool_json:message}}"},
    ]
    return [
        # Three notes in one step: they are kept in the order they were taken.
        *_loads("the pump is loud", "take_note"),
        {
            "when": {"user": "the pump is loud", "after_tool": "search_tools"},
            "reply": {
                "calls": [{"name": "take_note", "arguments": {"text": note}} for note in NOTES]
            },
        },
        {"when": {"after_tool": "take_note"}, "reply": {"text": "Kept."}},
        *tool_turn(
            "use my notes tab here",
            "offer_plugin",
            {"plugin": "notes-tab", "reason": "You asked for it.", "asked_for": True},
            say="",
            then="{{tool_json:message}}",
        ),
        # A picture comes as a message of its own, so a step is known by the results before it.
        {"when": {"user": ASKED, "step": 0}, "reply": replies[0]},
        *(
            {
                "when": {"tool_count": sum(len(it.get("calls", [])) for it in replies[:step])},
                "reply": reply,
            }
            for step, reply in enumerate(replies)
            if step
        ),
    ]


@pytest.mark.timeout(900)
@pytest.mark.usefixtures("my_plugins")
def test_a_tab_asked_for_is_made_from_the_references(clio: Clio) -> None:
    tries = _chromium(clio)
    clio.model.play(_rules(tries))
    talk = Talk(clio)

    talk.say(f"I need {ASKED} beside the chat.")
    row = talk.question()
    asked = row["tool_call"]["input"]
    # CLIO proposes where it is used; a yes that states no place goes no further than this one.
    assert (asked["proposed"], asked["applies_to"]) == ("every_conversation", "here"), asked
    card = asked["card"]
    lines = {(line["kind"], line.get("name")) for line in card["lines"]}
    assert ("view", "notes") in lines and card["title"] == "Notes", card

    def results(tool: str) -> list[dict[str, Any]]:
        """What the calls of a tool gave, in order."""
        rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
        parts = [part for message in rows for part in message["parts"]]
        return [p for p in parts if p["type"] == "tool_result" and p.get("tool_name") == tool]

    # Two mistakes came back, each where it is, and nothing of that attempt was saved.
    wrote = [json.dumps(part) for part in results("make_plugin")]
    for part in ("check_failed", "capability_not_listed", "host.records", "views/notes.html"):
        assert part in wrote[0], wrote[0]
    assert "onclick" in wrote[0] and "Nothing was saved" in wrote[0]
    # The changes were made to what was held, and nobody was asked about that version.
    assert '\\"written\\"' in wrote[1] or '"written"' in wrote[1], wrote[1]
    if tries:
        first, second = (json.dumps(part) for part in results("try_plugin_page"))
        assert "line is not defined" in first and "notes.js:" in first, first
        assert "Runs take_note" in second and "is not defined" not in second, second
        assert "3 notes are listed" in second and "Oil it" in second, second
        kept = clio.get(f"/v1/sessions/{talk.id}/artifacts")
        assert "trial_" in json.dumps(kept), kept
    mine = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert [(it["plugin"], bool(it["running"])) for it in mine] == [("notes-tab", False)], mine

    talk.answer(row, action="allow")
    # The fix after the yes is taken under it: its card says the same. The next one's does not.
    more = talk.question()
    taken = json.dumps(results("make_plugin")[-1])
    assert "accepted_with_version" in taken, taken
    added = more["tool_call"]["input"]["difference"]["added"]
    assert [line["kind"] for line in added] == ["online"], added
    talk.answer(more, action="deny")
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
    assert httpx.get(f"{page}notes.html").text == RIGHT["views/notes.html"]
    script = RIGHT["views/notes.js"].replace("No notes yet.", "There are no notes yet.")
    assert httpx.get(f"{page}notes.js").text == script
    assert httpx.get(f"{page}@clio/view-kit.js").status_code == 200
    data = clio.post(f"{views}/{opening['id']}/data/notes", {"args": {}}, timeout=120)
    assert data == NOTES, f"{data}{clio.explain()}"

    # The page's button runs the plugin's tool. The page has the result, and the conversation
    # has the call, made on that page.
    said = {"arguments": {"text": "Oil it"}}
    with ThreadPoolExecutor(1) as clicks:
        click = clicks.submit(
            clio.post, f"{views}/{opening['id']}/tools/take_note", said, timeout=120
        )
        # Where nothing confines the plugin, the person is asked about its tool here too.
        wait_for(lambda: clio.allow_unconfined(talk.id) or click.done(), 120, "the button")
        kept = click.result()
    assert kept["content"] == [{"type": "text", "text": "Kept."}], f"{kept}{clio.explain()}"
    data = clio.post(f"{views}/{opening['id']}/data/notes", {"args": {}}, timeout=120)
    assert data == [*NOTES, "Oil it"], f"{data}{clio.explain()}"
    rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
    calls = [part for row in rows for part in row["parts"] if part["type"] == "tool_call"]
    pages = {
        part["input"]["text"]: part["metadata"].get("page")
        for part in calls
        if part["tool_name"] == "take_note"
    }
    assert all(pages[note] is None for note in NOTES), pages
    assert pages["Oil it"]["title"] == "Notes" and pages["Oil it"]["plugin"] == "notes-tab"

    # What the tab shows is beside the person's next message.
    shown = {"view": "notes-tab/notes", "name": "Notes", "kind": "tab of the plugin Notes"}
    held = {
        "holder": "window",
        "shown": True,
        "file": {"workspace_id": "ws_default", "path": "", **shown},
        "state": ["4 notes are listed", "Oil it"],
    }
    address = f"{clio.url}/v1/sessions/{talk.id}/file-views/tab_1"
    httpx.put(address, json=held, headers=clio._headers(), timeout=60).raise_for_status()
    talk.say("What do you see?")
    talk.ended()
    read = "\n".join(text for _role, text in clio.model.requests()[-1]["messages"])
    assert "has the tab Notes open on screen" in read and "4 notes are listed" in read, read

    # The next conversation is about something else, and has none of it.
    other = Talk(clio)
    other.say("What goes into a risotto?")
    other.ended()
    assert "take_note" in talk.tools() and "take_note" not in other.tools()
    # Asked for by name there, it is added with no card: the person trusted it and named it.
    other.say("Use my notes tab here.")
    other.ended()
    assert "take_note" in other.tools() and other.questions() == []
    users = clio.get(f"/v1/plugins/mine/conversations?ref={mine[0]['ref']}")["conversations"]
    assert {it["id"] for it in users} == {talk.id, other.id}
    # From its page, every conversation has it.
    third = Talk(clio)
    assert "take_note" not in third.tools()
    everywhere = {"ref": mine[0]["ref"], "applies_to": "every_conversation"}
    answer = httpx.patch(
        f"{clio.url}/v1/plugins/mine", json=everywhere, headers=clio._headers(), timeout=120
    )
    assert answer.json()["applies_to"] == "every_conversation", answer.text
    assert "take_note" in third.tools()

    if tries:
        _a_viewer_from_a_folder(clio)


def _a_viewer_from_a_folder(clio: Clio) -> None:
    """The second half: a viewer, whose files the agent has in a folder."""

    folder = write_started(
        started("scan-view", Example.viewer, ".scan"), clio.workspace, "scan-view"
    )
    (folder / "__pycache__").mkdir()
    (folder / "__pycache__" / "left.pyc").write_bytes(b"\xff")
    (clio.workspace / "one.scan").write_text("angle,counts\n1,5\n")
    (clio.workspace / "two.scan").write_text("angle,counts\n1,5\n2,9\n3,4\n")
    loads = [
        {"name": "search_tools", "arguments": {"query": f"+{name}"}}
        for name in ("make_plugin", "try_plugin_page", "look_at_view")
    ]
    tried = {"from_folder": "scan-view", "file": "one.scan", "theme": "dark"}
    hands = {"name": "scan-view", "from_folder": str(folder)}
    fix = _edit("views/table.js", "'File order'", "'As in the file'")
    replies: list[dict[str, Any]] = [
        {"calls": loads},
        {"calls": [{"name": "try_plugin_page", "arguments": tried}]},
        {"calls": [{"name": "make_plugin", "arguments": hands}]},
        {"calls": [{"name": "make_plugin", "arguments": {**hands, "ask": True}}]},
        {"calls": [{"name": "look_at_view", "arguments": {"view": "two.scan"}}]},
        {"calls": [{"name": "make_plugin", "arguments": {"name": "scan-view", "changes": [fix]}}]},
        {"text": "Your .scan files open as tables now."},
    ]
    counts = [
        sum(len(it.get("calls", [])) for it in replies[:step]) for step in range(len(replies))
    ]
    clio.model.play(
        [{"when": {"tool_count": n}, "reply": it} for n, it in zip(counts, replies, strict=True)]
    )
    talk = Talk(clio)
    with talk.watched(of='"type"') as events:
        talk.say("Show my .scan files as tables.")
        card = talk.question()
        # The person reads the first file while they answer, and after.
        held = {
            "holder": "window",
            "shown": True,
            "file": {"workspace_id": "ws_default", "path": "one.scan", "name": "one.scan"},
        }
        address = f"{clio.url}/v1/sessions/{talk.id}/file-views/file_1"
        httpx.put(address, json=held, headers=clio._headers(), timeout=60).raise_for_status()
        talk.answer(card, action="allow")
        talk.ended()
    rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
    parts = [part for row in rows for part in row["parts"] if part["type"] == "tool_result"]
    said = {name: [json.dumps(p) for p in parts if p.get("tool_name") == name] for name in (
        "try_plugin_page", "make_plugin", "look_at_view"
    )}  # fmt: skip
    (shown,) = said["try_plugin_page"]
    assert "one.scan: 1 rows, 2 columns" in shown and "no errors" in shown, shown
    # The folder was the plugin, and handing it over again wrote nothing new.
    wrote, asked, fixed = said["make_plugin"]
    assert "views/table.js" in wrote and "left.pyc" not in wrote, wrote
    assert "accepted" in asked and "views/table.js" not in asked, asked
    # The look was the agent's alone: no window was asked for anything, or to open anything.
    (look,) = said["look_at_view"]
    assert "in_background" in look and "two.scan: 3 rows, 2 columns" in look, look
    kinds = {event["type"] for event in events}
    assert "tool.call.completed" in kinds or len(kinds) > 3, kinds
    assert not kinds & {"workbench.reveal", "file_view_look", "mcp_app_look"}, kinds
    # One card for the request, and the fix is on record as taken under its yes.
    assert "accepted_with_version" in fixed, fixed
    every = clio.get(f"/v1/permissions?session_id={talk.id}")["permissions"]
    assert len([it for it in every if it["tool_call"]["input"].get("trust_kind")]) == 1, every
