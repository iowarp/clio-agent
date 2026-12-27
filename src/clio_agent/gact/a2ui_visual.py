"""Bounded, revision-matched visual feedback from a mounted A2UI viewer.

The producer thread waits; the HTTP event loop never does. A request belongs
to exactly one viewer and one view epoch. No viewer is silently substituted.
"""

from __future__ import annotations

import base64
import binascii
import io
import json
import logging
import math
import time
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from threading import Condition
from typing import Any

from PIL import Image
from pydantic import BaseModel, ConfigDict, Field

MAX_IMAGE_BYTES = 5_000_000
#: The lease of a polling viewer, one that reports on a timer to claim its requests.
VIEWER_TTL = 4.0
#: The session event naming a viewer that has a request to claim. A viewer that follows
#: its session's events and reports ``push=True`` claims on it instead of on a timer.
PUSH_EVENT = "a2ui_visual_request"
#: A push viewer's lease, renewed by a report on any change to its view and by a
#: keepalive; it ends early with a ``closed`` report.
PUSH_LEASE = 30.0
PUSH_KEEPALIVE = 10.0
#: How long a request waits for its viewer to claim it before that viewer counts as
#: gone. A polling viewer claims within its period; a push viewer within milliseconds.
CLAIM_WAIT = 4.0
#: How long a viewer may hold a claimed capture or control request before it counts as
#: gone or unresponsive. Covers the renderer's 10 s capture budget plus PNG upload, while
#: bounding lost or silent owners; pre-claim render readiness waits remain unbounded while
#: the viewer renews its lease.
WORK_LEASE = 20.0
#: How long a capture waits for an open conversation's window to mount a surface: the
#: surface reaches the window by its event stream, and its viewer reports when it mounts.
MOUNT_WAIT = 3.0
#: How long a capture waits for a recently-disconnected window's event stream to
#: reconnect and report its viewer before refusing with the reconnecting state.
RECONNECT_WAIT = 5.0
#: Maximum age (seconds) since the last event-stream disconnect to classify the window as
#: briefly reconnecting rather than disconnected earlier in the session.
RECONNECT_WINDOW = 60.0
#: What a report's reply tells the viewer about push delivery.
PUSH_CONTRACT = {"event": PUSH_EVENT, "lease_s": PUSH_LEASE, "keepalive_s": PUSH_KEEPALIVE}

logger = logging.getLogger(__name__)


_NO_WINDOW_GUIDANCE = (
    "The person may simply not be looking right now. The surface was still delivered: it "
    "is part of the conversation and they see it when they open it, so your answer can "
    "point to it. This refusal says nothing about whether the surface is right. Without a "
    "window you can still read its components and data with inspect_a2ui_surface, and "
    "look at the images it shows with view_image (an SVG or a page you can open in your "
    "browser and screenshot). CLIO checked the definition against the catalog when you "
    "sent it; the renderer's own checks, such as whether an image loads, run when a "
    "window draws it, and if it rejects the surface then, CLIO passes you its reason, "
    "even after this turn."
)
_NOT_MOUNTED = (
    "No CLIO window has this surface mounted: its conversation is not open, or the surface "
    "is in an older part of a long conversation that is not loaded. It can be captured while "
    "a person has its conversation open in CLIO with that part loaded; it need not be on "
    "screen, since a surface scrolled out of view is captured where it is. Otherwise ask the "
    "person to open it, or show the view again in a new surface."
)
_NOT_OPEN = (
    "No CLIO window has this conversation open (no CLIO window has connected in this "
    "session), so nothing is drawing the surface and there are no pixels to capture. "
    + _NO_WINDOW_GUIDANCE
)
_OPEN_NOT_MOUNTED = (
    "This conversation is open in CLIO, but no window rendered this surface within "
    f"{MOUNT_WAIT:g} s: it is in an older part of a long conversation that is not loaded, "
    "or it is still loading. A surface scrolled out of view is captured where it is. Retry, "
    "ask the person to scroll back to it, or show the view again in a new surface."
)
_VIEWER_HIDDEN = (
    "The surface is open but hidden: its CLIO window is in the background or minimized, "
    "or the section holding it is collapsed. It can be captured once that window is in "
    "the foreground with the section expanded."
)
_VIEWER_CLOSED = (
    "The viewer showing this surface closed during the capture: its conversation was "
    "closed, reloaded or left. Retry while the conversation is open."
)
_VIEWER_SILENT = (
    f"The viewer showing this surface did not take the request within {CLAIM_WAIT:g} s: "
    "its window closed, lost its connection to CLIO, or is busy or asleep. Retry; if it "
    "fails again, ask the person to bring the conversation to the foreground."
)
_VIEWER_UNRESPONSIVE = (
    f"The viewer showing this surface claimed the request but did not finish within "
    f"{WORK_LEASE:g} s: its window closed, reloaded, lost its connection to CLIO, or "
    "stopped responding. Inspect if needed and retry while the conversation is open."
)


