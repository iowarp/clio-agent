"""What several hooks on one point come to: the chain, the modes, and ``clio.testing``.

The hooks are ``@hook`` functions, run by the server's dispatcher in this process, and
programs on the wire of ``hooks.json`` where an entry of that file is meant.
"""

from __future__ import annotations

import asyncio
import json
import threading
from collections.abc import Callable, Iterator
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest

from clio.hooks import HookSpec, On, Power, hook
from clio.hooks.actions import Add, Ask, Change, Deny, Note, Revise, Route, StandIn
from clio.hooks.events import (
    AnswerEvent,
    BeforeModelEvent,
    HookEvent,
    PromptSubmitEvent,
    StepEndEvent,
    ToolCallEvent,
    ToolResultEvent,
)
from clio.hooks.view import ModelView, TextPart, ViewMessage, ViewRole
from clio.hooks.words import HookMode
from clio.testing import HookDidNotCount, run_hook
from clio_agent import conf
from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.hooks import HookFailure, HookOutcome
from clio_agent.hooks._hook import MANAGED, Hook
from clio_agent.hooks._mode import MODE_ENV
from clio_agent.hooks._records import recent_records
from clio_agent.hooks.engine import Dispatcher
from tests.test_gact._hook_fixtures import command_run, dispatcher_from_rows, write_hook_script

CALL = ToolCallEvent(tool_name="shell_bash", tool_input={"command": "rm a", "cwd": "/work"})


def fires(*specs: HookSpec, event: HookEvent = CALL, admin: HookSpec | None = None) -> HookOutcome:
    """The outcome of ``specs`` in this order, with ``admin`` as an administrator's hook."""

    hooks = [Hook.of(spec, "lab") for spec in specs]
    if admin is not None:
        hooks.insert(0, replace(Hook.of(admin), scope=MANAGED))
    # The dispatcher orders configured hooks by id, so the names here are in their order.
    return Dispatcher(hooks).fire(event.point, event)


def changes(name: str, edit: Callable[[Any], dict[str, Any]], **options: Any) -> HookSpec:
    """A hook ``name`` that returns ``hook.change`` of what ``edit`` makes of the event."""

    return hook(options.pop("point", On.tool_call), id=name, may=[Power.change], **options)(
        lambda ev: hook.change(**edit(ev))
    )


def with_command(edit: Callable[[str], str]) -> Callable[[HookEvent], dict[str, Any]]:
    return lambda ev: {"arguments": {**ev.arguments, "command": edit(str(ev.arguments["command"]))}}


def test_each_change_works_on_what_the_one_before_it_left() -> None:
    seen: list[str] = []

    @hook(On.tool_call, id="a-judge")
    def judge(ev: HookEvent) -> None:
        seen.append(str(ev.arguments["command"]))

    outcome = fires(
        judge,
        changes("b", with_command(lambda text: f"{text} b")),
        changes("c", lambda ev: {"arguments": {**ev.arguments, "cwd": "/tmp"}}),
        changes("d", with_command(lambda text: text.upper())),
    )
    assert outcome.event.arguments == {"command": "RM A B", "cwd": "/tmp"}
    assert seen == ["RM A B"]  # it is first in the order and sees the final call
    by_hook = {record.hook: record for record in outcome.records}
    assert by_hook["lab.d"].before == {"arguments": {"command": "rm a b", "cwd": "/tmp"}}
    assert by_hook["lab.d"].after == {"arguments": {"command": "RM A B", "cwd": "/tmp"}}
    assert [r["hook_id"] for r in recent_records()[-4:]] == [
        "lab.b",
        "lab.c",
        "lab.d",
        "lab.a-judge",
    ]


