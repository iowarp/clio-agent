"""A script's own tools and hooks: how they are declared, called, answered and refused."""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path
from typing import Any, Literal

import pytest
from pydantic import BaseModel

from clio import AgentDefinitionError, HookEvent, hook, native_tool, tool
from clio.hooks.actions import Deny
from clio.hooks.events import StopEvent, ToolCallEvent
from clio.marketplace.default import StandardAgent
from clio.script_functions import host
from clio_agent.client import ClioClient
from clio_agent.gact import context
from clio_agent.gact.app import build_app
from clio_agent.gact.script_calls import ScriptCallStopped, ScriptOffline
from clio_agent.hooks import HookFailure, HookOutcome, engine
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc


class Filter(BaseModel):
    state: Literal["open", "closed"] = "open"


@tool(read_only=True, title="Search tickets", timeout=15)
def tickets(filter: Filter, limit: int = 50) -> list[dict[str, Any]]:
    """List tickets that match a filter."""
    if limit > 100:
        raise ValueError("at most 100")
    return [{"state": filter.state, "limit": limit}]


@hook("tool_call", tools="shell_.*", fail_closed=True)
def no_force_push(call: HookEvent) -> Deny | None:
    refused = "--force" in call.arguments["command"]
    return hook.deny("Force pushes are not allowed.") if refused else None


@hook("tool_call", tools="shell_.*")
def watches_only(_call: HookEvent) -> None: ...


@hook("stop")
def not_yet(_event: HookEvent) -> None:
    raise PermissionError("Run the tests first.")


class Triage(StandardAgent):
    """A bug triager."""

    tools = [tickets]
    hooks = [no_force_push, watches_only, not_yet]


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    custom_marketplace(tmp_path, monkeypatch)
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


@pytest.fixture()
def session_id(client: ClioClient) -> str:
    return client.sessions.create(agent=client._agent_ref(Triage), unattended=True).id


@pytest.fixture()
def pool() -> Iterator[ThreadPoolExecutor]:
    with ThreadPoolExecutor(4) as threads:
        yield threads


def test_functions_travel_as_declarations_and_need_no_trust(
    client: ClioClient, session_id: str
) -> None:
    resolution = client._request("GET", f"/v1/sessions/{session_id}/agent").json()["resolution"]
    (row,) = [row for row in resolution["tools"] if row["plugin"] == "triage"]
    assert (row["name"], row["kind"], row["read_only"]) == ("tickets", "script", True)
    assert (row["title"], row["timeout_s"], row["defer"]) == ("Search tickets", 15, False)
    assert row["description"] == "List tickets that match a filter."
    schema = row["input_schema"]
    assert schema["required"] == ["filter"] and schema["properties"]["limit"]["default"] == 50
    assert schema["properties"]["filter"]["properties"]["state"]["enum"] == ["open", "closed"]
    hooks = [
        (row["id"], row["event"], row["offline"])
        for row in resolution["hooks"]
        if row["plugin"] == "triage"
    ]
    assert hooks == [
        ("triage.no_force_push", "PreToolUse", "refuse"),
        ("triage.watches_only", "PreToolUse", "skip"),
        ("triage.not_yet", "Stop", "skip"),
    ]
    # The server runs nothing of theirs, so there is nothing to trust.
    assert not client.sessions.get(session_id).metadata.get("unattended_trusted")


@pytest.mark.parametrize(
    ("attribute", "entry", "says"),
    [
        ("tools", len, "put @tool above the function"),
        ("tools", native_tool("shell_bash"), "a tool of CLIO itself"),
        ("tools", tool(lambda *names: names, name="many"), "has no name the agent can use"),
        ("tools", tool(lambda: 1, name="find it"), "not a name for a tool"),
        ("hooks", len, "not a hook"),
        ("hooks", hook("session_start")(len), "this script makes and ends the session itself"),
        ("hooks", hook("tool_call", tools="(")(len), "not a regular expression"),
    ],
)
def test_a_function_the_agent_cannot_use_is_refused_where_it_is_written(
    attribute: str, entry: Any, says: str
) -> None:
    with pytest.raises(AgentDefinitionError, match=says):
        type("Bad", (StandardAgent,), {"__doc__": "Bad.", attribute: [entry]})


