"""Matching-view capture, ownership, stale rejection and native image delivery."""

from __future__ import annotations

import base64
import io
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from typing import Any

import pytest
from dspy.lm15 import ImagePart, TextPart
from fastapi.testclient import TestClient
from PIL import Image

from clio_agent.gact.a2ui_producer import (
    build_capture_a2ui_surface_tool,
    build_create_a2ui_surface_tool,
    build_inspect_a2ui_surface_tool,
    build_update_a2ui_components_tool,
    build_update_a2ui_data_model_tool,
)
from clio_agent.gact.a2ui_visual import (
    A2UIVisualFeedback,
    CaptureReply,
    ViewerReport,
    VisualFeedbackError,
    decode_png,
)
from clio_agent.gact.agents.clio_react_record import result_part
from clio_agent.gact.agents.native_tool_registry import build_native_tools
from clio_agent.gact.agents.resolution import session_agent_def
from clio_agent.tools.execution import tool_workspace_context
from tests.test_gact.test_a2ui_producer import _advertise_workspace_catalog, _session

#: How long the test waits for a pool thread to post its request (a loaded runner starts
#: threads late); the capture itself has no time limit.
CLAIM_WAIT_S = 15.0


@pytest.fixture(autouse=True)
def _lease_outlasts_a_stalled_runner(monkeypatch: pytest.MonkeyPatch) -> None:
    """A viewer's lease is wall-clock: a loaded runner that stalls past it between a test's
    report and its capture drops the viewer, so the capture says nothing is mounted. Only
    the tests about a lapsing lease need the real one; they set their own short TTL.
    """
    monkeypatch.setattr("clio_agent.gact.a2ui_visual.VIEWER_TTL", 60.0)


def png() -> str:
    """A real, bounded PNG with recognizable pixels for native hydration checks."""
    out = io.BytesIO()
    Image.new("RGB", (32, 16), "red").save(out, "PNG")
    return base64.b64encode(out.getvalue()).decode()


def viewer(viewer_id: str = "viewer-a", **changes: Any) -> ViewerReport:
    """One test renderer's report (browser behavior is covered separately)."""
    return ViewerReport.model_validate(
        {
            "viewer_id": viewer_id,
            "surface_id": "surface",
            "revision": 1,
            "view_revision": 0,
            "visible": True,
            "ready": True,
            "state": {"camera": {"zoom": 4}},
            **changes,
        }
    )


def claim(bridge: A2UIVisualFeedback, report: ViewerReport, sid: str = "sid") -> dict[str, Any]:
    """Wait for a real request to be assigned by the bridge, with a bounded budget.

    The capture runs on a pool thread, which a loaded runner can start seconds late, so the
    test waits CLAIM_WAIT_S for the request to appear.
    """
    deadline = time.monotonic() + CLAIM_WAIT_S
    while time.monotonic() < deadline:
        requests = bridge.report(sid, report)
        if requests:
            return requests[0]
        time.sleep(0.005)
    raise AssertionError("No capture request was assigned.")


def reply(job: dict[str, Any], report: ViewerReport, **changes: Any) -> CaptureReply:
    """Complete exactly the claimed request, with optional sabotage overrides."""
    return CaptureReply.model_validate(
        {
            "request_id": job["request_id"],
            "viewer_id": report.viewer_id,
            "revision": report.revision,
            "view_revision": report.view_revision,
            "png_base64": png(),
            **changes,
        }
    )


def test_two_viewers_cannot_race_or_complete_each_others_requests() -> None:
    bridge = A2UIVisualFeedback()
    first, other = viewer(), viewer("viewer-b", state={"camera": {"zoom": 8}})
    bridge.report("sid", first)
    bridge.report("sid", other)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1, viewer_id=first.viewer_id)
        job = claim(bridge, first)
        assert bridge.report("sid", other) == []
        with pytest.raises(VisualFeedbackError, match="Another viewer"):
            bridge.complete("sid", reply(job, other))
        with pytest.raises(VisualFeedbackError, match="expired or is unknown"):
            bridge.complete("different-session", reply(job, first))
        bridge.complete("sid", reply(job, first))
        data, evidence = future.result(timeout=2)
        assert data == base64.b64decode(png())
        assert evidence["viewer"]["state"] == first.state
        assert evidence["width"] == 32 and evidence["height"] == 16
    with pytest.raises(VisualFeedbackError, match="expired or is unknown"):
        bridge.complete("sid", reply(job, first))


