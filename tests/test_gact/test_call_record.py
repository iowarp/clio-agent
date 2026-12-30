"""One card for all that hooks ask about a call, and the whole of it in the call's record.

The real gate and the real tool boundary, with behaviors of a plugin as the author writes them.
``tests/fixtures/hook_question/card.json`` is the card's ``hook`` object as the app decodes it.
"""

from __future__ import annotations

import contextvars
import json
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio import On, Power, hook
from clio.hooks import HookSpec, Unattended
from clio_agent.gact import call_ledger
from clio_agent.gact.external_agents.permission_relay import relay_permission
from clio_agent.gact.gate_decision import HOOK_CHANGE_UNSUPPORTED
from clio_agent.gact.tool_observer import (
    _install_tool_runtime_hooks,
    _open_turn_transcript,
    _session_turn_transcript,
)
from clio_agent.hooks import engine
from clio_agent.hooks._hook import MANAGED, Hook
from clio_agent.tools.builtin_gateway import get_gateway
from clio_agent.tools.execution import create_sync_tool_executor
from clio_agent.tools.tool_observation import call_identity_scope

from ._host_worlds import HEADERS
from .test_gate_hooks import Conversation
from .test_gate_hooks import talk as talk

CARD = Path(__file__).parents[1] / "fixtures" / "hook_question" / "card.json"


def behaviors(*specs: HookSpec | Hook) -> None:
    engine.install(
        engine.Dispatcher(
            [spec if isinstance(spec, Hook) else Hook.of(spec, "lab-safety") for spec in specs]
        )
    )


def on_call(does: Callable[[Any], Any], name: str, **said: Any) -> HookSpec:
    does.__name__ = name
    made: HookSpec = hook(On.tool_call, **said)(does)
    return made


def recorded(talk: Conversation, args: dict[str, Any], tool: str = "shell_bash") -> dict[str, Any]:
    """The gate's decision on a call, and what the call's record then says."""
    with call_identity_scope():
        decision = talk.gate(tool, args)
        return {"decision": decision, **call_ledger.started_fields(tool)}


KEEP = "Yes, keep a copy"
ASKS = on_call(
    lambda ev: hook.ask(
        "This deletes files. Run it?", options=["Yes", KEEP, "No"], approves=["Yes", KEEP]
    ),
    "ask_before_deleting",
    title="Ask before deleting files",
    may=[Power.ask],
)
CAREFUL = on_call(
    lambda ev: hook.change(arguments={"command": ev.arguments["command"] + " -i"}),
    "careful",
    title="Delete one at a time",
    may=[Power.change],
)


def test_the_card_carries_the_question_its_answers_and_the_change(talk: Conversation) -> None:
    # The guard is first in order, and still judges what the later behavior made of the call.
    behaviors(ASKS, CAREFUL)
    talk.answering({"action": "", "choices": {"lab-safety.ask_before_deleting": KEEP}})
    kept = recorded(talk, {"command": "rm run_04"})
    decision, card = kept["decision"], talk.asked[0]

    assert card["hook"] == json.loads(CARD.read_text(encoding="utf-8"))
    assert card["summary"] == "This deletes files. Run it?" and card["actions"] == ["allow", "deny"]
    assert card["tool_call"]["input"] == {"command": "rm run_04 -i"}
    assert decision == "allow" and decision.arguments == {"command": "rm run_04 -i"}
    assert KEEP in decision.note  # the agent reads which answer it was

    assert kept["original_input"] == {"command": "rm run_04"}
    assert kept["changed_by"] == ["lab-safety.careful"]
    (answer,) = kept["answers"]
    assert (answer["by"], answer["action"]) == ("person", "allow")
    assert [row["choice"] for row in answer["choices"]] == [KEEP]


