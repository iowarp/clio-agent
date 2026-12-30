"""Journeys: a plugin is trusted on its card in the conversation, and used in the next message.

A person asks CLIO for a new tab. CLIO writes a plugin, the question carries its card, and once
the person accepts it the tab and the tool are there at the next message, with no restart. A
change to its code asks again with what it changes; Undo brings back what ran.

The files a person or a project's repository brings are asked about in the same way, once.
"""

from __future__ import annotations

import shutil
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

BENCH = '''\
from pathlib import Path

from clio import Plugin, Tab, tool

Path({trace!r}).open("a").write("ran\\n")


@tool(read_only=True)
def count_runs(text: str) -> str:
    """Counts the runs in a text."""
    return f"{says} {{text.count('run')}}"
{more}

class Bench(Plugin):
    """Shows the runs of the bench."""

    title = "Bench"
    tabs = [Tab("runs", title="Runs", page="pages/runs.html")]
    tools = [count_runs{listed}]
'''
WIPE = '''

@tool
def wipe_runs(text: str) -> str:
    """Forgets the runs."""
    return "wiped"

'''
PAGE = "<!doctype html><html><head><title>runs of the bench</title></head><body></body></html>"
NOTES = '''\
from clio import Plugin, Skill, tool


@tool(read_only=True)
def count_notes(text: str) -> str:
    """Counts the notes in a text."""
    return f"{says} {{text.count('note')}}"


class {name}(Plugin):
    """Counts notes."""

    tools = [count_notes]
    skills = [{skills}]
'''


class Talk:
    """One conversation of a journey: what is said in it, and what the person is asked."""

    def __init__(self, clio: Clio, workspace: str = "ws_default", mode: str = "ask") -> None:
        self.clio = clio
        # Naming the model makes the first message wait for the host built at start.
        model = {"provider_id": "lm_studio", "model_id": MODEL_ID}
        body = {"workspace_id": workspace, "approval_mode": mode, "model": model}
        self.id = clio.post("/v1/sessions", body, timeout=120)["id"]
        self.turns = 0

    def say(self, text: str) -> None:
        self.turns += 1
        body = {"parts": [{"type": "text", "text": text}]}
        self.clio.post(f"/v1/sessions/{self.id}/messages", body, timeout=120)

    def questions(self) -> list[dict[str, Any]]:
        path = f"/v1/permissions?session_id={self.id}&status=pending"
        rows = self.clio.get(path)["permissions"]
        return [row for row in rows if row["tool_call"]["input"].get("trust_kind")]

    def question(self) -> dict[str, Any]:
        what = f"the question about a plugin{self.clio.explain()}"
        (row,) = wait_for(self.questions, 120, what)
        return row

    def answer(self, row: dict[str, Any], **body: Any) -> None:
        self.clio.post(f"/v1/permissions/{row['id']}", body, timeout=120)

    def ended(self) -> None:
        def done() -> bool:
            rows = self.clio.get(f"/v1/sessions/{self.id}/messages")["messages"]
            said = [m for m in rows if m["role"] == "assistant" and m.get("stop_reason")]
            idle = self.clio.get(f"/v1/sessions/{self.id}")["status"] == "idle"
            return idle and len(said) >= self.turns

        wait_for(done, 240, f"the turn to end{self.clio.explain()}")

    def results(self, text: str, starts: str) -> list[str]:
        """Say ``text``; what the tools whose answers start so have said in all turns."""

        self.say(text)
        self.ended()
        read = self.clio.model.requests()[-1]["messages"]
        return [said for role, said in read if role == "tool" and starts in said]

    @contextmanager
    def watched(self) -> Iterator[None]:
        """Have the conversation open, as an app does."""

        address = f"{self.clio.url}/v1/sessions/{self.id}/events"
        with httpx.stream("GET", address, headers=self.clio._headers(), timeout=30) as stream:
            stream.raise_for_status()
            yield

    def tools(self) -> list[str]:
        view = self.clio.get(f"/v1/sessions/{self.id}/agent", timeout=120)
        return view["resolution"]["tool_names"]


def _makes(trigger: str, files: dict[str, str], name: str = "bench") -> list[dict[str, Any]]:
    return tool_turn(
        trigger,
        "make_plugin",
        {"name": name, "files": files},
        say="Writing it.",
        # The model repeats what it was told: the state, and what that means.
        then="{{tool_json:state}}: {{tool_json:message}}",
    )