@pytest.mark.parametrize(
    "change", [{"view_revision": 1}, {"revision": 2, "view_revision": 1}, {"visible": False}]
)
def test_human_or_producer_changes_during_capture_refuse(change: dict[str, Any]) -> None:
    bridge = A2UIVisualFeedback()
    report = viewer()
    bridge.report("sid", report)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        claim(bridge, report)
        bridge.report("sid", viewer(**change))
        with pytest.raises(VisualFeedbackError):
            future.result(timeout=2)


def test_unavailable_says_whether_the_surface_is_unmounted_hidden_or_closed(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The refusal names the case and what would make the surface capturable."""
    bridge = A2UIVisualFeedback()
    with pytest.raises(VisualFeedbackError) as unmounted:
        bridge.capture("sid", "surface", 1)
    assert unmounted.value.reason == "a2ui_viewer_unavailable"
    assert "need not be on screen" in str(unmounted.value)
    assert "no longer visible" not in str(unmounted.value)
    bridge.report("sid", viewer(visible=False))
    with pytest.raises(VisualFeedbackError, match="open but hidden.*foreground"):
        bridge.capture("sid", "surface", 1)
    # A lease that lapses before its viewer claims the capture: it closed, said as such.
    monkeypatch.setattr("clio_agent.gact.a2ui_visual.VIEWER_TTL", 0.3)
    bridge.report("sid", viewer(view_revision=1))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        with pytest.raises(VisualFeedbackError, match="closed during the capture"):
            future.result(timeout=3)


def test_a_closed_conversation_says_so_and_an_open_one_waits_for_its_viewer() -> None:
    """Live: a capture right after a surface was created, with no CLIO window open.

    The agent was told no viewer was mounted, which read like a broken surface. With no
    window following the conversation, the refusal says so and names a route that needs
    none; with one open, the capture waits for the new surface's viewer to mount.
    """
    bridge = A2UIVisualFeedback()
    with pytest.raises(VisualFeedbackError, match="No CLIO window has this conversation open"):
        bridge.capture("sid", "surface", 1, conversation_open=False)
    report = viewer()
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1, conversation_open=True)
        time.sleep(0.3)
        job = claim(bridge, report)
        bridge.complete("sid", reply(job, report))
        data, _ = future.result(timeout=2)
    assert data == base64.b64decode(png())


def test_concurrent_captures_survive_a_page_too_busy_to_renew(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Live: three parallel captures, one of a suspended surface, on one page.

    Capturing one view held the page's main thread for seconds, so no viewer on it
    renewed its lease, and every capture failed as if its viewer had closed. A viewer
    working on a claimed capture keeps its lease until the capture's deadline.
    """
    monkeypatch.setattr("clio_agent.gact.a2ui_visual.VIEWER_TTL", 0.2)
    bridge = A2UIVisualFeedback()
    reports = {
        surface: viewer(f"viewer-{surface}", surface_id=surface)
        for surface in ("section-a", "section-b", "glider")
    }
    reports["glider"] = viewer(
        "viewer-glider",
        surface_id="glider",
        view_revision=4,
        state={"suspended": True, "readiness": {"ready": True, "detail": ""}},
    )
    for report in reports.values():
        bridge.report("sid", report)
    with ThreadPoolExecutor(3) as pool:
        futures = {surface: pool.submit(bridge.capture, "sid", surface, 1) for surface in reports}
        # Each viewer renews and claims its own request, as the page's viewers do.
        jobs: dict[str, dict[str, Any]] = {}
        deadline = time.monotonic() + CLAIM_WAIT_S
        while len(jobs) < len(reports) and time.monotonic() < deadline:
            for surface, report in reports.items():
                for job in bridge.report("sid", report):
                    jobs[surface] = job
            time.sleep(0.005)
        assert set(jobs) == set(reports)
        time.sleep(0.6)  # The page is busy: no viewer renews for three TTLs.
        for surface, report in reports.items():
            bridge.complete("sid", reply(jobs[surface], report))
        for surface, future in futures.items():
            _, evidence = future.result(timeout=3)
            assert evidence["viewer"]["surface_id"] == surface


def test_capture_goes_to_the_viewer_still_reporting_not_a_lapsing_lease() -> None:
    """A renderer that just unmounted keeps its lease for a moment; it must not win."""
    bridge = A2UIVisualFeedback()
    lapsing, current = viewer("viewer-a"), viewer("viewer-b")
    bridge.report("sid", lapsing)
    time.sleep(0.01)
    bridge.report("sid", current)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        job = claim(bridge, current)
        assert bridge.report("sid", lapsing) == []
        bridge.complete("sid", reply(job, current))
        _, evidence = future.result(timeout=2)
    assert evidence["viewer"]["viewer_id"] == "viewer-b"


def test_a_push_viewer_is_told_of_its_request_and_a_silent_one_is_refused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The viewer is told of a request on its session's events instead of polling for it.

    A push viewer keeps a long lease and reports only on change; a request it does not
    take within the claim wait refuses typed and ends its lease, and a closing report
    ends the lease at once.
    """
    monkeypatch.setattr("clio_agent.gact.a2ui_visual.VIEWER_TTL", 0.2)
    announced: list[tuple[str, dict[str, Any]]] = []
    bridge = A2UIVisualFeedback(notify=lambda sid, payload: announced.append((sid, payload)))
    report = viewer(push=True)
    bridge.report("sid", report)
    time.sleep(0.3)  # past a polling lease; the push lease still holds
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        job = claim(bridge, report)
        assert announced == [
            (
                "sid",
                {
                    "request_id": job["request_id"],
                    "viewer_id": "viewer-a",
                    "surface_id": "surface",
                    "artifact_id": "",
                },
            )
        ]
        bridge.complete("sid", reply(job, report))
        future.result(timeout=2)
    monkeypatch.setattr("clio_agent.gact.a2ui_visual.CLAIM_WAIT", 0.2)
    with pytest.raises(VisualFeedbackError, match="did not take the request") as silent:
        bridge.capture("sid", "surface", 1)
    assert silent.value.reason == "a2ui_viewer_unavailable"
    assert bridge.viewers("sid", "surface") == []
    bridge.report("sid", report)
    bridge.report("sid", viewer(push=True, closed=True))
    assert bridge.viewers("sid", "surface") == []


def test_suspended_surface_viewer_continues_the_lease_and_takes_the_capture() -> None:
    """A transcript surface scrolled away reports suspended under the same viewer.

    Its renderer unmounts, but the same viewer id reports a new epoch saying it is
    suspended and ready: a capture is dispatched to it and its pixels are accepted.
    """
    bridge = A2UIVisualFeedback()
    bridge.report("sid", viewer(view_revision=3))
    suspended = viewer(
        view_revision=4,
        state={"suspended": True, "readiness": {"ready": True, "detail": ""}},
    )
    bridge.report("sid", suspended)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1, component_id="view-2")
        job = claim(bridge, suspended)
        assert (job["view_revision"], job["component_id"]) == (4, "view-2")
        bridge.complete("sid", reply(job, suspended))
        _, evidence = future.result(timeout=2)
    assert evidence["viewer"]["state"]["suspended"] is True


def test_unavailable_stale_timeout_failure_and_malformed_pixels() -> None:
    bridge = A2UIVisualFeedback()
    with pytest.raises(VisualFeedbackError, match="No CLIO window has this surface mounted"):
        bridge.capture("sid", "surface", 1)
    bridge.report("sid", viewer())
    with pytest.raises(VisualFeedbackError, match="expected definition"):
        bridge.capture("sid", "surface", 2, view_revision=0)
    with pytest.raises(VisualFeedbackError, match="was stopped"):
        bridge.capture("sid", "surface", 1, stopped=lambda: True)
    for changes, reason in [
        ({"error": "Map tiles failed."}, "tiles failed"),
        ({"png_base64": "AA=="}, "cannot identify"),
    ]:
        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(bridge.capture, "sid", "surface", 1)
            job = claim(bridge, viewer())
            bridge.complete("sid", reply(job, viewer(), **changes))
            with pytest.raises(VisualFeedbackError, match=reason):
                future.result(timeout=2)
    with pytest.raises(VisualFeedbackError):
        decode_png("not base64")


def test_malformed_capture_does_not_load_unrelated_image_decoders(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Invalid PNGs must not wait for unrelated decoder-plugin initialization."""
    release = Event()
    initialized = Event()
    initialize = Image.init

    def blocked_initialization() -> bool:
        initialized.set()
        assert release.wait(10), "Decoder initialization gate was not released"
        return initialize()

    monkeypatch.setattr(Image, "init", blocked_initialization)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(decode_png, "AA==")
        try:
            with pytest.raises(VisualFeedbackError, match="cannot identify"):
                future.result(timeout=2)
        finally:
            release.set()
    assert not initialized.is_set()


def test_changed_state_requires_new_epoch_and_updated_renderer_can_catch_up() -> None:
    bridge = A2UIVisualFeedback()
    old = viewer()
    bridge.report("sid", old)
    with pytest.raises(VisualFeedbackError, match="new view epoch"):
        bridge.report("sid", viewer(state={"camera": {"zoom": 8}}))
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 2)
        updated = viewer(revision=2, view_revision=1)
        job = claim(bridge, updated)
        bridge.complete("sid", reply(job, updated))
        _, evidence = future.result(timeout=2)
        assert evidence["viewer"]["revision"] == 2


