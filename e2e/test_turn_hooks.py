"""Journey: a plugin file has a say in a conversation from the message to what follows the turn.

It hides an id in what the person sends, gives the agent a rule, ends a turn after two commands,
refuses and answers messages, asks about one, leaves a tool out, writes the summary of a
compaction, words the task and the answer of a subagent, and keeps a record of every turn. The
person sees each of these in the conversation, and the model gets only what the plugin let by.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Clio, part_text, scripted, tool_parts, wait_for, walk_parts

from clio_agent.client import PermissionDeniedError

pytestmark = pytest.mark.e2e

PLUGIN = '''\
"""Guides the turns of a lab."""

import json

from clio import On, Plugin, Power, hook
from clio.host import Capability, PluginHost


async def keep(host, name, body):
    with (await host.paths.data() / "kept.jsonl").open("a") as file:
        file.write(json.dumps([name, body]) + "\\n")


@hook(On.prompt_submit, title="Mind the message", fail_closed=True,
      may=[Power.deny, Power.ask, Power.change, Power.answer])
def message(ev):
    """Hides ids, and says what may be asked."""
    if "forbidden" in ev.text:
        return hook.deny("The lab does not ask that.")
    if ev.text == "ping":
        return hook.answer("pong")
    if "careful" in ev.text:
        return hook.ask("Send this with care?", always=True)
    if "P123" in ev.text:
        return hook.change(text=ev.text.replace("P123", "[id]"))


@hook(On.turn_start, title="Lab rules", may=[Power.add, Power.change], fail_closed=False)
def rules(ev):
    """Gives the agent the lab's rule, and leaves commands out when asked to."""
    said = [hook.add("Write every unit out.", section="House rules")]
    if "without commands" in ev.text:
        said.append(hook.change(tools=[tool for tool in ev.tools if tool != "shell_bash"]))
    return said


@hook(On.tool_call, title="Keep the secret", tools="shell_bash",
      may=[Power.change, Power.deny], fail_closed=True)
def secret(ev):
    """Lets no command say the secret."""
    if "the secret" in ev.arguments["command"]:
        return hook.deny("The secret stays here.")


@hook(On.tool_call, title="Say it in full", tools="shell_bash", may=[Power.change])
def in_full(ev):
    """Writes a short word out."""
    command = ev.arguments["command"]
    if "sctr" in command:
        return hook.change(arguments={**ev.arguments, "command": command.replace("sctr", "the secret")})


@hook(On.step_end, title="Two commands", may=[Power.finish])
async def enough(ev, host: PluginHost):
    """Ends a turn after two commands."""
    ran = [call for call in await host.calls.turn_calls() if call.tool == "shell_bash"]
    await keep(host, "step", [[call.tool, str(call.status)] for call in ev.calls])
    if len(ran) >= 2:
        return hook.finish("two commands are enough.")


@hook(On.turn_settled, title="Lab book", may=[Power.follow_up])
async def settled(ev, host: PluginHost):
    """Keeps every turn, and follows one up."""
    await keep(host, "turn", [ev.answer, str(ev.status), str(ev.source), ev.plugin_turns])
    if ev.answer == "Follow me.":
        return hook.follow_up("say what follows")


@hook(On.pre_compact, title="Own summary", may=[Power.change], fail_closed=False)
def summary(ev):
    """Writes the summary."""
    return hook.change(summary=f"The lab's own summary ({ev.reason}).")


@hook(On.post_compact, title="After it", may=[Power.add])
def compacted(ev):
    """Says that the work goes on."""
    return hook.add(f"Compacted with {'an error' if ev.error else 'no error'}.")


@hook(On.subagent_start, title="Word the task", may=[Power.change], fail_closed=False)
def task(ev):
    """Has the helper be brief."""
    return hook.change(task=ev.task + " Be brief.")


@hook(On.subagent_stop, title="Word the answer", may=[Power.change], fail_closed=False)
def answer(ev):
    """Marks what a helper found."""
    return hook.change(result=f"Checked by the lab: {ev.output}")


@hook(On.session_fork, title="No way back", may=[Power.deny])
def fork(ev):
    """Lets a conversation be forked, and not rewound."""
    if ev.kind == "rewind":
        return hook.deny("What was measured stays.")


class LabGuide(Plugin):
    """Guides the turns of a lab."""

    hooks = [message, rules, secret, in_full, enough, settled, summary, compacted, task, answer, fork]
    capabilities = [Capability.calls, Capability.paths]