class VisualFeedbackError(ValueError):
    """An explicit unavailable, stale, failed, or timed-out visual operation."""

    def __init__(self, reason: str, detail: str) -> None:
        super().__init__(detail)
        self.reason = reason


class ViewerReport(BaseModel):
    """The mounted renderer's bounded state; definition and view epochs differ."""

    model_config = ConfigDict(extra="forbid", strict=True)
    viewer_id: str = Field(min_length=1, max_length=128)
    surface_id: str = Field(min_length=1, max_length=256)
    revision: int = Field(ge=1)
    view_revision: int = Field(ge=0)
    visible: bool
    ready: bool
    state: dict[str, Any] = Field(default_factory=dict)
    artifact_id: str = Field(default="", max_length=128)
    #: The viewer follows its session's events and claims on ``PUSH_EVENT``.
    push: bool = False
    #: The viewer is unmounting: its lease ends now.
    closed: bool = False


class CaptureReply(BaseModel):
    """One claimed viewer's image or explicit failure, never a previous frame."""

    model_config = ConfigDict(extra="forbid", strict=True)
    request_id: str = Field(min_length=1, max_length=128)
    viewer_id: str = Field(min_length=1, max_length=128)
    revision: int = Field(ge=1)
    view_revision: int = Field(ge=0)
    png_base64: str = Field(default="", max_length=6_666_668)
    error: str = Field(default="", max_length=2000)
    previous_view_revision: int | None = Field(default=None, ge=0)


@dataclass
class _Viewer:
    report: ViewerReport
    seen: float


@dataclass
class _Capture:
    session_id: str
    report: ViewerReport
    component_id: str
    deadline: float
    claimed: bool = False
    reply: CaptureReply | None = None
    data_model_update: dict[str, Any] | None = None


