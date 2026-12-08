"""A person's click approves exactly where the drawn button says it connects."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.gact import server_actions
from clio_agent.gact.runtime import egress_declared, egress_holds

GATE = {"host": "gate.example.org", "port": 22}
LAB = {"host": "lab.example.org", "port": 2200}
APP: Any = SimpleNamespace()


def _surface(*components: dict[str, Any]) -> Any:
    return SimpleNamespace(id="s1", messages=[{"updateComponents": {"components": components}}])


def _menu(row: str, reaches: Any) -> dict[str, Any]:
    context = {"token": f"t-{row}", "row": row, "reaches": reaches}
    return {"id": row, "action": {"event": {"name": "probe", "context": context}}}


def _state() -> Any:
    return SimpleNamespace(scope=SimpleNamespace(namespace="relay"), declared={})


@pytest.fixture
def held(monkeypatch: pytest.MonkeyPatch) -> list[list[tuple[str, int]]]:
    found: list[list[tuple[str, int]]] = []

    def hold(_app: Any, session_id: str, destinations: list[tuple[str, int]]) -> str:
        found.append(destinations)
        return session_id

    monkeypatch.setattr(egress_holds, "hold_picked", hold)
    monkeypatch.setattr(egress_declared, "_record", lambda *args: None)
    return found


def _click(name: str, context: dict[str, Any]) -> dict[str, Any]:
    return {"name": name, "sourceComponentId": "table", "context": context}


def test_a_row_click_approves_its_own_row_only(held: list[list[tuple[str, int]]]) -> None:
    table = {"id": "table", "rows": [_menu("a", [GATE]), _menu("b", [LAB])]}
    surface = _surface(table)
    click = _click("probe", {"token": "t-b", "row": "b", "reaches": [GATE]})

    got = asyncio.run(egress_declared.approve_click(APP, "sess", _state(), surface, click))

    assert got == [("lab.example.org", 2200)], "the drawn row decides, not the browser's list"
    forged = _click("probe", {"token": "made-up", "row": "b"})
    assert not asyncio.run(egress_declared.approve_click(APP, "sess", _state(), surface, forged))
    assert held == [[("lab.example.org", 2200)]]


def test_a_resolver_gets_what_the_person_typed_and_its_answer_is_held(
    held: list[list[tuple[str, int]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    asked: list[tuple[str, dict[str, Any]]] = []

    async def call(_app: Any, _sid: str, _scope: Any, name: str, args: Any, **_kw: Any) -> Any:
        asked.append((name, dict(args)))
        return SimpleNamespace(is_error=False, structured_content={"reaches": [GATE, LAB]})

    monkeypatch.setattr(server_actions, "call_server_action", call)
    context = {"token": "t1", "values": {"path": "/add"}, "reaches": "where"}
    button = {"id": "table", "action": {"event": {"name": "test", "context": context}}}
    typed = {"own": {"ssh_profile": "lab"}}
    click = _click("test", {"token": "t1", "values": typed, "reaches": "evil"})

    got = asyncio.run(egress_declared.approve_click(APP, "sess", _state(), _surface(button), click))

    assert asked == [("where", {"token": "t1", "values": typed})]
    assert got == [("gate.example.org", 22), ("lab.example.org", 2200)]


def test_a_resolver_that_fails_approves_nothing(
    held: list[list[tuple[str, int]]], monkeypatch: pytest.MonkeyPatch
) -> None:
    async def call(*_args: Any, **_kw: Any) -> Any:
        raise server_actions.ServerActionError(403, "a2ui_server_tool_not_app_visible", "no")

    monkeypatch.setattr(server_actions, "call_server_action", call)
    button = _menu("a", "where") | {"id": "table"}
    click = _click("probe", {"token": "t-a", "row": "a"})

    assert not asyncio.run(
        egress_declared.approve_click(APP, "sess", _state(), _surface(button), click)
    )
    assert held == []
