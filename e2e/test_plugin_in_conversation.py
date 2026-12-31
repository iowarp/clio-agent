"""Journeys: a plugin is trusted on its card in the conversation, and used in the next message.

A person asks CLIO for a new tab. CLIO writes a plugin, the question carries its card, and once
the person accepts it the tab and the tool are there at the next message, with no restart. A
change to its code asks again with what it changes; Undo brings back what ran.

The files a person or a project's repository brings are asked about in the same way, once.
"""

from __future__ import annotations

import contextlib
import json
import shutil
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import httpx
import psutil
import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

pytestmark = pytest.mark.e2e

BENCH = '''\
from clio import Plugin, Tab, tool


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
from clio import On, Plugin, Power, Skill, hook, tool


@tool(read_only=True)
def count_notes(text: str) -> str:
    """Counts the notes in a text."""
    return f"{says} {{text.count('note')}}"

{code}

class {name}(Plugin):
    """Counts notes."""

    tools = [count_notes]
    skills = [{skills}]
    {more}
'''


def notes(name: str, says: str, *, skills: str = "", code: str = "", more: str = "") -> str:
    """A plugin of one file that counts notes."""

    return NOTES.format(name=name, says=says, skills=skills, code=code, more=more)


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
    def watched(self, of: str = '"plugin_updated"') -> Iterator[list[dict[str, Any]]]:
        """Have the conversation open, as an app does; its events that hold ``of``, those that
        said something of its plugins unless told otherwise."""

        address = f"{self.clio.url}/v1/sessions/{self.id}/events"
        heard: list[dict[str, Any]] = []

        def listen(stream: httpx.Response) -> None:
            with contextlib.suppress(httpx.HTTPError):  # closed below
                for line in stream.iter_lines():
                    if line.startswith("data:") and of in line:
                        heard.append(json.loads(line.removeprefix("data:")))

        with httpx.stream("GET", address, headers=self.clio._headers(), timeout=None) as stream:
            stream.raise_for_status()
            threading.Thread(target=listen, args=(stream,), daemon=True).start()
            yield heard

    def told_of(self, heard: list[dict[str, Any]], ref: str, kind: str) -> dict[str, Any]:
        """The row an event had of the plugin file ``ref``."""

        def row() -> dict[str, Any] | None:
            for event in heard:
                assert event["type"] == "session.updated" and event["payload"]["id"] == self.id
                for found in event["payload"]["files"]:
                    if (found["ref"], found["kind"]) == (ref, kind):
                        return found
            return None

        return wait_for(row, 60, f"the app to hear that {ref} {kind}: {heard}")

    def tools(self) -> list[str]:
        view = self.clio.get(f"/v1/sessions/{self.id}/agent", timeout=120)
        return view["resolution"]["tool_names"]


