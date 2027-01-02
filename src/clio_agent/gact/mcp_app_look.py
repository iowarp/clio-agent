"""The agent looks at an open view: its pixels and its last reported context (CM1, FV-D3).

The view is an MCP App view, a client-rendered file view (a file in a plugin's viewer, such as a
3D model) or a plugin's tab (both :mod:`clio_agent.gact.file_views`): one tool for all.

``look_at_view`` is a native tool. It names one of the session's live MCP App views (by
title, server, tool or instance id; the only one when there is one) and returns an
image of what that view shows right now, as the person sees it, with the context the view
last reported (:mod:`clio_agent.gact.mcp_app_context`) and the view's identity.

The pixels come from the surface that holds the view, as an app tool's answer does
(MA13): the tool publishes the session event :data:`LOOK_EVENT`; the surface asks CLIO's
sandbox document for a snapshot of the view
(:mod:`clio_agent.gact.mcp_app_snapshot_script`) and posts it to
``POST .../mcp-apps/{app_id}/looks/{call_id}``. The call waits with no timeout (rule 6);
cancelling the turn releases it, and so does the view no longer being held
(:func:`clio_agent.gact.mcp_app_held.view_held`, the one answer view tools share). A
surface says it holds a view through ``PUT .../mcp-apps/{app_id}/shown``.

A look never changes what the person has open or in front of them. A page of a plugin nobody has
on screen (a file its viewer opens, or its tab) is shown to CLIO alone
(:mod:`clio_agent.gact.views.background_look`). An app view no surface holds is answered at once,
naming how the person can show it.

The image reaches the model as the call's native image part: the result is a
``view_image`` descriptor (:mod:`clio_agent.gact.view_image_tool`) whose ``model_text`` is
the readable identity, context and coverage (:mod:`clio_agent.gact.agents.recorded_media`).
Every gap is typed: a view not shown (``mcp_app_view_not_shown``), several views and no
choice (``mcp_app_view_ambiguous``), no view (``mcp_app_view_none``), a tab that is there
from the next message (``plugin_view_next_message``), a snapshot the
sandbox refused (its own reason), and the parts of the view the snapshot could not paint.

The pending looks and the holders are runtime state that mirrors which views are on
screen, like the app tool table; nothing here is persisted.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import io
import json
import secrets
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any

from clio_agent.gact.mcp_app_held import view_held, watched
from clio_agent.runtime import trace
from clio_agent.tools.result_errors import ToolFailure

if TYPE_CHECKING:
    from clio_agent.gact.views.background_look import Seen, Target

__all__ = [
    "HOLDER_LEASE_SECONDS",
    "LOOK_EVENT",
    "LookAnswerInvalid",
    "ViewLooks",
    "build_look_at_view_tool",
    "decode_snapshot_png",
    "keep_picture",
    "lacks_text",
    "look_table",
    "publish_look",
    "view_context_lines",
]

#: The session event a surface answers with a snapshot of the view it holds.
LOOK_EVENT = "mcp_app_look"
#: The longest side of the image the agent receives, in pixels.
LOOK_MAX_SIDE = 1568
#: A snapshot's encoded PNG, at most (the base64 text the surface posts).
MAX_SNAPSHOT_BASE64 = 16 * 1024 * 1024
#: Typed outcomes.
VIEW_NOT_SHOWN = "mcp_app_view_not_shown"
VIEW_NONE = "mcp_app_view_none"
VIEW_NEXT_MESSAGE = "plugin_view_next_message"
VIEW_AMBIGUOUS = "mcp_app_view_ambiguous"
VIEW_CLOSED = "mcp_app_view_closed"
#: What the picture leaves out when the page's own text could not be drawn in it.
HTML_NOT_DRAWN = "html_not_drawn"
#: How much of a view's context the agent reads with one look or one comment.
CONTEXT_CHARS = 4000

_SKIP_WORDS = {
    "frame_cross_origin": "a frame from another origin",
    "view_not_drawing": "the view itself: the browser is not drawing it (hidden or off screen)",
    "webgl_frame_not_redrawn": "a WebGL canvas that did not redraw when asked",
    "webgl_canvas_idle": "a blank WebGL canvas that drew nothing while the view redrew",
    "cross_origin_pixels": "pixels from another origin",
    "not_drawable": "an element the browser could not draw",
    "wrapped_text_not_drawn": "text that wraps over several lines",
    "canvas_not_readable": "a canvas the browser would not read",
    HTML_NOT_DRAWN: "the page's text and controls, which the browser could not draw",
    "page_empty": "anything: the page has nothing on it at this moment, and may still be loading",
    "picture_not_readable": "a picture the browser would not read again",
    "video_not_readable": "a video with no frame the browser would read",
    "media_not_drawn": "the page's pictures, drawings and frames: only its text is drawn",
    "scroll_not_kept": "where the page's panes are scrolled to: each is drawn from its top",
    "font_not_readable": "a font the page made itself: its text is in another font",
}


class LookAnswerInvalid(ValueError):
    """A surface's answer that is not a snapshot (the route answers 422)."""


