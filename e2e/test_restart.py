"""Journey: CLIO is killed in the middle of a turn; the conversation survives the restart.

A power cut or a crash ends the server and its clio-core daemon at once while the model
is still answering. After CLIO starts again on the same home, the person finds the
conversation in the list with every earlier message intact, the cut turn finished by the
restart (CLIO resumes it in place, docs/design/stop-and-restart.md section 2), and a new
question answered from the earlier turns. The last check is on the model's side: the
follow-up rule only matches when the earlier turn reached the model's context.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable

import pytest
from conftest import BUSY, Clio, wait_for

pytestmark = pytest.mark.e2e


def _oldest_first(messages: list) -> list:
    return sorted(messages, key=lambda message: message.created_at)


# Two cold boots of a real server and its clio-core daemon on the same store.
@pytest.mark.timeout(900)
def test_conversation_survives_a_kill_mid_turn(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio()
    code = f"kestrel-{secrets.token_hex(4)}"
    clio.model.play(
        [
            {"when": {"user": "remember the code"}, "reply": {"text": "Noted."}},
            {
                "when": {"user": "long count"},
                "reply": {"text": "Counted to a thousand.", "delay_s": 900},
            },
        ]
    )
    clio.start()
    with clio.client() as client:
        conversation = client.session(title="Restart journey")
        first = conversation.run(f"Please remember the code {code}.")
        assert first.status == "completed", f"{first.error}{clio.explain()}"
        sid = conversation.id
        before = {m.id: m for m in client.messages.list(sid) if m.role in {"user", "assistant"}}

        client.messages.post(sid, "Start the long count.")
        wait_for(
            lambda: any("long count" in row.get("user", "") for row in clio.model.requests()),
            120,
            "the long turn to reach the model",
        )
        assert client.sessions.get(sid).status in BUSY

    clio.kill()
    clio.model.play(
        [
            {"when": {"user": "long count"}, "reply": {"text": "Counted to a thousand."}},
            {
                "when": {"user": "which code", "history": code},
                "reply": {"text": f"You gave me {code}."},
            },
        ],
        default={"text": "I have no earlier turns to go on."},
    )
    clio.start()

    with clio.client() as client:
        listed = {session.id for session in client.sessions.list()}
        assert sid in listed, f"the conversation is not listed after the restart{clio.explain()}"

        status = wait_for(
            lambda: (s := client.sessions.get(sid).status) not in BUSY and s,
            180,
            "the cut turn to settle after the restart",
        )
        messages = _oldest_first(client.messages.list(sid))
        by_id = {message.id: message for message in messages}
        for message_id, earlier in before.items():
            kept = by_id.get(message_id)
            assert kept is not None, f"{earlier.role} message {message_id} lost{clio.explain()}"
            assert kept.text() == earlier.text(), f"message {message_id} changed"

        last_user = max(i for i, m in enumerate(messages) if m.role == "user")
        assert "long count" in messages[last_user].text()
        tail = messages[last_user + 1 :]
        assert any(m.stop_reason == "end_turn" for m in tail) or any(m.error_info for m in tail), (
            f"the cut turn neither finished nor carries a reason (status {status}): "
            f"{[(m.role, m.stop_reason, m.error_info) for m in tail]}{clio.explain()}"
        )

        followup = client.session(id=sid).run("Which code did I give you?")
        assert followup.status == "completed", f"{followup.error}{clio.explain()}"
        assert code in followup.text, (
            f"the follow-up was answered without the earlier turns: {followup.text!r}"
            f"{clio.explain()}"
        )