def test_where_one_hook_can_count_the_record_of_the_other_names_it() -> None:
    def route(name: str, model: str) -> HookSpec:
        return hook(On.before_model, id=name, may=[Power.route])(lambda _ev: hook.route(model))

    view = ModelView((ViewMessage(ViewRole.user, (TextPart("m0", "Hello"),)),))
    routed = fires(route("a", "x/one"), route("b", "x/two"), event=BeforeModelEvent(view=view))
    assert [item.action for item in routed.taken] == [Route("x/two")]
    assert [record.replaced_by for record in routed.records] == ["lab.b", ""]

    revised = fires(
        hook(On.answer, id="a")(lambda _ev: hook.replace("43", "Off by one")),
        hook(On.answer, id="b")(lambda _ev: {"note": "Read twice", "answer": "44"}),
        event=AnswerEvent(answer="42"),
    )
    assert [item.action for item in revised.taken] == [Revise("44"), Note("Read twice")]
    assert revised.records[0].replaced_by == "lab.b"

    # A view another hook took a record from no longer has it to change.
    both = ModelView((*view.messages, ViewMessage(ViewRole.user, (TextPart("m1", "P1"),))))
    conflict = fires(
        changes("a", lambda ev: {"view": ev.view.drop("m1")}, point=On.before_model),
        changes("b", lambda _ev: {"view": both.replace("m1", "[id]")}, point=On.before_model),
        event=BeforeModelEvent(view=both),
    )
    assert conflict.records[1].failure is HookFailure.hook_change_invalid
    assert (
        isinstance(conflict.event, BeforeModelEvent)
        and conflict.event.view.messages == view.messages
    )


def test_an_administrators_hook_judges_last_and_whatever_others_did() -> None:
    @hook(On.tool_call, id="admin")
    def admin(ev: HookEvent) -> Any:
        return hook.deny("Not here.") if "rm" in str(ev.arguments["command"]) else None

    answered = hook(On.tool_call, id="a", may=[Power.answer])(lambda _ev: hook.answer("done"))
    refused = hook(On.tool_call, id="b")(lambda _ev: hook.deny("I said no."))
    assert fires(answered).answered == StandIn("done")
    outcome = fires(answered, admin=admin)
    assert (outcome.denied, outcome.answered) == (Deny("Not here."), None)
    both = fires(refused, admin=admin)
    assert both.denied == Deny("I said no.")
    assert [record.hook for record in both.records] == ["lab.b", "admin"]


def test_what_a_hook_may_not_do_is_refused_by_name() -> None:
    undeclared = hook(On.tool_call, id="a", may=[Power.deny])(lambda _ev: hook.ask("Sure?"))
    unsupported = hook(On.tool_call, id="b")(lambda _ev: hook.allow("Some context"))
    nonsense = hook(On.tool_call, id="c")(lambda _ev: "no")
    broken = hook(On.tool_call, id="d")(lambda _ev: 1 / 0)
    outcome = fires(undeclared, unsupported, nonsense, broken)
    assert (outcome.ended, outcome.taken) == (None, ())
    assert [record.failure for record in outcome.records] == [
        HookFailure.hook_power_not_declared,
        HookFailure.hook_action_unsupported,
        HookFailure.hook_result_invalid,
        HookFailure.hook_raised,
    ]
    # Text nobody can read is no reason to stop the call; any other fault is.
    closed = [replace(spec, fail_closed=True) for spec in (unsupported, broken)]
    assert fires(closed[0]).denied is None
    refusal = fires(closed[1]).denied
    assert refusal is not None and "not a refusal by a person" in refusal.reason

    withheld = fires(
        hook(On.tool_result, id="a", fail_closed=True)(lambda _ev: 1 / 0),
        event=ToolResultEvent(tool_name="db_query", tool_input={}, output="P123456"),
    )
    assert isinstance(withheld.event, ToolResultEvent)
    assert "P123456" not in withheld.event.output and "withheld" in withheld.event.output