@dataclass
class PendingLook:
    """One look waiting for the surface's snapshot."""

    call_id: str
    session_id: str
    app_instance_id: str
    done: threading.Event = field(default_factory=threading.Event)
    answer: dict[str, Any] | None = None
    closed: bool = False

    def event_payload(self) -> dict[str, Any]:
        return {
            "session_id": self.session_id,
            "app_instance_id": self.app_instance_id,
            "call_id": self.call_id,
            "max_side": LOOK_MAX_SIDE,
        }


#: How long a mount's claim to hold a view lasts unless it is renewed. A mounted view
#: renews it (gact-tui every 20 s); a window that went away without unloading its frames
#: (closed, crashed, asleep) stops renewing, so its claim lapses instead of leaving a look
#: waiting on a surface that can never answer.
HOLDER_LEASE_SECONDS = 60.0


class ViewLooks:
    """Per session: which surface holds each view, and the looks waiting on views."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.RLock()
        self._clock = clock
        # Every mount that holds the view now, with when it last said so (a card and a tab
        # can overlap while a frame moves); the view is shown while any claim is current.
        self._holders: dict[tuple[str, str], dict[str, float]] = {}
        #: Views a mount has claimed at least once: their claims say whether they are held.
        self._claimed: set[tuple[str, str]] = set()
        self._looks: dict[str, PendingLook] = {}

    def set_shown(self, sid: str, app_id: str, holder: str, shown: bool) -> bool:
        """A mount of the view loaded or renewed its claim (``shown``), or unloaded; returns
        whether any mount still holds the view. An unload names its own mount, so a frame
        moving between the card and a tab never hides the other mount; an empty ``holder``
        lets every mount go.
        """
        key = (sid, app_id)
        with self._lock:
            holders = self._holders.setdefault(key, {})
            holders.pop(holder, None)
            self._claimed.add(key)
            if shown:
                holders[holder] = self._clock()
            elif not holder:
                holders.clear()
            return self._current(key)

    def shown(self, sid: str, app_id: str) -> bool:
        with self._lock:
            return self._current((sid, app_id))

    def claimed(self, sid: str, app_id: str) -> bool:
        """Whether a mount ever claimed this view (its claims, current or not, then count)."""
        with self._lock:
            return (sid, app_id) in self._claimed

    def _current(self, key: tuple[str, str]) -> bool:
        """Drop the claims that lapsed; whether one is left."""
        holders = self._holders.get(key, {})
        cutoff = self._clock() - HOLDER_LEASE_SECONDS
        for holder in [name for name, seen in holders.items() if seen < cutoff]:
            holders.pop(holder)
        if not holders:
            self._holders.pop(key, None)
            return False
        return True

    def begin(self, sid: str, app_id: str) -> PendingLook:
        look = PendingLook(f"look_{secrets.token_urlsafe(12)}", sid, app_id)
        with self._lock:
            self._looks[look.call_id] = look
        return look

    def pending_for_app(self, sid: str, app_id: str) -> list[PendingLook]:
        with self._lock:
            return [
                look
                for look in self._looks.values()
                if look.session_id == sid and look.app_instance_id == app_id
            ]

    def settle(self, sid: str, app_id: str, call_id: str, answer: Mapping[str, Any]) -> bool:
        """Deliver the surface's snapshot; ``False`` when no look of this app waits."""
        with self._lock:
            look = self._looks.get(call_id)
            if look is None or look.session_id != sid or look.app_instance_id != app_id:
                return False
            self._looks.pop(call_id, None)
        look.answer = dict(answer)
        look.done.set()
        return True

    def forget(self, look: PendingLook) -> None:
        with self._lock:
            self._looks.pop(look.call_id, None)

    def drop_app(self, sid: str, app_id: str) -> None:
        """The app closed: no surface holds it, and every waiting look learns so."""
        with self._lock:
            self._holders.pop((sid, app_id), None)
            self._claimed.discard((sid, app_id))
            looks = self.pending_for_app(sid, app_id)
            for look in looks:
                self._looks.pop(look.call_id, None)
        for look in looks:
            look.closed = True
            look.done.set()


