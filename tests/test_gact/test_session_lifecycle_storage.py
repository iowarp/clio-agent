"""Session lifecycle effects wait for their own storage, not for unrelated sessions."""

import json
from collections.abc import Sequence
from concurrent.futures import ThreadPoolExecutor
from threading import Event
from types import SimpleNamespace

import pytest

from clio_agent.arc.batch_put import PutRecord
from clio_agent.gact import hooks
from clio_agent.gact.sessions import SessionStore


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
    monkeypatch.setattr(hooks, "session_start_may_run_hooks", lambda sid: True)
    monkeypatch.setattr(hooks, "dispatch_session_start", lambda **kw: effects.append("start"))
    monkeypatch.setattr(hooks, "dispatch_session_end", lambda **kw: effects.append("end"))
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
