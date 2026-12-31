"""Journeys: each port of a pi extension does in a conversation what the extension does in pi.

The nine files of ``examples/pi-ports/``, one case each, all on one server. The person accepts the
file, and a scripted turn shows what makes the port right (the table of "Ports of pi extensions" in
``docs/design/sdk/plugin-platform/hooks-plan.md``). The model is told what to call, so this shows
the mechanism; ``briefs/pi-ports-live.md`` has the runs with a real model beside pi.
"""

from __future__ import annotations

import importlib
import json
import re
import shutil
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import (
    MODEL_ID,
    REPO,
    Clio,
    Model,
    part_text,
    scripted,
    tool_parts,
    tool_turn,
    wait_for,
)

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent
from clio_agent.client import NotFoundError

pytestmark = [pytest.mark.e2e, pytest.mark.timeout(900)]

PORTS = REPO / "examples" / "pi-ports"
STRONG, SMALL = "clio-strong", "clio-small"


@pytest.fixture(scope="module")
def clio(
    tmp_path_factory: pytest.TempPathFactory,
    model: Model,
    folder_for: Callable[[Path], Path],
    workspace_for: Callable[[Path], Path],
) -> Iterator[Clio]:
    """The one server of the ports. One of them restarts it, so it is not the shared one."""

    root = folder_for(tmp_path_factory.mktemp("ports"))
    server = Clio(root, model, workspace=workspace_for(root))
    try:
        server.start()
        yield server
    finally:
        server.close()