def look_table(app: Any) -> ViewLooks:
    """The app's table (created on first use)."""
    state = app.state
    table = getattr(state, "mcp_app_looks", None)
    if not isinstance(table, ViewLooks):
        table = ViewLooks()
        state.mcp_app_looks = table
    return table


def publish_look(app: Any, look: PendingLook) -> None:
    """Ask the surface holding the view for a snapshot of it."""
    from clio_agent.gact.events import Event  # noqa: PLC0415

    bus = getattr(app.state, "bus", None)
    if bus is not None:
        # Transient: a surface that mounts while a look waits gets it again (shown route).
        bus.publish(
            Event(
                type=LOOK_EVENT,
                session_id=look.session_id,
                payload=look.event_payload(),
                transient=True,
            )
        )


# ---- readable context -------------------------------------------------------------


def _compact(value: Any, limit: int = 400) -> str:
    text = value if isinstance(value, str) else json.dumps(value, sort_keys=True, default=str)
    text = " ".join(text.split())
    return text if len(text) <= limit else f"{text[: limit - 1]}…"


def view_context_lines(context: Any, limit: int = CONTEXT_CHARS) -> list[str]:
    """What a view reported (``ui/update-model-context`` params), as readable lines.

    The view's own text comes first, as it wrote it; each ``structuredContent`` key
    follows on its own line. The whole is cut at ``limit`` characters, and the cut says
    how much was left out.
    """
    if not isinstance(context, Mapping):
        return []
    lines: list[str] = []
    for block in context.get("content") or ():
        if isinstance(block, Mapping) and block.get("type") == "text":
            text = str(block.get("text") or "").strip()
            if text:
                lines.extend(text.splitlines())
    structured = context.get("structuredContent")
    if isinstance(structured, Mapping):
        lines.extend(f"{key}: {_compact(value)}" for key, value in structured.items())
    out: list[str] = []
    used = 0
    for index, line in enumerate(lines):
        if used + len(line) > limit:
            rest = sum(len(item) for item in lines[index:])
            out.append(f"(cut here: {rest} more characters of the view's report)")
            break
        out.append(line)
        used += len(line) + 1
    return out


def coverage_lines(snapshot: Mapping[str, Any]) -> list[str]:
    """What the snapshot painted and what it could not, in words."""
    painted = snapshot.get("painted") if isinstance(snapshot.get("painted"), Mapping) else {}
    drawn = [
        f"{count} {name}{'' if count == 1 else 's'}"
        for name, count in (painted or {}).items()
        if isinstance(count, int) and count > 0 and name != "text"
    ]
    lines = []
    if drawn:
        lines.append("Painted from the view itself: " + ", ".join(drawn) + ".")
    lines.append(
        "The view's HTML (panels, labels, buttons) is drawn approximately: backgrounds and "
        "one-line text, not its exact styling."
    )
    skipped = listed if isinstance(listed := snapshot.get("skipped"), list) else []
    gaps = sorted(
        {
            f"{_SKIP_WORDS.get(str(row.get('reason')), str(row.get('reason')))} "
            f"({row.get('reason')})"
            for row in skipped
            if isinstance(row, Mapping) and row.get("reason")
        }
    )
    if gaps:
        lines.append("Not in the image: " + "; ".join(gaps) + ".")
    return lines


def decode_snapshot_png(data: str) -> tuple[bytes, int, int]:
    """The PNG bytes of a snapshot's data URL, with its pixel size.

    Raises:
        LookAnswerInvalid: not base64 PNG data, or too large.
    """
    from PIL import Image  # noqa: PLC0415

    if len(data) > MAX_SNAPSHOT_BASE64:
        raise LookAnswerInvalid("the snapshot is too large")
    try:
        raw = base64.b64decode(data.split(",", 1)[-1], validate=True)
    except (binascii.Error, ValueError) as exc:
        raise LookAnswerInvalid("the snapshot is not base64 PNG data") from exc
    if not raw.startswith(b"\x89PNG"):
        raise LookAnswerInvalid("the snapshot is not a PNG")
    try:
        with Image.open(io.BytesIO(raw)) as image:
            width, height = image.size
    except OSError as exc:
        raise LookAnswerInvalid("the snapshot PNG does not decode") from exc
    return raw, width, height