class A2UIVisualFeedback:
    """Short-lived viewer leases and bounded, single-owner capture requests.

    ``notify(session_id, payload)`` announces a new request to the session's windows,
    so a push viewer claims it at once; it is called from the producer's thread.
    """

    def __init__(self, notify: Callable[[str, dict[str, Any]], None] | None = None) -> None:
        self._condition = Condition()
        self._viewers: dict[tuple[str, str], _Viewer] = {}
        self._requests: dict[str, _Capture] = {}
        self._notify = notify

    def _working(self, key: tuple[str, str], now: float) -> bool:
        """Whether this viewer claimed a request still within its post-claim work lease.

        Capturing runs on the page's main thread; a large view can hold it for seconds
        while the viewer's keepalive timer is paused. Claiming bounds ``job.deadline``
        to ``WORK_LEASE`` so a working viewer keeps its lease through a valid capture or
        control without letting a lost or silent owner pin work indefinitely.
        """
        return any(
            (job.session_id, job.report.viewer_id) == key and job.claimed and job.deadline > now
            for job in self._requests.values()
        )

    def _live(self, key: tuple[str, str], row: _Viewer, now: float) -> bool:
        ttl = PUSH_LEASE if row.report.push else VIEWER_TTL
        return now - row.seen < ttl or self._working(key, now)

    def _post(self, request_id: str, request: _Capture) -> float:
        """Hold a new request for its viewer, announce it, and return when it was posted."""
        self._requests[request_id] = request
        if self._notify is not None:
            payload = {
                "request_id": request_id,
                "viewer_id": request.report.viewer_id,
                "surface_id": request.report.surface_id,
                "artifact_id": request.report.artifact_id,
            }
            try:
                self._notify(request.session_id, payload)
            except (OSError, RuntimeError, ValueError) as exc:  # a polling viewer still claims it
                logger.warning(
                    "a2ui_visual_push_failed session_id=%s request_id=%s error=%r",
                    request.session_id,
                    request_id,
                    exc,
                )
        return time.monotonic()

    def _assert_claimed(
        self,
        request: _Capture,
        posted: float,
        *,
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
    ) -> None:
        """A request its viewer has not taken within ``CLAIM_WAIT`` ends that viewer's lease."""
        if request.claimed or time.monotonic() - posted < CLAIM_WAIT:
            return
        self._viewers.pop((request.session_id, request.report.viewer_id), None)
        open_now = _resolve_bool(conversation_open)
        ago = _resolve_float(last_connected_ago)
        if open_now is False and ago is not None and ago <= RECONNECT_WINDOW:
            raise VisualFeedbackError("a2ui_viewer_unavailable", _reconnecting_claim_detail(ago))
        raise VisualFeedbackError("a2ui_viewer_unavailable", _VIEWER_SILENT)

    def _assert_within_work_lease(
        self,
        request: _Capture,
        *,
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
    ) -> None:
        """A claimed request not finished within ``WORK_LEASE`` evicts its silent owner."""
        if not request.claimed or time.monotonic() < request.deadline:
            return
        key = (request.session_id, request.report.viewer_id)
        if key not in self._viewers:
            return
        self._viewers.pop(key, None)
        open_now = _resolve_bool(conversation_open)
        ago = _resolve_float(last_connected_ago)
        if open_now is False and ago is not None and ago <= RECONNECT_WINDOW:
            raise VisualFeedbackError("a2ui_viewer_unavailable", _reconnecting_reply_detail(ago))
        raise VisualFeedbackError("a2ui_viewer_unavailable", _VIEWER_UNRESPONSIVE)

    def _await_reply(
        self,
        request_id: str,
        request: _Capture,
        posted: float,
        *,
        allow_epoch_change: bool = False,
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
        stopped: Callable[[], bool] = lambda: False,
    ) -> CaptureReply:
        """Wait for one owner's reply, failing on close, silence, staleness, or stop."""
        try:
            while request.reply is None:
                self._assert_within_work_lease(
                    request,
                    conversation_open=conversation_open,
                    last_connected_ago=last_connected_ago,
                )
                self._assert_current(
                    request,
                    allow_epoch_change=allow_epoch_change,
                    conversation_open=conversation_open,
                    last_connected_ago=last_connected_ago,
                )
                self._assert_claimed(
                    request,
                    posted,
                    conversation_open=conversation_open,
                    last_connected_ago=last_connected_ago,
                )
                _raise_if_stopped(stopped)
                self._condition.wait(0.25)
            self._assert_current(
                request,
                allow_epoch_change=allow_epoch_change,
                conversation_open=conversation_open,
                last_connected_ago=last_connected_ago,
            )
            return request.reply
        finally:
            self._requests.pop(request_id, None)

    def _prune(self) -> None:
        now = time.monotonic()
        self._viewers = {
            key: row for key, row in self._viewers.items() if self._live(key, row, now)
        }

    def report(self, sid: str, report: ViewerReport) -> list[dict[str, Any]]:
        """Renew a viewer lease and atomically claim its assigned requests."""
        if len(json.dumps(report.state)) > 64_000:
            raise VisualFeedbackError("a2ui_view_state_too_large", "Viewer state exceeds 64 KB.")
        with self._condition:
            self._prune()
            key = (sid, report.viewer_id)
            if report.closed:
                self._viewers.pop(key, None)
                self._condition.notify_all()
                return []
            previous = self._viewers.get(key)
            if previous and report.view_revision < previous.report.view_revision:
                raise VisualFeedbackError("a2ui_view_stale", "Viewer epoch moved backwards.")
            if (
                previous
                and report.view_revision == previous.report.view_revision
                and (
                    report.state != previous.report.state
                    or report.revision != previous.report.revision
                    or report.surface_id != previous.report.surface_id
                    or report.artifact_id != previous.report.artifact_id
                )
            ):
                raise VisualFeedbackError(
                    "a2ui_view_stale", "Changed state requires a new view epoch."
                )
            if key not in self._viewers and len(self._viewers) >= 1024:
                raise VisualFeedbackError("a2ui_viewer_limit", "Too many mounted viewers.")
            now = time.monotonic()
            self._viewers[key] = _Viewer(report.model_copy(deep=True), now)
            requests = []
            for request_id, request in self._requests.items():
                if (
                    request.session_id == sid
                    and request.report.viewer_id == report.viewer_id
                    and not request.claimed
                    and request.deadline > now
                ):
                    request.claimed = True
                    request.deadline = min(request.deadline, now + WORK_LEASE)
                    requests.append(
                        {
                            "request_id": request_id,
                            "surface_id": request.report.surface_id,
                            "revision": request.report.revision,
                            "view_revision": request.report.view_revision,
                            "component_id": request.component_id,
                            "artifact_id": request.report.artifact_id,
                            **(
                                {"data_model_update": request.data_model_update}
                                if request.data_model_update is not None
                                else {}
                            ),
                        }
                    )
            self._condition.notify_all()
            return requests

    def viewers(self, sid: str, surface_id: str) -> list[dict[str, Any]]:
        """Inspect fresh viewer-local state without mistaking it for producer state."""
        with self._condition:
            self._prune()
            return [
                row.report.model_dump()
                for (session, _), row in self._viewers.items()
                if session == sid and row.report.surface_id == surface_id
            ]

    def complete(self, sid: str, reply: CaptureReply) -> None:
        """Accept only the assigned viewer, while its exact requested view is current."""
        with self._condition:
            request = self._requests.get(reply.request_id)
            if request is None or request.session_id != sid:
                raise VisualFeedbackError(
                    "a2ui_capture_not_found", "Capture expired or is unknown."
                )
            if not request.claimed or request.reply is not None:
                raise VisualFeedbackError(
                    "a2ui_capture_unclaimed", "Capture is unclaimed or completed."
                )
            if reply.viewer_id != request.report.viewer_id:
                raise VisualFeedbackError(
                    "a2ui_capture_wrong_viewer", "Another viewer owns this request."
                )
            if time.monotonic() >= request.deadline:
                raise VisualFeedbackError(
                    "a2ui_capture_not_found", "Capture expired or is unknown."
                )
            control = request.data_model_update is not None
            self._assert_current(request, allow_epoch_change=control)
            if control:
                current = self._viewers[(sid, reply.viewer_id)].report
                if (
                    reply.previous_view_revision != request.report.view_revision
                    or reply.revision != request.report.revision
                    or reply.view_revision != current.view_revision
                    or (not reply.error and reply.view_revision <= request.report.view_revision)
                ):
                    raise VisualFeedbackError(
                        "a2ui_view_stale",
                        "Control acknowledgement does not match its viewer epochs.",
                    )
            elif (reply.revision, reply.view_revision) != (
                request.report.revision,
                request.report.view_revision,
            ):
                raise VisualFeedbackError(
                    "a2ui_view_stale", "Capture does not match the requested view."
                )
            self._viewers[(sid, reply.viewer_id)].seen = time.monotonic()
            request.reply = reply
            self._condition.notify_all()

    def _assert_current(
        self,
        request: _Capture,
        *,
        allow_epoch_change: bool = False,
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
    ) -> None:
        key = (request.session_id, request.report.viewer_id)
        row = self._viewers.get(key)
        if row is None or not self._live(key, row, time.monotonic()):
            open_now = _resolve_bool(conversation_open)
            ago = _resolve_float(last_connected_ago)
            if open_now is False and ago is not None and ago <= RECONNECT_WINDOW:
                raise VisualFeedbackError("a2ui_viewer_unavailable", _reconnecting_detail(ago))
            raise VisualFeedbackError("a2ui_viewer_unavailable", _VIEWER_CLOSED)
        if not row.report.visible:
            raise VisualFeedbackError("a2ui_viewer_unavailable", _VIEWER_HIDDEN)
        if (
            row.report.surface_id != request.report.surface_id
            or row.report.artifact_id != request.report.artifact_id
            or row.report.revision != request.report.revision
            or (not allow_epoch_change and row.report.view_revision != request.report.view_revision)
        ):
            raise VisualFeedbackError(
                "a2ui_view_stale", "The view changed during capture; inspect and retry."
            )

    def _viewers_of(
        self, sid: str, surface_id: str, artifact_id: str, viewer_id: str
    ) -> list[_Viewer]:
        """Every live viewer of this surface, visible or hidden."""
        return [
            row
            for (session, _), row in self._viewers.items()
            if session == sid
            and row.report.surface_id == surface_id
            and row.report.artifact_id == artifact_id
            and (not viewer_id or row.report.viewer_id == viewer_id)
        ]

    def _unavailable_detail(
        self,
        sid: str,
        surface_id: str,
        artifact_id: str,
        viewer_id: str,
        conversation_open: bool | None = None,
        last_connected_ago: float | None = None,
    ) -> str:
        """Why no viewer can take this capture, and what would make one able to."""
        if self._viewers_of(sid, surface_id, artifact_id, viewer_id):
            return _VIEWER_HIDDEN
        if artifact_id:
            return (
                "No CLIO window has this saved dashboard open. It can be captured while a "
                "person has it open."
            )
        if (
            conversation_open is False
            and last_connected_ago is not None
            and last_connected_ago <= RECONNECT_WINDOW
        ):
            return _reconnecting_detail(last_connected_ago)
        if viewer_id:
            return (
                "That viewer is no longer open. Inspect the surface again for the viewers "
                "showing it now."
            )
        if conversation_open is False:
            if last_connected_ago is not None:
                return _disconnected_detail(last_connected_ago)
            return _NOT_OPEN
        if conversation_open:
            return _OPEN_NOT_MOUNTED
        return _NOT_MOUNTED

    def control(
        self,
        sid: str,
        surface_id: str,
        revision: int,
        *,
        artifact_id: str,
        viewer_id: str,
        view_revision: int,
        path: str,
        value: Any,
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
        stopped: Callable[[], bool] = lambda: False,
    ) -> dict[str, Any]:
        """Apply one declared local binding to a pinned saved view, with an epoch guard."""
        if len(json.dumps(value)) > 4096:
            raise VisualFeedbackError(
                "a2ui_view_value_too_large",
                "View controls are limited to 4 KB; revise source data separately.",
            )
        with self._condition:
            self._prune()
            row = self._viewers.get((sid, viewer_id))
            if row is None or not row.report.visible:
                raise VisualFeedbackError(
                    "a2ui_viewer_unavailable", "Open and inspect the saved dashboard first."
                )
            if (
                row.report.surface_id != surface_id
                or row.report.artifact_id != artifact_id
                or row.report.revision != revision
                or row.report.view_revision != view_revision
            ):
                raise VisualFeedbackError(
                    "a2ui_view_stale", "The selected saved view changed; inspect and retry."
                )
            if len(self._requests) >= 128 or any(
                job.session_id == sid and job.report.viewer_id == viewer_id
                for job in self._requests.values()
            ):
                raise VisualFeedbackError(
                    "a2ui_viewer_busy", "This viewer already has an operation in progress."
                )
            request = _Capture(
                sid,
                row.report.model_copy(deep=True),
                "",
                math.inf,  # bounded to WORK_LEASE once claimed; CLAIM_WAIT bounds claiming
                data_model_update={"path": path, "value": value},
            )
            request_id = uuid.uuid4().hex
            posted = self._post(request_id, request)
            reply = self._await_reply(
                request_id,
                request,
                posted,
                allow_epoch_change=True,
                conversation_open=conversation_open,
                last_connected_ago=last_connected_ago,
                stopped=stopped,
            )
            if reply.error:
                current = self._viewers[(sid, viewer_id)].report
                if current.view_revision != request.report.view_revision:
                    raise VisualFeedbackError("a2ui_view_stale", reply.error)
                raise VisualFeedbackError("a2ui_view_control_failed", reply.error)
            current = self._viewers[(sid, viewer_id)].report
            if current.view_revision != reply.view_revision:
                raise VisualFeedbackError(
                    "a2ui_view_stale", "The view changed after the control acknowledgement."
                )
            return {
                "controlled": True,
                "request_id": request_id,
                "viewer": current.model_dump(),
            }

    def capture(
        self,
        sid: str,
        surface_id: str,
        revision: int,
        *,
        component_id: str = "",
        viewer_id: str = "",
        view_revision: int | None = None,
        artifact_id: str = "",
        conversation_open: bool | Callable[[], bool] | None = None,
        last_connected_ago: float | Callable[[], float | None] | None = None,
        stopped: Callable[[], bool] = lambda: False,
    ) -> tuple[bytes, dict[str, Any]]:
        """Wait for an eligible mounted renderer and its matching fresh PNG.

        There is no time limit: the wait ends when the viewer answers, when the viewer is
        gone (its lease lapses or its view changes, a typed refusal), when a matched viewer
        reports its view failed to render (``a2ui_render_failed`` with the app's own text),
        or when ``stopped`` says the call was stopped (``a2ui_capture_stopped``).

        ``conversation_open`` says whether a CLIO window follows the session's events.
        While one does, a surface it has not mounted yet (one just created) gets up to
        ``MOUNT_WAIT`` to appear before the capture says why it cannot be taken. When a
        window disconnected recently (``last_connected_ago <= RECONNECT_WINDOW``), the
        capture waits up to ``RECONNECT_WAIT`` for the window to reconnect and report its
        viewer before refusing with the factual reconnecting state.
        """
        with self._condition:
            deadline = math.inf
            self._prune()
            eligible = [
                row
                for row in self._viewers_of(sid, surface_id, artifact_id, viewer_id)
                if row.report.visible
            ]
            open_now = _resolve_bool(conversation_open)
            ago_now = _resolve_float(last_connected_ago)
            reconnecting = open_now is False and ago_now is not None and ago_now <= RECONNECT_WINDOW
            wait_by: float | None = None
            if open_now:
                wait_by = min(deadline, time.monotonic() + MOUNT_WAIT)
            elif reconnecting:
                wait_by = min(deadline, time.monotonic() + RECONNECT_WAIT)
            extended_for_mount = False
            while (
                wait_by is not None
                and not artifact_id
                and (not viewer_id or reconnecting)
                and not self._viewers_of(sid, surface_id, artifact_id, viewer_id)
            ):
                _raise_if_stopped(stopped)
                remaining = wait_by - time.monotonic()
                if remaining <= 0:
                    break
                self._condition.wait(min(remaining, 0.25))
                self._prune()
                eligible = [
                    row
                    for row in self._viewers_of(sid, surface_id, artifact_id, viewer_id)
                    if row.report.visible
                ]
                if reconnecting and not extended_for_mount and _resolve_bool(conversation_open):
                    extended_for_mount = True
                    wait_by = max(wait_by, min(deadline, time.monotonic() + MOUNT_WAIT))
            if not eligible:
                raise VisualFeedbackError(
                    "a2ui_viewer_unavailable",
                    self._unavailable_detail(
                        sid,
                        surface_id,
                        artifact_id,
                        viewer_id,
                        _resolve_bool(conversation_open),
                        _resolve_float(last_connected_ago),
                    ),
                )
            matched = [
                row
                for row in eligible
                if row.report.revision == revision
                and (view_revision is None or row.report.view_revision == view_revision)
            ]
            # A producer update may reach the mounted browser on its next SSE/poll.
            # Wait only for an older definition; never substitute a newer revision
            # or a different explicit human view epoch. A failed view is terminal.
            while view_revision is None and (
                (not matched and any(row.report.revision < revision for row in eligible))
                or (
                    matched
                    and not any(row.report.ready for row in matched)
                    and not _failed(matched)
                )
            ):
                _raise_if_stopped(stopped)
                self._condition.wait(0.25)
                self._prune()
                eligible = [
                    row
                    for (session, _), row in self._viewers.items()
                    if session == sid
                    and row.report.surface_id == surface_id
                    and row.report.artifact_id == artifact_id
                    and row.report.visible
                    and (not viewer_id or row.report.viewer_id == viewer_id)
                ]
                matched = [row for row in eligible if row.report.revision == revision]
            if not eligible:
                raise VisualFeedbackError(
                    "a2ui_viewer_unavailable",
                    self._unavailable_detail(
                        sid,
                        surface_id,
                        artifact_id,
                        viewer_id,
                        _resolve_bool(conversation_open),
                        _resolve_float(last_connected_ago),
                    ),
                )
            if matched and not any(row.report.ready for row in matched):
                if failed := _failed(matched):
                    raise VisualFeedbackError(
                        "a2ui_render_failed",
                        "The view failed to render" + _viewer_reasons(failed),
                    )
                raise VisualFeedbackError(
                    "a2ui_render_not_ready",
                    "Required data or rendering is not ready" + _viewer_reasons(matched),
                )
            matched = [row for row in matched if row.report.ready]
            if not matched:
                raise VisualFeedbackError(
                    "a2ui_view_stale", "No viewer has the expected definition and view revision."
                )
            if len(self._requests) >= 128:
                raise VisualFeedbackError("a2ui_capture_limit", "Too many captures are pending.")
            matched = [
                row
                for row in matched
                if not any(
                    job.session_id == sid and job.report.viewer_id == row.report.viewer_id
                    for job in self._requests.values()
                )
            ]
            if not matched:
                raise VisualFeedbackError(
                    "a2ui_viewer_busy",
                    "Matching viewers are already capturing; retry after they complete.",
                )
            # The most recently renewed lease: a viewer that just unmounted still has
            # one until it lapses, and must not win over one that is still reporting.
            row = sorted(matched, key=lambda item: (-item.seen, item.report.viewer_id))[0]
            request = _Capture(sid, row.report.model_copy(deep=True), component_id, deadline)
            request_id = uuid.uuid4().hex
            posted = self._post(request_id, request)
            reply = self._await_reply(
                request_id,
                request,
                posted,
                conversation_open=conversation_open,
                last_connected_ago=last_connected_ago,
                stopped=stopped,
            )
            if reply.error:
                raise VisualFeedbackError("a2ui_capture_failed", reply.error)
            data, dimensions = decode_png(reply.png_base64)
            return data, {
                "request_id": request_id,
                "viewer": request.report.model_dump(),
                "component_id": component_id,
                **dimensions,
            }


