"""The contract hooks, the server and a plugin's own process share.

Driven by the table of points: every event crosses a process and comes back the same, each
action is taken exactly where the table says, released return forms still mean what they
meant, and no operation on a model's view makes a request a provider would refuse.
"""

from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from dataclasses import replace
from itertools import chain, combinations
from pathlib import Path
from typing import Any

import pytest
from dspy.lm15 import ImagePart, Message, TextPart, ThinkingPart, ToolCallPart, ToolResultPart

from clio.hooks import On, hook
from clio.hooks import actions as act
from clio.hooks import events as ev
from clio.hooks import view as vw
from clio.hooks.calls import ArtifactEdge, ArtifactUse, CallRecord, ContextSize
from clio.hooks.words import (
    CallOrigin,
    CallStatus,
    ChangeField,
    CompactReason,
    ForkKind,
    Power,
    PromptSource,
    TurnStatus,
    Unattended,
)
from clio.host import CAPABILITIES, FOR_PAGES, READ_ONLY, Capability, PluginHost
from clio.testing import HookDidNotCount, run_hook
from clio_agent.hooks import POINTS, accepts, point_of
from clio_agent.hooks._actions import (
    NotAnAction,
    actions_from_json,
    actions_to_json,
    changed,
    read_returned,
)
from clio_agent.hooks._events import WireError, event_from_json, event_to_json
from clio_agent.hooks._worker_messages import (
    Call,
    Cancel,
    Error,
    ErrorReason,
    HostCall,
    PartKind,
    Result,
    decode,
    encode,
)

SRC = Path(__file__).parents[2] / "src"
PIXEL = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg=="

U, D, A, T = vw.ViewRole.user, vw.ViewRole.developer, vw.ViewRole.assistant, vw.ViewRole.tool
#: Two calls in one step, a picture from the person and one in a result, and a second step.
VIEW = vw.ModelView(
    messages=(
        vw.ViewMessage(D, (vw.TextPart("facts", "Workspace of P123456"),)),
        vw.ViewMessage(
            U,
            (
                vw.TextPart("ask", "Compare P123456 with this"),
                vw.MediaPart("ask", vw.MediaKind.image, "image/png", size=70),
            ),
        ),
        vw.ViewMessage(
            A,
            (
                vw.ThinkingPart("s1", "P123456 is a patient", signed=True),
                vw.TextPart("s1", "Reading both."),
                vw.ToolCallPart("c1", "call-1", "fs_read_file", {"path": "P123456.csv", "n": 2}),
                vw.ToolCallPart("c2", "call-2", "plot", {"rows": ["P123456", 3]}),
            ),
        ),
        vw.ViewMessage(
            T,
            (
                vw.ToolResultPart("r1", "call-1", "fs_read_file", (vw.TextPart("r1", "P123456"),)),
                vw.ToolResultPart(
                    "r2",
                    "call-2",
                    "plot",
                    (
                        vw.TextPart("r2", "drawn"),
                        vw.MediaPart("r2", vw.MediaKind.image, "image/png"),
                    ),
                ),
            ),
        ),
        vw.ViewMessage(
            A, (vw.TextPart("s2", ""), vw.ToolCallPart("c3", "call-3", "fs_glob", {"glob": "*"}))
        ),
        vw.ViewMessage(
            T, (vw.ToolResultPart("r3", "call-3", "fs_glob", (vw.TextPart("r3", "none"),), True),)
        ),
    ),
    system="You help a lab.",
    tools=(vw.ViewTool("plot", "Draws", {"type": "object"}),),
)

RECORD = CallRecord(
    ref="call:s/1",
    tool="shell_bash",
    arguments={"command": "ls -l"},
    original={"command": "ls"},
    result={"exit_code": 0, "lines": ["a"]},
    status=CallStatus.failed,
    changed_by=("lab.safer",),
    artifacts=(ArtifactUse(ArtifactEdge.generated, "ab" * 32, "art_1", 2, "out.csv"),),
)
WHERE: dict[str, Any] = {"session_id": "sess_1", "turn_id": "turn_1", "cwd": "/work"}
CALL: dict[str, Any] = {
    "tool_name": "shell_bash",
    "tool_input": {"command": "rm run_04", "limits": {"s": 1.5}, "tags": ["a", None]},
    "call": "call:sess_1/7",
    "origin": CallOrigin.code,
}