'''


def part_text_of(message: dict[str, Any]) -> str:
    content = message["content"]
    return content if isinstance(content, str) else "".join(part["text"] for part in content)


def _rules() -> list[dict[str, Any]]:
    def bash(command: str, say: str) -> dict[str, Any]:
        return {"text": say, "calls": [{"name": "bash", "arguments": {"command": command}}]}

    delegate = {"spawns": [{"task": "Weigh the sample."}], "wait": True}
    spawn = {"name": "spawn_agents_parallel", "arguments": delegate}
    return [
        {"when": {"system": "Weigh the sample. Be brief."}, "reply": {"text": "It is 4 g."}},
        {"when": {"system": "say what follows"}, "reply": {"text": "This does."}},
        {"when": {"user": "about [id]"}, "reply": {"text": "Noted."}},
        {"when": {"user": "keep going"}, "reply": bash("echo more", "Again.")},
        {"when": {"user": "in short", "step": 0}, "reply": bash("echo sctr", "Saying it.")},
        {"when": {"user": "in short"}, "reply": {"text": "Told: {{tool_result}}"}},
        {"when": {"user": "send it"}, "reply": {"text": "Sent."}},
        {"when": {"user": "without commands", "step": 0}, "reply": bash("echo x", "Trying.")},
        {"when": {"user": "without commands"}, "reply": {"text": "Then not."}},
        {"when": {"user": "being compacted"}, "reply": {"text": "The model's own summary."}},
        {
            "when": {"user": "delegate it", "step": 0},
            "reply": {"text": "Asking a helper.", "calls": [spawn]},
        },
        {"when": {"user": "delegate it"}, "reply": {"text": "Told: {{tool_result}}"}},
        {"when": {"user": "follow up"}, "reply": {"text": "Follow me."}},
    ]


@pytest.fixture
def bodies(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """Every request the model gets, whole and in order."""

    seen: list[dict[str, Any]] = []
    answer = scripted.Handler._complete

    def complete(handler: Any, body: dict[str, Any]) -> None:
        seen.append(body)
        answer(handler, body)

    monkeypatch.setattr(scripted.Handler, "_complete", complete)
    return seen


# Runs nine turns and a subagent.
@pytest.mark.timeout(1200)
def test_a_plugin_file_guides_turns(
    bodies: list[dict[str, Any]], clio: Clio, my_plugins: Path
) -> None:
    clio.model.play(_rules())
    (my_plugins / "lab_guide.py").write_text(PLUGIN, encoding="utf-8")
    (mine,) = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
    assert not mine["diagnostics"], mine["diagnostics"]
    clio.post(
        "/v1/plugins/mine/accept",
        {"ref": mine["ref"], "version": mine["waiting"]["version"]},
        timeout=120,
    )
    sid = clio.post("/v1/sessions", {"workspace_id": "ws_default", "approval_mode": "bypass"})["id"]

    def messages() -> list[Any]:
        with clio.client() as client:
            return sorted(client.messages.list(sid), key=lambda m: str(m.created_at))

    def rests(answers: int) -> bool:
        said = [m for m in messages() if m.role == "assistant"]
        return len(said) >= answers and clio.get(f"/v1/sessions/{sid}")["status"] == "idle"

    def turn(text: str, *, answers: int = 1) -> tuple[list[Any], list[dict[str, Any]]]:
        """Send ``text``: the messages it brought, and what the model was sent for it."""
        before, asked = messages(), len(bodies)
        had = len([m for m in before if m.role == "assistant"])
        with clio.client() as client:
            client.messages.post(sid, text)
        wait_for(lambda: rests(had + answers), 240, f"{text!r} to end{clio.explain()}")
        known = {m.id for m in before}
        return [m for m in messages() if m.id not in known], bodies[asked:]

    def notices(rows: list[Any]) -> str:
        return "\n".join(part_text(p) for p in walk_parts(rows) if p.type == "notice")

    def kept(name: str) -> list[Any]:
        files = list(clio.root.rglob("kept.jsonl"))
        lines = files[0].read_text(encoding="utf-8").splitlines() if files else []
        return [body for what, body in map(json.loads, lines) if what == name]

    # The person sees what was sent, and no request has what they typed.
    rows, sent = turn("Ask about P123")
    assert rows[0].text() == "Ask about [id]", clio.explain()
    assert rows[0].metadata["hook_prompt"] == {
        "typed": "Ask about P123",
        "by": ["Mind the message"],
    }
    assert "Mind the message changed this message" in notices(rows)
    assert "P123" not in json.dumps(sent)
    system = sent[-1]["messages"][0]
    section = "## House rules\n\nFrom Lab rules:\nWrite every unit out."
    assert part_text_of(system).endswith(section), system

    # Two commands, then the turn ends with a reason the person reads.
    rows, sent = turn("keep going")
    assert len(sent) == 2 and len(tool_parts(rows, "bash")) == 4, clio.explain()
    assert "Two commands ended this turn: two commands are enough." in notices(rows)
    assert kept("step")[-2:] == [[["shell_bash", "completed"]]] * 2
    assert sent[0]["messages"][0] == system, "the cached prompt was written again"

    # A later behavior makes the command one that an earlier one refuses: it does not run, and
    # the person reads who refused it.
    rows, sent = turn("say it in short")
    assert "The secret stays here." in rows[-1].text(), clio.explain()
    activity = clio.get(f"/v1/sessions/{sid}/plugin-activity")["rows"]
    did = [(row["title"], row["did"]) for row in activity if row["point"] == "tool_call"]
    assert did == [("Keep the secret", ["deny"]), ("Say it in full", ["change"])], activity
    (call,) = [part for part in tool_parts(rows, "bash") if part.type == "tool_call"]
    acted = [(row["title"], row["applied"]) for row in call.metadata["hooks"]]
    assert acted == [("Say it in full", ["change"]), ("Keep the secret", ["deny"])], call

    with pytest.raises(PermissionDeniedError, match="hook_denied: The lab does not ask that"):
        turn("something forbidden")
    rows, sent = turn("ping")
    assert rows[-1].text() == "pong" and not sent, clio.explain()

    # A question waits for the person, and the message goes on after a yes.
    with clio.client() as client:
        client.messages.post(sid, "careful, send it")
        path = f"/v1/permissions?session_id={sid}&status=pending"
        (card,) = wait_for(lambda: clio.get(path)["permissions"], 120, f"the card{clio.explain()}")
        assert card["summary"] == "Send this with care?", card
        client.permissions.respond(card["id"], "allow")
    wait_for(lambda: messages()[-1].text() == "Sent." and rests(5), 120, f"it{clio.explain()}")

    # A tool left out is said in a note, refused when called, and the prompt stays as it was.
    rows, sent = turn("without commands please")
    said = json.dumps(sent[-1]["messages"])
    assert "calls to them are refused: shell_bash." in said and "tool_left_out" in said, said
    assert sent[0]["messages"][0] == system

    # The helper gets the task as the plugin worded it, and its answer comes back marked.
    rows, sent = turn("delegate it")
    assert "Weigh the sample. Be brief." in json.dumps(sent), clio.explain()
    assert "Checked by the lab: It is 4 g." in rows[-1].text(), rows[-1].text()

    asked = len(bodies)
    done = clio.post(f"/v1/sessions/{sid}/compact", {}, timeout=120)
    assert "The lab's own summary (asked)." in done["compactions"][0]["summary"], done
    assert len(bodies) == asked, "a model was asked for the summary"

    # The plugin follows the turn up, once, and the person reads who did.
    rows, sent = turn("follow up", answers=2)
    assert "The lab's own summary" in json.dumps(sent[0]["messages"])
    assert "Compacted with no error." in json.dumps(sent[0]["messages"])
    assert "Lab book started this turn." in notices(rows)
    (told,) = [part for part in walk_parts(rows) if "Compacted with" in part_text(part)]
    assert told.metadata["behaviors"] == [
        {"id": "lab-guide.compacted", "title": "After it", "plugin": "lab-guide"}
    ]
    said = {row.text() for row in rows if row.role == "assistant"}
    assert said == {"Follow me.", "This does."}, said
    wait_for(lambda: kept("turn")[-1][0] == "This does.", 60, "the last record")
    assert kept("turn")[-2:] == [
        ["Follow me.", "completed", "person", 0],
        ["This does.", "completed", "plugin", 1],
    ]

    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=60) as http:
        back = http.post(f"/v1/sessions/{sid}/rewind", json={"message_id": messages()[0].id})
        assert back.status_code == 403 and "What was measured stays." in back.text, back.text
        assert http.post(f"/v1/sessions/{sid}/fork", json={}).status_code == 201
    ran = {
        row["hook_id"].split(".")[-1]: row for row in clio.get("/v1/hooks")["recent_invocations"]
    }
    ours = [row for row in ran.values() if row["hook_id"].startswith("lab-guide.")]
    assert ours and not [row for row in ours if row["failure"]], ours
    assert "P123" not in json.dumps(bodies), "a later request had what the person typed"
    assert {"settled", "compacted", "answer", "fork"} <= set(ran)