def _readiness(row: _Viewer) -> dict[str, Any]:
    """The viewer's reported ``state.readiness`` (empty when an older build omits it)."""
    readiness = row.report.state.get("readiness")
    return readiness if isinstance(readiness, dict) else {}


def _failed(rows: list[_Viewer]) -> list[_Viewer]:
    """Viewers whose view failed to render as reported; ``loading`` or no state may recover."""
    return [row for row in rows if _readiness(row).get("state") == "failed"]


def _viewer_reasons(rows: list[_Viewer]) -> str:
    """What the viewers say keeps the view from being ready (a chart's own error), verbatim.

    Its reason tells the producer what to change (its data, a field name). The report
    state is bounded on intake, so each reason is kept whole.
    """

    reasons: list[str] = []
    for row in rows:
        detail = str(_readiness(row).get("detail") or "").strip()
        if detail and detail not in reasons:
            reasons.append(detail)
    return f": {'; '.join(reasons)}" if reasons else "; inspect viewer state."


def decode_png(encoded: str) -> tuple[bytes, dict[str, int]]:
    """Verify actual PNG pixels and size before accepting an image from a viewer."""
    try:
        data = base64.b64decode(encoded, validate=True)
        if not 0 < len(data) <= MAX_IMAGE_BYTES:
            raise ValueError("Image exceeds the 5 MB capture limit.")
        with Image.open(io.BytesIO(data), formats=["PNG"]) as image:
            width, height = image.size
            if image.format != "PNG" or not (0 < width <= 4096 and 0 < height <= 4096):
                raise ValueError("Capture must be a PNG no larger than 4096 × 4096.")
            image.verify()
    except (ValueError, OSError, binascii.Error, Image.DecompressionBombError) as exc:
        raise VisualFeedbackError("a2ui_capture_invalid_image", str(exc)) from exc
    return data, {"width": width, "height": height}