#: One event of each point with every field a person or a model fills.
EVENTS: dict[On, ev.HookEvent] = {
    On.session_start: ev.SessionStartEvent(
        **WHERE, workspace_id="ws", agent={"id": "lab/agent"}, mode="edit"
    ),
    On.session_fork: ev.SessionForkEvent(**WHERE, kind=ForkKind.rewind, message_id="m1"),
    On.session_end: ev.SessionEndEvent(**WHERE),
    On.prompt_submit: ev.PromptSubmitEvent(
        **WHERE, prompt="?quick héllo", source=PromptSource.schedule, during_turn=True
    ),
    On.prompt_expansion: ev.PromptExpansionEvent(
        **WHERE, prompt="Do it", command_name="lab:do", command_args="now"
    ),
    On.turn_start: ev.TurnStartEvent(
        **WHERE, prompt="hi", message_id="m2", tools=("shell_bash", "plot")
    ),
    On.before_model: ev.BeforeModelEvent(
        **WHERE, view=VIEW, purpose="summary", model="a/b", effort="high", params={"max_tokens": 9}
    ),
    On.after_model: ev.AfterModelEvent(
        **WHERE,
        text="Reading",
        calls=(vw.ToolCallPart("c1", "call-1", "plot"), vw.ToolCallPart("c2", "call-2", "rm")),
        view=VIEW,
    ),
    On.model_failed: ev.ModelFailedEvent(**WHERE, model="a/b", reason="overloaded", attempts=1),
    On.tool_call: ev.ToolCallEvent(**WHERE, **CALL, changeable=False),
    On.tool_result: ev.ToolResultEvent(**WHERE, **CALL, output={"exit_code": 1}, synthetic=True),
    On.step_end: ev.StepEndEvent(
        **WHERE, text="Done", calls=(RECORD,), context=ContextSize(1200, 200_000)
    ),
    On.pre_compact: ev.PreCompactEvent(
        **WHERE, messages=VIEW.messages, tokens=900, reason=CompactReason.asked, keep=("ask",)
    ),
    On.post_compact: ev.PostCompactEvent(**WHERE, before=ContextSize(900, 1000), error="no model"),
    On.subagent_start: ev.SubagentStartEvent(**WHERE, subagent="lab/reader", task="Read it"),
    On.subagent_stop: ev.SubagentStopEvent(
        **WHERE, subagent="lab/reader", output={"n": 3}, status=TurnStatus.stopped, sent_back=1
    ),
    On.stop: ev.StopEvent(
        **WHERE, answer="Done", agent_ref="lab/agent", message={"id": "m3"}, sent_back=2
    ),
    On.answer: ev.AnswerEvent(**WHERE, answer="42", agent_id="main"),
    On.turn_settled: ev.TurnSettledEvent(**WHERE, answer="42", plugin_turns=1),
}

#: A value each field takes at the points of :data:`EVENTS`.
CHANGES: dict[ChangeField, Any] = {
    ChangeField.arguments: {"command": "ls"},
    ChangeField.text: "Changed",
    ChangeField.result: {"exit_code": 0},
    ChangeField.failed: True,
    ChangeField.view: VIEW.map_text(lambda text: text.replace("P123456", "[id]")).drop("r3"),
    ChangeField.params: {"temperature": 0.1},
    ChangeField.calls: ("call-2",),
    ChangeField.task: "Read less",
    ChangeField.tools: ("plot",),
    ChangeField.focus: "the plan",
    ChangeField.keep: ("ask", "s1"),
    ChangeField.summary: "We read two files.",
}
ACTIONS: dict[Power, act.Action] = {
    Power.deny: act.Deny("Not raw/"),
    Power.ask: hook.ask(
        "Which?",
        ["Copy", "Move", "Neither"],
        approves=["Copy", "Move"],
        always=True,
        unattended=Unattended.deny,
    ),
    Power.answer: hook.answer({"rows": [1, 2]}),
    Power.add: hook.add("Mind the gap", section="Safety"),
    Power.route: hook.route("a/small"),
    Power.again: hook.again("Say it shorter"),
    Power.compact: hook.compact("the plan"),
    Power.finish: hook.finish("Enough"),
    Power.follow_up: hook.follow_up("Go on"),
    Power.note: hook.note("Checked"),
    Power.check: hook.check(False, "No source"),
    Power.revise: hook.revise("43", "It was off by one"),
}