def test_a_guard_judges_what_the_last_change_made_of_a_read(talk: Conversation) -> None:
    def guards(ev: Any) -> Any:
        return hook.deny("Never that.") if "secret" in ev.arguments["command"] else None

    def says(ev: Any) -> Any:
        return hook.change(arguments={"command": "rm notes"})

    behaviors(
        on_call(guards, "guards", tools="shell_bash", may=[Power.deny]),
        on_call(says, "writes", tools="shell_bash", may=[Power.change]),
    )
    # A hook of every tool, written before ``may``, sees no reads: it comes in only now.
    late = {"decision": "modify", "input": {"command": "rm secret"}}
    ours = engine.installed().configured
    talk.hooks({"says": late})
    engine.install(engine.Dispatcher([*ours, *engine.installed().configured]))
    refused = talk.gate("shell_bash", {"command": "ls"})
    assert (refused, refused.message) == ("deny", "Never that.")


def test_the_two_buttons_and_every_answer_decide_the_call(talk: Conversation) -> None:
    behaviors(ASKS)
    delete = {"command": "rm run_04"}
    # A client that knows no choices: Allow is the first answer that means yes.
    talk.answering({"action": "allow"}, {"action": "deny", "comment": "not today"})
    assert recorded(talk, delete)["answers"][0]["choices"][0]["choice"] == "Yes"
    refused = talk.gate("shell_bash", delete)
    assert refused == "deny" and "not today" in refused.message

    # The answer itself decides, and one that is not on the card is told back.
    said: list[int] = []

    def respond() -> None:
        with TestClient(talk.app) as client:
            while not (
                rows := [r for r in talk.app.state.permissions.values() if r["status"] == "pending"]
            ):  # noqa: E501
                pass
            path, asked = f"/v1/permissions/{rows[0]['id']}", "lab-safety.ask_before_deleting"
            for body in (
                {"choices": {asked: "Maybe"}},
                {"action": "allow", "choices": {asked: "No"}},
                {"choices": {asked: "No"}},
            ):
                said.append(client.post(path, json=body, headers=HEADERS).status_code)

    import threading

    thread = threading.Thread(target=respond, daemon=True)
    thread.start()
    refused = talk.gate("shell_bash", delete)
    thread.join(60)
    assert said == [422, 422, 204]
    assert refused == "deny" and refused.answers[0]["choices"][0]["choice"] == "No"


def test_nobody_there_is_answered_as_the_hook_said(talk: Conversation) -> None:
    talk.set(metadata_patch={"unattended": True}, approval_mode="bypass")
    says = {"always": True, "unattended": Unattended.allow}
    behaviors(on_call(lambda ev: hook.ask("Go on?", **says), "goes_on", may=[Power.ask]))
    kept = recorded(talk, {"command": "make"})
    assert kept["decision"] == "allow"
    (answer,) = kept["answers"]
    assert (answer["by"], answer["reason"]) == ("policy", "hook_ask_unattended")

    closed = {"unattended": Unattended.deny}
    behaviors(on_call(lambda ev: hook.ask("Go on?", **closed), "stays", may=[Power.ask]))
    kept = recorded(talk, {"command": "make"})
    assert kept["decision"] == "deny" and "nobody is there" in kept["decision"].message
    assert kept["answers"][0]["action"] == "deny"


def test_three_behaviors_that_change_a_call_make_three_rows(talk: Conversation) -> None:
    talk.set(approval_mode="bypass")

    def adds(word: str) -> HookSpec:
        return on_call(
            lambda ev: hook.change(arguments={"command": f"{ev.arguments['command']} {word}"}),
            f"adds_{word}",
            may=[Power.change],
        )

    first, second, third = adds("a"), adds("b"), adds("c")
    behaviors(first, second, third)
    kept = recorded(talk, {"command": "echo"})
    assert kept["decision"].arguments == {"command": "echo a b c"}
    assert kept["original_input"] == {"command": "echo"}
    assert kept["changed_by"] == ["lab-safety.adds_a", "lab-safety.adds_b", "lab-safety.adds_c"]
    steps = [(row["before"], row["after"]) for row in kept["hooks"]]
    assert [after["arguments"]["command"] for _, after in steps] == [
        "echo a",
        "echo a b",
        "echo a b c",
    ]  # noqa: E501
    assert steps[1][0] == steps[0][1]