def test_capture_is_only_auto_attached_for_a_vision_capable_model(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app, sid = _session(tmp_path, monkeypatch)
    definition = session_agent_def(app, sid)
    assert "capture_a2ui_surface" in definition.tools  # claimed by the visuals plugin
    text_tools, _, text_withheld = build_native_tools(
        definition, definition.tools, {}, supports_vision=False, a2ui_catalogs=True
    )
    image_tools, _, image_withheld = build_native_tools(
        definition, definition.tools, {}, supports_vision=True, a2ui_catalogs=True
    )
    assert "capture_a2ui_surface" not in text_tools
    assert text_withheld["capture_a2ui_surface"] == "model_lacks_image_input"
    assert "capture_a2ui_surface" in image_tools
    assert "capture_a2ui_surface" not in image_withheld


def test_unready_view_never_returns_previous_pixels() -> None:
    """An unready view is waited for (no time limit), never answered with old pixels; the
    wait ends when the call is stopped."""
    bridge = A2UIVisualFeedback()
    bridge.report("sid", viewer(ready=False))
    with pytest.raises(VisualFeedbackError, match="was stopped") as stopped:
        bridge.capture("sid", "surface", 1, stopped=lambda: True)
    assert stopped.value.reason == "a2ui_capture_stopped"


def test_a_failed_view_ends_the_wait_with_the_apps_own_failure_text() -> None:
    """A loading view is waited for; once it reports ``failed`` the capture ends at once,
    typed, carrying the app's text verbatim (it never waits for a Stop)."""
    bridge = A2UIVisualFeedback()
    loading = {"readiness": {"ready": False, "state": "loading", "detail": "Mounting."}}
    bridge.report("sid", viewer(ready=False, state=loading))
    text = "Chart failed: field 'temperature' is not in the data. " + "x" * 400
    failed = {"readiness": {"ready": False, "state": "failed", "detail": text}}
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        time.sleep(0.3)
        assert not future.done()
        bridge.report("sid", viewer(ready=False, view_revision=1, state=failed))
        with pytest.raises(VisualFeedbackError) as ended:
            future.result(timeout=CLAIM_WAIT_S)
    assert ended.value.reason == "a2ui_render_failed"
    assert str(ended.value).endswith(text)


def test_a_slow_view_is_captured_however_long_it_takes() -> None:
    """Found live (KQ18): app views in a workbench took longer than the old 15 s budget, the
    capture failed and the view's late reply was refused (409). The capture now waits."""
    bridge = A2UIVisualFeedback()
    report = viewer(ready=False)
    bridge.report("sid", report)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.capture, "sid", "surface", 1)
        time.sleep(0.6)  # still loading: the capture waits, it does not give up
        assert not future.done()
        ready = viewer()
        request = claim(bridge, ready)
        bridge.complete(
            "sid",
            CaptureReply.model_validate(
                {
                    "request_id": request["request_id"],
                    "viewer_id": ready.viewer_id,
                    "revision": 1,
                    "view_revision": 0,
                    "png_base64": png(),
                }
            ),
        )
        data, _ = future.result(timeout=5)
    assert data.startswith(b"\x89PNG")


