"""A part that shares what it signs in with: the card says it, and an older yes is asked once."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from clio_agent.gact import permission_gate
from clio_agent.gact import shared_sign_in_question as question
from clio_agent.gact.agents import resolution
from clio_agent.plugins import own_access, shared_sign_ins
from clio_agent.plugins.store import PluginStore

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
    store.trust("lab")
    (record,) = store.installed_records()
    shared_sign_ins.check("runs", "signed")  # each has a container of its own

    outside = True  # a program left its container, or a new CLIO knows better
    assert shared_sign_ins.missing(store, record) == {"signed"}
    shared_sign_ins.check("runs", "plain")
    with pytest.raises(shared_sign_ins.NotAnsweredError, match="sign_in_not_answered"):
        shared_sign_ins.check("runs", "signed")

    store.trust("lab")  # the card says so now
    assert not shared_sign_ins.missing(store, record)
    shared_sign_ins.check("runs", "signed")


def test_the_question_is_asked_until_it_is_answered(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = PluginStore(tmp_path / "store")
    store.install(str(_marketplace(tmp_path / "lab")), name="lab")
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: False)
    store.trust("lab")
    monkeypatch.setattr(own_access, "outside_containers", lambda _argv: True)
    (record,) = store.installed_records()
    app = SimpleNamespace(state=SimpleNamespace(sessions={}))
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
