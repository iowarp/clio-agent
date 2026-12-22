"""What a script gives a run and reads back: files, images, artifacts, changes, usage."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client.errors import ModelCannotSeeImages, ResultUnavailable
from clio_agent.client.events import FileDiffApplied
from clio_agent.client.results import Usage
from tests._harness import install_host_agent_executor
from tests.test_client.conftest import StubAgent
from tests.test_gact._writing_agent import WritingAgent

PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d4948445200000001000000010802000000907753de0000000c49444154"
    "08d763f8cfc0000003010100c9fe92ef0000000049454e44ae426082"
)


@pytest.fixture
def workspace(tmp_path: Path, client: ClioClient) -> Path:
    """The workspace folder the client's runs work in."""

    root = tmp_path / "work"
    root.mkdir()
    client.options = ClioOptions(url="http://testserver", workspace=str(root), banner=False)
    return root


@pytest.mark.usefixtures("host_agent_executor")
def test_files_reach_the_turn_from_the_workspace_or_as_uploads(
    client: ClioClient, app: Any, workspace: Path, tmp_path: Path
) -> None:
    (workspace / "inside.txt").write_text("in the workspace", encoding="utf-8")
    outside = tmp_path / "crash.log"
    outside.write_bytes(b"Traceback: boom\n" * 1000)

    session = client.session(title="files")
    result = session.run("Why does this crash?", files=["inside.txt", outside])
    assert result.status == "completed", result.error

    asked = next(m for m in client.messages.list(session.id) if m.role == "user")
    parts = {part.type: part.model_extra or {} for part in asked.parts}
    assert parts["context_ref"]["ref_id"] == "inside.txt"
    uploaded = parts["resource_ref"]
    assert uploaded["name"] == "crash.log"
    wid = session.session.workspace_id
    content = client._request(
        "GET", f"/v1/workspaces/{wid}/resources/{uploaded['resource_id']}/content"
    ).content
    assert content == outside.read_bytes()
    # The turn itself was given the upload, not only the transcript.
    assert "crash.log" in app.state.agent.calls[0][0]

    with pytest.raises(FileNotFoundError):
        session.run("and this?", files=[tmp_path / "missing.log"])


@pytest.mark.usefixtures("host_agent_executor")
def test_images_for_a_model_that_takes_none_are_refused_before_the_turn(
    client: ClioClient, workspace: Path, stub_agent: StubAgent
) -> None:
    (workspace / "shot.png").write_bytes(PNG)
    with pytest.raises(ModelCannotSeeImages, match="takes no images"):
        client.run("What is wrong here?", images=[workspace / "shot.png"])
    assert stub_agent.calls == []


@pytest.mark.usefixtures("host_agent_executor")
def test_every_artifact_is_listed_and_downloads(
    client: ClioClient, workspace: Path, tmp_path: Path
) -> None:
    session = client.session(title="artifacts")
    names = [f"plot_{index}.txt" for index in range(60)]  # the route's page is 50
    for name in names:
        (workspace / name).write_text(f"bytes of {name}", encoding="utf-8")
        body = {"path": str(workspace / name)}
        client._request("POST", f"/v1/sessions/{session.id}/artifacts/pin", json=body)

    result = session.run("list them")
    assert sorted(artifact.name for artifact in result.artifacts) == sorted(names)
    artifact = next(a for a in result.artifacts if a.name == "plot_7.txt")
    assert artifact.version == 1 and artifact.media_type == "text/plain"
    assert artifact.read_bytes() == b"bytes of plot_7.txt"
    saved = artifact.save(f"{tmp_path / 'out'}/")
    assert saved == tmp_path / "out" / "plot_7.txt"
    assert saved.read_bytes() == b"bytes of plot_7.txt"
    assert artifact.save(tmp_path / "copy.txt").read_bytes() == b"bytes of plot_7.txt"


def test_changes_are_listed_per_run_and_revert(
    client: ClioClient, app: Any, workspace: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    install_host_agent_executor(monkeypatch)
    agent = WritingAgent()
    app.state.agent = agent
    kept, made = workspace / "kept.py", workspace / "made.py"
    kept.write_text("x = 1\n", encoding="utf-8")

    session = client.session(title="changes")
    agent.calls = [
        ("fs_read_file", {"path": str(kept)}),
        ("fs_edit_file", {"path": str(kept), "old_string": "x = 1", "new_string": "x = 2"}),
    ]
    first = session.run("fix it")
    agent.calls = [("fs_write_file", {"path": str(made), "content": "y = 1\n"})]
    stream = session.stream("add a file")
    applied = [event.path for event in stream if isinstance(event, FileDiffApplied)]
    second = stream.result
    assert second is not None and applied == [str(made)]

    assert kept.read_text() == "x = 2\n", agent.results
    # Read after the second run: each result still holds its own run's change only.
    assert [(change.path, change.kind) for change in first.changes] == [(str(kept), "modified")]
    assert [(change.path, change.kind) for change in second.changes] == [(str(made), "created")]
    assert "-x = 1" in first.changes[0].diff and "+x = 2" in first.changes[0].diff
    first.changes[0].revert()
    second.changes[0].revert()
    assert first.changes[0].status == "reverted"
    assert kept.read_text() == "x = 1\n" and not made.exists()

    assert any(event.type.startswith("turn.") for event in first.trace(scope="turn."))
    assert first.context_frames() and first.provenance()


def test_usage_reads_as_an_object_and_as_the_servers_record() -> None:
    record = {
        "tokens_input": 10,
        "tokens_output": 5,
        "tokens_cached": 2,
        "cost_usd": 0.25,
        "turns": 2,
        "turns_without_cost": 0,
        "sessions": 3,
        "by_model": {"a/m": {"tokens_input": 10, "turns": 2, "turns_without_cost": 2}},
    }
    usage = Usage(record)
    assert (usage.cost_usd, usage.tokens_input, usage.sessions) == (0.25, 10, 3)
    assert usage.get("cost_usd") == usage["cost_usd"] == 0.25
    assert usage.by_model["a/m"].tokens_input == 10
    assert usage.by_model["a/m"].cost_usd is None  # no turn's cost is known
    assert json.loads(json.dumps(usage)) == record


@pytest.mark.usefixtures("host_agent_executor")
def test_a_list_first_read_after_the_client_closed_says_so(
    client: ClioClient, workspace: Path
) -> None:
    result = client.run("hello")
    assert result.usage.get("turns") == result.usage.turns
    client.close()
    with pytest.raises(ResultUnavailable, match="client is closed"):
        _ = result.artifacts