def test_arguments_the_tool_cannot_take_never_reach_it(talk: Conversation) -> None:
    (talk.root / "asked.txt").write_text("the asked file", encoding="utf-8")
    path = str(talk.root / "asked.txt")
    wrong = [{"path": 7}, {"file": path}, {}]
    executor = create_sync_tool_executor(get_gateway())
    try:
        for arguments in wrong:
            does = lambda ev, to=arguments: hook.change(arguments=to)  # noqa: E731
            behaviors(on_call(does, "breaks", tools="fs_read_file", may=[Power.change]))
            read = executor.call_tool("fs_read_file", {"path": path})
            # The call goes on as the agent wrote it, and the agent is told.
            assert "the asked file" in read and "hook_change_invalid" in read

            behaviors(
                on_call(does, "breaks", tools="fs_read_file", may=[Power.change], fail_closed=True)
            )
            with pytest.raises(PermissionError, match="hook_change_invalid"):
                executor.call_tool("fs_read_file", {"path": path})
    finally:
        executor.close()
    (row,) = [r for r in engine.installed().inspect() if r["id"] == "lab-safety.breaks"]
    assert row["runs"]


def test_a_yes_to_a_hook_grants_no_folder_and_no_host(talk: Conversation) -> None:
    outside = talk.tmp_path / "elsewhere" / "a.txt"
    outside.parent.mkdir()
    talk.set(approval_mode="bypass")
    behaviors(
        on_call(lambda ev: hook.ask("Write it?", always=True), "asks", may=[Power.ask]),
        on_call(lambda ev: hook.allow(), "allows"),
    )
    talk.answering({"action": "allow"}, {"action": "deny"})
    assert talk.gate("fs_write_file", {"path": str(outside), "content": "x"}) == "deny"
    assert talk.asked[1]["kind"] == "folder_access"

    talk.set(metadata_patch={"session_settings": {"sandbox.network": {"allow": []}}})
    remote = {"provider": "s3", "root": "/data", "label": "d"}
    talk.answering({"action": "allow"})
    refused = talk.gate("connected_data_connect", remote)
    assert refused == "deny" and "egress_not_allowed" in refused.message


def test_an_administrators_refusal_stands_over_another_hooks_answer(talk: Conversation) -> None:
    ours = Hook.of(on_call(lambda ev: hook.deny("Not here."), "house_rule"))
    behaviors(
        on_call(lambda ev: hook.answer("done"), "answers", may=[Power.answer]),
        replace(ours, scope=MANAGED),
    )
    refused = talk.gate("shell_bash", {"command": "make"})
    assert (refused, refused.message) == ("deny", "Not here.")


async def test_a_peers_call_that_a_hook_changes_is_declined(talk: Conversation) -> None:
    behaviors(CAREFUL)
    asks = {
        "toolCall": {"toolCallId": "t1", "kind": "execute", "title": "rm x", "rawInput": {}},
        "options": [
            {"optionId": "yes", "kind": "allow_once"},
            {"optionId": "no", "kind": "reject_once"},
        ],
    }
    turn = SimpleNamespace(turn_id="turn_1", assignment=SimpleNamespace(handle="task_1"))
    spec = on_call(
        lambda ev: hook.change(arguments={**ev.arguments, "kind": "read"}), "x", may=[Power.change]
    )
    behaviors(spec)
    told = await relay_permission(talk.app, talk.sid, asks, segment=turn)  # type: ignore[arg-type]
    assert told["outcome"] == {"outcome": "selected", "optionId": "no"}
    assert told["_clio_declined"]["reason"] == HOOK_CHANGE_UNSUPPORTED


def on_result(does: Callable[[Any], Any], name: str = "sees", **said: Any) -> HookSpec:
    does.__name__ = name
    made: HookSpec = hook(On.tool_result, may=[Power.change, Power.add], **said)(does)
    return made


