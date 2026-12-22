"""Compute's rows from clio-relay's durable operation store (``state/operations/op_*.json``).

An operation the scheduler never got (relay refused it, the person declined it, or its
submit failed) is not a job, so Compute lists no row for it. A job the scheduler got is
listed however it ended.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI

from clio_agent.gact.relay_job_runs import expand_card_to_raw_jobs
from clio_agent.gact.routes import _compute_operations
from clio_agent.gact.routes._compute_operations import read_relay_operations


def _op(operation_id: str, **fields: Any) -> dict[str, Any]:
    return {
        "operation_id": operation_id,
        "kind": "install",
        "site": "ares",
        "spec": {"package": {"name": "clio_jarvis.slicer3d"}},
        "created_at": "2026-12-22T10:00:00+00:00",
        "updated_at": "2026-12-22T10:01:00+00:00",
        **fields,
    }


@pytest.fixture
def store(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    config = tmp_path / "data" / "clio-relay" / "config"
    operations = config.parent / "state" / "operations"
    operations.mkdir(parents=True)
    monkeypatch.setattr(_compute_operations, "sites_file", lambda: config / "sites.yaml")
    monkeypatch.setattr(_compute_operations, "_relay_record", lambda app: None)
    return operations


def test_only_jobs_the_scheduler_got_are_compute_rows(store: Path) -> None:
    docs = [
        _op("op_refused", state="failed", error={"reason": "install_unsized"}),
        _op("op_setup_only", state="completed", result={"setup_only": True}),
        _op("op_declined", kind="run", state="cancelled", error={"reason": "declined"}),
        _op(
            "op_built",
            state="completed",
            jobs=[{"job_id": "31801", "kind": "install", "state": "completed"}],
        ),
        _op(
            "op_rejected_by_slurm",
            kind="run",
            state="failed",
            handle={"native_id": "31802"},
            exit_code=1,
        ),
        _op("op_waiting", kind="run", state="awaiting_input"),
    ]
    for doc in docs:
        (store / f"{doc['operation_id']}.json").write_text(json.dumps(doc), encoding="utf-8")

    rows, has_store = read_relay_operations(FastAPI(), normalize_job_fn=lambda raw, **_: dict(raw))

    assert has_store
    listed = {row["operation_id"] for row in rows}
    assert listed == {"op_built", "op_rejected_by_slurm", "op_waiting"}


@pytest.mark.parametrize("outcome", ["not_submitted", "declined"])
def test_a_card_relay_says_was_never_submitted_is_no_row(outcome: str) -> None:
    card = {"operation_id": "op_x", "site": "ares", "phase": "ended", "outcome": outcome}
    assert expand_card_to_raw_jobs(card) == []
    assert expand_card_to_raw_jobs({**card, "outcome": "failed"}) != []