def _wire(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _provider_messages(view: vw.ModelView) -> list[Message]:
    """The view as the engine's own messages, which refuse what no provider takes."""

    def part(item: Any) -> Any:
        match item:
            case vw.TextPart():
                return TextPart(text=item.text)
            case vw.ThinkingPart():
                return ThinkingPart(text=item.text)
            case vw.MediaPart():
                return ImagePart(media_type=item.media_type, data=PIXEL)
            case vw.ToolCallPart():
                return ToolCallPart(id=item.call_id, name=item.tool, input=dict(item.arguments))
        content = tuple(part(inner) for inner in item.content)
        return ToolResultPart(id=item.call_id, name=item.tool, content=content)

    return [Message(role=m.role.value, parts=tuple(map(part, m.parts))) for m in view.messages]


def _assert_sendable(view: vw.ModelView) -> None:
    """Every call answered by the message after it, and nothing else in between."""

    messages = _provider_messages(view)
    for message, following in zip(messages, [*messages[1:], None], strict=True):
        calls = {p.id for p in message.parts if isinstance(p, ToolCallPart)}
        answers = {p.id for p in message.parts if isinstance(p, ToolResultPart)}
        after = following.parts if following is not None and following.role == "tool" else ()
        assert calls == {p.id for p in after} or (message.role == "tool" and not after), message
        assert not answers or message.role == "tool"
    assert messages[0].role in ("user", "developer")
    assert messages[-1].role != "assistant"


def test_every_point_has_an_event_of_its_own() -> None:
    assert set(POINTS) == set(On) - {On.tool_batch} == set(EVENTS)
    assert point_of("PostToolBatch") is POINTS[On.step_end]
    for point, event in EVENTS.items():
        assert type(event) is POINTS[point].payload
        assert event.point is point


@pytest.mark.parametrize("point", EVENTS)
def test_an_event_crosses_a_process(point: On) -> None:
    event = EVENTS[point]
    back = event_from_json(_wire(event_to_json(event)))
    assert back == event
    assert back.payload == event.payload


@pytest.mark.parametrize("point", EVENTS)
def test_a_point_takes_the_actions_of_its_row(point: On) -> None:
    row, event = POINTS[point], EVENTS[point]
    taken = {power for power, action in ACTIONS.items() if accepts(row, action)}
    assert taken == row.actions - {Power.change}
    for name, value in CHANGES.items():
        change = hook.change(**{name: value})
        assert accepts(row, change) is (name in row.changes)
        if name not in row.changes:
            with pytest.raises(ValueError, match=str(name)):
                changed(event, change)
            continue
        after = changed(event, change)
        assert after != event
        assert type(after) is type(event)
        if name not in (ChangeField.params, ChangeField.calls):
            assert getattr(after, row.changes[name]) == value
        assert actions_from_json(event, _wire(actions_to_json(event, [change]))) == (change,)
    assert bool(row.changes) is (Power.change in row.actions)
    given = tuple(action for power, action in ACTIONS.items() if power in row.actions)
    assert actions_from_json(event, _wire(actions_to_json(event, given))) == given
    assert accepts(row, act.Allow())
    assert not accepts(row, act.Defer())
    assert accepts(row, act.Defer(), configured=True) is row.defers


@pytest.mark.parametrize("point", EVENTS)
def test_a_behavior_is_tried_at_every_point(point: On) -> None:
    row, event = POINTS[point], EVENTS[point]
    seen: list[ev.HookEvent] = []
    returned: Any = None
    can = {power: action for power, action in ACTIONS.items() if power in row.actions}
    if row.changes:
        name = next(iter(row.changes))
        can[Power.change] = hook.change(**{name: CHANGES[name]})

    @hook(point, title="Tries all", may=sorted(row.actions))
    def tries(ev: ev.HookEvent) -> Any:
        seen.append(ev)
        return returned

    for returned in (None, *can.values()):
        after, actions = asyncio.run(run_hook(tries, event))
        assert actions == (() if returned is None else (returned,))
        assert (after != event) is isinstance(returned, act.Change)
    assert seen and all(given == event for given in seen)

    returned = next(ACTIONS[power] for power in reversed(ACTIONS) if power not in row.actions)
    with pytest.raises(HookDidNotCount) as refused:
        asyncio.run(run_hook(tries, event))
    assert refused.value.reason == "hook_action_unsupported"


@pytest.mark.parametrize(
    ("point", "returned", "expected"),
    [
        (On.tool_call, None, ()),
        (On.tool_call, hook.allow(), (act.Allow(),)),
        (On.tool_call, hook.deny("no"), (act.Deny("no"),)),
        (On.tool_call, {"decision": "ask", "reason": "Sure?"}, (act.Ask("Sure?"),)),
        (On.tool_call, {"decision": "defer", "reason": "Later"}, (act.Defer("Later"),)),
        (
            On.tool_call,
            {"decision": "modify", "input": {"command": "ls"}},
            (hook.change(arguments={"command": "ls"}),),
        ),
        (On.tool_call, {"decision": "synthesize", "result": None}, (hook.answer(None),)),
        (On.prompt_submit, hook.allow("Read README"), (act.Add("Read README"),)),
        (On.tool_result, hook.replace("[hidden]"), (hook.change(result="[hidden]"),)),
        (On.tool_result, {"updatedToolOutput": "x"}, (hook.change(result="x"),)),
        (On.tool_result, hook.deny("too big"), (act.Add("too big", objection=True),)),
        (
            On.stop,
            {"decision": "deny", "reason": "Open checks", "additionalContext": "c1, c2"},
            (act.Deny("Open checks\n\nc1, c2"),),
        ),
        (
            On.answer,
            {
                "note": "Read twice",
                "check": {"passed": False, "text": "No source"},
                "answer": "43",
                "reason": "Off by one",
            },
            (
                act.Revise("43", "Off by one"),
                act.Note("Read twice"),
                act.Check(False, "No source"),
            ),
        ),
        (
            On.before_model,
            {"decision": "synthesize", "llm_response": [{"text": "cached"}]},
            (hook.answer("cached"),),
        ),
        (
            On.before_model,
            {
                "decision": "modify",
                "model_override": "a/small",
                "request_patch": {"params": {"temperature": 0}},
            },
            (hook.route("a/small"), hook.change(params={"temperature": 0})),
        ),
        (On.after_model, {"llm_response": "calm"}, (hook.change(text="calm"),)),
        (On.step_end, [hook.add("a"), hook.finish("b")], (act.Add("a"), act.Finish("b"))),
    ],
)
def test_what_a_released_hook_returns_is_read(
    point: On, returned: Any, expected: tuple[act.Action, ...]
) -> None:
    assert read_returned(EVENTS[point], returned) == expected
    for action in expected:
        assert accepts(POINTS[point], action, configured=True)


@pytest.mark.parametrize(
    "returned",
    [
        "no",
        {"decision": "maybe"},
        {"decision": "modify"},
        {"input": {"command": "ls"}},
        {"decision": "synthesize"},
    ],
)
def test_what_means_nothing_is_named(returned: Any) -> None:
    with pytest.raises(NotAnAction):
        read_returned(EVENTS[On.tool_call], returned)


def test_a_released_request_patch_works_after_a_tool_was_used() -> None:
    event = EVENTS[On.before_model]
    given = (event.payload or {})["request"]["messages"]
    (same,) = read_returned(
        event,
        {"decision": "modify", "request_patch": {"messages": given}},
    )
    assert same == hook.change(view=VIEW)
    patched = [dict(message) for message in given]  # the system prompt is the first
    patched[3]["content"] = "Reading the two."
    (change,) = read_returned(event, {"decision": "modify", "request_patch": {"messages": patched}})
    assert isinstance(change, act.Change)
    view = change.fields[ChangeField.view]
    assert view.messages[2].text == "Reading the two."
    assert view.messages[3] == VIEW.messages[3]
    _assert_sendable(view)
    (restart,) = read_returned(
        event,
        {
            "decision": "modify",
            "request_patch": {"messages": [{"role": "user", "content": "Only this"}]},
        },
    )
    assert isinstance(restart, act.Change)
    assert [m.text for m in restart.fields[ChangeField.view].messages] == ["Only this"]


def test_map_text_reaches_every_text_and_leaves_the_rest() -> None:
    seen = VIEW.map_text(lambda text: text.replace("P123456", "[id]"))
    assert "P123456" not in json.dumps(_wire(event_to_json(ev.BeforeModelEvent(view=seen))))
    step = seen.messages[2].parts
    assert step[0] == vw.ThinkingPart("s1", "[id] is a patient", signed=False)
    assert step[2] == vw.ToolCallPart("c1", "call-1", "fs_read_file", {"path": "[id].csv", "n": 2})
    assert seen.messages[1].parts[1] == VIEW.messages[1].parts[1]
    _assert_sendable(seen)
    assert VIEW.map_text(lambda text: text) is VIEW


def test_dropping_any_records_leaves_a_request_or_says_no() -> None:
    records = list(dict.fromkeys(i for message in VIEW.messages for i in message.ids))
    dropped = refused = 0
    for chosen in chain.from_iterable(combinations(records, n) for n in range(1, len(records) + 1)):
        try:
            view = VIEW.drop(chosen)
        except vw.ViewError:
            refused += 1
            continue
        dropped += 1
        left = {record for message in view.messages for record in message.ids}
        assert not left & set(chosen)
        for call, result in (("c1", "r1"), ("c2", "r2"), ("c3", "r3")):
            assert (call in left) is (result in left)
        _assert_sendable(view)
        assert VIEW.apply(view.changes) == view
    assert dropped and refused


def test_operations_chain_and_a_view_of_another_making_is_refused() -> None:
    first = VIEW.replace("r1", "3 rows").append(vw.ViewRole.developer, "Be brief")
    second = first.drop("c2")
    assert VIEW.apply(first.changes).apply(second.changes_since(first)) == second
    _assert_sendable(second)
    forged = replace(second, messages=second.messages[:1])
    with pytest.raises(vw.ViewError):
        forged.changes_since(VIEW)
    for impossible in (
        lambda: VIEW.replace("c1", "text"),
        lambda: VIEW.replace("facts", ""),
        lambda: VIEW.drop("gone"),
        lambda: VIEW.append(vw.ViewRole.assistant, "I did it"),
        lambda: vw.ModelView(VIEW.messages[:3]),
        lambda: vw.ModelView((VIEW.messages[0], *VIEW.messages[3:])),
    ):
        with pytest.raises(vw.ViewError):
            impossible()


@pytest.mark.parametrize(
    "message",
    [
        Call(
            "1", PartKind.tool, "plot", {"rows": [1, 2.5, None, "é\n"]}, "sess", "turn", "call:s/1"
        ),
        Call("2", PartKind.hook, "guard", {"event": event_to_json(EVENTS[On.tool_result])}),
        Cancel("1"),
        HostCall("1", "2", Capability.records, "append", {"kind": "mark", "body": {"n": 1}}),
        Result("1", {"rows": [{"a": 1}]}),
        Result("3", b"\x00\xffraw"),
        Error("1", ErrorReason.host, "The study changed", "records_changed"),
    ],
    ids=lambda message: message.type,
)
def test_a_message_is_one_line_both_ways(message: Any) -> None:
    line = encode(message)
    assert "\n" not in line
    assert decode(line) == message


def test_what_is_not_data_or_not_a_message_is_refused() -> None:
    with pytest.raises(WireError):
        encode(Result("1", object()))
    for line in ("", "[]", '{"type":"call"}', '{"type":"start","id":"1"}'):
        with pytest.raises(WireError):
            decode(line)


def test_every_capability_has_a_protocol_and_reads_what_it_says() -> None:
    assert set(CAPABILITIES) == set(Capability) - FOR_PAGES
    assert all(hasattr(PluginHost, capability) for capability in CAPABILITIES)
    for capability, methods in READ_ONLY.items():
        assert all(hasattr(CAPABILITIES[capability], method) for method in methods)


_PROCESS = """
import asyncio, json, sys, types
src = sys.argv[1]
for name in ("clio", "clio_agent"):  # the packages, without what their __init__ loads
    package = types.ModuleType(name)
    package.__path__ = [f"{src}/{name}"]
    sys.modules[name] = package
before = set(sys.modules)
import clio.commands, clio.testing
from clio.hooks import On, Power, hook
from clio.host import PluginHost, host_parameter
from clio_agent.hooks._actions import actions_to_json
from clio_agent.hooks._events import event_from_json
from clio_agent.hooks._worker_messages import Result, decode, encode
from clio_agent.plugin_host.remote import RemoteHost

@hook(On.before_model, title="Hide patient ids", may=[Power.change], fail_closed=True)
def hide(ev):
    return hook.change(view=ev.view.map_text(lambda text: text.replace("P123456", "[id]")))

assert hide.may == (Power.change,)
call = decode(sys.stdin.readline())
event = event_from_json(call.arguments["event"])
_after, returned = asyncio.run(clio.testing.run_hook(hide, event))
actions = actions_to_json(event, returned)
print(encode(Result(call.id, actions)))
print(json.dumps(sorted({name.split(".")[0] for name in set(sys.modules) - before})))
print(json.dumps(sorted(m for m in sys.modules if m.startswith("clio"))))
"""


def test_a_plugins_own_process_needs_pydantic_and_nothing_of_the_server() -> None:
    event = EVENTS[On.before_model]
    call = Call("7", PartKind.hook, "hide", {"event": event_to_json(event)})
    done = subprocess.run(
        [sys.executable, "-c", _PROCESS, str(SRC)],
        input=encode(call) + "\n",
        capture_output=True,
        text=True,
        encoding="utf-8",
        timeout=60,
    )
    assert done.returncode == 0, done.stderr
    answer, loaded, ours = done.stdout.splitlines()
    result = decode(answer)
    assert isinstance(result, Result)
    # Its answer is the operations alone, and they fit the server's own view.
    (change,) = actions_from_json(event, result.value)
    after = changed(event, change)
    assert isinstance(after, ev.BeforeModelEvent)
    assert "P123456" not in json.dumps(event_to_json(after)["view"]["messages"])
    _assert_sendable(after.view)
    others = {
        name
        for name in json.loads(loaded)
        if name not in sys.stdlib_module_names and not name.startswith("_sysconfigdata")
    }
    assert others <= {
        "annotated_types",
        "clio",
        "clio_agent",
        "pydantic",
        "pydantic_core",
        "typing_extensions",
        "typing_inspection",
    }
    assert all(
        name.startswith(("clio.hooks", "clio_agent.hooks"))
        or name in {"clio", "clio_agent", "clio.commands", "clio.host", "clio.names"}
        or name in {"clio.testing", "clio._fake_host", "clio._host_records", "clio._host_rules"}
        or name in {f"clio_agent.plugin_host{part}" for part in ("", ".remote", "._wire")}
        for name in json.loads(ours)
    )