def test_unready_view_says_why_when_the_viewer_knows() -> None:
    """A chart still loading its data names why, whole, not only that it is unready."""
    bridge = A2UIVisualFeedback()
    reason = "Chart unavailable: the artifact is not a CSV or Parquet table. " + "x" * 400
    bridge.report(
        "sid",
        viewer(ready=False, state={"readiness": {"ready": False, "detail": reason}}),
    )
    # A pinned view epoch does not wait for readiness (an unpinned capture waits, unbounded).
    with pytest.raises(VisualFeedbackError, match="not a CSV or Parquet table") as unready:
        bridge.capture("sid", "surface", 1, view_revision=0)
    assert unready.value.reason == "a2ui_render_not_ready"
    assert str(unready.value).endswith(reason)


def test_saved_view_control_requires_its_owner_and_advancing_epoch() -> None:
    bridge = A2UIVisualFeedback()
    before = viewer(artifact_id="artifact_saved")
    bridge.report("sid", before)
    arguments = {
        "artifact_id": "artifact_saved",
        "viewer_id": before.viewer_id,
        "view_revision": 0,
        "path": "/tab",
        "value": "detail",
    }
    with pytest.raises(VisualFeedbackError, match="Open and inspect"):
        bridge.control("other", "surface", 1, **arguments)
    with pytest.raises(VisualFeedbackError, match="selected saved view changed"):
        bridge.control("sid", "surface", 2, **arguments)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(bridge.control, "sid", "surface", 1, **arguments)
        job = claim(bridge, before)
        assert job["data_model_update"] == {"path": "/tab", "value": "detail"}
        with pytest.raises(VisualFeedbackError, match="operation in progress"):
            bridge.control("sid", "surface", 1, **arguments)
        with pytest.raises(VisualFeedbackError, match="viewer epochs"):
            bridge.complete("sid", reply(job, before, png_base64="", previous_view_revision=0))
        after = viewer(artifact_id="artifact_saved", view_revision=2, state={"tab": "detail"})
        bridge.report("sid", after)
        with pytest.raises(VisualFeedbackError, match="viewer epochs"):
            bridge.complete("sid", reply(job, after, previous_view_revision=1))
        bridge.complete("sid", reply(job, after, png_base64="", previous_view_revision=0))
        result = future.result(timeout=2)
        assert result["controlled"] is True
        assert result["viewer"]["state"] == {"tab": "detail"}
        assert result["viewer"]["view_revision"] == 2


