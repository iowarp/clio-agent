"""Whether a surface holds a view now: the one answer looks and view tools both wait on.

A look (:mod:`clio_agent.gact.mcp_app_look`) and a view tool's call
(:mod:`clio_agent.gact.mcp_app_tools`) wait, with no timeout (rule 6), for the surface
that holds the view to answer. A surface that can no longer answer must end that wait,
so both ask :func:`view_held` while they wait:

* a window shows the conversation (it is subscribed to the session's events, where the
  look and the call are published);
* a mount of the view claims it (``PUT .../shown``), and the claim is current: a mounted
  view renews it, an unloading frame lets it go, and a window that went away without
  unloading stops renewing, so its claim lapses after ``HOLDER_LEASE_SECONDS``.

An app view is held only while its app is open in the registry: a close, an expiry or a
stopped server (:mod:`clio_agent.gact.mcp_app_fleet`) ends it. A view whose surface has
not claimed it yet (its tool list can arrive first) is held while it offers its tools;
an unloading frame's empty list ends that. A view opened again that has not listed its
tools yet can still list them while a window shows the conversation
(:func:`app_view_mountable`).
"""

from __future__ import annotations

from typing import Any

__all__ = ["app_open", "app_view_held", "app_view_mountable", "view_held", "watched"]


def watched(app: Any, sid: str) -> bool:
    """Whether a window shows this conversation now (one is subscribed to its events)."""
    bus = getattr(app.state, "bus", None)
    count = getattr(bus, "subscriber_count", None)
    return bool(count(sid)) if callable(count) else True


def view_held(app: Any, sid: str, app_id: str, looks: Any = None) -> bool:
    """Whether a mount's claim on the view is current and a window shows the conversation.

    ``looks`` is the table holding the view's claims (an app view's by default; a file
    view's is its own).
    """
    if looks is None:
        from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415

        looks = look_table(app)
    return bool(looks.shown(sid, app_id)) and watched(app, sid)


def app_open(app: Any, sid: str, app_id: str) -> bool:
    """Whether the app instance is open in the session (not closed, expired or stopped)."""
    from clio_agent.gact.mcp_apps import _registry  # noqa: PLC0415

    return any(r.app_instance_id == app_id for r in _registry(app).records_for_session(sid))


def app_view_held(app: Any, sid: str, app_id: str) -> bool:
    """:func:`view_held` for an app view: its app is open, and a surface holds it."""
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415
    from clio_agent.gact.mcp_app_tools import app_tool_table  # noqa: PLC0415

    if not app_open(app, sid, app_id):
        return False
    looks = look_table(app)
    if looks.claimed(sid, app_id):
        return view_held(app, sid, app_id, looks)
    return app_tool_table(app).holds(sid, app_id)


def app_view_mountable(app: Any, sid: str, app_id: str) -> bool:
    """Whether an app view that has not listed its tools yet can still list them.

    A view opened again lists its tools once a window mounts its frame: its app is open,
    a window shows the conversation, and no mount that claimed the view has let it go.
    """
    from clio_agent.gact.mcp_app_look import look_table  # noqa: PLC0415

    if not app_open(app, sid, app_id):
        return False
    looks = look_table(app)
    if looks.claimed(sid, app_id):
        return view_held(app, sid, app_id, looks)
    return watched(app, sid)
