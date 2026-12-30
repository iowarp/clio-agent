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
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for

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


# Boots an older release and then this build on the same store, each with its clio-core.
@pytest.mark.timeout(900)
def test_update_keeps_the_conversation(own_clio: Callable[..., Clio]) -> None:
    python, version = _old_release()
    installed = subprocess.run(  # noqa: S603 - fixed argv
        [python, "-c", "import clio_agent; print(clio_agent.__version__)"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert installed == version, f"the older venv runs {installed}, not {version}"

    code = f"osprey-{secrets.token_hex(4)}"
    old = own_clio("store", python=python)
    old.model.play([{"when": {"user": "remember the code"}, "reply": {"text": "Noted."}}])
    old.start()
    # The current SDK requires a matching server. Naming the scripted model on the
    # old wire API also makes the first message wait for the host being built at boot.
    sid = old.post(
        "/v1/sessions",
        {
            "workspace_id": "ws_default",
            "title": "Update journey",
            "unattended": True,
            "model": {"provider_id": "lm_studio", "model_id": MODEL_ID},
        },
    )["id"]
    endpoint = f"/v1/sessions/{sid}/messages"
    old.post(endpoint, {"parts": [{"type": "text", "text": f"Please remember the code {code}."}]})

    def saved_messages() -> list[Message]:
        rows = [Message.model_validate(row) for row in old.get(endpoint)["messages"]]
        return rows if any(m.role == "assistant" and m.stop_reason for m in rows) else []

    saved = wait_for(saved_messages, 180, "the earlier release's reply")
    before = {m.id: m.text() for m in saved}
    assert "Noted." in before.values(), f"{before}{old.explain()}"
    old.stop()

    new = own_clio("store")
    new.model.play(
        [
            {
                "when": {"user": "which code", "history": code},
                "reply": {"text": f"You gave me {code}."},
            }
        ],
        default={"text": "I have no earlier turns to go on."},
    )
    new.start()
    with new.client() as client:
        listed = {session.id for session in client.sessions.list()}
        assert sid in listed, f"the {version} conversation is not listed{new.explain()}"
        after = {m.id: m.text() for m in client.messages.list(sid)}
        for message_id, text in before.items():
            assert after.get(message_id) == text, (
                f"message {message_id} from {version} was lost or changed{new.explain()}"
            )
        followup = client.session(id=sid).run("Which code did I give you?")
        assert followup.status == "completed", f"{followup.error}{new.explain()}"
        assert code in followup.text, (
            f"the follow-up was answered without the {version} turns: {followup.text!r}"
            f"{new.explain()}"
        )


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


# Boots an older release and then this build on the same store, each with its clio-core.
@pytest.mark.timeout(900)
def test_update_moves_the_persons_plugins(own_clio: Callable[..., Clio]) -> None:
    python, _version = _old_release()
    rules = [
        *tool_turn(
            "write the reader",
            "make_plugin",
            {"name": "reader", "files": _with_a_tool("reader", "read_words", "read")},
            say="Writing it.",
            then="Written.",
        ),
        *tool_turn("count them", "count_words", {"text": "a b c"}, say="Counting.", then="Done."),
    ]

    def ask(clio: Clio, sid: str, text: str, turns: int) -> list[str]:
        """One more turn of the conversation; what its tools have said in all of them."""
        endpoint = f"/v1/sessions/{sid}/messages"
        clio.post(endpoint, {"parts": [{"type": "text", "text": text}]})

        def answered() -> bool:
            rows = clio.get(endpoint)["messages"]
            done = [m for m in rows if m["role"] == "assistant" and m.get("stop_reason")]
            return len(done) >= turns and clio.get(f"/v1/sessions/{sid}")["status"] == "idle"

        wait_for(answered, 240, f"the answer to {text!r}")
        read = clio.model.requests()[-1]["messages"]
        return [said for role, said in read if role == "tool"]

    old = own_clio("plugins", python=python)
    old.model.play(rules)
    old.start()
    old.post(
        "/v1/plugins/local",
        {"name": "weigh", "skill": "---\nname: weigh\ndescription: How to weigh.\n---\nTwice.\n"},
        timeout=120,
    )
    old.post(
        "/v1/plugins/local",
        {"name": "counter", "files": _with_a_tool("counter", "count_words", "counted")},
        timeout=120,
    )
    old.post("/v1/plugins/marketplaces/private-local/trust", {}, timeout=120)
    model = {"provider_id": "lm_studio", "model_id": MODEL_ID}
    start = {"workspace_id": "ws_default", "approval_mode": "bypass", "model": model}
    sid = old.post("/v1/sessions", start)["id"]
    joined = httpx.patch(
        f"{old.url}/v1/sessions/{sid}/agent",
        json={"add": ["private-local/counter"]},
        headers=old._headers(),
        timeout=120.0,
    )
    assert joined.status_code == 200, joined.text
    ask(old, sid, "Please write the reader.", 1)
    assert any("counted 3" in said for said in ask(old, sid, "Please count them.", 2))
    old.stop()

    new = own_clio("plugins")
    new.model.play(rules)
    new.start()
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
    said = [text for text in ask(new, sid, "Please count them.", 3) if "counted 3" in text]
    assert len(said) == 2, f"{said}{new.explain()}"
    assert (
        "count_words"
        not in new.get(f"/v1/sessions/{new.post('/v1/sessions', start)['id']}/agent", timeout=120)[
            "resolution"
        ]["tool_names"]
    )