def _raise_if_stopped(stopped: Callable[[], bool]) -> None:
    """End a wait the calling tool was stopped in, with its typed reason."""
    if stopped():
        raise VisualFeedbackError("a2ui_capture_stopped", "The call was stopped.")


def _resolve_bool(value: bool | Callable[[], bool] | None) -> bool | None:
    return value() if callable(value) else value


def _resolve_float(value: float | Callable[[], float | None] | None) -> float | None:
    return value() if callable(value) else value


def _format_ago(seconds: float) -> str:
    whole = max(1, round(seconds))
    if whole >= 120:
        return f"{whole // 60} min ago"
    return f"{whole} s ago"


def _reconnecting_detail(ago: float) -> str:
    return (
        f"The CLIO window for this conversation is reconnecting (events stream last seen "
        f"{_format_ago(ago)}), so no viewer can capture pixels right now. Wait a few seconds "
        "and retry capture_a2ui_surface; do not tell the person no window is open unless "
        "retries continue to fail. The surface was still delivered and will render when the "
        "window reconnects."
    )


def _reconnecting_claim_detail(ago: float) -> str:
    return (
        f"The CLIO window for this conversation is reconnecting (events stream last seen "
        f"{_format_ago(ago)}), so the viewer showing this surface did not take the request "
        f"within {CLAIM_WAIT:g} s. Wait a few seconds and retry; do not "
        "tell the person no window is open unless retries continue to fail."
    )


def _reconnecting_reply_detail(ago: float) -> str:
    return (
        f"The CLIO window for this conversation is reconnecting (events stream last seen "
        f"{_format_ago(ago)}), so the viewer showing this surface did not finish its "
        f"claimed request within {WORK_LEASE:g} s. Wait a few seconds and retry; do not "
        "tell the person no window is open unless retries continue to fail."
    )


def _disconnected_detail(ago: float) -> str:
    return (
        f"No CLIO window is currently connected to this conversation (the last window "
        f"disconnected {_format_ago(ago)}), so nothing is drawing the surface and there are "
        "no pixels to capture. " + _NO_WINDOW_GUIDANCE
    )
