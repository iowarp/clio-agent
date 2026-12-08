"""A person's allow of a view's call holds for reopening that view.

A view (an MCP App) is opened by a tool call the person may be asked to allow.
Reopening it, from its card or a tab after a reload or a CLIO restart, replays
that call (:mod:`.mcp_app_calls`). The person allowed the view, so the replay is
not asked about again: their allow is kept on the session, keyed by the view.

A view is what its call names, not where its service is reached today: the
view's server and tool, and its arguments with every served address read as
the service port it stands for (:func:`.mcp_app_served_address.stable_arguments`:
``served:<server>/<site>/<operation>/<port>``). Relay's ``describe`` moves a
served address to a new local port when a forward is rebuilt, over ssh, stcp,
xtcp or a site's own loopback alike; the view is still the same one, so its
allow still holds. A view of other data, or of a service on another site or in
another operation, is a different view, and the replay asks as any call does.

Only a replay is let through this way: a call the agent makes asks as its
permission rules say, and an ``ask`` from a rule or the tool's default always
asks. The allow is kept under the reserved session metadata key
:data:`SESSION_KEY`, which a client cannot set, as a digest per view. Each reuse
is on the permission record (reason :data:`REASON`) and in the trace
(``view_grant_reused``, with ``endpoint_changed`` when the address moved).
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Mapping, Sequence
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from clio_agent.gact import mcp_app_served_address as served_address
from clio_agent.runtime.stream_audit import stream_audit

logger = logging.getLogger(__name__)

SESSION_KEY = "mcp_app_view_grants"
REASON = "view_grant_reused"
#: Views a session keeps an allow for; the oldest is forgotten first.
MAX_GRANTS = 256

_LOCK = threading.RLock()


@dataclass(frozen=True)
class _Allowed:
    """A call the gate just let through, for the view its result opens."""

    tool_name: str
    permission_id: str
    #: ``person`` for a person's answer, ``view_grant`` for a reused one.
    by: str


_ALLOWED: ContextVar[_Allowed | None] = ContextVar("mcp_app_view_allowed", default=None)


@dataclass(frozen=True)
class ViewIdentity:
    """One view, whichever address its service is reached on."""

    digest: str
    sites: tuple[str, ...]
    operations: tuple[str, ...]
    endpoints: tuple[str, ...]


def identity(app: Any, name: str, arguments: Mapping[str, Any]) -> ViewIdentity:
    """The view a call of tool ``name`` with ``arguments`` opens."""

    from clio_agent.tools.task_call_context import server_arguments  # noqa: PLC0415

    stable, entries = served_address.stable_arguments(app, server_arguments(arguments))
    encoded = json.dumps({"tool": name, "arguments": stable}, sort_keys=True, default=str)
    return ViewIdentity(
        digest=hashlib.sha256(encoded.encode("utf-8")).hexdigest(),
        sites=tuple(sorted({entry["site"] for entry in entries if entry["site"]})),
        operations=tuple(sorted({entry["operation"] for entry in entries})),
        endpoints=tuple(sorted({entry["token"] for entry in entries})),
    )


# ---- what the gate decided --------------------------------------------------


def clear() -> None:
    """Forget the last call's allow: every gated call decides its own."""

    _ALLOWED.set(None)


def person_allowed(name: str, row: Mapping[str, Any]) -> None:
    """Note that the person allowed this call (row ``row``), for the view it opens."""

    _ALLOWED.set(_Allowed(name, str(row.get("id") or ""), "person"))


def _take(name: str) -> _Allowed | None:
    allowed = _ALLOWED.get()
    if allowed is None:
        return None
    _ALLOWED.set(None)
    return allowed if allowed.tool_name == name else None


# ---- the session's grants ---------------------------------------------------


def _grants(app: Any, sid: str) -> dict[str, dict[str, Any]]:
    session = app.state.sessions.get(sid)
    found = (getattr(session, "metadata", None) or {}).get(SESSION_KEY) if session else None
    if not isinstance(found, Mapping):
        return {}
    return {str(key): dict(value) for key, value in found.items() if isinstance(value, Mapping)}


def record(app: Any, sid: str, name: str, calls: Sequence[Mapping[str, Any]]) -> None:
    """Keep the allow the gate gave ``name`` for each view call in ``calls``.

    ``calls`` are the arguments a reopen of the admitted view may replay: its
    opening call and, when the server declares one, its reopen call. Nothing is
    kept unless the person allowed this very call, or it was a reopen let
    through by their allow.
    """

    allowed = _take(name)
    if allowed is None or not sid:
        return
    views = {}
    for arguments in calls:
        view = identity(app, name, arguments)
        views[view.digest] = view
    now = datetime.now(timezone.utc).isoformat()
    with _LOCK:
        grants = _grants(app, sid)
        for digest, view in views.items():
            grants.pop(digest, None)
            grants[digest] = {
                "tool": name,
                "sites": list(view.sites),
                "operations": list(view.operations),
                "endpoints": list(view.endpoints),
                "permission_id": allowed.permission_id,
                "granted_by": allowed.by,
                "granted_at": now,
            }
        while len(grants) > MAX_GRANTS:
            grants.pop(next(iter(grants)))
        app.state.sessions.update(sid, metadata_patch={SESSION_KEY: grants})
    logger.info(
        "view_grant_recorded session=%s tool=%s by=%s views=%d sites=%s operations=%s",
        sid,
        name,
        allowed.by,
        len(views),
        sorted({site for view in views.values() for site in view.sites}),
        sorted({op for view in views.values() for op in view.operations}),
    )


def reuse(app: Any, sid: str, name: str, arguments: Mapping[str, Any]) -> dict[str, Any] | None:
    """The person's allow of the view this replay reopens, or ``None``.

    On a match the reuse is traced and the view the replay admits keeps the allow.
    """

    if not sid:
        return None
    view = identity(app, name, arguments)
    grant = _grants(app, sid).get(view.digest)
    if grant is None or grant.get("tool") != name:
        return None
    endpoints = list(view.endpoints)
    changed = endpoints != list(grant.get("endpoints") or [])
    fields = {
        "session_id": sid,
        "tool": name,
        "sites": list(view.sites),
        "operations": list(view.operations),
        "endpoints": endpoints,
        "granted_endpoints": list(grant.get("endpoints") or []),
        "endpoint_changed": changed,
        "permission_id": str(grant.get("permission_id") or ""),
    }
    stream_audit(REASON, **fields)
    logger.info(
        "%s session=%s tool=%s sites=%s operations=%s endpoint_changed=%s %s -> %s",
        REASON,
        sid,
        name,
        fields["sites"],
        fields["operations"],
        changed,
        fields["granted_endpoints"],
        endpoints,
    )
    _ALLOWED.set(_Allowed(name, str(fields["permission_id"]), "view_grant"))
    return fields