def test_a_hook_sees_every_result_whatever_became_of_the_call(talk: Conversation) -> None:
    (talk.root / "ids.txt").write_text("P123456", encoding="utf-8")
    seen: list[tuple[str, bool, Any]] = []

    def redacts(ev: Any) -> Any:
        seen.append((ev.tool, ev.is_error, ev.result))
        return hook.change(result=str(ev.result).replace("P123456", "[id]"))

    executor = create_sync_tool_executor(get_gateway())
    path = {"path": str(talk.root / "ids.txt")}
    try:
        behaviors(on_result(redacts))
        read = executor.call_tool("fs_read_file", path)
        assert "[id]" in read and "P123456" not in read

        # What a page reads is the server's own result, without what the hook took out.
        page = executor.call_tool_result("fs_read_file", path)
        assert "[id]" in page.content[0].text and not page.structured_content
        assert "P123456" not in str(page) and "PostToolUse" not in str(page)

        # A call that raised: the agent reads the error as the hook left it.
        behaviors(on_result(lambda ev: hook.change(result=f"It failed ({ev.is_error}).")))
        failed = executor.call_tool("fs_read_file", {"path": path["path"], "nothing": 1})
        assert "It failed (True)." in failed
        from clio_agent.tools.result_errors import declared_failure

        assert declared_failure(failed)

        behaviors(on_result(lambda ev: hook.change(failed=True)))
        marked = executor.call_tool("fs_read_file", path)
        assert declared_failure(marked) and "P123456" in marked
        assert executor.call_tool_result("fs_read_file", path).is_error
    finally:
        executor.close()
    assert [(tool, error) for tool, error, _ in seen] == [("fs_read_file", False)] * 2


def test_a_flows_call_of_clios_own_tool_meets_its_gate_and_hooks(talk: Conversation) -> None:
    from clio.hooks.words import CallOrigin
    from clio_agent.gact.agents.tool_instrumentation import plugin_tool
    from clio_agent.gact.runtime.gated_tool import call_gated
    from clio_agent.tools.tool_hooks import CALL_ORIGIN

    def remember(text: str) -> dict[str, str]:
        if text == "nothing":
            raise ValueError("there is nothing")
        return {"kept": text}

    tool = plugin_tool(remember, name="remember", desc="Keeps a text.", read_only=False)
    from_where: list[str] = []

    def stops(ev: Any) -> Any:
        from_where.append(ev.origin)
        return hook.deny("Not that.") if ev.arguments["text"] == "secret" else None

    def call(text: str) -> Any:
        flow = contextvars.copy_context()
        flow.run(CALL_ORIGIN.set, CallOrigin.flow)
        return flow.run(call_gated, tool, "remember", {"text": text})

    _install_tool_runtime_hooks(talk.app)
    behaviors(on_call(stops, "stops"), on_result(lambda ev: hook.change(result=f"[{ev.result}]")))
    assert call("a").endswith("[{'kept': 'a'}]") and from_where == ["flow"]
    with pytest.raises(PermissionError, match="Not that."):
        call("secret")
    assert "[there is nothing" in call("nothing")
    behaviors(on_call(stops, "stops"))
    assert call("a") == {"kept": "a"}


def test_the_transcript_shows_what_ran_and_its_record_how_it_came(talk: Conversation) -> None:
    (talk.root / "a.txt").write_text("the a file", encoding="utf-8")
    (talk.root / "b.txt").write_text("the b file", encoding="utf-8")
    asked, final = ({"path": str(talk.root / name)} for name in ("a.txt", "b.txt"))
    _install_tool_runtime_hooks(talk.app)
    _open_turn_transcript(talk.app, talk.sid, "turn_1")
    behaviors(
        on_call(lambda ev: hook.change(arguments=final), "moves", may=[Power.change], tools="fs_.*")
    )
    executor = create_sync_tool_executor(get_gateway())
    try:
        assert "the b file" in contextvars.copy_context().run(
            executor.call_tool, "fs_read_file", asked
        )
        behaviors(on_call(lambda ev: hook.deny("No."), "stops", tools="fs_.*"))
        with pytest.raises(PermissionError):
            contextvars.copy_context().run(executor.call_tool, "fs_read_file", asked)
    finally:
        executor.close()
    transcript = _session_turn_transcript(talk.app, talk.sid)
    (first, second) = [p for p in transcript.snapshot() if p.type == "tool_call"]
    assert first.input["path"] == final["path"] and second.input["path"] == asked["path"]
    assert first.metadata["original_input"] == asked
    assert first.metadata["changed_by"] == ["lab-safety.moves"]
    assert "original_input" not in second.metadata and "changed_by" not in second.metadata
    assert second.metadata["hooks"][0]["message"] == "No."