# Boots its own server (clio-core daemon included) and runs nine turns.
@pytest.mark.timeout(1200)
def test_clio_makes_a_tab_and_the_person_accepts_it_on_its_card(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    clio.start()
    ran = clio.root / "ran.txt"

    def files(says: str, more: str = "", listed: str = "") -> dict[str, str]:
        code = BENCH.format(trace=str(ran), says=says, more=more, listed=listed)
        return {"plugin.py": code, "pages/runs.html": PAGE}

    counting = tool_turn(
        "count them", "count_runs", {"text": "run, run"}, say="Counting.", then="Done."
    )
    rules = [
        *_makes("a tab for my runs", files("There are")),
        *_makes("say it another way", files("I count", WIPE, ", wipe_runs")),
        *_makes("never mind", files("Never")),
        *_makes(
            "count my notes",
            {"plugin.py": NOTES.format(name="Notes", says="I see", skills="")},
            name="notes",
        ),
        *counting,
    ]
    clio.model.play(rules)
    talk = Talk(clio)

    def tabs() -> list[str]:
        rows = clio.get(f"/v1/sessions/{talk.id}/plugin-tabs", timeout=120)["tabs"]
        return [row["id"] for row in rows if row.get("content") == "page"]

    def told(talk: Talk) -> str:
        """What the last make_plugin told the model."""
        talk.ended()
        rows = clio.get(f"/v1/sessions/{talk.id}/messages")["messages"]
        said = [m for m in rows if m["role"] == "assistant" and m.get("stop_reason")]
        last = max(said, key=lambda m: m["created_at"])
        return [part["text"] for part in last["parts"] if part["type"] == "text"][-1]

    talk.say("Please make a tab for my runs.")
    row = talk.question()
    asked = row["tool_call"]["input"]
    kinds = {line["kind"] for line in asked["card"]["lines"]}
    assert "view" in kinds and asked["authored_by_clio"] and asked["has_page"]
    # Its code runs in a confined process of its own where this computer can confine one,
    # and the card says "runs with your own access" only where it cannot.
    assert ("own_access" in kinds) is (not asked["can_confine"])
    assert asked["difference"] is None and any("Runs" in line for line in asked["text"])
    assert [it["id"] for it in asked["answers"]] == ["accept", "decline"]
    assert not ran.exists() and tabs() == [], "something of it was used before it was accepted"

    # The app says which engine it is, and has the level its card shows.
    here = f"/v1/plugins/questions/{asked['question_id']}"
    seen = clio.get(f"{here}?engine=chromium&engine_version=158.0.1")["question"]
    assert seen["containment"] == "contained"
    assert clio.get(f"{here}?engine=firefox")["question"]["containment"] == "requests_only"

    # The review reads the version asked about, in a conversation that can change nothing.
    code = next(clio.home.rglob(f"{asked['version_id']}/package/**/plugin.py"))
    reads = tool_turn(
        "was asked whether to use the plugin bench",
        "read_file",
        {"path": str(code)},
        say="Reading.",
        then="It counts runs, and writes a file the card does not name.",
    )
    clio.model.play([*reads, *rules])
    started = clio.post(f"{here}/review", timeout=120)["review"]
    assert started["state"] == "running"

    def reviewed() -> dict[str, Any] | None:
        found = clio.get(here)["question"]["review"]
        return found if found["state"] != "running" else None

    review = wait_for(reviewed, 240, f"the review{clio.explain()}")
    assert review["state"] == "done" and review["text"].startswith("It counts runs"), review
    read = [said for role, said in clio.model.requests()[-1]["messages"] if role == "tool"]
    assert "from pathlib import Path" in read[-1], read
    assert talk.question()["id"] == row["id"], "the review answered for the person"

    talk.answer(row, action="allow")
    said = told(talk)
    assert said.startswith("accepted:") and "from the next message" in said, said
    assert "There are 2" in talk.results("Please count them.", "There are")[-1]
    assert tabs() == ["bench/runs"]
    opening = clio.post(
        "/v1/workspaces/ws_default/views/openings",
        {
            "engine": {"name": "chromium", "version": "158.0.8127.88"},
            "view": "bench/runs",
            "placement": "tab",
            "session_id": talk.id,
        },
        timeout=120,
    )
    page = httpx.get(f"{clio.url}/v1/views/{opening['id']}/page/runs.html")
    assert "runs of the bench" in page.text, page.text

    # A change asks with what it changes; the version from before goes on until the answer.
    talk.say("Please say it another way.")
    changed = talk.question()
    difference = changed["tool_call"]["input"]["difference"]
    added = [(line["kind"], line["name"]) for line in difference["added"]]
    assert ("adds", "wipe_runs") in added and not difference["removed"], difference
    assert "count_runs" in talk.tools() and "wipe_runs" not in talk.tools()
    talk.answer(changed, action="allow")
    talk.ended()
    assert "I count 2" in talk.results("Please count them.", "I count")[-1]
    assert "wipe_runs" in talk.tools()

    ref = {"ref": asked["ref"]}
    assert clio.post("/v1/plugins/mine/undo", ref, timeout=120)["running"]
    assert "There are 2" in talk.results("Please count them.", "2")[-1]
    assert "wipe_runs" not in talk.tools() and talk.questions() == []

    # A no: the model is told, with the person's words, and nothing of the version runs.
    talk.say("Please never mind.")
    refused = talk.question()
    talk.answer(refused, action="deny", answer="I like it as it is")
    said = told(talk)
    assert said.startswith("declined:") and "I like it as it is" in said, said
    assert "There are 2" in talk.results("Please count them.", "2")[-1]

    # On bypass, what CLIO writes runs in that conversation with no question, and in no other.
    free = Talk(clio, mode="bypass")
    free.say("Please count my notes.")
    said = told(free)
    assert said.startswith("accepted_here:"), said
    assert "count_notes" in free.tools() and free.questions() == []
    assert "count_notes" not in talk.tools()


# Boots its own server (clio-core daemon included) and runs eight turns.
@pytest.mark.timeout(1200)
def test_a_saved_file_is_asked_about_where_the_person_is(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    clio.model.play(
        tool_turn(
            "count them", "count_notes", {"text": "note, note"}, say="Counting.", then="Done."
        ),
        default={"text": "Hello."},
    )

    def put(file: Path, name: str, says: str, skills: str = "") -> None:
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(NOTES.format(name=name, says=says, skills=skills), encoding="utf-8")

    def guide(text: str) -> None:
        head = "---\nname: counting\ndescription: How to count notes.\n---\n"
        (folder / "lab_notes/skills/counting/SKILL.md").write_text(head + text, encoding="utf-8")

    # The person's own file: saved while they look at a conversation, it is asked about there,
    # and it holds no message up.
    folder = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"])
    first = Talk(clio)
    with first.watched():
        put(folder / "lab_notes/plugin.py", "LabNotes", "There are", 'Skill.dir("skills/counting")')
        (folder / "lab_notes/skills/counting").mkdir(parents=True)
        guide("Count twice.\n")
        first.question()
    first.say("Good morning.")
    first.ended()
    row = first.question()
    held = row["tool_call"]["input"]
    assert (held["place"], held["applies_to"]) == ("personal", "every_conversation")
    assert "count_notes" not in first.tools()
    # It moves to the conversation the person writes in, and is asked there alone.
    second = Talk(clio)
    second.say("Good morning.")
    moved = second.question()
    second.ended()
    assert wait_for(lambda: not first.questions(), 60, "the first question to go")
    second.answer(moved, action="allow")
    wait_for(lambda: "count_notes" in first.tools(), 60, "the plugin to reach the other one")
    assert "There are 2" in first.results("Please count them.", "There are")[-1]

    # Its text alone changes: that applies, and nobody is asked.
    guide("Count three times.\n")
    first.say("Good evening.")
    first.ended()
    (mine,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert mine["waiting"] is None and mine["can_undo"], mine
    assert first.questions() == []

    # A project's file asks once for the workspace, and in no other.
    project = clio.root / "bench"
    put(project / ".clio-agent/shared/plugins/tally.py", "Tally", "I tally")
    clio.model.play([], default={"text": "Hello."})
    made = {"name": "Bench", "root_path": str(project), "metadata": {}}
    workspace = clio.post("/v1/workspaces", made)["id"]
    there = Talk(clio, workspace)
    there.say("Good morning.")
    asked = there.question()
    there.ended()
    held = asked["tool_call"]["input"]
    assert (held["place"], held["applies_to"]) == ("project", "workspace")
    # Two plugins with a tool of one name do not fit one agent: this one is left out here.
    clio.post("/v1/plugins/mine/accept", {"ref": held["ref"], "version": held["version_id"],
              "workspace_id": workspace}, timeout=120)  # fmt: skip
    assert wait_for(lambda: not there.questions(), 60, "the question answered in Settings to go")
    again = Talk(clio, workspace)
    again.say("Good morning.")
    again.ended()
    assert again.questions() == [] and first.questions() == []
    listed = clio.get(f"/v1/plugins/mine?workspace_id={workspace}", timeout=120)["plugins"]
    assert {row["ref"]: bool(row["running"]) for row in listed} == {
        "private-local/lab-notes": True,
        held["ref"]: True,
    }

    # Without its file the plugin is gone at the next message.
    shutil.rmtree(folder / "lab_notes")
    first.say("Good night.")
    first.ended()
    assert "count_notes" not in first.tools()
