"""A deleted conversation's per-conversation stores are erased, and only its own."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

import pytest

from clio_agent.arc.live import _MemoryStore
from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.response_feedback import ResponseFeedback, ResponseFeedbackLedger
from clio_agent.arc.session_erase import erase_arc_session
from clio_agent.gact import session_erase
from clio_agent.gact.semantic_events import SemanticEvent
from clio_agent.gact.semantic_trace_file import FileSemanticTraceBackend


def _event(session_id: str) -> SemanticEvent:
    return SemanticEvent(
        event_type="probe.test",
        session_id=session_id,
        trace_id="t",
        turn_id="tu",
        actor={},
        payload={},
    )


def test_trace_file_is_removed_and_a_late_event_does_not_recreate_it(tmp_path: Path) -> None:
    sid, other = f"sess_{uuid4().hex[:12]}", f"sess_{uuid4().hex[:12]}"
    backend = FileSemanticTraceBackend(tmp_path)
    backend.emit(_event(sid))
    backend.emit(_event(other))
    backend.flush()

    assert backend.forget_session(sid) is True
    backend.emit(_event(sid))  # a late event of the deleted conversation
    backend.flush()

    assert not (tmp_path / f"{sid}.semantic.jsonl").exists()
    assert (tmp_path / f"{other}.semantic.jsonl").exists()
    assert backend.forget_session(sid) is False


def test_a_shared_trace_file_is_not_per_conversation_and_stays(tmp_path: Path) -> None:
    target = tmp_path / "all.jsonl"
    backend = FileSemanticTraceBackend(target)
    backend.emit(_event("s1"))
    backend.flush()

    assert backend.forget_session("s1") is False
    assert target.exists()


def _rating(session_id: str) -> ResponseFeedback:
    return ResponseFeedback(
        feedback_id=uuid4(),
        rating="good",
        session_id=session_id,
        message_id="answer",
        turn_id="question",
        response_text="A response",
        response_sha256="snapshot_hash",
        message_created_at="2026-10-10T00:00:00Z",
        stop_reason="end_turn",
    )


def test_ratings_of_the_deleted_conversation_only_are_removed() -> None:
    ledger = ResponseFeedbackLedger(_MemoryStore())
    ledger.record(_rating("s1"), expected_feedback_id=None)
    ledger.record(_rating("s10"), expected_feedback_id=None)

    assert ledger.forget_session("s1") >= 1
    assert ledger.history("s1") == []
    assert len(ledger.history("s10")) == 1


def test_plans_are_removed_only_inside_clio_plan_folders(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    plans = tmp_path / "plans"
    plans.mkdir()
    monkeypatch.setattr(
        "clio_agent.gact.runtime.grant_resolver.plans_dir", lambda: plans, raising=True
    )
    sid = "sess_803f6addcd6c"
    titled = plans / "hey-i-have-this-board-803f6addcd6c.md"
    renamed = plans / "renamed.md"
    neighbour = plans / "another-plan-aaaaaaaaaaaa.md"
    outside = tmp_path / "project" / "803f6addcd6c.md"
    outside.parent.mkdir()
    for path in (titled, renamed, neighbour, outside):
        path.write_text("# plan\n", encoding="utf-8")
    app = SimpleNamespace(state=SimpleNamespace(workspaces=None))

    recorded = SimpleNamespace(metadata={"plan_file": str(renamed)})
    assert session_erase._erase_plan_files(app, sid, recorded, "") == 2  # type: ignore[arg-type]
    assert not titled.exists() and not renamed.exists()
    assert neighbour.exists() and outside.exists()

    elsewhere = SimpleNamespace(metadata={"plan_file": str(outside)})
    assert session_erase._erase_plan_files(app, sid, elsewhere, "") == 0  # type: ignore[arg-type]
    assert outside.exists()


def _arc_with_events(tmp_path: Path, *sids: str) -> ARCMemory:
    arc = ARCMemory(data_dir=str(tmp_path / "arc"), store=_MemoryStore(), working_set_fold=True)
    for sid in sids:
        arc.append_segment(sid, "agentA", "user", {"text": f"zanzibar {sid}"}, step=0)
        arc.record_semantic_event(_event(sid))
    return arc


def test_arc_records_are_erased_and_a_late_event_does_not_recreate_them(tmp_path: Path) -> None:
    sid, other = f"sess_{uuid4().hex[:12]}", f"sess_{uuid4().hex[:12]}"
    arc = _arc_with_events(tmp_path, sid, other)
    assert arc._store.scan_names("segments", prefix=f"{sid}__")

    assert erase_arc_session(arc, sid) >= 2
    arc.record_semantic_event(_event(sid))  # its session.deleted, arriving after the erase

    assert not list(arc._store.scan_names("segments", prefix=f"{sid}__"))
    assert list(arc._store.scan_names("segments", prefix=f"{other}__"))


def test_a_store_that_refuses_keeps_the_conversation_recording(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    sid = f"sess_{uuid4().hex[:12]}"
    arc = _arc_with_events(tmp_path, sid)
    monkeypatch.setattr(session_erase, "_erase_recall", lambda _app, _sid: False)

    def refuse(_app: object, _sid: str) -> int:
        raise OSError("trace file is locked")

    monkeypatch.setattr(session_erase, "_erase_trace", refuse)
    app = SimpleNamespace(state=SimpleNamespace(arc=arc, workspaces=None))

    with pytest.raises(session_erase.SessionEraseError) as raised:
        session_erase.erase_session_stores(app, sid, None, "")  # type: ignore[arg-type]

    assert raised.value.error_type == "session_erase_failed"
    assert raised.value.details["store"] == "semantic_trace"
    arc.record_semantic_event(_event(sid))  # the kept conversation records again
    assert arc._store.scan_names("segments", prefix=f"{sid}__")
