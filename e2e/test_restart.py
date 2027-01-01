"""Journey: CLIO is killed in the middle of a turn; the conversation survives the restart.

A power cut or a crash ends the server and its clio-core daemon at once while the model
is still answering. After CLIO starts again on the same home, the person finds the
conversation in the list with every earlier message intact, the cut turn finished by the
restart (CLIO resumes it in place, docs/design/stop-and-restart.md section 2), and a new
question answered from the earlier turns. The last check is on the model's side: the
follow-up rule only matches when the earlier turn reached the model's context.

The second journey starts CLIO where its context engine, clio-core, is not installed: CLIO
exits before it starts anything and says why, with the fix; the doctor says the same.
"""

from __future__ import annotations

import json
import os
import secrets
import subprocess
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import BUSY, Clio, wait_for

from clio import PolicyNotLoaded
from clio_agent.client import ClioClient, ClioOptions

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
        listed = {session.id: session.status for session in client.sessions.list()}
        assert sid in listed, f"the conversation is not listed after the restart{clio.explain()}"

        status = wait_for(
            lambda: (s := client.sessions.get(sid).status) not in BUSY and s,
            180,
            "the cut turn to settle after the restart",
        )
        messages = _oldest_first(client.messages.list(sid))
        assert client.sessions.get(sid).status == listed[sid], "opening it changed its status"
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


def _doctor(clio: Clio) -> str:
    """What ``clio-agent doctor --json`` prints where ``clio`` would run."""
    printed = subprocess.run(  # noqa: S603 - fixed argv
        [clio.python, "-m", "clio_agent.ui.cli", "doctor", "--json"],
        env=clio.env(),
        cwd=clio.workspace,
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    ).stdout
    return printed[printed.index("{") :]


# One boot of a real server that starts nothing.
@pytest.mark.timeout(300)
def test_clio_without_its_context_engine_refuses_to_start(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    hidden = tmp_path / "no-clio-core"
    hidden.mkdir()
    (hidden / "sitecustomize.py").write_text(
        "import sys\nsys.modules['iowarp_core'] = sys.modules['clio_cte_core_ext'] = None\n",
        encoding="utf-8",
    )
    search = os.pathsep.join(filter(None, [str(hidden), os.environ.get("PYTHONPATH", "")]))
    clio = own_clio(extra_env={"PYTHONPATH": search})
    with pytest.raises(pytest.fail.Exception, match="CLIO exited with 1 before it was ready"):
        clio.start()
    said = clio.log_tail().strip().splitlines()[-1]
    prefix, fix = (
        "CLIO cannot start (clio_core_binding_absent): ",
        "Install a build of iowarp-core for this platform, then start CLIO again.",
    )
    assert said.startswith(prefix) and said.endswith(fix), said
    why = said.removeprefix(prefix)

    rows = json.loads(_doctor(clio))["integrations"]
    row = next(item for item in rows if item["name"] == "clio_core")
    assert (row["status"], row["summary"], row["next_action"]) == ("unavailable", why, fix), row


# One boot of a real server that starts nothing, and one the SDK starts.
@pytest.mark.timeout(300)
def test_clio_refuses_to_start_under_a_policy_it_cannot_use(
    own_clio: Callable[..., Clio], tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.yaml"
    policy.write_text("profile_id: lab\nname: Our lab\nversion: [1\n", encoding="utf-8")
    clio = own_clio(extra_env={"CLIO_MANAGED_POLICY_PATH": str(policy)})
    with pytest.raises(pytest.fail.Exception, match="CLIO exited with 1 before it was ready"):
        clio.start()
    said = clio.log_tail().strip().splitlines()[-1]
    assert said.startswith("CLIO cannot start (policy_not_loaded): "), said
    assert str(policy) in said and "not valid YAML in line" in said, said

    rows = json.loads(_doctor(clio))["integrations"]
    row = next(item for item in rows if item["name"] == "managed_policy")
    assert (row["status"], row["details"]["reason"]) == ("misconfigured", "policy_not_loaded")
    assert str(policy) in row["summary"] and row["next_action"], row

    for name, value in clio.env().items():
        if name.startswith("CLIO_"):  # the same home, for the server the SDK starts
            monkeypatch.setenv(name, value)
    options = ClioOptions(url=f"http://127.0.0.1:{clio.port}", banner=False)
    with pytest.raises(PolicyNotLoaded, match="not valid YAML in line"):
        ClioClient(options).open()