def test_saved_view_control_cannot_survive_artifact_replacement() -> None:
    bridge = A2UIVisualFeedback()
    before = viewer(artifact_id="artifact_saved")
    bridge.report("sid", before)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            bridge.control,
            "sid",
            "surface",
            1,
            artifact_id="artifact_saved",
            viewer_id=before.viewer_id,
            view_revision=0,
            path="/tab",
            value="detail",
        )
        claim(bridge, before)
        bridge.report("sid", viewer(artifact_id="artifact_replacement", view_revision=1))
        with pytest.raises(VisualFeedbackError, match="view changed"):
            future.result(timeout=2)


def test_saved_view_control_reports_renderer_failure_instead_of_success() -> None:
    bridge = A2UIVisualFeedback()
    before = viewer(artifact_id="artifact_saved")
    bridge.report("sid", before)
    with ThreadPoolExecutor(1) as pool:
        future = pool.submit(
            bridge.control,
            "sid",
            "surface",
            1,
            artifact_id="artifact_saved",
            viewer_id=before.viewer_id,
            view_revision=0,
            path="/tab",
            value="detail",
        )
        job = claim(bridge, before)
        bridge.complete(
            "sid",
            reply(
                job,
                before,
                png_base64="",
                previous_view_revision=0,
                error="The view changed before control.",
            ),
        )
        with pytest.raises(VisualFeedbackError, match="before control"):
            future.result(timeout=2)