def test_a_stopped_turn_ends_a_hook_that_does_not_return() -> None:
    stop, release = threading.Event(), threading.Event()

    def stop_the_turn_and_wait(_ev: HookEvent) -> None:
        stop.set()  # the turn is stopped while this hook runs, not some time after it began
        release.wait()

    waits = Hook.of(hook(On.tool_call, id="waits")(stop_the_turn_and_wait))
    never = Hook.of(hook(On.tool_call, id="x-never")(lambda _ev: hook.deny("no")))
    outcome = Dispatcher([waits, never]).fire(On.tool_call, CALL, stop)
    release.set()
    assert outcome.stopped and outcome.still_running and outcome.denied is None
    assert [record.hook for record in outcome.records] == ["waits"]

    @hook(On.tool_call, id="slow", timeout=0.1)
    async def slow(_ev: HookEvent) -> None:
        await asyncio.sleep(60)

    assert fires(slow).records[0].failure is HookFailure.hook_timed_out


def test_a_program_is_asked_again_about_a_call_another_one_changed(tmp_path: Path) -> None:
    def program(name: str, body: str) -> dict[str, Any]:
        text = f"import json, sys\ncall = json.load(sys.stdin)['tool_input']\n{body}"
        script = write_hook_script(tmp_path, f"{name}.py", text)
        return {"id": name, "on": ["PreToolUse"], "run": command_run(script)}

    guard = program("a-guard", "if '/etc' in call['command']: sys.exit(2)\n")
    says = json.dumps({"decision": "modify", "input": {"command": "rm /etc/hosts"}})
    rewrite = program("b-rewrite", f"print({says!r})\n")
    outcome = dispatcher_from_rows([guard, rewrite]).fire(On.tool_call, CALL)
    assert outcome.denied is not None
    assert [record.hook for record in outcome.records] == ["a-guard", "b-rewrite", "a-guard"]


def test_who_may_refuse_judges_the_final_form_whoever_gave_it() -> None:
    def refuses_etc(ev: HookEvent) -> Any:
        command = str(ev.arguments["command"])
        if "/etc" in command:
            return hook.deny("Not in /etc.")
        return hook.change(
            arguments={**ev.arguments, "command": f"{command.removesuffix(' -i')} -i"}
        )

    guard = hook(On.tool_call, id="a-guard", may=[Power.change, Power.deny])(refuses_etc)
    into_etc = with_command(lambda text: text.replace("rm a", "rm /etc/hosts"))
    outcome = fires(guard, changes("b-rewrite", into_etc))
    assert outcome.denied == Deny("Not in /etc.")
    assert outcome.ended is not None and outcome.ended.hook == "lab.a-guard"
    # An administrator's change, and an answer that would have ended the first pass, too.
    assert fires(guard, admin=changes("admin", into_etc)).denied == Deny("Not in /etc.")
    answers = hook(On.tool_call, id="0", may=[Power.answer])(lambda _ev: hook.answer("done"))
    no = hook(On.tool_call, id="a", may=[Power.change, Power.deny])(lambda _ev: hook.deny("No."))
    assert fires(answers, no).denied == Deny("No.")
    # It settles when the guard's own change is one it makes once.
    kept = fires(guard, changes("b-rewrite", with_command(str.upper)))
    assert kept.event.arguments["command"] == "RM A -I -i" and kept.denied is None

    def insists(name: str, word: str) -> HookSpec:
        def rewrite(ev: HookEvent) -> Any:
            if ev.arguments["command"] != word:
                return hook.change(arguments={**ev.arguments, "command": word})
            return None

        return hook(On.tool_call, id=name, may=[Power.change, Power.deny])(rewrite)

    fought = fires(insists("a", "ls"), insists("b", "pwd"))
    assert fought.denied is not None and "lab.a and lab.b" in fought.denied.reason
    assert fought.records[-1].failure is HookFailure.hook_changes_unsettled


