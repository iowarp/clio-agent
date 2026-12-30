"""Session lifecycle effects wait for their own storage, not for unrelated sessions."""

import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.arc.batch_put import PutRecord
from clio_agent.gact.routes.sessions import register_sessions_routes
from clio_agent.gact.routes.workspaces import register_workspaces_routes
from clio_agent.gact.sessions import SessionStore
from clio_agent.gact.transcript_file import TranscriptEraseError, install_transcript_error_handler
from clio_agent.gact.turn_runner import install_turn_runner
from clio_agent.hooks import lifecycle
from clio_agent.tools.servers.shell_spill_store import spill_directory


@pytest.mark.parametrize("stage", ["started", "completed", "delete"])
def test_session_lifecycle_orders_effects_without_holding_other_rows(
    stage: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    records: dict[str, bytes] = {}
    entered, release = Event(), Event()
    effects: list[str] = []
    target = ""

    def hold() -> None:
        entered.set()
        release.wait(10)

    def put_many(kind: str, batch: Sequence[PutRecord]) -> None:
        for item in batch:
            if (
                target
                and item.name.endswith(target)
                and json.loads(item.data)["creation_hook_state"] == stage
            ):
                hold()
            records[item.name] = item.data

    def delete(kind: str, name: str) -> None:
        if target and name.endswith(target):
            hold()
        records.pop(name, None)

    backing = SimpleNamespace(
        get=lambda kind, name: records.get(name), put_many=put_many, delete=delete
    )
    sessions = SessionStore(store=backing)
    other = sessions.create(workspace_id="w")
    child = sessions.create(
        workspace_id="w",
        parent_session_id=other.id,
        creation_id="delegated",
        creation_digest="a" * 64,
        defer_initialization=True,
    )
    target = f"row/{child.id}"
    sessions.set_lifecycle_observer(lambda event, row: effects.append(event))
    monkeypatch.setattr(lifecycle, "may_run_at_start", lambda sid: True)
    monkeypatch.setattr(
        lifecycle, "session_started", lambda session, cancel: effects.append("start") or ""
    )
    monkeypatch.setattr(lifecycle, "session_ended", lambda session: effects.append("end"))
    with ThreadPoolExecutor(max_workers=2) as pool:
        pending = pool.submit(
            sessions.delete if stage == "delete" else sessions.initialize, child.id
        )
        try:
            assert entered.wait(5)
            update = pool.submit(
                sessions.update, other.id, metadata_patch={"composer_queue_paused": True}
            )
            assert update.result(timeout=5) is not None
            saved = SessionStore(store=backing).get(other.id)
            assert saved and saved.metadata["composer_queue_paused"]
            assert not pending.done()
            if stage == "delete":
                assert not effects
            else:
                with pytest.raises(RuntimeError):
                    sessions.initialize(child.id)
                assert effects.count("start") == int(stage == "completed")
        finally:
            release.set()
        assert pending.result()
    reopened = SessionStore(store=backing)
    if stage == "delete":
        assert reopened.get(child.id) is None
        assert effects == ["end", "session.deleted"]
    else:
        assert reopened.initialize(child.id).creation_hook_state == "completed"
        assert effects == ["session.created", "start"]


@pytest.mark.parametrize("lose_restore", [False, True])
def test_child_delete_receipt_failure_is_retryable(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lose_restore: bool
) -> None:
    monkeypatch.setenv("CLIO_AGENT_STATE_DIR", str(tmp_path / "state"))
    app = FastAPI()
    sessions = app.state.sessions = SessionStore()
    app.state.workspaces = {"w": SimpleNamespace(root_path=str(tmp_path))}
    app.state.turn_runner = Mock(
        settle_admission=AsyncMock(),
        drain_input_commit=AsyncMock(),
        busy=Mock(return_value=False),
    )
    app.state.task_history = Mock(tree_handles=Mock(return_value=[]))
    app.state.a2ui_catalogs = app.state.a2ui_store = Mock()
    monkeypatch.setattr("clio_agent.gact.routes.session_delete.erase_session_stores", Mock())
    register_sessions_routes(app, Mock())
    install_transcript_error_handler(app)
    parent = sessions.create(workspace_id="w")
    child = sessions.create(
        workspace_id="w", parent_session_id=parent.id, metadata={"session_type": "agent_task"}
    )
    saved = spill_directory(tmp_path, session_id=child.id) / "result.txt"
    saved.parent.mkdir(parents=True)
    saved.write_bytes(b"saved")
    ended: list[str] = []
    sessions.set_lifecycle_observer(lambda event, row: ended.append(row.id))
    url = f"/v1/sessions/{parent.id}"
    with TestClient(app) as client:
        # The in-memory writer lands the mutations; only their acknowledgements are lost.
        receipts = [
            TimeoutError("delete receipt"),
            TimeoutError("restore receipt") if lose_restore else None,
        ]
        with patch.object(sessions.index, "settle_write", side_effect=receipts):
            response = client.delete(url)
        assert response.status_code == 503 and response.headers["Retry-After"] == "1"
        error = response.json()["error"]
        assert error["error"] == "session_erase_failed" and error["recoverable"]
        details = error["details"]
        assert details["session_id"] == child.id and details["restore_unconfirmed"] is lose_restore
        assert "delete receipt" in details["detail"]
        assert not ended and sessions.get(child.id) and saved.read_bytes() == b"saved"
        assert client.delete(url).status_code == 204
        assert ended == [child.id, parent.id] and not saved.exists()


@pytest.mark.parametrize("workspace", [False, True])
def test_partial_delete_reports_progress_and_reopens_only_survivors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, workspace: bool
) -> None:
    app = FastAPI()
    sessions = app.state.sessions = SessionStore()
    app.state.workspaces = Mock(get=Mock(return_value=SimpleNamespace(root_path=str(tmp_path))))
    app.state.task_history = Mock(tree_handles=Mock(return_value=[]))
    app.state.a2ui_catalogs = app.state.a2ui_store = Mock()
    runner = install_turn_runner(app)
    reopen = Mock(wraps=runner.reopen_admission)
    monkeypatch.setattr(runner, "reopen_admission", reopen)
    parent = sessions.create(workspace_id="w")
    child = sessions.create(
        workspace_id="w", parent_session_id=parent.id, metadata={"session_type": "agent_task"}
    )
    branch = sessions.create(
        workspace_id="other", parent_session_id=parent.id, metadata={"session_kind": "branch"}
    )
    running = {parent.id, child.id}

    async def stop(app: FastAPI, deps: object, sid: str, children: str) -> None:
        running.remove(sid)

    monkeypatch.setattr(runner, "busy", running.__contains__)
    monkeypatch.setattr(
        "clio_agent.gact.routes.session_cancellation.cancel_session_state_async", stop
    )
    monkeypatch.setattr("clio_agent.gact.routes.session_delete.erase_session_stores", Mock())
    deps = Mock()
    deps.delete_session_messages.side_effect = [
        None,
        TranscriptEraseError(parent.id, OSError("transcript unavailable")),
        None,
    ]
    register_sessions_routes(app, deps)
    register_workspaces_routes(app, deps)
    install_transcript_error_handler(app)
    url = "/v1/workspaces/w" if workspace else f"/v1/sessions/{parent.id}"
    with TestClient(app) as client:
        response = client.delete(url)
        assert response.status_code == 503
        error = response.json()["error"]
        assert error["error"] == "transcript_erase_failed" and error["recoverable"]
        assert error["details"]["session_id"] == parent.id
        assert error["details"]["cause"] == "OSError"
        assert error["details"]["deleted_session_ids"] == [child.id]
        assert sessions.get(child.id) is None and sessions.get(parent.id)
        # Reopening signals pending work, so only the survivor is reopened. The erased
        # row's gate is dropped without a signal rather than kept for a missing session.
        reopen.assert_called_once_with(parent.id)
        assert not runner.retired(parent.id) and not runner.retired(child.id)
        app.state.workspaces.delete.assert_not_called()
        assert client.delete(url).status_code == 204
        assert sessions.get(parent.id) is None and sessions.get(branch.id)