# ---- the agent-facing tool -------------------------------------------------------------


@dataclass(frozen=True)
class ViewIdentity:
    """A live view as the agent names it."""

    app_instance_id: str
    server: str
    tool: str
    title: str
    resource_uri: str
    shown: bool
    #: ``app`` (an MCP App view), ``file`` (a client-rendered file view, FV-D3) or ``page`` (a
    #: plugin's tab, whose ``resource_uri`` is its view).
    kind: str = "app"
    #: A file view: the kind of view ("3D model") and the file's workspace. A tab: whose it is.
    renderer: str = ""
    workspace_id: str = ""
    #: The text values the view was opened with (its saved call's arguments, such as
    #: a scene name), so the agent can name the view as it named it when opening it.
    names: tuple[str, ...] = ()

    @property
    def drawn_here(self) -> bool:
        """The app draws it, and pictures it exactly (:mod:`clio_agent.gact.file_views`)."""
        return self.kind != "app"

    def describe(self) -> str:
        where = "on screen" if self.shown else "not on screen"
        if self.kind == "page":
            return f"“{self.title}” ({self.renderer}, {where})"
        if self.kind == "file":
            return (
                f"“{self.title}” ({self.renderer or 'file'} view of the workspace file "
                f"{self.resource_uri}, {where})"
            )
        return (
            f"“{self.title}” ({self.server or 'server'} view, opened by {self.tool}, "
            f"id {self.app_instance_id}, {where})"
        )


def _drawn(view: str, target: Target, seen: Seen, workspace_id: str) -> ViewIdentity:
    """A plugin's view as the agent names it, shown to CLIO alone."""
    whose = (
        f"{seen.title} (from the plugin {seen.plugin_title})"
        if target.path
        else f"tab of the plugin {seen.plugin_title}"
    )
    return ViewIdentity(
        app_instance_id=view,
        server="",
        tool="",
        title=target.title,
        resource_uri=target.path or target.view,
        shown=False,
        kind="file" if target.path else "page",
        renderer=whose,
        workspace_id=workspace_id,
    )


def _views(app: Any, sid: str) -> list[ViewIdentity]:
    from clio_agent.gact.mcp_app_calls import saved_call  # noqa: PLC0415
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    table = look_table(app)
    views = []
    for record in sorted(_registry(app).records_for_session(sid), key=lambda r: r.created_at):
        saved = saved_call(app, sid, record.app_instance_id) or {}
        arguments = saved.get("arguments")
        names = tuple(
            value.strip()
            for value in (arguments.values() if isinstance(arguments, Mapping) else ())
            if isinstance(value, str) and value.strip()
        )
        tool = str(record.tool_name or "")
        views.append(
            ViewIdentity(
                app_instance_id=record.app_instance_id,
                server=str(record.source_namespace or ""),
                tool=tool,
                title=str(saved.get("label") or tool.replace("_", " ").strip() or "view"),
                resource_uri=str(record.resource_uri or ""),
                shown=table.shown(sid, record.app_instance_id),
                names=names,
            )
        )
    return views + _file_views(app, sid)


def _file_views(app: Any, sid: str) -> list[ViewIdentity]:
    """The session's client-rendered file views and plugin tabs, as look targets (FV-D3)."""
    from clio_agent.gact.file_views import file_view_looks, file_view_table  # noqa: PLC0415

    looks = file_view_looks(app)
    return [
        ViewIdentity(
            app_instance_id=view.view_id,
            server="",
            tool="",
            title=view.name,
            resource_uri=view.path or view.page,
            shown=looks.shown(sid, view.view_id),
            kind="page" if view.page else "file",
            renderer=view.kind,
            workspace_id=view.file.get("workspace_id", ""),
        )
        for view in file_view_table(app).views(sid)
    ]


def _choose(views: Sequence[ViewIdentity], name: str) -> tuple[ViewIdentity | None, str]:
    """The view ``name`` means; else ``None`` and the typed reason."""
    if not views:
        return None, VIEW_NONE
    wanted = name.strip().lower()
    if not wanted:
        shown = [view for view in views if view.shown]
        if len(views) == 1:
            return views[0], ""
        if len(shown) == 1:
            return shown[0], ""
        return None, VIEW_AMBIGUOUS
    exact = [view for view in views if view.app_instance_id.lower() == wanted]
    if exact:
        return exact[0], ""
    # The name the view was opened with (a scene, say) means that view.
    named = [view for view in views if wanted in (name.lower() for name in view.names)]
    if len(named) == 1:
        return named[0], ""
    if named:
        shown = [view for view in named if view.shown]
        return (shown[0], "") if len(shown) == 1 else (None, VIEW_AMBIGUOUS)
    matches = [
        view
        for view in views
        if wanted in view.title.lower()
        or wanted in view.server.lower()
        or wanted in view.tool.lower()
        or wanted in view.resource_uri.lower()
    ]
    shown = [view for view in matches if view.shown]
    if len(matches) == 1:
        return matches[0], ""
    if len(shown) == 1:
        return shown[0], ""
    return None, VIEW_AMBIGUOUS if matches else VIEW_NONE