def _makes(trigger: str, files: dict[str, str], name: str = "bench") -> list[dict[str, Any]]:
    return tool_turn(
        trigger,
        "make_plugin",
        {"name": name, "files": files, "ask": True},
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

    def files(says: str, more: str = "", listed: str = "") -> dict[str, str]:
        code = BENCH.format(says=says, more=more, listed=listed)
        return {"plugin.py": code, "pages/runs.html": PAGE}

    tally = notes("Tally", "I tally").replace("count_notes", "count_tally")
    counting = tool_turn(
        "count them", "count_runs", {"text": "run, run"}, say="Counting.", then="Done."
    )
    rules = [
        *_makes("a tab for my runs", files("There are")),
        *_makes("say it another way", files("I count", WIPE, ", wipe_runs")),
        *_makes("never mind", files("Never")),
        *_makes(
            "count my notes",
            {"plugin.py": notes("Notes", "I see")},
            name="notes",
        ),
        *tool_turn(
            "draft a tally",
            "make_plugin",
            {"name": "tally", "files": {"plugin.py": tally}},
            say="Writing it.",
            then="{{tool_json:state}}: {{tool_json:message}}",
        ),
        *tool_turn(
            "count otherwise",
            "make_plugin",
            {
                "name": "tally",
                "changes": [{"path": "plugin.py", "old_string": "I tally", "new_string": "I add"}],
            },
            say="Changing it.",
            then="{{tool_json:state}}: {{tool_json:message}}",
        ),
        *counting,
    ]
    clio.model.play(rules)
    talk = Talk(clio)

    def ran() -> bool:
        """Whether a plugin's code has run: that is in a process of its own."""
        assert clio.process is not None
        for child in psutil.Process(clio.process.pid).children(recursive=True):
            with contextlib.suppress(psutil.Error):
                if any(part.endswith("worker_main.py") for part in child.cmdline()):
                    return True
        return False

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
    # It is for this conversation, and the person can choose more.
    assert asked["applies_to"] == "here"
    assert asked["applies_to_choices"] == ["here", "every_conversation"]  # in no project
    assert asked["difference"] is None and any("Runs" in line for line in asked["text"])
    # What is confined can be kept applying.
    keep = ["keep_applying"] if asked["can_confine"] else []
    assert [it["id"] for it in asked["answers"]] == ["accept", *keep, "decline"]
    assert not ran() and tabs() == [], "something of it was used before it was accepted"

    # The app says which engine it is, and has the level its card shows.
    here = f"/v1/plugins/questions/{asked['question_id']}"
    seen = clio.get(f"{here}?engine=chromium&engine_version=158.0.1")["question"]
    assert seen["containment"] == "contained"
    assert clio.get(f"{here}?engine=firefox")["question"]["containment"] == "requests_only"

    # The review reads the version asked about: its files are in the one request it makes.
    says = {"text": "It counts runs, and nothing else. I was sent: {{user}}"}
    clio.model.play([{"when": {"user": "whether to use the plugin bench"}, "reply": says}, *rules])
    started = clio.post(f"{here}/review", timeout=120)["review"]
    assert started["state"] == "running"

    def reviewed() -> dict[str, Any] | None:
        found = clio.get(here)["question"]["review"]
        return found if found["state"] != "running" else None

    review = wait_for(reviewed, 240, f"the review{clio.explain()}")
    assert review["state"] == "done" and review["text"].startswith("It counts runs"), review
    assert "1| from clio import Plugin, Tab" in review["text"], review
    assert not clio.model.requests()[-1]["offered"]
    assert talk.question()["id"] == row["id"], "the review answered for the person"

    # The app hears that the open conversation has it, once the turn that made it is over.
    with talk.watched() as heard:
        talk.answer(row, action="allow")
        said = told(talk)
        joined = talk.told_of(heard, asked["ref"], "joined")
    # Enough for the app to open the tab by itself: it is new, and CLIO made it here.
    assert joined["made_here"] and [it["name"] for it in joined["views"]] == ["runs"], joined
    assert said.startswith("accepted:") and "from the next message" in said, said
    assert "There are 2" in talk.results("Please count them.", "There are")[-1]
    assert tabs() == ["bench/runs"] and ran()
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

    # A turn that ends before CLIO asked: the person is asked then. The next change is on the same
    # card, and a yes to the version that was there is not one to this.
    with talk.watched():
        talk.say("Please draft a tally.")
        talk.ended()
        first = talk.question()
        seen = first["tool_call"]["input"]["version_id"]
        talk.say("Please count otherwise.")
        talk.ended()
        moved = talk.question()
        assert moved["id"] == first["id"] and "shows this version now" in told(talk)
        now = moved["tool_call"]["input"]["version_id"]
        assert now != seen
        with pytest.raises(httpx.HTTPStatusError, match="409"):
            talk.answer(moved, action="allow", input={"version_id": seen})
        talk.answer(moved, action="allow", input={"version_id": now})
        wait_for(lambda: "count_tally" in talk.tools(), 60, "the tally to be there")

    # On bypass, what CLIO writes runs in that conversation with no question, and in no other.
    free = Talk(clio, mode="bypass")
    with free.watched() as heard:
        free.say("Please count my notes.")
        said = told(free)
        free.told_of(heard, "private-local/notes", "joined")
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
        file.write_text(notes(name, says, skills=skills), encoding="utf-8")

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


# Boots its own server (clio-core daemon included) and runs twelve turns.
@pytest.mark.timeout(1500)
def test_a_person_keeps_applying_their_changes(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    clio.start()
    rewrites = tool_turn(
        "rewrite my plugin",
        "make_plugin",
        {
            "name": "lab-notes",
            "files": {"plugin.py": notes("LabNotes", "CLIO counts")},
            "ask": True,
        },
        say="Writing it.",
        then="{{tool_json:state}}: {{tool_json:message}}",
    )
    counts = tool_turn(
        "count them", "count_notes", {"text": "note, note"}, say="Counting.", then="Done."
    )
    offers = tool_turn(
        "weigh this",
        "offer_plugin",
        {"plugin": "scales", "reason": "It weighs."},
        say="Offering it.",
        then="It is here.",
    )
    clio.model.play([*rewrites, *offers, *counts], default={"text": "Hello."})
    ref = "private-local/lab-notes"
    file = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"]) / "lab_notes.py"
    file.parent.mkdir(exist_ok=True)

    def save(says: str, **more: str) -> str:
        text = notes("LabNotes", says, **more)
        file.write_text(text, encoding="utf-8")
        return text

    def lines(question: dict[str, Any], which: str) -> list[str]:
        return [line["kind"] for line in question["tool_call"]["input"]["difference"][which]]

    talk = Talk(clio)
    talk.say("Good morning.")
    talk.ended()
    # An open conversation the model has answered in takes the plugin up by itself: as a note,
    # which leaves the prompt the model has cached as it is.
    with talk.watched() as heard:
        save("There are")
        row = talk.question()
        buttons = {it["id"]: it for it in row["tool_call"]["input"]["answers"]}
        if "keep_applying" not in buttons:
            assert not row["tool_call"]["input"]["can_confine"]
            pytest.skip("this computer cannot confine a plugin, so nothing is kept applying")
        button = buttons["keep_applying"]
        talk.answer(row, action=button["action"], input=button["input"])
        talk.told_of(heard, ref, "joined")
        basis = clio.get(f"/v1/sessions/{talk.id}/agent", timeout=120)["prompt_basis"]
        assert basis["pending"] and basis["added"] == ["lab-notes"], basis
        assert "There are 2" in talk.results("Please count them.", "There are")[-1]

        # A change to what the code does applies at the next message, and nobody is asked.
        save("I count")
        assert "I count 2" in talk.results("Please count them.", "I count")[-1]
        assert talk.told_of(heard, ref, "changed")["can_undo"] and talk.questions() == []

    # What the card says is still asked about, and what was accepted goes on meanwhile.
    save("I ask the world", more='network = ["api.example.org"]')
    said = talk.results("Please count them.", " 2")
    online = talk.question()
    assert "I count 2" in said[-1] and lines(online, "added") == ["online"]
    talk.answer(online, action="deny")
    stop = "@hook(On.tool_call, title='Stop it', may=[Power.deny])\ndef stop(ev):\n    pass\n"
    save("I stop it", code=stop, more="hooks = [stop]")
    talk.say("Good evening.")
    power = talk.question()
    talk.ended()
    assert "stops" in lines(power, "added")
    talk.answer(power, action="deny")

    # Turned off, a change to the code alone is asked about again.
    off = httpx.patch(
        f"{clio.url}/v1/plugins/mine",
        json={"ref": ref, "keep_applying": False},
        headers=clio._headers(),
        timeout=120,
    )
    assert off.status_code == 200 and not off.json()["keep_applying"], off.text
    save("I see")
    said = talk.results("Please count them.", " 2")
    code = talk.question()
    assert "I count 2" in said[-1] and code["tool_call"]["input"]["code_changed"]
    assert not any(lines(code, which) for which in ("added", "removed", "changed"))
    talk.answer(code, action="allow")
    assert "I see 2" in talk.results("Please count them.", "I see")[-1]

    # A yes that cannot be carried out is asked again with why.
    text = save("I need", more='requirements = ["clio-has-no-such-package==0.0.1"]')
    talk.say("Good night.")
    needs = talk.question()
    talk.ended()
    talk.answer(needs, action="allow")

    def again() -> dict[str, Any] | None:
        return next((it for it in talk.questions() if it["id"] != needs["id"]), None)

    failed = wait_for(again, 240, f"the question again{clio.explain()}")
    problem = failed["tool_call"]["input"]["problem"]
    assert problem["code"] == "requirements_failed" and problem["message"], problem
    talk.answer(failed, action="deny")

    # CLIO may rewrite the person's own file. They say no: the file is as they left it.
    talk.say("Please rewrite my plugin.")
    mine = talk.question()
    assert mine["tool_call"]["input"]["authored_by_clio"] and "CLIO counts" in file.read_text()
    talk.answer(mine, action="deny")
    talk.ended()
    assert file.read_text(encoding="utf-8") == text and talk.questions() == []
    assert "I see 2" in talk.results("Please count them.", " 2")[-1]

    # A plugin of somebody else's marketplace, not trusted yet: the agent can offer it, and the
    # same card asks. A yes has it here.
    scales = clio.root / "scales"
    scales.mkdir()
    code = notes("Scales", "It weighs").replace("count_notes", "weigh")
    (scales / "plugin.py").write_text(code, encoding="utf-8")
    clio.post("/v1/plugins/marketplaces", {"source": str(scales)}, timeout=120)
    with talk.watched() as heard:
        talk.say("Please weigh this.")
        offered = talk.question()
        shown = offered["tool_call"]["input"]
        assert shown["place"] is None and shown["applies_to"] == "here" and shown["card"]
        talk.answer(offered, action="allow")
        talk.ended()
        assert "weigh" in talk.tools()
        added = talk.told_of(heard, shown["ref"], "joined")
        assert not added["made_here"], added