@pytest.fixture
def bodies(clio: Clio, monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request a model gets, whole. The model's server lists two more models."""

    seen: list[dict[str, Any]] = []
    answer, listed = scripted.Handler._complete, scripted.Handler._json

    def complete(handler: Any, body: dict[str, Any]) -> None:
        seen.append(body)
        answer(handler, body)

    def three_models(handler: Any, status: int, payload: dict[str, Any]) -> None:
        for key in ("data", "models"):
            if rows := payload.get(key):
                first = json.dumps(rows[0])
                more = [json.loads(first.replace(MODEL_ID, name)) for name in (STRONG, SMALL)]
                payload = {**payload, key: [*rows, *more]}
        listed(handler, status, payload)

    monkeypatch.setattr(scripted.Handler, "_complete", complete)
    monkeypatch.setattr(scripted.Handler, "_json", three_models)
    clio.post("/v1/providers/servers", {"address": clio.model.base_url, "preset_id": "lm_studio"})
    clio.get("/v1/provider-catalog?provider=lm_studio&refresh=true", timeout=120)
    return seen


class Talk:
    """One conversation: what is said in it, and what the person is asked."""

    def __init__(self, clio: Clio, **created: Any) -> None:
        self.clio = clio
        # Naming the model makes the first message wait for the host built at start.
        model = {"provider_id": "lm_studio", "model_id": MODEL_ID}
        body = {"workspace_id": "ws_default", "approval_mode": "bypass", "model": model, **created}
        self.id = clio.post("/v1/sessions", body, timeout=120)["id"]

    def messages(self) -> list[dict[str, Any]]:
        rows = self.clio.get(f"/v1/sessions/{self.id}/messages")["messages"]
        return sorted(rows, key=lambda row: str(row["created_at"]))

    def answers(self) -> list[dict[str, Any]]:
        return [m for m in self.messages() if m["role"] == "assistant" and m.get("stop_reason")]

    def send(self, text: str) -> None:
        body = {"parts": [{"type": "text", "text": text}]}
        self.clio.post(f"/v1/sessions/{self.id}/messages", body, timeout=120)

    def ended(self, answers: int) -> str:
        """Wait until the agent has answered so often; all it said and did in its last turn."""

        def done() -> bool:
            return self.state() == "idle" and len(self.answers()) >= answers

        wait_for(done, 240, f"answer {answers}{self.clio.explain()}")
        return json.dumps(self.answers()[-1]["parts"])

    def say(self, text: str) -> str:
        had = len(self.answers())
        self.send(text)
        return self.ended(had + 1)

    def card(self) -> dict[str, Any]:
        path = f"/v1/permissions?session_id={self.id}&status=pending"
        what = f"a card{self.clio.explain()}"
        (row,) = wait_for(lambda: self.clio.get(path)["permissions"], 120, what)
        return row

    def question(self) -> dict[str, Any]:
        path = f"/v1/questions?session_id={self.id}&status=pending"
        what = f"a question{self.clio.explain()}"
        (row,) = wait_for(lambda: self.clio.get(path)["questions"], 120, what)
        return row

    def answer(self, row: dict[str, Any], option: str, comment: str = "") -> None:
        path = f"/v1/sessions/{self.id}/questions/{row['id']}/answer"
        self.clio.post(path, {"selected_options": [option], "answer": comment})

    def command(self, name: str, after: str = "") -> dict[str, Any]:
        path = f"/v1/sessions/{self.id}/commands/{name}"
        return self.clio.post(path, {"input": after}, timeout=300)["result"]

    def state(self) -> str:
        """What the conversation is doing."""

        return str(self.clio.get(f"/v1/sessions/{self.id}")["status"])

    def status(self) -> str:
        """The line of the plugin beside the message box."""

        lines = self.clio.get(f"/v1/sessions/{self.id}")["metadata"].get("plugin_status") or {}
        return next(iter(lines.values()), "")


def port(clio: Clio, folder: Path, name: str, **settings: Any) -> str:
    """The person saves a port in My plugins, accepts its card and sets ``settings``: its ref."""

    shutil.copy(PORTS / f"{name}.py", folder)
    (row,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert not row["diagnostics"], row["diagnostics"]
    accepted = {"ref": row["ref"], "version": row["waiting"]["version"]}
    clio.post("/v1/plugins/mine/accept", accepted, timeout=120)
    for key, value in settings.items():
        set_to(clio, row["ref"], key, value)
    return str(row["ref"])


def set_to(clio: Clio, ref: str, key: str, value: Any) -> None:
    path = f"{clio.url}/v1/plugins/{ref}/settings/{key}"
    httpx.put(path, json={"value": value}, headers=clio._headers(), timeout=60).raise_for_status()


def replies(user: str, *steps: dict[str, Any]) -> list[dict[str, Any]]:
    """The replies to a message with ``user`` in it, one after the other."""

    return [{"when": {"user": user, "step": n}, "reply": step} for n, step in enumerate(steps)]


def bash(command: str, text: str = "Doing it.") -> dict[str, Any]:
    return {"text": text, "calls": [{"name": "shell_bash", "arguments": {"command": command}}]}


def test_permission_gate(clio: Clio, my_plugins: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    port(clio, my_plugins, "permission_gate")
    runs = clio.workspace / "runs"
    runs.mkdir()
    told = {"text": "I was told: {{tool_result}}"}
    clio.model.play(replies("clear the runs", bash("rm -rf runs"), told))

    # The card comes in the approval mode that approves everything too, as in pi.
    talk = Talk(clio)
    talk.send("clear the runs")
    card = talk.card()
    assert "rm -rf runs" in card["summary"], card
    clio.post(f"/v1/permissions/{card['id']}", {"action": "deny"})
    assert "declined" in talk.ended(1), clio.explain()

    assert runs.is_dir()

    # Nobody is there in a script's run, so there it is refused.
    monkeypatch.setattr(sys, "path", [str(PORTS), *sys.path])
    gate = importlib.import_module("permission_gate")

    class Cleaner(StandardAgent):
        """Clears folders."""

        plugins = [gate.PermissionGate]

    target = Remote(clio.url, token=clio.token)
    try:
        result = Cleaner.run(
            "Please clear the runs.",
            on=target,
            model=LMStudio(MODEL_ID),
            workspace=clio.workspace,
            banner=False,
        )
        assert result.status == "completed", f"{result.error}{clio.explain()}"
        messages = shared_client(target).messages.list(result.session_id)
    finally:
        shared_client(target).close()
    assert "refused" in " ".join(map(part_text, tool_parts(messages, "bash"))), clio.explain()
    assert runs.is_dir()


def test_protected_paths(clio: Clio, my_plugins: Path) -> None:
    port(clio, my_plugins, "protected_paths")
    secret, note = clio.workspace / "app" / ".env", clio.workspace / "app" / "note.md"
    talk = Talk(clio)
    for path in (secret, note):
        arguments = {"path": str(path), "content": "A=1"}
        said = f"write {path.name}"
        clio.model.play(
            tool_turn(said, "write_file", arguments, say="Writing.", then="{{tool_result}}")
        )
        heard = talk.say(said)
        assert ("is protected" in heard) == (path == secret), heard + clio.explain()
        assert path.exists() == (path == note), clio.explain()


def test_tool_override(clio: Clio, my_plugins: Path) -> None:
    for name, text in {"levels.txt": "1.8\n1.9\n2.4\n", ".env": "TOKEN=abc\n"}.items():
        (clio.workspace / name).write_text(text, encoding="utf-8")

    def reads(talk: Talk, **arguments: Any) -> str:
        """What the agent got for a read, without the reference of the call."""

        said = f"read {json.dumps(arguments)}"
        clio.model.play(
            tool_turn(said, "read_file", arguments, say="Reading.", then="{{tool_result}}")
        )
        talk.say(said)
        return re.sub(r"call:[^\s\]\"]+", "", part_text_of(talk.answers()[-1]))

    levels = {"path": str(clio.workspace / "levels.txt"), "offset": 2}
    before = reads(Talk(clio), **levels)
    port(clio, my_plugins, "tool_override")
    talk = Talk(clio)
    assert talk.command("read-log") == {"type": "system_message", "text": "No file was read yet."}
    assert "1.9" in before and "1.8" not in before
    assert reads(talk, **levels) == before, clio.explain()
    refused = reads(talk, path=str(clio.workspace / ".env"))
    assert "holds secrets" in refused and "TOKEN" not in refused, refused
    first, *lines = talk.command("read-log")["text"].splitlines()
    assert first == "The last reads:" and len(lines) == 2, lines
    assert "ALLOWED" in lines[0] and "BLOCKED" in lines[1], lines


def part_text_of(message: dict[str, Any]) -> str:
    """The text of a message."""

    return "\n".join(p.get("text") or "" for p in message["parts"] if p["type"] == "text")


def test_input_transform(clio: Clio, my_plugins: Path, bodies: list[dict[str, Any]]) -> None:
    port(clio, my_plugins, "input_transform")
    clio.model.play([{"when": {"user": "What is a flux?"}, "reply": {"text": "A flow."}}])
    talk = Talk(clio)
    assert "A flow." in talk.say("?quick What is a flux?"), clio.explain()
    asked = "Respond briefly in 1-2 sentences: What is a flux?"
    assert asked in json.dumps(bodies) and "?quick" not in json.dumps(bodies)
    count = len(bodies)
    assert "pong" in talk.say("ping"), clio.explain()
    assert len(bodies) == count, "a model was asked for the answer to ping"


def test_plan_mode(clio: Clio, my_plugins: Path, bodies: list[dict[str, Any]]) -> None:
    port(clio, my_plugins, "plan_mode")
    noted = clio.workspace / "levels.md"
    plan = "Plan:\n1. Write the levels down\n2. Say which rose"
    write = {"name": "fs_write_file", "arguments": {"path": str(noted), "content": "2.4"}}
    # What a plugin follows a turn up with is no message of the person's: the model reads it
    # among CLIO's own words.
    carry = {"system": "Execute the plan."}
    clio.model.play(
        [
            *replies("go on", {"text": "Both rose. [DONE:2]"}),
            {
                "when": {**carry, "after_tool": "fs_write_file"},
                "reply": {"text": "The first step stands."},
            },
            {"when": carry, "reply": {"text": "Written. [DONE:1]", "calls": [write]}},
            {"when": {"system": "say the units"}, "reply": {"text": f"{plan} in metres"}},
            *replies("look at the levels", bash("touch sneaky.txt"), {"text": plan}),
        ]
    )

    def asked() -> list[dict[str, Any]]:
        return [body for body in bodies if body.get("tools")]

    talk = Talk(clio)
    # The command is the first act of the conversation: no model has answered in it yet.
    assert "Plan mode is on" in talk.command("plan")["text"] and talk.status() == "Planning"
    talk.send("look at the levels")
    row = talk.question()
    assert talk.state() == "waiting_user", clio.explain()
    offered = {tool["function"]["name"] for tool in asked()[0]["tools"]}
    assert "fs_read_file" in offered and not offered & {"fs_write_file", "fs_edit_file"}
    assert "[PLAN MODE ACTIVE]" in json.dumps(asked()[0]["messages"])
    assert "Plan mode: this command" in json.dumps(asked()[-1]["messages"]), clio.explain()
    assert not (clio.workspace / "sneaky.txt").exists() and talk.status() == "Planning"

    # The person refines the plan first, then has it carried out.
    assert "1. [ ] Write the levels down" in row["prompt"], row
    carry_out, stay, refine = [option["value"] for option in row["options"]]
    assert stay == "Stay in plan mode", row
    talk.answer(row, refine, "say the units")
    row = talk.question()
    assert "Say which rose in metres" in row["prompt"], row
    count = len(asked())
    talk.answer(row, carry_out)
    talk.ended(4)
    carried = asked()[count:]
    assert noted.read_text(encoding="utf-8") == "2.4", clio.explain()
    assert "fs_write_file" in {tool["function"]["name"] for tool in carried[0]["tools"]}
    assert "[PLAN MODE ACTIVE]" not in json.dumps([body["messages"] for body in carried])
    assert talk.status() == "1/2 steps done"

    clio.stop()
    clio.start()
    assert "1. [x] Write the levels down" in talk.command("todos")["text"]
    count = len(asked())
    heard = talk.say("go on")
    left = "Remaining steps:\n2. Say which rose in metres"
    assert left in "".join(map(message_text, asked()[count]["messages"])), clio.explain()
    assert "Plan complete: Write the levels down" in heard, heard
    assert talk.status() == ""
    assert "Plan mode is on" in talk.command("plan")["text"] and talk.status() == "Planning"


def message_text(message: dict[str, Any]) -> str:
    content = message["content"] or ""
    return content if isinstance(content, str) else "".join(p.get("text", "") for p in content)


def test_custom_compaction(clio: Clio, my_plugins: Path, bodies: list[dict[str, Any]]) -> None:
    ref = port(clio, my_plugins, "custom_compaction")
    with clio.client() as client:
        (role,) = client.plugins.settings(ref).roles
        assert (role.name, role.model) == ("summary", None)
        with pytest.raises(NotFoundError):
            client.plugins.set_role(ref, "summaries", f"lm_studio/{SMALL}")
        (role,) = client.plugins.set_role(ref, "summary", f"lm_studio/{SMALL}").roles
        assert role.model == f"lm_studio/{SMALL}"
    clio.model.play(
        [
            {"when": {"user": "<conversation>"}, "reply": {"text": "The small one's summary."}},
            {"when": {"user": "being compacted"}, "reply": {"text": "CLIO's own summary."}},
            {"when": {"user": "how high"}, "reply": {"text": "2.4 metres."}},
            {"when": {"user": "and then"}, "reply": {"text": "It fell."}},
        ]
    )
    talk = Talk(clio)
    for _ in range(2):  # the last turn stays as it is
        talk.say("how high is the river")
    clio.post(f"/v1/sessions/{talk.id}/compact", {}, timeout=120)
    (request,) = [body for body in bodies if "<conversation>" in json.dumps(body["messages"])]
    assert request["model"] == SMALL, clio.explain()
    assert "how high is the river" in json.dumps(request["messages"])
    talk.say("and then")
    context = json.dumps(bodies[-1]["messages"])
    assert "The small one's summary." in context and "CLIO's own summary" not in context
    assert bodies[-1]["model"] == MODEL_ID


def test_trigger_compact(clio: Clio, my_plugins: Path, bodies: list[dict[str, Any]]) -> None:
    port(clio, my_plugins, "trigger_compact")
    clio.model.play(
        [
            {"when": {"user": "being compacted"}, "reply": {"text": "The summary."}},
            *replies("start small", {"text": "Small."}),
            *replies("count far", bash("seq 1 1500"), {"text": "Counted."}),
            *replies("once more", {"text": "Again."}),
        ]
    )
    talk = Talk(clio)
    talk.say("start small")
    used = scripted._tokens(bodies[-1]["messages"])
    (row,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    set_to(clio, row["ref"], "threshold", used + 500)

    def summaries() -> list[dict[str, Any]]:
        return [b for b in bodies if "being compacted" in message_text(b["messages"][-1])]

    talk.say("start small")
    assert not summaries(), "compacted below the size"
    talk.say("count far")
    talk.say("once more")
    assert len(summaries()) == 1, clio.explain()
    assert "The summary." in json.dumps(bodies[-1]["messages"]), clio.explain()

    talk.say("once more")
    said = talk.command("trigger-compact", "the river levels")
    assert said == {"type": "system_message", "text": "The conversation was compacted."}, said
    assert "the river levels" in json.dumps(summaries()[-1]["messages"])


def test_jev_router(clio: Clio, my_plugins: Path, bodies: list[dict[str, Any]]) -> None:
    port(
        clio,
        my_plugins,
        "jev_router",
        complex_model=f"lm_studio/{STRONG}",
        standard_model=f"lm_studio/{MODEL_ID}",
        implementation_model=f"lm_studio/{SMALL}",
    )
    path = clio.workspace / "router.md"
    write = {"name": "fs_write_file", "arguments": {"path": str(path), "content": "done"}}
    clio.model.play(
        [
            {"when": {"system": "How demanding is"}, "reply": {"text": "complex"}},
            *replies(
                "redesign the cache",
                bash("ls"),
                {"text": "Editing.", "calls": [write]},
                {"text": "It is done."},
            ),
            *replies("and the tests", {"text": "They pass."}),
        ]
    )
    talk = Talk(clio)
    talk.say("redesign the cache")
    talk.say("and the tests")
    rated = [body for body in bodies if "How demanding is" in json.dumps(body["messages"])]
    assert len(rated) == 1 and "redesign the cache" in json.dumps(rated[0]["messages"])
    ours = [body["model"] for body in bodies if body.get("tools")]
    assert ours == [STRONG, STRONG, SMALL, SMALL], clio.explain()


def test_git_checkpoint(clio: Clio, my_plugins: Path) -> None:
    port(clio, my_plugins, "git_checkpoint")
    code = clio.workspace / "model.py"
    code.write_text("first\n", encoding="utf-8")
    who = ["-c", "user.name=a", "-c", "user.email=a@b.test", "-c", "commit.gpgsign=false"]
    for words in (["init", "-q"], ["add", "model.py"], ["commit", "-qm", "first"]):
        subprocess.run(["git", *who, *words], cwd=clio.workspace, check=True)  # noqa: S603, S607
    code.write_text("mine\n", encoding="utf-8")  # not committed when the turn starts
    clio.model.play(
        [
            *replies("rewrite it", bash("echo theirs > model.py"), {"text": "Rewritten."}),
            *replies("once again", bash("echo again > model.py"), {"text": "And again."}),
        ]
    )
    talk = Talk(clio)
    talk.say("rewrite it")
    ran = clio.get(f"/v1/hooks?session_id={talk.id}")["recent_invocations"]
    assert not [row["message"] for row in ran if row["status"] == "failed"], clio.explain()
    talk.say("once again")
    assert code.read_text(encoding="utf-8") == "again\n", clio.explain()

    def back(action: str, option: int, **where: Any) -> str:
        """Fork or rewind, answer with the option, and say what is in the file then."""

        with ThreadPoolExecutor() as beside:
            path = f"/v1/sessions/{talk.id}/{action}"
            done = beside.submit(lambda: clio.post(path, where, timeout=300))
            row = talk.question()
            assert "Restore the files" in row["prompt"], row
            talk.answer(row, row["options"][option]["value"])
            done.result()
        return code.read_text(encoding="utf-8")

    # A fork keeps the turn it is made from, so the files are those that turn left.
    first = talk.answers()[0]["id"]
    assert back("fork", 1, at_message_id=first) == "again\n", clio.explain()
    assert back("fork", 0, at_message_id=first) == "theirs\n", clio.explain()
    # A rewind to the message takes its turn away, and what the turn did with it.
    asked = next(m["id"] for m in talk.messages() if m["role"] == "user")
    assert back("rewind", 0, message_id=asked, include_target=True) == "mine\n", clio.explain()