def _identity_fields(view: ViewIdentity) -> dict[str, Any]:
    if view.kind == "page":
        return {
            "kind": "page",
            "view_id": view.app_instance_id,
            "title": view.title,
            "view": view.resource_uri,
            "workspace_id": view.workspace_id,
            "renderer": view.renderer,
        }
    if view.kind == "file":
        return {
            "kind": "file",
            "view_id": view.app_instance_id,
            "title": view.title,
            "path": view.resource_uri,
            "workspace_id": view.workspace_id,
            "renderer": view.renderer,
        }
    return {
        "app_instance_id": view.app_instance_id,
        "server": view.server,
        "tool": view.tool,
        "title": view.title,
        "resource_uri": view.resource_uri,
    }


def _refusal(reason: str, text: str, **extra: Any) -> ToolFailure:
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
    )

    trace.event("APPS", "%s %s", reason, " ".join(f"{k}={v}" for k, v in extra.items()))
    row = ToolFailure({"ok": False, "reason": reason, "text": text, **extra})
    declare_structured_content(row)
    return row


def _not_shown_text(view: ViewIdentity) -> str:
    if view.kind == "page":
        return (
            f"The tab {view.describe()} is not on screen, so it cannot be looked at. The person "
            "can show it by bringing it forward beside the conversation."
        )
    if view.kind == "file":
        return (
            f"The file view {view.describe()} is not on screen, so it cannot be looked at. "
            "The person can show it by opening the file from Files in the workbench, or by "
            "bringing its tab forward."
        )
    return (
        f"The view {view.describe()} is not on screen, so it cannot be looked at. The person "
        f"can show it by opening its card in the conversation or its tab; calling {view.tool} "
        "again opens a new view."
    )


def _context_for(
    app: Any, sid: str, view: ViewIdentity, answer: Mapping[str, Any]
) -> tuple[list[str], str]:
    from clio_agent.gact.mcp_app_context import stored_app_context  # noqa: PLC0415

    if view.drawn_here:
        from clio_agent.gact.file_views import file_view_table  # noqa: PLC0415

        found = file_view_table(app).get(sid, view.app_instance_id)
        state = answer.get("state")
        lines = (
            list(state) if isinstance(state, list) and state else list(found.state if found else [])
        )
        digest = hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest() if lines else ""
        return lines, digest

    entry = stored_app_context(app, sid, view.app_instance_id) or {}
    return view_context_lines(entry.get("context")), str(entry.get("sha256") or "")


def _model_text(view: ViewIdentity, context: list[str], snapshot: Mapping[str, Any]) -> str:
    size = f"({snapshot.get('width')}x{snapshot.get('height')} CSS pixels on screen)"
    lines = [
        f"This image is not what the person sees: their window could not draw the text and "
        f"controls of the view {view.describe()} {size} in it, so they are missing here and an "
        "empty picture says nothing of the view."
        if lacks_text(snapshot)
        else f"This image is what the view {view.describe()} shows now, as the person sees it "
        f"{size}."
    ]
    if context:
        lines.append(
            "The view state when the image was taken:"
            if view.drawn_here
            else "What the view last reported:"
        )
        lines.extend(f"  {line}" for line in context)
    else:
        lines.append("The view has reported no context.")
    if view.drawn_here:
        # The file viewer composites its own canvas and HTML (labels, panels) exactly.
        lines.extend(line for line in coverage_lines(snapshot) if "approximately" not in line)
    else:
        lines.extend(coverage_lines(snapshot))
    return "\n".join(lines)


