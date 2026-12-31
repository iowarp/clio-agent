"""Journeys: a person updates CLIO and finds their conversations and plugins where they left them.

An older release (installed from PyPI into its own venv by CI) creates the store: its
home, the gact session ledger and the clio-core data. It stops gracefully, as an update
does. This build then opens the same home: the conversation is listed, every message is
intact, and a new question is answered from the earlier turns (the follow-up rule only
matches when they reached the model's context).

Their own plugins, which the older release kept in its store, are in My plugins, still trusted,
and the conversation that had one goes on calling it.

CI sets ``CLIO_E2E_OLD_PYTHON`` to the older release's interpreter and
``CLIO_E2E_OLD_VERSION`` to its version; without them the journey is skipped outside CI
and fails in CI.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import MODEL_ID, Clio, Model, tool_turn, wait_for

from clio_agent.client import Message

pytestmark = pytest.mark.e2e


def _old_release() -> tuple[str, str]:
    python = os.environ.get("CLIO_E2E_OLD_PYTHON", "")
    version = os.environ.get("CLIO_E2E_OLD_VERSION", "")
    if python and version:
        return python, version
    if os.environ.get("CI"):
        pytest.fail("CI must install the older release and set CLIO_E2E_OLD_PYTHON/_VERSION")
    pytest.skip("needs an older release installed (CLIO_E2E_OLD_PYTHON, CLIO_E2E_OLD_VERSION)")


def _with_a_tool(name: str, tool: str, says: str) -> dict[str, str]:
    """A plugin as one was written for the older release."""
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": name,
        "version": "1.0.0",
        "description": f"The {name} plugin.",
    }
    part = f"""from clio_agent.sdk import tool


@tool(read_only=True)
def {tool}(text: str) -> str:
    "Counts the words of a text."
    return f"{says} {{len(text.split())}}"
"""
    return {"plugin.json": json.dumps(manifest), "ai.iowarp.clio/tools/parts.py": part}


@dataclass
class Updated:
    """What the older release left on the store, and this build on the same one."""

    new: Clio
    version: str
    code: str
    #: The conversation that was given the code, and its messages as they were.
    talk: str
    before: dict[str, str]
    #: The conversation that has a plugin of the person's own.
    counting: str


CREATED = {
    "workspace_id": "ws_default",
    # The current SDK requires a matching server. Naming the scripted model on the
    # old wire API also makes the first message wait for the host being built at boot.
    "model": {"provider_id": "lm_studio", "model_id": MODEL_ID},
}
RULES = [
    *tool_turn(
        "write the reader",
        "make_plugin",
        {"name": "reader", "files": _with_a_tool("reader", "read_words", "read")},
        say="Writing it.",
        then="Written.",
    ),
    *tool_turn("count them", "count_words", {"text": "a b c"}, say="Counting.", then="Done."),
]


def _ask(clio: Clio, sid: str, text: str, turns: int) -> list[Message]:
    """One more turn of the conversation; all its messages, once it has had ``turns``."""
    endpoint = f"/v1/sessions/{sid}/messages"
    clio.post(endpoint, {"parts": [{"type": "text", "text": text}]})

    def answered() -> list[Message]:
        rows = [Message.model_validate(row) for row in clio.get(endpoint)["messages"]]
        done = [m for m in rows if m.role == "assistant" and m.stop_reason]
        idle = clio.get(f"/v1/sessions/{sid}")["status"] == "idle"
        return rows if len(done) >= turns and idle else []

    return wait_for(answered, 240, f"the answer to {text!r}{clio.explain()}")


def _tools_said(clio: Clio) -> list[str]:
    """What the tools have said in the conversation the model was last asked in."""
    return [said for role, said in clio.model.requests()[-1]["messages"] if role == "tool"]


def _on_the_older_release(old: Clio, version: str, code: str) -> Updated:
    """The person's work before the update: a conversation, and plugins of their own."""
    old.model.play([{"when": {"user": "remember the code"}, "reply": {"text": "Noted."}}, *RULES])
    old.start()
    talk = old.post("/v1/sessions", {**CREATED, "title": "Update journey", "unattended": True})
    saved = _ask(old, talk["id"], f"Please remember the code {code}.", 1)
    before = {m.id: m.text() for m in saved}
    assert "Noted." in before.values(), f"{before}{old.explain()}"

    skill = "---\nname: weigh\ndescription: How to weigh.\n---\nTwice.\n"
    old.post("/v1/plugins/local", {"name": "weigh", "skill": skill}, timeout=120)
    counter = {"name": "counter", "files": _with_a_tool("counter", "count_words", "counted")}
    old.post("/v1/plugins/local", counter, timeout=120)
    old.post("/v1/plugins/marketplaces/private-local/trust", {}, timeout=120)
    sid = old.post("/v1/sessions", {**CREATED, "approval_mode": "bypass"})["id"]
    joined = httpx.patch(
        f"{old.url}/v1/sessions/{sid}/agent",
        json={"add": ["private-local/counter"]},
        headers=old._headers(),
        timeout=120.0,
    )
    assert joined.status_code == 200, joined.text
    _ask(old, sid, "Please write the reader.", 1)
    _ask(old, sid, "Please count them.", 2)
    assert any("counted 3" in said for said in _tools_said(old)), old.explain()
    old.stop()
    return Updated(old, version, code, talk["id"], before, sid)


