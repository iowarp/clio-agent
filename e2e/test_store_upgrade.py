"""Journey: a person updates CLIO and finds their conversations where they left them.

An older release (installed from PyPI into its own venv by CI) creates the store: its
home, the gact session ledger and the clio-core data. It stops gracefully, as an update
does. This build then opens the same home: the conversation is listed, every message is
intact, and a new question is answered from the earlier turns (the follow-up rule only
matches when they reached the model's context).

CI sets ``CLIO_E2E_OLD_PYTHON`` to the older release's interpreter and
``CLIO_E2E_OLD_VERSION`` to its version; without them the journey is skipped outside CI
and fails in CI.
"""

from __future__ import annotations

import os
import secrets
import subprocess
from collections.abc import Callable

import pytest
from conftest import MODEL_ID, Clio, wait_for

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
