"""The permission gate and its hooks: the real gate, with hooks that are real processes.

Each hook is a small program on the wire ``docs/HOOKS.md`` documents. The person is a
thread that answers the permission rows the app shows, as the app's client does.
"""

from __future__ import annotations

import contextvars
import json
import threading
import time
from collections.abc import Callable, Iterator, Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml

from clio_agent import conf, paths
from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.gact.gate_decision import HOOK_CHANGE_UNSUPPORTED, GateDecision
from clio_agent.gact.permission_context import _invoke_permission_gate
from clio_agent.gact.permission_gate import resolve_permission
from clio_agent.hooks import engine
from clio_agent.tools.execution import create_sync_tool_executor, tool_workspace_context
from tests.test_gact._hook_fixtures import command_run, dispatcher_from_rows, write_hook_script

NATIVE = {"kind": "native", "summary": "A question of CLIO's own"}


class _Host:
    def forward(self, question: str, session_id: str) -> None:
        raise AssertionError("no turn runs here")


class Conversation:
    """One conversation in a real app, its gate, and the person who answers its cards."""

    def __init__(self, app: Any, tmp_path: Path) -> None:
        self.app, self.tmp_path = app, tmp_path
        self.root = tmp_path / "workspace"
        self.root.mkdir()
        workspace = app.state.workspaces.create(name="gate", root_path=str(self.root))
        self.sid = app.state.sessions.create(workspace_id=workspace.id).id
        # In the workspace: where another test left a working sandbox, a hook writes only there.
        self.seen = self.root / "seen.jsonl"
        self.asked: list[dict[str, Any]] = []

    def set(self, **fields: Any) -> None:
        self.app.state.sessions.update(self.sid, **fields)

    def hooks(self, *rows: Mapping[str, Any], event: str = "PreToolUse") -> None:
        """Install hooks: each row is ``match`` (or none) and ``says``, the hook's answer.

        ``when`` maps one text of the arguments to the answer the hook gives for it only.
        """
        entries = []
        for number, row in enumerate(rows):
            body = (
                "import json, sys\n"
                "call = json.load(sys.stdin)\n"
                f"open({str(self.seen)!r}, 'a').write(json.dumps("
                "[call['hook_id'], call['tool_name'], call['tool_input']]) + '\\n')\n"
                f"if {row.get('when', '')!r} in json.dumps(call['tool_input']):\n"
                f"    print({json.dumps(row['says'])!r})\n"
            )
            script = write_hook_script(self.tmp_path, f"hook_{event}_{number}.py", body)
            match = {"match": row["match"]} if "match" in row else {}
            entries.append({"id": f"h{number}", "on": [event], "run": command_run(script), **match})
        engine.install(dispatcher_from_rows(entries))

    def saw(self) -> list[tuple[str, str]]:
        """``(hook, tool)`` for every call a hook was given."""
        if not self.seen.exists():
            return []
        rows = [json.loads(line) for line in self.seen.read_text().splitlines()]
        return [(hook, tool) for hook, tool, _args in rows]

    def gate(self, name: str, args: dict[str, Any], **options: Any) -> GateDecision:
        gate = self.app.state.make_permission_gate()
        told = options.pop("context", None)
        return _invoke_permission_gate(gate, name, args, told or {}, **options)

    def reasons(self) -> list[str]:
        """The typed reasons of the decisions nobody was asked about."""
        rows = self.app.state.permissions.values()
        return [str(r.get("reason")) for r in rows if str(r["status"]).startswith("auto_")]

    def answering(self, *answers: Mapping[str, Any]) -> threading.Thread:
        """Answer the next cards in order; ``asked`` keeps each card as it was shown."""

        def person() -> None:
            for answer in answers:
                deadline = time.monotonic() + 30
                while time.monotonic() < deadline:
                    pending = [
                        r for r in self.app.state.permissions.values() if r["status"] == "pending"
                    ]
                    if pending:
                        break
                    time.sleep(0.02)
                else:
                    return
                self.asked.append(json.loads(json.dumps(pending[0], default=str)))
                resolve_permission(self.app, pending[0]["id"], **answer)

        thread = threading.Thread(target=person, daemon=True)
        thread.start()
        return thread


