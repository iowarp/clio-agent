"""The relay operations a view follows the link of (relay's viewer contract, D5)."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.gact import mcp_app_link
from clio_agent.gact import mcp_app_served_address as served_address
from clio_agent.gact.mcp_app_served_address import Served


def _app(*known: tuple[str, Served]) -> Any:
    app = SimpleNamespace(state=SimpleNamespace())
    ledger = served_address._ledger(app)
    for token, served in known:
        ledger[token] = served
    return app


def _record(**tool_input: Any) -> Any:
    return SimpleNamespace(
        session_id="s1", app_instance_id="a1", source_namespace="paraview", tool_input=tool_input
    )


def test_the_operations_come_from_the_arguments_the_needs_and_the_saved_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        ("127.0.0.1:41001", Served("relay", "op_args", "http", "address", "ares")),
        ("127.0.0.1:41002", Served("relay", "op_need", "pvserver", "address", "ares")),
    )
    saved = {"served_addresses": [{"server": "relay", "operation": "op_saved", "site": "lab"}]}
    monkeypatch.setattr("clio_agent.gact.mcp_app_calls.saved_call", lambda *_a: saved)
    monkeypatch.setattr(
        mcp_app_link,
        "_connector_values",
        lambda _app, sid, ns: {"pvserver": "127.0.0.1:41002"} if ns == "paraview" else {},
    )
    found = mcp_app_link.served_operations(app, _record(url="http://127.0.0.1:41001/"))
    assert found == [
        {"server": "relay", "operation": "op_saved", "site": "lab"},
        {"server": "relay", "operation": "op_args", "site": "ares"},
        {"server": "relay", "operation": "op_need", "site": "ares"},
    ]


def test_one_operation_is_named_once_and_a_view_on_no_served_address_follows_none(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    app = _app(
        ("127.0.0.1:41001", Served("relay", "op_1", "http", "address", "ares")),
        ("127.0.0.1:41003", Served("relay", "op_1", "ws", "address", "ares")),
    )
    monkeypatch.setattr("clio_agent.gact.mcp_app_calls.saved_call", lambda *_a: None)
    monkeypatch.setattr(mcp_app_link, "_connector_values", lambda *_a: {})
    both = _record(a="127.0.0.1:41001", b="127.0.0.1:41003")
    assert mcp_app_link.served_operations(app, both) == [
        {"server": "relay", "operation": "op_1", "site": "ares"}
    ]
    assert mcp_app_link.served_operations(app, _record(path="/data/run.vtu")) == []