def test_real_routes_tool_artifact_and_native_media_roundtrip(
    tmp_path: Path, monkeypatch: Any
) -> None:
    app, sid = _session(tmp_path, monkeypatch)
    _advertise_workspace_catalog(app, sid)
    created = build_create_a2ui_surface_tool()(
        surface_id="surface",
        components=[{"id": "root", "component": "Text", "text": {"path": "/caption"}}],
    )
    report = viewer(revision=created["revision"])
    path = f"/v1/sessions/{sid}/a2ui/visual-feedback"
    with TestClient(app) as client:
        assert client.post(path, json=report.model_dump()).status_code == 200
        inspected = build_inspect_a2ui_surface_tool()(surface_id="surface")
        assert inspected["controls"][0]["path"] == "/caption"
        assert inspected["viewers"][0]["viewer_id"] == report.viewer_id
        assert client.post(path, json={"viewer_id": "bad"}).status_code == 422
        assert (
            client.post(
                "/v1/sessions/missing/a2ui/visual-feedback", json=report.model_dump()
            ).status_code
            == 404
        )

        def capture() -> dict[str, Any]:
            # The scoped context is real; the fake renderer exists only in this test.
            with tool_workspace_context(tmp_path):
                return build_capture_a2ui_surface_tool()(
                    surface_id="surface", expected_revision=created["revision"]
                )

        with ThreadPoolExecutor(1) as pool:
            future = pool.submit(capture)
            job = claim(app.state.a2ui_visual, report, sid)
            assert client.post(path, json=reply(job, report).model_dump()).status_code == 200
            result = future.result(timeout=5)
        assert result.get("ok") is not False, result
        assert result["artifact_id"].startswith("artifact_")
        assert "base64" not in str(result)
        with tool_workspace_context(tmp_path):
            native = result_part("call", "capture_a2ui_surface", result, False)
        assert isinstance(native.content[0], ImagePart)
        assert native.content[0].data is not None
        assert isinstance(native.content[1], TextPart)
        assert native.content[0].media_type == "image/png"
        assert base64.b64decode(native.content[0].data) == base64.b64decode(png())
        assert result["sha256"] in native.content[1].text
        assert job["request_id"] in native.content[1].text
        # The normal session fold does not necessarily retain a tool-specific
        # workspace ContextVar. Hydrate from the session, not the server cwd.
        with tool_workspace_context(None):
            folded = result_part("call", "capture_a2ui_surface", result, False)
        assert isinstance(folded.content[0], ImagePart)
        assert folded.content[0].media_type == "image/png"
        assert folded.content[0].data == native.content[0].data


def test_conditional_updates_reject_a_concurrent_revision(tmp_path: Path, monkeypatch: Any) -> None:
    app, sid = _session(tmp_path, monkeypatch)
    _advertise_workspace_catalog(app, sid)
    created = build_create_a2ui_surface_tool()(
        surface_id="surface", components=[{"id": "root", "component": "Text", "text": "First"}]
    )
    update = build_update_a2ui_data_model_tool()
    applied = update(
        surface_id="surface", path="/x", value=1, expected_revision=created["revision"]
    )
    assert applied.get("ok") is not False
    for tool, args in [
        (update, {"path": "/x", "value": 2}),
        (
            build_update_a2ui_components_tool(),
            {"components": [{"id": "root", "component": "Text", "text": "Lost"}]},
        ),
    ]:
        rejected = tool(surface_id="surface", expected_revision=created["revision"], **args)
        assert rejected["reason"] == "a2ui_view_stale", rejected
        assert app.state.a2ui_store.get(sid, "surface").revision == applied["revision"]