def test_a_call_waits_for_the_script_over_the_api(
    app: Any, client: ClioClient, session_id: str, pool: ThreadPoolExecutor
) -> None:
    path = f"/v1/sessions/{session_id}/script-calls"
    calls = app.state.script_calls

    def watch(host_id: str = "host_a", **body: Any) -> Any:
        return client._http.post(f"{path}/watch", json={"host": host_id, "wait_s": 10, **body})

    def ask(**options: Any) -> Future[Any]:
        return pool.submit(calls.call, session_id, "tool", "tickets", {"arguments": {}}, **options)

    def refused(response: Any) -> tuple[int, str]:
        return response.status_code, response.json()["error"]["error"]

    with pytest.raises(ScriptOffline):
        ask().result(5)
    assert watch(attach=True, wait_s=0).json() == {"calls": [], "withdrawn": []}

    waiting = ask()
    (call,) = watch().json()["calls"]
    assert (call["kind"], call["name"], call["arguments"]) == ("tool", "tickets", {})
    assert call["session_id"] == session_id
    listed = client._request("GET", path).json()
    assert listed == {"online": True, "calls": [call]}
    # The script holds it now, so it is not given out again.
    assert watch(holding=[call["id"]], wait_s=0).json()["calls"] == []
    answered = client._http.post(f"{path}/{call['id']}/answer", json={"result": [1, None]})
    assert answered.status_code == 200 and waiting.result(5).value == [1, None]
    late = client._http.post(f"{path}/{call['id']}/answer", json={"result": 2})
    assert refused(late) == (409, "script_call_resolved")

    # A stopped turn takes its call back, and tells the script.
    stop = threading.Event()
    stopping = ask(stopped=stop)
    (call,) = watch().json()["calls"]
    stop.set()
    with pytest.raises(ScriptCallStopped):
        stopping.result(5)
    assert watch(holding=[call["id"]]).json() == {"calls": [], "withdrawn": [call["id"]]}

    # Another script takes over: the first is told, and what it was doing has no answer.
    left_open = ask()
    assert watch().json()["calls"]
    assert watch("host_b", attach=True, wait_s=0).status_code == 200
    with pytest.raises(ScriptOffline) as gone:
        left_open.result(5)
    assert gone.value.started
    assert refused(watch(wait_s=0)) == (409, "script_host_replaced")

    # A script that says goodbye is gone at once.
    waiting = ask()
    assert client._http.delete(f"{path}/hosts/host_b").json() == {"left": True}
    with pytest.raises(ScriptOffline):
        waiting.result(5)
    assert client._request("GET", path).json() == {"online": False, "calls": []}


def test_the_client_answers_with_what_the_function_did(
    app: Any, client: ClioClient, session_id: str
) -> None:
    calls = app.state.script_calls

    def ask(name: str, arguments: dict[str, Any]) -> Any:
        return calls.call(session_id, "tool", name, {"arguments": arguments}, timeout_s=10)

    answering = host(client, session_id, Triage)
    assert answering is not None
    try:
        given = {"filter": {"state": "closed"}, "limit": 7}
        assert ask("tickets", given).value == [{"state": "closed", "limit": 7}]
        raised = ask("tickets", {"filter": {}, "limit": 101}).error
        assert (raised["reason"], raised["type"], raised["message"]) == (
            "raised",
            "ValueError",
            "at most 100",
        )
        wrong = ask("tickets", {"filter": {"state": "lost"}}).error
        assert wrong["reason"] == "invalid" and "filter.state" in wrong["message"]
        assert ask("renamed", {}).error["reason"] == "unknown"
    finally:
        answering.close()
    started = time.monotonic()
    with pytest.raises(ScriptOffline):
        ask("tickets", {"filter": {}})
    assert time.monotonic() - started < 1


def test_a_hook_decides_in_the_script_and_refuses_or_is_skipped_without_it(
    app: Any, client: ClioClient, session_id: str
) -> None:
    def fire(event: HookEvent) -> HookOutcome:
        token = context.set_app(app)
        try:
            return engine.fire(event.point, replace(event, session_id=session_id))
        finally:
            context.reset(token)

    def call(tool: str, **arguments: Any) -> HookOutcome:
        return fire(ToolCallEvent(tool_name=tool, tool_input=arguments))

    def refusal(outcome: HookOutcome) -> str | None:
        return outcome.denied.reason if outcome.denied is not None else None

    def failures(outcome: HookOutcome) -> dict[str, Any]:
        return {record.hook: record.failure for record in outcome.records}

    answering = host(client, session_id, Triage)
    assert answering is not None
    try:
        pushed = call("shell_bash", command="git push --force")
        assert refusal(pushed) == "Force pushes are not allowed."
        assert refusal(call("shell_bash", command="ls")) is None
        assert call("fs_write_file", path="a").records == ()
        assert refusal(fire(StopEvent())) == "Run the tests first."
    finally:
        answering.close()

    pushed = call("shell_bash", command="ls")
    assert (refusal(pushed) or "").startswith("script_hooks_offline: ")
    done = fire(StopEvent())
    assert refusal(done) is None
    assert failures(done) == {"triage.not_yet": HookFailure.script_hooks_offline}


def test_a_declaration_the_server_cannot_use_is_refused_with_its_reason(
    client: ClioClient,
) -> None:
    from clio.agent import _checksum

    file = "ai.iowarp.clio/script.json"
    good = json.loads(Triage.wire()["content"]["files"][file])
    tool_part = next(p for p in good["declaration"]["parts"] if p["kind"] == "tool")
    looped = {"tickets": {"type": "object", "properties": {"a": {"$ref": "#"}}}}

    def with_part(part: dict[str, Any]) -> dict[str, Any]:
        return {**good, "declaration": {**good["declaration"], "parts": [part]}}

    for body, says in (
        (with_part({**tool_part, "name": "find it"}), "is not a tool name"),
        ({**good, "schemas": looped}, r"no \$ref"),
        (with_part({**tool_part, "module": "os"}), "module"),
        (with_part({"kind": "hook", "name": "h", "point": "nope"}), "point"),
        (with_part({"kind": "hook", "name": "h", "point": "session_end"}), "not one a script"),
    ):
        record = {key: value for key, value in Triage.wire().items() if key != "checksum"}
        record["content"]["files"][file] = json.dumps(body)
        record["checksum"] = _checksum(record)
        answer = client._http.put("/v1/agents/script", json=record)
        assert answer.status_code == 422, answer.text
        error = answer.json()["error"]
        assert error["error"] == "script_content_invalid"
        with pytest.raises(AssertionError, match=says):
            raise AssertionError(error["message"])
