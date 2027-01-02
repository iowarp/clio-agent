"""A part that shares what it signs in with: the card says it, and an older yes is asked once."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from clio_agent.connectors import shared_sandbox
from clio_agent.gact import connector_outside, permission_gate
from clio_agent.gact import shared_sign_in_question as question
from clio_agent.gact.agents import resolution
from clio_agent.plugins import own_access, shared_sign_ins
from clio_agent.plugins.store import PluginStore
from clio_agent.runtime import sandbox
from clio_agent.tools.mcp_config import MCPServerSpec, load_mcp_servers

SCHEMA = "https://agent-plugins.org/schemas/1.0.0"


def _marketplace(root: Path) -> Path:
    plugin = root / "plugins" / "runs"
    plugin.mkdir(parents=True)
    manifest = {"$schema": f"{SCHEMA}/plugin.schema.json", "name": "runs", "version": "1.0.0"}
    (plugin / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    servers = {
        "signed": {"type": "stdio", "command": "signed.cmd", "env": {"KEY": "${RUNS_KEY}"}},
        "plain": {"type": "stdio", "command": "plain.cmd"},
    }
    declared = {"$schema": f"{SCHEMA}/mcp.schema.json", "mcpServers": servers}
    (plugin / "mcp.json").write_text(json.dumps(declared), encoding="utf-8")
    return root


def test_a_plugin_accepted_before_is_asked_about_once(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PluginStore(tmp_path / "store")
    monkeypatch.setattr("clio_agent.plugins.service.plugin_store_root", lambda **_: store.root)
    store.install(str(_marketplace(tmp_path / "lab")), name="lab")
    outside = False
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: outside)
    monkeypatch.setattr(shared_sign_ins, "_WAITING", set())
    store.trust("lab")
    (record,) = store.installed_records()
    assert not shared_sign_ins.missing(store, record)  # each has a container of its own

    assert shared_sign_ins.check("runs", "plain") == ()
    with pytest.raises(shared_sign_ins.NotAnsweredError, match="sign_in_not_answered"):
        shared_sign_ins.check("runs", "signed")  # it left its container, which no card knew
    assert shared_sign_ins.missing(store, record) == {"signed"}

    outside = True  # the card says so now
    store.trust("lab")
    assert not shared_sign_ins.missing(store, record)
    assert shared_sign_ins.check("runs", "signed") == ("runs/signed",)


def test_the_question_is_asked_until_it_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PluginStore(tmp_path / "store")
    store.install(str(_marketplace(tmp_path / "lab")), name="lab")
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: False)
    store.trust("lab")
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: True)
    (record,) = store.installed_records()
    app = SimpleNamespace(state=SimpleNamespace(permissions={}, sessions={}))
    monkeypatch.setattr(question, "_may_need", lambda: True)
    monkeypatch.setattr(resolution, "plugin_service", lambda _app: SimpleNamespace(store=store))
    monkeypatch.setattr(question.unattended_trust, "answer_alone", lambda *_: None)
    asked: list[str] = []
    answers = iter(["deny", "allow"])

    def person(_app: object, session: str, *_rest: object) -> str:
        asked.append(session)
        return next(answers)

    monkeypatch.setattr(permission_gate, "_ask_person", person)
    for session in ("one", "one", "two", "three"):  # a no holds in its conversation, a yes in all
        question.ask(app, session, {"runs"})
    assert asked == ["one", "two"]
    assert not shared_sign_ins.missing(store, record)


def test_a_connector_shares_its_key_only_after_a_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Asked where it is turned on, and with a message where it was turned on before."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    fixtures = Path(__file__).resolve().parents[1] / "fixtures" / "connectors"
    monkeypatch.setenv("CLIO_CONNECTOR_CATALOG_DIRS", str(fixtures))
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: True)
    monkeypatch.setattr(shared_sandbox, "_WAITING", set())
    monkeypatch.setattr(sandbox, "fence_enforced", lambda: True)
    monkeypatch.setattr(question.unattended_trust, "answer_alone", lambda *_: None)
    app = SimpleNamespace(
        state=SimpleNamespace(
            permissions={}, sessions={"one": SimpleNamespace(parent_session_id="", metadata={})}
        )
    )
    asked: list[str] = []
    answers = iter(["deny", "allow"])

    def person(_app: object, _session: str, _name: str, _args: object, card: dict, *_: object):
        asked.append(card["consent"]["scope"])
        return next(answers)

    monkeypatch.setattr(permission_gate, "_ask_person", person)
    assert shared_sandbox.check("fixture-plain") == ()
    with pytest.raises(shared_sign_ins.NotAnsweredError, match="sign_in_not_answered"):
        shared_sandbox.check("fixture-secret")
    for _ in range(2):  # a no is kept: no message asks again
        connector_outside.ask_to_share(app, "one", "fixture-secret")
    with pytest.raises(shared_sign_ins.NotAnsweredError, match="sign_in_not_shared"):
        shared_sandbox.check("fixture-secret")
    for _ in range(2):  # until the person turns it on again
        connector_outside.ask_in_conversation(app, "one", "fixture-secret", "turn_on")
    assert asked == ["connector_shared_sign_in"] * 2
    assert shared_sandbox.check("fixture-secret") == ("fixture-secret/token",)


def test_a_server_of_mcp_yaml_shares_its_values_only_after_a_yes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Another value asks nothing, another variable does, and no value is kept."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setattr(shared_sandbox, "_WAITING", set())
    monkeypatch.setattr(question, "_may_need", lambda: True)
    monkeypatch.setattr(question.unattended_trust, "answer_alone", lambda *_: None)
    monkeypatch.setattr(resolution, "plugin_service", lambda _app: SimpleNamespace(store=store))
    store = PluginStore(tmp_path / "store")
    written = tmp_path / "home" / "config" / "mcp.yaml"
    written.parent.mkdir(parents=True)

    def write(**env: str) -> MCPServerSpec:
        servers = {"lab": {"command": "lab-server", "env": env}, "bare": {"command": "bare"}}
        written.write_text(json.dumps({"mcp_servers": servers}), encoding="utf-8")
        return load_mcp_servers(cwd=tmp_path)["lab"]

    asked: list[str] = []

    def person(_app: object, _session: str, _name: str, _args: object, card: dict, *_: object):
        asked.append(card["summary"])
        return "allow"

    monkeypatch.setattr(permission_gate, "_ask_person", person)
    session = SimpleNamespace(
        workspace_id="", working_directory=str(tmp_path), parent_session_id="", metadata={}
    )
    monkeypatch.setattr(question, "session_workspace_root", lambda *_: str(tmp_path))
    app = SimpleNamespace(state=SimpleNamespace(permissions={}, sessions={"one": session}))
    lab = shared_sandbox.served(write(LAB_LOGIN="sesame", LEVEL="2"))
    with pytest.raises(shared_sign_ins.NotAnsweredError, match="LAB_LOGIN, LEVEL"):
        shared_sandbox.check(lab)
    question.ask(app, "one", set())
    shared_sandbox.served(write(LAB_LOGIN="another", LEVEL="2"))
    question.ask(app, "one", set())
    assert len(asked) == 1 and "LAB_LOGIN, LEVEL" in asked[0] and "sesame" not in asked[0]
    assert shared_sandbox.check(lab) == (f"{lab}/LAB_LOGIN", f"{lab}/LEVEL")
    kept = (written.parent / "connectors.yaml").read_text(encoding="utf-8")
    assert "sesame" not in kept and "another" not in kept
    shared_sandbox.served(write(LAB_LOGIN="another", OTHER="2"))
    question.ask(app, "one", set())
    assert len(asked) == 2