@pytest.fixture(scope="module")
def updated(
    tmp_path_factory: pytest.TempPathFactory,
    folder_for: Callable[[Path], Path],
    workspace_for: Callable[[Path], Path],
) -> Iterator[Updated]:
    """An older release used and stopped, and this build started on its store."""
    python, version = _old_release()
    installed = subprocess.run(  # noqa: S603 - fixed argv
        [python, "-c", "import clio_agent; print(clio_agent.__version__)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert installed == version, f"the older venv runs {installed}, not {version}"

    root = folder_for(tmp_path_factory.mktemp("updated"))
    old = Clio(root, Model(), workspace=workspace_for(root), python=python)
    new = Clio(root, Model(), workspace=workspace_for(root))
    try:
        left = _on_the_older_release(old, version, f"osprey-{secrets.token_hex(4)}")
        new.start()
        yield replace(left, new=new)
    finally:
        for server in (old, new):
            server.close()
            server.model.close()


# Boots an older release and then this build on the same store, each with its clio-core.
@pytest.mark.timeout(900)
def test_update_keeps_the_conversation(updated: Updated) -> None:
    new, sid, code, version = updated.new, updated.talk, updated.code, updated.version
    new.model.play(
        [
            {
                "when": {"user": "which code", "history": code},
                "reply": {"text": f"You gave me {code}."},
            }
        ],
        default={"text": "I have no earlier turns to go on."},
    )
    with new.client() as client:
        listed = {session.id for session in client.sessions.list()}
        assert sid in listed, f"the {version} conversation is not listed{new.explain()}"
        after = {m.id: m.text() for m in client.messages.list(sid)}
        for message_id, text in updated.before.items():
            assert after.get(message_id) == text, (
                f"message {message_id} from {version} was lost or changed{new.explain()}"
            )
        followup = client.session(id=sid).run("Which code did I give you?")
        assert followup.status == "completed", f"{followup.error}{new.explain()}"
        assert code in followup.text, (
            f"the follow-up was answered without the {version} turns: {followup.text!r}"
            f"{new.explain()}"
        )


@pytest.mark.timeout(900)
def test_update_moves_the_persons_plugins(updated: Updated) -> None:
    new, sid = updated.new, updated.counting
    new.model.play(RULES)
    listed: dict[str, Any] = {
        row["plugin"]: row for row in new.get("/v1/plugins/mine", timeout=120)["plugins"]
    }
    assert set(listed) == {"weigh", "counter", "reader"}, f"{listed}{new.explain()}"
    assert all(row["running"] for name, row in listed.items() if name != "reader"), listed
    # Nobody had trusted what CLIO wrote, so it waits still.
    assert listed["reader"]["waiting"] and not listed["reader"]["running"]
    # Each stays in the conversations it was picked for, and in no other.
    assert {row["applies_to"] for row in listed.values()} == {"here"}, listed
    agent = new.get(f"/v1/sessions/{sid}/agent", timeout=120)
    assert "count_words" in agent["resolution"]["tool_names"], new.explain()
    _ask(new, sid, "Please count them.", 3)
    said = [text for text in _tools_said(new) if "counted 3" in text]
    assert len(said) == 2, f"{said}{new.explain()}"
    other = new.post("/v1/sessions", {**CREATED, "approval_mode": "bypass"})["id"]
    agent = new.get(f"/v1/sessions/{other}/agent", timeout=120)
    assert "count_words" not in agent["resolution"]["tool_names"], new.explain()
