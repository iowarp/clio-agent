"""``attended=Attended(...)``: what is refused before an agent is put to work."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import clio.running
from clio import Agent, Approval
from clio_agent.client import ClioClient, ClioOptions, ModelUse
from clio_agent.client.attended import Allow, Attended


class Triage(Agent):
    """A bug triager."""

    banner = False


def _allow(_request: object) -> Allow:
    return Allow()


async def _later(_request: object) -> Allow:
    return Allow()


@pytest.mark.parametrize(
    ("given", "says"),
    [
        ({"permission": _allow}, "question"),
        ({"question": str}, "permission"),
        ({"question": str, "permission": None}, "permission"),
        ({"question": str, "permission": _later}, "not an async one"),
    ],
)
def test_an_attended_run_needs_both_functions(given: dict[str, Any], says: str) -> None:
    with pytest.raises(TypeError, match=says):
        Attended(**given)


@pytest.fixture
def here(client: ClioClient, monkeypatch: pytest.MonkeyPatch) -> Iterator[ClioClient]:
    """The real application in this process as every run's server."""

    client.options = ClioOptions(url="http://127.0.0.1:9", banner=False)
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: client)
    model = ModelUse("ollama", "qwen3", "server")
    monkeypatch.setattr(clio.running, "check_model", lambda *_a, **_k: model)
    yield client


@pytest.mark.usefixtures("host_agent_executor")
def test_who_is_asked_is_fixed_by_how_the_session_was_made(
    here: ClioClient, tmp_path: Path
) -> None:
    before = {row.id for row in here.sessions.list()}
    with pytest.raises(ValueError, match="needs attended=Attended"):
        Triage.run("hello", approval=Approval.ask, workspace=tmp_path)
    assert {row.id for row in here.sessions.list()} == before

    attended = Attended(question=str, permission=_allow)
    unattended = Triage.run("hello", workspace=tmp_path)
    assert unattended.settings["approval"].value == "bypass"
    with pytest.raises(ValueError, match="made unattended"):
        Triage().session(id=unattended.session_id, attended=attended)
    assert here.sessions.get(unattended.session_id).approval_mode == "bypass"

    answered = Triage.run(
        "hello", workspace=tmp_path, attended=attended, approval=Approval.auto_edits
    )
    assert answered.status == "completed", answered.error
    session = here.sessions.get(answered.session_id)
    assert not session.metadata.get("unattended")
    assert session.approval_mode == "auto-edits"
    recorded = session.metadata["script_settings"]["attended"]["value"]
    assert recorded == "question=str, permission=_allow, timeout=60"