def keep_picture(
    app: Any, sid: str, png: bytes, call_id: str, designation: str = "app_view_look"
) -> dict[str, Any]:
    """Keep the image: a session snapshot the history reads, and an artifact the person
    can open from the transcript."""
    from clio_agent import paths  # noqa: PLC0415
    from clio_agent.gact import viewed_media  # noqa: PLC0415
    from clio_agent.gact.artifacts.minting import (  # noqa: PLC0415
        _session_workspace_id,
        _workspace_root,
        artifact_name_for_path,
        mint_artifact,
    )
    from clio_agent.gact.artifacts.records import ArtifactKind, Mechanism  # noqa: PLC0415
    from clio_agent.gact.artifacts.storage import ingest_artifact_identity  # noqa: PLC0415

    workspace_id = _session_workspace_id(app, sid)
    root = _workspace_root(app, workspace_id)
    if root is None:
        raise LookAnswerInvalid("this session has no resolved workspace")
    folder = (paths.workspace_state_dir(root) / "app-view-looks").resolve()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / f"{call_id}.png"
    target.write_bytes(png)
    # Kept where the history reads it back: the call's own tool workspace (as view_image).
    snapshot, snapshot_hash = viewed_media.snapshot(png, ".png")
    row: dict[str, Any] = {
        "path": str(target),
        "snapshot": snapshot,
        "snapshot_sha256": snapshot_hash,
    }
    ingested = ingest_artifact_identity(app, target, workspace_root=root)
    version = mint_artifact(
        app,
        sid,
        name=artifact_name_for_path(target),
        workspace_id=workspace_id,
        evidence=ingested.evidence,
        kind=ArtifactKind.IMAGE,
        mechanism=Mechanism.HARNESS,
        producer={"designation": designation, "purpose": "verification", "session_id": sid},
        custody=ingested.custody,
        path=str(target),
        ingested=ingested,
        not_ingested_size=ingested.not_ingested_size,
    )
    if version is not None:
        row["artifact_id"] = version.artifact_id
    return row


def _look_route(app: Any, view: ViewIdentity) -> tuple[ViewLooks, Any]:
    """The look table holding ``view`` and how to ask its surface for a snapshot."""
    if view.drawn_here:
        from clio_agent.gact.file_views import (  # noqa: PLC0415
            file_view_looks,
            publish_file_view_look,
        )

        return file_view_looks(app), publish_file_view_look
    return look_table(app), publish_look


def _older_words(app: Any, sid: str, view: ViewIdentity) -> list[str]:
    """That a window still has the view as it was before its plugin changed; empty: none has."""
    from clio_agent.gact.views.openings import older_open  # noqa: PLC0415

    if view.kind == "app":
        return []
    path, tab = (view.resource_uri, "") if view.kind == "file" else ("", view.resource_uri)
    if not older_open(app, view.workspace_id, path=path, tab=(tab, sid)):
        return []
    return [
        "The person's window still shows this view as it was before its plugin changed: what is new "
        "is not on their screen yet. It takes the new version by itself, or, where they have "
        "changes in the view that are not saved, once they save them or let them go."
    ]


def _pictured(
    app: Any,
    sid: str,
    view: ViewIdentity,
    png: bytes,
    pixels: tuple[int, int],
    call_id: str,
    context: tuple[list[str], str],
    model_text: str,
    **facts: Any,
) -> dict[str, Any]:
    """The look as the call's image, kept, with what the view says of itself."""
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        declare_structured_content,
    )
    from clio_agent.gact.model_media import deliver  # noqa: PLC0415
    from clio_agent.gact.view_image_tool import VIEW_IMAGE_DESCRIPTOR_TYPE  # noqa: PLC0415

    saved = keep_picture(app, sid, png, call_id)
    descriptor = {
        "type": VIEW_IMAGE_DESCRIPTOR_TYPE,
        "path": saved["path"],
        "media_type": "image/png",
        "size_bytes": len(png),
        "sha256": hashlib.sha256(png).hexdigest(),
        "snapshot": saved["snapshot"],
        "snapshot_sha256": saved["snapshot_sha256"],
        **({"artifact_id": saved["artifact_id"]} if "artifact_id" in saved else {}),
        "view": _identity_fields(view),
        "pixels": list(pixels),
        "context_lines": context[0],
        "context_sha256": context[1],
        "model_text": model_text,
        **facts,
    }
    delivered = deliver(descriptor, tool="look_at_view")
    declare_structured_content(delivered)
    return delivered


def lacks_text(snapshot: Mapping[str, Any]) -> bool:
    """Whether a surface's picture lacks the page's own text and controls."""
    skipped = snapshot.get("skipped")
    return isinstance(skipped, list) and any(
        isinstance(row, Mapping) and row.get("reason") == HTML_NOT_DRAWN for row in skipped
    )


