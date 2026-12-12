"""Focused unit tests for relay run view output gating, frame evidence, and open errors."""

from __future__ import annotations

import asyncio
from contextlib import nullcontext
from types import SimpleNamespace
from typing import Any

from clio_agent.gact import relay_run_view_evidence as ev
from clio_agent.gact import relay_run_views as rv


def _make_entry(
    *,
    output_name: str = "live-output",
    path: str = "/runs/op_1/out/latest.vtp",
    growing: bool = True,
) -> ev.RunViewEntry:
    return ev.RunViewEntry(
        operation_id="op_1",
        handle="task_1",
        session_id="sess_1",
        relay_server="relay",
        site="cluster",
        kind="run",
        output_name=output_name,
        descriptor={
            "schema": "clio.view-descriptor.v1",
            "path": path,
            "reader": "XMLPolyDataReader",
            "growing": growing,
        },
    )


def test_output_is_available_uses_output_own_evidence() -> None:
    desc_growing = {"path": "/runs/op_1/latest.vtp", "growing": True}
    desc_oneshot = {"path": "/runs/op_1/final.vtp", "growing": False}

    # metadata.state == producing with revision ticks but no bytes is NOT available
    assert not ev._output_is_available(
        {"name": "live", "size": None, "metadata": {"state": "producing", "revision": 20}},
        desc_growing,
    )
    # metadata.state == producing with positive byte size IS available
    assert ev._output_is_available(
        {"name": "live", "size": 4096, "metadata": {"state": "producing", "revision": 1}},
        desc_growing,
    )
    # metadata.state == available or finalized is available even without size
    assert ev._output_is_available(
        {"name": "live", "size": None, "metadata": {"state": "available", "revision": 23}},
        desc_growing,
    )
    assert ev._output_is_available(
        {"name": "live", "size": None, "metadata": {"state": "finalized", "revision": 7}},
        desc_oneshot,
    )
    # failed output is never available, even if growing=False and revision >= 1
    assert not ev._output_is_available(
        {"name": "live", "size": None, "metadata": {"state": "failed", "revision": 7}},
        desc_oneshot,
    )
    # one-shot output with empty or unknown state and no size/revision is NOT available
    assert not ev._output_is_available(
        {"name": "final", "size": None, "metadata": {}}, desc_oneshot
    )
    assert not ev._output_is_available(
        {"name": "final", "size": None, "metadata": {"state": "queued", "revision": 3}},
        desc_oneshot,
    )
    # adapter omitting state still works via size or revision
    assert ev._output_is_available({"name": "final", "size": 128, "metadata": {}}, desc_oneshot)
    assert ev._output_is_available(
        {"name": "final", "size": None, "metadata": {"revision": 1}},
        desc_oneshot,
    )


def test_update_frame_evidence_ignores_run_steps_and_producing_revisions() -> None:
    entry = _make_entry()

    # Producing output with high visible_steps and revision ticks records 0 frames
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": None,
            "metadata": {
                "state": "producing",
                "revision": 20,
                "observed_at": "2026-12-12T15:01:31+00:00",
            },
        },
        visible_steps=20,
        pace_at="2026-12-12T15:01:31+00:00",
    )
    assert (first, later) == (False, False)
    assert entry.frame_count == 0
    assert not entry.first_frame_seen
    assert not entry.later_frame_seen

    # First available poll (even with revision=23) is frame 1, NOT frame 23 / later_frame
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": None,
            "metadata": {
                "state": "available",
                "revision": 23,
                "observed_at": "2026-12-12T15:05:44+00:00",
            },
        },
        visible_steps=23,
    )
    assert (first, later) == (True, False)
    assert entry.frame_count == 1
    assert entry.first_frame_seen
    assert not entry.later_frame_seen

    # Identical poll does not double-count
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": None,
            "metadata": {
                "state": "available",
                "revision": 23,
                "observed_at": "2026-12-12T15:05:44+00:00",
            },
        },
    )
    assert (first, later) == (False, False)
    assert entry.frame_count == 1

    # Subsequent available poll with higher revision advances to frame 2 (later frame)
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": None,
            "metadata": {
                "state": "available",
                "revision": 25,
                "observed_at": "2026-12-12T15:07:21+00:00",
            },
        },
    )
    assert (first, later) == (False, True)
    assert entry.frame_count == 2
    assert entry.later_frame_seen


def test_open_view_timeout_and_empty_exception_report_plain_reasons(monkeypatch: Any) -> None:
    from clio_agent.gact import mcp_apps, server_actions
    from clio_agent.gact.runtime import tool_permission_layers

    class _FakeReg:
        def records_for_session(self, _sid: str) -> list[Any]:
            return []

    published: list[tuple[str, str, str]] = []

    async def _fake_pub(_app: Any, entry: ev.RunViewEntry) -> None:
        published.append((entry.failure_reason, entry.failure_detail, entry.tool_name))

    async def _raise_timeout(_app: Any, _sid: str, _fn: Any) -> Any:
        raise TimeoutError()

    monkeypatch.setattr(mcp_apps, "_registry", lambda _app: _FakeReg())
    monkeypatch.setattr(mcp_apps, "_run_bound", _raise_timeout)
    monkeypatch.setattr(tool_permission_layers, "person_answered", lambda _name: nullcontext())
    monkeypatch.setattr(server_actions, "is_error_result", lambda _raw: False)
    monkeypatch.setattr(server_actions, "error_text", lambda _raw: "")
    monkeypatch.setattr(rv, "_publish_failure_notice", _fake_pub)

    app = SimpleNamespace(state=SimpleNamespace())
    entry = _make_entry()
    asyncio.run(rv._open_view_for_entry(app, entry, pvserver="127.0.0.1:63965"))  # type: ignore[arg-type]

    assert entry.status == "failed"
    assert entry.failure_reason == "open_view_timeout"
    assert entry.failure_reason in rv._RETRYABLE_REASONS
    assert "Timed out after" in entry.failure_detail
    assert "live-output" in entry.failure_detail
    assert "/runs/op_1/out/latest.vtp" in entry.failure_detail
    assert "127.0.0.1:63965" in entry.failure_detail
    assert published[-1][0] == "open_view_timeout"

    async def _raise_empty_runtime(_app: Any, _sid: str, _fn: Any) -> Any:
        raise RuntimeError()

    monkeypatch.setattr(mcp_apps, "_run_bound", _raise_empty_runtime)
    entry2 = _make_entry()
    asyncio.run(rv._open_view_for_entry(app, entry2, pvserver="127.0.0.1:63965"))  # type: ignore[arg-type]

    assert entry2.status == "failed"
    assert entry2.failure_reason == "executor_unavailable"
    assert "RuntimeError" in entry2.failure_detail
    assert entry2.failure_detail.strip().endswith("RuntimeError")
