"""A script's agent sends work to a peer it lists, and the script lands the peer's branch."""

from __future__ import annotations

import subprocess
from collections.abc import Callable
from pathlib import Path
from uuid import uuid4

import pytest
from conftest import MODEL_ID, Clio, tool_turn, wait_for
from test_acp_peer import _install_notebook
from test_coder_package import _edit_rules, coding_server
from test_coder_package import pytestmark as needs_the_coder

from clio import AcpExternalAgent, LMStudio, NotFoundError, UnsupportedError
from clio.deploy import Remote, shared_client
from clio.marketplace.default import ClioCoder, StandardAgent
from clio_agent.client import InvalidRequestError
from clio_agent.client.api.peers import LandOutcome, LandStrategy

__all__ = ["coding_server"]  # a fixture

pytestmark = pytest.mark.e2e


class Desk(StandardAgent):
    """A desk that sends repository changes to the coder."""

    id = "peer-desk"
    peers = [ClioCoder]
    subagent_models = {ClioCoder: LMStudio(MODEL_ID)}


class Notebook(AcpExternalAgent):
    """A peer that a plugin on the server declares, selected by its id."""

    id = "notebook"


@pytest.mark.timeout(300)
def test_a_script_reads_and_changes_a_peers_own_settings(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    clio = own_clio()
    clio.start()
    _install_notebook(clio, tmp_path / "notebook")
    target = Remote(clio.url, token=clio.token)
    client = shared_client(target)
    try:
        with Notebook(on=target, banner=False, workspace=clio.workspace) as notebook:
            with notebook.session() as chat:
                assert client.peers.settings(chat.id).settings == []  # it has not started yet
                assert client.peers.set(chat.id, "compact", True).editable
                compact = client.peers.settings(chat.id)["compact"]
                assert (compact.type, compact.current_value) == ("boolean", True)
                with pytest.raises(InvalidRequestError) as unknown:
                    client.peers.set(chat.id, "nothing", True)
                assert unknown.value.error == "setting_not_found"
                with pytest.raises(UnsupportedError) as no_worktree:
                    client.peers.diff(chat.id)
                assert no_worktree.value.error == "workspace_ops_unsupported"
                stopped = client.peers.cancel(chat.id)
                assert not stopped.cancelled and stopped.reason, stopped
                assert [row.id for row in client.peers.sessions(Notebook, limit=1)] == [chat.id]
    finally:
        client.close()


# One server, one planning turn and one worker of the coding engine.
@needs_the_coder[1]
@pytest.mark.timeout(420)
def test_an_agent_delegates_to_a_peer_and_the_script_lands_its_branch(
    coding_server: Clio, capfd: pytest.CaptureFixture[str]
) -> None:
    clio, receipt = coding_server, uuid4().hex
    # The coder commits as the person's git does; a signing key is not part of this journey.
    subprocess.run(["git", "config", "commit.gpgsign", "false"], cwd=clio.workspace, check=True)
    clio.model.play(
        [
            *_edit_rules("child receipt", receipt),
            *tool_turn(
                "delegate this",
                "spawn_agent_task",
                {"agent": "coder", "task": "Write and commit a child receipt."},
                say="Sending the assignment.",
                then="Assignment sent.",
            ),
        ]
    )
    target = Remote(clio.url, token=clio.token)
    client = shared_client(target)
    try:
        assert client.peers.availability(ClioCoder), client.peers.availability(ClioCoder)
        coder = client.peers.get(ClioCoder)
        assert coder in client.peers.list() and coder.availability.available
        assert (coder.protocol, coder.workspace_mode) == ("acp", "worktree")
        assert coder.subagent is not None and coder.subagent["id"] == "coder"
        with pytest.raises(NotFoundError, match="clio-coder"):
            client.peers.get("nobody")

        with Desk(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as desk:
            run = desk.run("Delegate this to the coding agent.", timeout=180)
        assert run.completed, f"{run.error}{clio.explain()}"
        assert "coder (CLIO Coder)" in capfd.readouterr().err

        (task,) = clio.get(f"/v1/sessions/{run.session_id}/agent-tasks")["tasks"]
        wait_for(
            lambda: (
                clio.get(f"/v1/agent-tasks/{task['task_id']}")["status"] in {"completed", "failed"}
            ),
            120,
            "the coder's work",
        )
        wait_for(
            lambda: client.sessions.get(task["child_session_id"]).status == "idle",
            30,
            "the coder's session to be free",
        )
        child = client.sessions.get(task["child_session_id"])
        # The model came from ``subagent_models``, not from the agent that delegated.
        assert child.metadata["model_choice"]["source"] == "script", child.metadata
        assert [row.id for row in client.peers.sessions(ClioCoder)] == [child.id]

        work = client.peers.diff(child.id)
        assert [(row.path, row.status) for row in work.files] == [("receipt.txt", "A")], work
        assert not work.dirty and work.base_branch == "main", work
        assert f"+{receipt}\n" in work.patch

        with pytest.raises(TypeError, match=r"LandStrategy\.ff_only"):
            client.peers.land(child.id, strategy="ff_only")  # type: ignore[arg-type]
        with pytest.raises(InvalidRequestError) as refused:
            client.peers.diff(run.session_id)
        assert refused.value.error == "session_not_external"
        landed = client.peers.land(
            child.id, strategy=LandStrategy.squash, message="Record the child receipt"
        )
        assert landed.landed and landed.outcome is LandOutcome.squashed, landed
        assert (landed.source_branch, landed.target_branch) == (work.branch, "main")
        assert (Path(clio.workspace) / "receipt.txt").read_text() == receipt + "\n"
        subject = subprocess.check_output(
            ["git", "log", "-1", "--format=%s", "main"], cwd=clio.workspace, text=True
        )
        assert subject.strip() == "Record the child receipt"
        again = client.peers.land(child.id)
        assert not again.landed and again.outcome is LandOutcome.up_to_date, again
    finally:
        client.close()