def _behind(
    app: Any,
    sid: str,
    name: str,
    chosen: ViewIdentity | None,
    file: str,
    *,
    not_drawn: str = "",
) -> dict[str, Any] | None:
    """Look at a page of a plugin in CLIO's own browser; ``None``: none is meant.

    Args:
        app: The app.
        sid: The conversation.
        name: The view as the agent named it.
        chosen: The open view it means, if one is.
        file: The workspace file it means, if one is.
        not_drawn: Why the person's window, which has it on screen, gave no picture of it;
            empty when it is not on screen.
    """
    from clio_agent.gact.views import background_look  # noqa: PLC0415
    from clio_agent.gact.views.trial_run import NotShown  # noqa: PLC0415

    if chosen is not None and chosen.kind == "app":
        return None
    session = app.state.sessions.get(sid)
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    if chosen is not None and chosen.kind == "file":
        file = chosen.resource_uri if chosen.workspace_id == workspace_id else ""
    elif chosen is not None:
        name = chosen.resource_uri
    target = background_look.target_of(app, sid, name, file)
    if target is None:
        return None
    call_id = f"look_{secrets.token_urlsafe(12)}"
    try:
        seen = background_look.look(app, sid, target)
    except NotShown as exc:
        return _refusal(exc.reason, f"{target.title} could not be looked at: {exc}")
    view = _drawn(call_id, target, seen, workspace_id)
    state = list(seen.facts["state"])
    digest = hashlib.sha256("\n".join(state).encode("utf-8")).hexdigest() if state else ""
    _raw, width, height = decode_snapshot_png(base64.b64encode(seen.png).decode("ascii"))
    text = [
        f"This image is what {target.title} looks like in the {view.renderer}, {width}x{height} "
        "pixels. CLIO showed it to itself: "
        + (
            f"the person has it on screen, and their window could not draw it ({not_drawn}). What "
            "they picked, scrolled to or typed in theirs is not in this one."
            if not_drawn
            else "it is not on the person's screen, and nothing they have open changed."
        ),
        *_older_words(app, sid, view),
        *seen.lines(),
    ]
    trace.event("APPS", "background_look view=%s ready=%s", target.view, seen.facts["ready"])
    return _pictured(
        app,
        sid,
        view,
        seen.png,
        (width, height),
        call_id,
        (state, digest),
        "\n".join(text),
        in_background=True,
        **({"not_drawn_on_screen": not_drawn} if not_drawn else {}),
        errors=list(seen.facts["errors"]),
        failed_requests=list(seen.facts["failed_requests"]),
    )