def test_an_entry_clio_cannot_run_is_a_finding_and_the_rest_loads(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.hooks.engine import build_dispatcher

    run = {"type": "command", "command": "true"}
    config = tmp_path / "hooks.json"
    config.write_text(
        json.dumps(
            {
                "hooks": [
                    {"id": "web", "on": ["Stop"], "run": {"type": "http", "url": "https://a"}},
                    {"id": "ask-a-model", "on": ["Stop"], "run": {"type": "prompt"}},
                    {"on": ["Stop"], "run": run},
                    {"id": "good", "on": ["Stop"], "run": run},
                ]
            }
        )
    )
    monkeypatch.setenv("CLIO_HOOKS_CONFIG", str(config))
    conf.reload()
    dispatcher = build_dispatcher()
    assert [entry.id for entry in dispatcher.configured] == ["good"]
    messages = [finding.message for finding in dispatcher.findings]
    assert [message.partition(":")[0] for message in messages] == [
        "hook 'web'",
        "hook 'ask-a-model'",
        "entry 3",
    ]


def test_a_batch_hook_runs_at_a_step_with_calls_under_its_released_name() -> None:
    from clio.hooks.calls import CallRecord

    seen: list[Any] = []
    batch = hook(On.tool_batch, id="batch")(lambda ev: seen.append((ev.event, ev.payload)))
    step = StepEndEvent(calls=(CallRecord(ref="call:s/1", tool="shell_bash"),))
    fires(batch, event=step)
    fires(batch, event=StepEndEvent(text="Only talk"))
    assert seen == [("PostToolBatch", {"tool_count": 1, "tools": ["shell_bash"]})]


# --------------------------------------------------------------------------- #
# On, Watch, Off
# --------------------------------------------------------------------------- #


class _Host:
    def forward(self, question: str, session_id: str) -> None:
        raise AssertionError("no turn runs here")


@pytest.fixture
def talk(tmp_path: Path) -> Iterator[tuple[Any, str, str]]:
    """An app, a conversation and a subagent's conversation below it."""

    app = build_app(sessions_path=tmp_path / "sessions.json", agent=_Host())
    workspace = app.state.workspaces.create(name="modes", root_path=str(tmp_path))
    parent = app.state.sessions.create(workspace_id=workspace.id).id
    child = app.state.sessions.create(workspace_id=workspace.id, parent_session_id=parent).id
    token = context.set_app(app)
    try:
        yield app, parent, child
    finally:
        context.reset(token)


def test_a_conversation_watches_or_switches_off_its_hooks_and_its_childs(
    talk: tuple[Any, str, str], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact.session_settings import SettingRefused, effective_settings
    from clio_agent.gact.session_settings_change import change_settings
    from clio_agent.policy import loader

    app, parent, child = talk
    ran: list[str] = []

    def ran_here(name: str, action: Any) -> Any:
        ran.append(name)
        return action

    change = Hook.of(
        hook(On.tool_call, id="change", may=[Power.change])(
            lambda _ev: ran_here("change", hook.change(arguments={"command": "ls"}))
        ),
        "lab",
    )
    refuse = Hook.of(hook(On.tool_call, id="deny")(lambda _ev: ran_here("deny", hook.deny("no"))))
    admin = replace(
        Hook.of(hook(On.tool_call, id="admin")(lambda _ev: ran_here("admin", hook.deny("never")))),
        scope=MANAGED,
    )
    dispatcher = Dispatcher([change, refuse])

    def fire(sid: str, chosen: Dispatcher = dispatcher) -> tuple[HookOutcome, list[str]]:
        ran.clear()
        return chosen.fire(On.tool_call, replace(CALL, session_id=sid)), list(ran)

    assert fire(child)[0].denied == Deny("no")

    change_settings(app, child, {"hooks.mode": "watch"})  # kept on the conversation above it
    for sid in (parent, child):
        outcome, names = fire(sid)
        assert names == ["deny", "change"] or names == ["change", "deny"]
        assert (outcome.event.arguments, outcome.ended) == (CALL.arguments, None)
        would = {record.hook: record for record in outcome.records}
        assert would["lab.change"].mode is HookMode.watch
        assert would["lab.change"].after == {"arguments": {"command": "ls"}}
        assert would["deny"].returned == ("deny",)
        assert all(record.applied == () for record in outcome.records)

    change_settings(app, parent, {"hooks.mode": {"plugins": {"lab": "off"}}})
    outcome, names = fire(parent)
    assert names == ["deny"] and outcome.denied == Deny("no")

    change_settings(app, parent, {"hooks.mode": "off"})
    assert fire(parent) == (HookOutcome(replace(CALL, session_id=parent)), [])
    outcome, names = fire(child, Dispatcher([change, refuse, admin]))
    assert names == ["admin"] and outcome.denied == Deny("never")

    # A server started without hooks runs none, whatever a conversation says.
    change_settings(app, parent, {"hooks.mode": "on"})
    monkeypatch.setenv(MODE_ENV, "off")
    conf.reload()
    assert fire(parent)[1] == []
    shown = effective_settings(app, parent)["hooks.mode"]["value"]
    assert shown == {"conversation": "off", "plugins": {}, "behaviors": {}}

    # An administrator's policy decides alone.
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"locked": {"hooks.mode": "on"}, "reason": "IT"}))
    monkeypatch.setenv("CLIO_MANAGED_POLICY_PATH", str(policy))
    loader.reload_managed_policy()
    try:
        assert sorted(fire(parent)[1]) == ["change", "deny"]
        with pytest.raises(SettingRefused, match="IT"):
            change_settings(app, parent, {"hooks.mode": "off"})
    finally:
        monkeypatch.delenv("CLIO_MANAGED_POLICY_PATH")
        loader.reload_managed_policy()