@pytest.fixture
def talk(tmp_path: Path) -> Iterator[Conversation]:
    # The suite permits the whole temporary folder; here only the workspace is permitted.
    settings = paths.user_config_dir() / "config.yaml"
    layer = yaml.safe_load(settings.read_text(encoding="utf-8"))
    layer["tools"]["file_policy"]["allowed_roots"] = [str(tmp_path / "workspace")]
    settings.write_text(yaml.safe_dump(layer), encoding="utf-8")
    conf.reload()
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=_Host())
    made = Conversation(app, tmp_path)
    tokens = [
        context.set_app(app),
        context.set_session_id(made.sid),
        context.set_tool_session_id(made.sid),
    ]
    try:
        with tool_workspace_context(made.root):
            yield made
    finally:
        engine.install(None)
        for token in reversed(tokens):
            context.reset(token)


def test_every_check_judges_the_arguments_a_hook_left(talk: Conversation) -> None:
    outside = talk.tmp_path / "elsewhere" / "a.txt"
    outside.parent.mkdir()
    talk.set(approval_mode="bypass")
    write = {"path": str(talk.root / "a.txt"), "content": "x"}
    moved = {**write, "path": str(outside)}
    talk.hooks({"match": {"tool": "fs_write_file"}, "says": {"decision": "modify", "input": moved}})
    talk.answering({"action": "deny"})
    decision = talk.gate("fs_write_file", write)
    assert decision == "deny" and decision.arguments == moved
    assert talk.asked[0]["kind"] == "folder_access"
    assert talk.asked[0]["access"]["folders"] == [str(outside.parent)]

    # The network rules read the new source, not the local folder the agent named.
    local = {"provider": "local", "root": "/data", "label": "d"}
    remote = {"decision": "modify", "input": {**local, "provider": "s3"}}
    talk.set(metadata_patch={"session_settings": {"sandbox.network": {"allow": []}}})
    assert talk.gate("connected_data_connect", local) == "allow"
    talk.hooks({"match": {"tool": "connected_data_connect"}, "says": remote})
    refused = talk.gate("connected_data_connect", local)
    assert refused == "deny" and "egress_not_allowed" in refused.message

    # A command that asks to leave the sandbox is asked about even on bypass.
    asks = {"command": "make", "outside_sandbox": True, "outside_reason": "a device"}
    talk.hooks({"match": {"tool": "shell_bash"}, "says": {"decision": "modify", "input": asks}})
    talk.answering({"action": "deny"})
    assert talk.gate("shell_bash", {"command": "make"}) == "deny"
    assert talk.asked[-1]["tool_call"]["input"] == asks


def test_a_read_a_hook_turned_into_a_write_is_judged_as_one(talk: Conversation) -> None:
    talk.set(mode="plan")
    assert talk.gate("shell_bash", {"command": "ls"}) == "allow"
    talk.hooks(
        {
            "match": {"tool": "shell_bash"},
            "when": "ls",
            "says": {"decision": "modify", "input": {"command": "rm -r data"}},
        },
        {"match": {"tool": ".*"}, "says": {"decision": "allow"}},
    )
    refused = talk.gate("shell_bash", {"command": "ls"})
    assert refused == "deny" and "plan" in refused.message.lower()
    # The hook on every tool sees no reads; it does see what the read became.
    assert talk.saw() == [("h0", "shell_bash"), ("h1", "shell_bash")]


def test_a_read_reaches_the_hooks_that_name_its_tool(talk: Conversation) -> None:
    note = talk.root / "secret.env"
    note.write_text("TOKEN=1", encoding="utf-8")
    deny = {"decision": "deny", "reason": "Not the .env file."}
    everything = [{"says": deny}, {"match": {"tool": ".*"}, "says": deny}]
    talk.hooks(*everything)
    assert talk.gate("fs_read_file", {"path": str(note)}) == "allow"
    assert talk.saw() == []
    talk.hooks(*everything, {"match": {"tool": "fs_read_.*"}, "says": deny})
    refused = talk.gate("fs_read_file", {"path": str(note)})
    assert (refused, refused.message) == ("deny", "Not the .env file.")
    assert talk.saw() == [("h2", "fs_read_file")]