def look_at_view(view: str = "") -> dict[str, Any]:
    """Look at a view of this conversation, without changing anything on the person's screen.

    A view is an app view, a plugin's tab, or a file drawn in the person's browser (a 3D
    model: STEP, STL, 3MF, OBJ, PLY, glTF; or one in a plugin's viewer). Returns an image of
    the view, with the context or view state it reports (its time step, camera,
    section, selection, measurements and the like) and its identity. Use it to see a 3D
    scene, a model, a structure, a plot or any other view before you describe it or act
    on it. ``view`` names the view by its title, file name or path, server, tool or id;
    leave it empty when only one view is open.

    A view on the person's screen is read as they see it. A 3D model, a file a plugin's viewer
    opens and a plugin's tab are seen without being open: name the file by its path, and it is
    shown to you alone. No tab opens or comes forward for a look, so never open something for the
    person in order to look at it. An app view is seen only while the person has it on screen; the
    answer says so when they do not.
    """
    from clio_agent.gact.mcp_app_tools import _cancelled, _session  # noqa: PLC0415
    from clio_agent.gact.views.background_look import (  # noqa: PLC0415
        starts_next_message,
        workspace_file,
    )

    app, sid = _session()
    if app is None or not sid:
        raise RuntimeError("look_at_view can only run inside a session")
    views = _views(app, sid)
    chosen, reason = _choose(views, view)
    file = workspace_file(app, sid, view)
    if file and (chosen is None or chosen.kind == "file"):
        # A file is meant by its path, not by one that contains it.
        chosen = next((it for it in views if it.kind == "file" and it.resource_uri == file), None)
        reason = VIEW_NONE if chosen is None else ""
    if chosen is None or not chosen.shown or not watched(app, sid):
        if (seen := _behind(app, sid, view, chosen, file)) is not None:
            return seen
    if chosen is None:
        if reason == VIEW_NONE and not file and (late := starts_next_message(app, sid, view)):
            return _refusal(
                VIEW_NEXT_MESSAGE,
                f"The person accepted {late} while this turn ran, so it has no tab yet: its tabs "
                "are there from the next message, and nothing is wrong with them. "
                "try_plugin_page shows its page now, with data you give it.",
                plugin=late,
                views=[_identity_fields(item) for item in views],
            )
        listing = "; ".join(item.describe() for item in views)
        text = (
            f"No plugin's viewer opens {file}. Read it with the tool for its kind of file: "
            "view_image, view_pdf, the document tools or a script."
            if file
            else "No app view, file view or plugin tab is open in this conversation."
            if reason == VIEW_NONE and not views
            else f"No open view matches “{view}”. Open views: {listing}."
            if reason == VIEW_NONE
            else f"Several views are open; name one. Open views: {listing}."
        )
        return _refusal(reason, text, views=[_identity_fields(item) for item in views])
    table, publish = _look_route(app, chosen)
    if not chosen.shown or not watched(app, sid):
        return _refusal(VIEW_NOT_SHOWN, _not_shown_text(chosen), view=_identity_fields(chosen))
    look = table.begin(sid, chosen.app_instance_id)
    publish(app, look)
    unwatched = False
    try:
        # No timeout (rule 6): the look ends when the surface answers, the app closes, the
        # turn is cancelled, or the view is no longer held (mcp_app_held.view_held: no
        # window shows the conversation, or no mount's claim on the view is current).
        while not look.done.wait(0.25):
            if _cancelled(app):
                from clio_agent.gact.agents.clio_react import _turn_cancelled  # noqa: PLC0415

                raise _turn_cancelled()
            if not view_held(app, sid, chosen.app_instance_id, table):
                unwatched = True
                break
    finally:
        table.forget(look)
    identity = _identity_fields(chosen)
    if unwatched or look.closed:
        # Described as it is now: the view stopped being on screen while the look waited.
        gone = replace(chosen, shown=False)
        if unwatched:
            table.set_shown(sid, chosen.app_instance_id, "", False)
            # The person went on to something else: a plugin's page is seen without them.
            if (seen := _behind(app, sid, view, gone, file)) is not None:
                return seen
            return _refusal(VIEW_NOT_SHOWN, _not_shown_text(gone), view=identity)
        return _refusal(VIEW_CLOSED, _not_shown_text(gone), view=identity)
    answer = look.answer or {}
    error = answer.get("error")
    if isinstance(error, Mapping) or not answer.get("image"):
        error = error if isinstance(error, Mapping) else {}
        reason = str(error.get("reason") or "snapshot_failed")
        message = str(error.get("message") or "The view did not return a snapshot.")
        seen = _behind(app, sid, view, chosen, file, not_drawn=reason)
        if seen is not None and seen.get("ok") is not False:
            return seen
        return _refusal(
            reason,
            f"The view {chosen.describe()} could not be looked at: {message} ({reason}).",
            view=identity,
        )
    png, width_px, height_px = decode_snapshot_png(str(answer["image"]))
    context, context_sha = _context_for(app, sid, chosen, answer)
    skipped = answer.get("skipped") or []
    if lacks_text(answer):
        seen = _behind(app, sid, view, chosen, file, not_drawn=HTML_NOT_DRAWN)
        if seen is not None and seen.get("ok") is not False:
            return seen
    trace.event(
        "APPS",
        "mcp_app_look app=%s pixels=%sx%s skipped=%d",
        chosen.app_instance_id,
        width_px,
        height_px,
        len(skipped),
    )
    return _pictured(
        app,
        sid,
        chosen,
        png,
        (width_px, height_px),
        look.call_id,
        (context, context_sha),
        "\n".join([_model_text(chosen, context, answer), *_older_words(app, sid, chosen)]),
        coverage={"painted": answer.get("painted") or {}, "skipped": skipped},
    )


def build_look_at_view_tool() -> Any:
    """Build the declared native tool."""
    from clio_agent.gact.agents.tool_instrumentation import native_tool  # noqa: PLC0415
    from clio_agent.gact.mcp_app_look_presentation import present  # noqa: PLC0415

    return native_tool(
        look_at_view,
        name="look_at_view",
        presentation=present,
        domain="surfaces",
        desc=look_at_view.__doc__,
        title="Look at view",
        args={
            "view": {
                "type": "string",
                "description": (
                    "The view's title, file name or path, server, tool or id; empty when "
                    "one view is open. A file of the workspace need not be open."
                ),
            }
        },
        read_only=True,
    )