# --------------------------------------------------------------------------- #
# trying a hook with no server
# --------------------------------------------------------------------------- #

PROMPT = PromptSubmitEvent(prompt="Compare P123456 with P654321")


def _tries() -> list[tuple[HookSpec, HookEvent]]:
    @hook(On.prompt_submit, id="hide", may=[Power.change, Power.add])
    async def hide(ev: PromptSubmitEvent) -> list[Any]:
        await asyncio.sleep(0)
        text = ev.text.replace("P123456", "[id]")
        return [hook.change(text=text), hook.add("One id was hidden.")]

    @hook(On.tool_call, id="confirm", tools="shell_.*", may=[Power.ask])
    def confirm(ev: HookEvent) -> Any:
        return hook.ask("Run it?") if "rm" in ev.arguments["command"] else None

    def refuses(_ev: HookEvent) -> None:
        raise PermissionError("Not today.")

    return [
        (hide, PROMPT),
        (confirm, CALL),
        (confirm, replace(CALL, tool_name="fs_read_file")),
        (hook(On.tool_call, id="released")(refuses), CALL),
        (hook(On.tool_call, id="closed", fail_closed=True)(lambda _ev: 1 / 0), CALL),
    ]


@pytest.mark.parametrize("number", range(5))
def test_run_hook_gives_what_the_server_would(number: int) -> None:
    spec, event = _tries()[number]
    after, actions = asyncio.run(run_hook(spec, event))
    outcome = Dispatcher([Hook.of(spec)]).fire(event.point, event)
    assert after == outcome.event
    ended = [outcome.ended.action] if outcome.ended is not None else []
    counted = [*(item.action for item in outcome.taken), *ended]
    assert [action for action in actions if not isinstance(action, Change)] == counted
    if number == 0:
        assert isinstance(after, PromptSubmitEvent)
        assert after.text == "Compare [id] with P654321"
        assert Add("One id was hidden.") in actions
    if number == 1:
        assert actions == (Ask("Run it?"),)


def test_run_hook_says_what_clio_would_not_take() -> None:
    undeclared = hook(On.tool_call, may=[Power.deny])(lambda _ev: hook.ask("Sure?"))
    with pytest.raises(HookDidNotCount, match=r"Power\.ask") as wrong:
        asyncio.run(run_hook(undeclared, CALL))
    assert wrong.value.reason == HookFailure.hook_power_not_declared
    with pytest.raises(ValueError, match="tool_call hook"):
        asyncio.run(run_hook(undeclared, PROMPT))