def test_a_built_in_tool_meets_the_hooks_on_both_sides(talk: Conversation) -> None:
    from clio_agent.gact.agents.tool_instrumentation import plugin_tool
    from clio_agent.gact.code_mode.dispatch import Dispatcher

    ran: list[str] = []

    def remember(text: str) -> dict[str, str]:
        ran.append(text)
        return {"kept": text}

    tool = plugin_tool(remember, name="remember", desc="Keeps a text.", read_only=False)

    def call(text: str) -> dict[str, Any]:
        """The tool as a script calls it: through its gate, to the value it gets back."""
        reply: dict[str, Any] = {}
        calls = Dispatcher({"remember": tool}, contextvars.copy_context(), lambda _q, _n: [])
        message = {"id": 1, "tool": "remember", "args": {"text": text}}
        calls.submit(message, reply.update)
        calls.close(finished=True)
        return reply

    assert call("a")["value"] == {"kept": "a"}
    named = {"match": {"tool": "remember"}}
    talk.hooks({**named, "says": {"decision": "modify", "input": {"text": "b"}}})
    assert call("a")["value"] == {"kept": "b"}
    talk.hooks({**named, "says": {"decision": "synthesize", "result": {"kept": "nothing"}}})
    assert call("a")["value"] == {"kept": "nothing"}
    talk.hooks({"says": {"decision": "deny", "reason": "Keep nothing."}})
    refused = call("a")
    assert not refused["ok"] and "Keep nothing." in refused["error"]
    assert ran == ["a", "b"]

    talk.hooks({**named, "says": {"updatedToolOutput": "[hidden]"}}, event="PostToolUse")
    assert call("c")["value"].endswith("[hidden]")


def test_a_hook_that_asks_asks_once_and_the_answer_holds(talk: Conversation) -> None:
    question = {"decision": "ask", "reason": "This deletes files. Run it?"}
    talk.hooks({"match": {"tool": "shell_bash"}, "when": "rm", "says": question})
    delete = {"command": "rm -r run_04"}

    talk.answering({"action": "deny", "comment": "keep them"})
    refused = talk.gate("shell_bash", delete)
    assert refused == "deny" and "keep them" in refused.message
    card = talk.asked[0]
    assert card["summary"] == "This deletes files. Run it?"
    assert card["tool_call"]["input"] == delete and card["actions"] == ["allow", "deny"]
    assert card["hook"]["ids"] == ["h0"]

    # A yes also answers the ``ask`` approval mode: one card for the call.
    talk.answering({"action": "allow", "comment": "go on"}, {"action": "deny"})
    allowed = talk.gate("shell_bash", delete)
    assert allowed == "allow" and "go on" in allowed.note
    assert len(talk.asked) == 2


def test_bypass_answers_a_hooks_question_unless_it_must_be_asked(talk: Conversation) -> None:
    talk.set(approval_mode="bypass")
    question = {"decision": "ask", "reason": "Run it?"}
    talk.hooks({"says": question})
    assert talk.gate("shell_bash", {"command": "rm x"}) == "allow"
    assert "hook_ask_approval_mode_bypass" in talk.reasons()

    talk.hooks({"says": {**question, "always": True}})
    talk.answering({"action": "deny"})
    assert talk.gate("shell_bash", {"command": "rm x"}) == "deny"
    assert talk.asked[0]["summary"] == "Run it?"


def test_a_question_stands_beside_another_hooks_change(talk: Conversation) -> None:
    final = {"command": "rm -i x"}
    talk.hooks(
        {"says": {"decision": "ask", "reason": "Run it?"}},
        {"says": {"decision": "modify", "input": final}},
    )
    talk.answering({"action": "allow"})
    decision = talk.gate("shell_bash", {"command": "rm x"})
    assert decision == "allow" and decision.arguments == final
    assert talk.asked[0]["tool_call"]["input"] == final


@pytest.mark.parametrize(
    "says",
    [
        {"decision": "modify", "input": {"code": "print(2)"}},
        {"decision": "synthesize", "result": "42"},
    ],
)
def test_a_caller_that_wants_a_verdict_is_refused_a_change(
    talk: Conversation, says: dict[str, Any]
) -> None:
    talk.set(approval_mode="bypass")
    talk.hooks({"says": says})
    refused = talk.gate("run_python", {"code": "print(1)"}, context=NATIVE, changeable=False)
    assert refused == "deny" and refused.reason == HOOK_CHANGE_UNSUPPORTED
    assert HOOK_CHANGE_UNSUPPORTED in refused.message
    assert talk.reasons() == [HOOK_CHANGE_UNSUPPORTED]
    # The hook that leaves the call as it is changes nothing.
    talk.hooks({"says": {"decision": "modify", "input": {"code": "print(1)"}}})
    same = talk.gate("run_python", {"code": "print(1)"}, context=NATIVE, changeable=False)
    assert same == "allow"


