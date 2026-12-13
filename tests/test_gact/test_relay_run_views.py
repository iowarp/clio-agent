"""Focused unit tests for relay run view output gating, frame evidence, and open errors."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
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

    # Subsequent poll with only higher revision / observed_at / byte size does NOT fabricate frame 2
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": 8192,
            "metadata": {
                "state": "available",
                "revision": 25,
                "observed_at": "2026-12-12T15:07:21+00:00",
            },
        },
    )
    assert (first, later) == (False, False)
    assert entry.frame_count == 1
    assert not entry.later_frame_seen

    # Real frame count (explicit timesteps / frame_count or reader view_timesteps) advances to frame 2
    first, later = ev._update_frame_evidence(
        entry,
        output={
            "name": "live-output",
            "size": 16384,
            "metadata": {
                "state": "available",
                "revision": 26,
                "observed_at": "2026-12-12T15:08:00+00:00",
                "timesteps": 2,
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


def test_quiet_harness_call_suppresses_observer_but_preserves_result_sink() -> None:
    from clio_agent.tools import tool_observation

    seen: list[tuple[str, str]] = []

    def observer(
        name: str,
        args: Mapping[str, Any],
        phase: str | None,
        error: str | None = None,
        result: Any = None,
    ) -> str:
        del args, error, result
        seen.append((name, str(phase)))
        return "handle"

    sink: list[tuple[str | None, Any]] = []
    token = tool_observation.RESULT_SINK.set(sink)
    try:
        with tool_observation.quiet_harness_call():
            tool_observation.notify_tool_observer(
                observer, "relay_describe", {"job": "op_1"}, "started"
            )
            tool_observation.notify_tool_observer(
                observer, "relay_describe", {"job": "op_1"}, "completed", None, {"ok": True}
            )
    finally:
        tool_observation.RESULT_SINK.reset(token)

    assert seen == []
    assert sink == [(None, {"ok": True})]


def test_begin_check_gates_on_typed_status_change_not_timer() -> None:
    mgr = ev.RelayRunViews()
    sig1 = ("running", "running", "", (("qe", "running"),), None, "ok", "", None)
    sig2 = ("running", "running", "", (("qe", "done"),), None, "ok", "", None)

    assert mgr.begin_check("op_1", status_sig=sig1) is True
    mgr.end_check("op_1")
    # Unchanged status never triggers another check
    assert mgr.begin_check("op_1", status_sig=sig1) is False
    assert mgr.begin_check("op_1", status_sig=sig1) is False
    # Typed status change triggers one check
    assert mgr.begin_check("op_1", status_sig=sig2) is True
    mgr.end_check("op_1")
    assert mgr.begin_check("op_1", status_sig=sig2) is False


def test_follow_signal_file_count_and_mtime_frame_evidence() -> None:
    fc_entry = _make_entry()
    fc_entry.descriptor = {
        "schema": "clio.view-descriptor.v1",
        "path": "/work/frames",
        "reader": "paraview",
        "growing": True,
        "follow": {"signal": "file-count"},
    }
    # Producing growing output with bytes but no file_count does not count as a frame
    assert ev._update_frame_evidence(
        fc_entry,
        output={"name": "frames", "size": 4096, "metadata": {"state": "producing", "revision": 5}},
    ) == (False, False)
    assert fc_entry.frame_count == 0
    # Real file_count advances first and later frames
    assert ev._update_frame_evidence(
        fc_entry,
        output={"name": "frames", "metadata": {"state": "producing", "file_count": 1}},
    ) == (True, False)
    assert ev._update_frame_evidence(
        fc_entry,
        output={"name": "frames", "metadata": {"state": "producing", "file_count": 3}},
    ) == (False, True)
    assert fc_entry.frame_count == 3

    mt_entry = _make_entry()
    mt_entry.descriptor = {
        "schema": "clio.view-descriptor.v1",
        "path": "/work/live.vtu",
        "reader": "paraview",
        "growing": True,
        "follow": {"signal": "mtime"},
    }
    assert ev._update_frame_evidence(
        mt_entry,
        output={"name": "live", "size": 100, "metadata": {"state": "producing", "mtime_ns": 1000}},
    ) == (True, False)
    # Same mtime with different observed_at does not count as a new frame
    assert ev._update_frame_evidence(
        mt_entry,
        output={
            "name": "live",
            "size": 200,
            "metadata": {
                "state": "producing",
                "mtime_ns": 1000,
                "observed_at": "2026-12-12T16:00:00Z",
            },
        },
    ) == (False, False)
    # New mtime advances frame count
    assert ev._update_frame_evidence(
        mt_entry,
        output={"name": "live", "size": 200, "metadata": {"state": "producing", "mtime_ns": 2000}},
    ) == (False, True)
    assert mt_entry.frame_count == 2


def test_task_changes_emits_typed_view_frame_change_from_card() -> None:
    from clio_agent.arc.task_types import TaskOwner, TaskSnapshot
    from clio_agent.gact.task_changes import changes
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

    def _snap(frame_count: int) -> TaskSnapshot:
        return TaskSnapshot(
            handle="mcp:relay:op_1",
            kind="MCP",
            label="QE Copper",
            status="running",
            owner=TaskOwner(session_id="sess_1", human_id="human_1", assignment_id="asgn_1"),
            invocation_id="inv_1",
            tool="relay_run",
            created_at="2026-12-12T15:00:00Z",
            updated_at="2026-12-12T15:01:00Z",
            metadata={
                RELAY_JOB_META: {
                    "operation_id": "op_1",
                    "phase": "running",
                    "views": [
                        {
                            "name": "ionic-live",
                            "path": "/work/ionic.pvd",
                            "metadata": {
                                "state": "producing",
                                "frame_count": frame_count,
                                "view": {
                                    "schema": "clio.view-descriptor.v1",
                                    "path": "/work/ionic.pvd",
                                    "reader": "paraview",
                                    "growing": True,
                                },
                            },
                        }
                    ],
                }
            },
        )

    assert changes(_snap(0), _snap(0)) == []
    found = changes(_snap(0), _snap(1))
    assert len(found) == 1
    assert found[0]["field"] == "view_frame"
    assert found[0]["view"] == "ionic-live"
    assert found[0]["from"] == 0
    assert found[0]["to"] == 1