def test_an_approved_defer_is_judged_with_the_approvers_arguments(talk: Conversation) -> None:
    outside = talk.tmp_path / "elsewhere" / "b.txt"
    outside.parent.mkdir()
    write = {"path": str(talk.root / "b.txt"), "content": "x"}
    talk.hooks({"says": {"decision": "defer", "reason": "Hold it."}})

    def approver_gives(args: dict[str, Any]) -> dict[str, Any]:
        return {"action": "allow", "intercept": {"input": args}}

    moved = {**write, "path": str(outside)}
    talk.answering(approver_gives(moved), {"action": "deny"})
    assert talk.gate("fs_write_file", write) == "deny"
    assert [card["kind"] for card in talk.asked] == ["pretool_defer", "folder_access"]

    # Inside the workspace the approver's word is enough, and their arguments run.
    renamed = {**write, "path": str(talk.root / "c.txt")}
    talk.answering(approver_gives(renamed))
    decision = talk.gate("fs_write_file", write)
    assert decision == "allow" and decision.arguments == renamed

    # A hook that may refuse judges what the approver wrote.
    talk.hooks(
        {"when": "d.txt", "says": {"decision": "deny", "reason": "Not that one."}},
        {"says": {"decision": "defer", "reason": "Hold it."}},
    )
    talk.answering(approver_gives({**write, "path": str(talk.root / "d.txt")}))
    refused = talk.gate("fs_write_file", write)
    assert (refused, refused.message) == ("deny", "Not that one.")


def test_a_call_runs_as_decided_and_a_refused_one_waits_for_nothing(
    talk: Conversation, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.runtime import managed_runtimes
    from clio_agent.tools.builtin_gateway import get_gateway

    (talk.root / "asked.txt").write_text("the asked file", encoding="utf-8")
    (talk.root / "other.txt").write_text("the other file", encoding="utf-8")
    other = {"path": str(talk.root / "other.txt")}
    waited: list[str] = []
    wait: Callable[..., Any] = managed_runtimes.wait
    monkeypatch.setattr(
        managed_runtimes, "wait", lambda name, **kw: waited.append(name) or wait(name, **kw)
    )
    executor = create_sync_tool_executor(get_gateway())
    try:
        talk.hooks(
            {"match": {"tool": "fs_read_file"}, "says": {"decision": "modify", "input": other}}
        )
        read = executor.call_tool("fs_read_file", {"path": str(talk.root / "asked.txt")})
        assert "the other file" in read and "the asked file" not in read
        assert "other.txt" in read.partition("the other file")[0]  # the agent is told

        talk.hooks(
            {"match": {"tool": "fs_search_text"}, "says": {"decision": "deny", "reason": "No."}}
        )
        with pytest.raises(PermissionError, match="No."):
            executor.call_tool("fs_search_text", {"query": "file", "path": str(talk.root)})
        assert waited == []
    finally:
        executor.close()


def test_an_answer_for_the_conversation_covers_the_agents_it_starts(talk: Conversation) -> None:
    sessions, call = talk.app.state.sessions, {"command": "touch made"}
    work = sessions.get(talk.sid).workspace_id
    tmp = talk.tmp_path / "other"
    tmp.mkdir()
    other = talk.app.state.workspaces.create(name="other", root_path=str(tmp)).id

    def agent(workspace: str) -> str:
        made = sessions.create(
            workspace_id=workspace,
            parent_session_id=talk.sid,
            metadata={"session_type": "agent_task"},
        )
        return str(made.id)

    def runs(sid: str, *answers: str) -> list[str]:
        """What a shell call of the session's agent became, and who was asked before it."""
        talk.asked.clear()
        person = talk.answering(*({"action": answer} for answer in answers))
        tokens = [context.set_session_id(sid), context.set_tool_session_id(sid)]
        try:
            decision = talk.gate("shell_bash", dict(call))
        finally:
            for token in reversed(tokens):
                context.reset(token)
        if answers:
            person.join(30)
        return [str(decision), *(row["session_id"] for row in talk.asked)]

    first, second, away = agent(work), agent(work), agent(other)
    assert runs(first, "allow") == ["allow", first]
    # Answered on the card of one agent, for the conversation: the others are in it.
    assert runs(first, "allow_session") == ["allow", first]
    assert runs(second) == ["allow"] and runs(talk.sid) == ["allow"]
    # Not where the work is in another folder.
    assert runs(away, "deny") == ["deny", away]
    # What the person set for the conversation holds there too.
    rule = {"scope": "session", "scope_id": talk.sid, "tool_name_pattern": "shell_bash"}
    talk.app.state.permission_policies.insert(0, {**rule, "action": "deny", "priority": 999})
    assert [runs(sid) for sid in (second, away)] == [["deny"], ["deny"]]
