"""A conversation's own connector values: read, write, apply (CV-D1 to CV-D5).

Values the agent sets with ``set_connector_value`` and values the person types in a
setup card inside a conversation belong to that conversation (the overlay,
:mod:`clio_agent.connectors.overlay`), kept in the session metadata of the
conversation tree's root (:func:`tree_root`). A parent and all its subagents are one
conversation: they read and write the same values, so they launch each connector the
same way and share one server of it, and through it one desktop app (one KiCad
server, one pcbnew). The person's defaults in ``connectors.yaml`` stay what
Extensions edits; a card's "Save as default" also writes them there. Secrets and
sign-ins are never per conversation.

Applying a conversation's values never touches another conversation's server:

* the conversation's server set is resolved again with the new overlay, so its
  connector declarations, and the fleet key, carry the new values
  (``plugins.servers``, ``tools.fleet_key``); the next resolve for this conversation
  gets its own fleet, built lazily, and every other conversation keeps its own;
* :func:`move_session_fleet` builds that fleet now, lists the connector's tools
  there (its state), and moves the connector's namespace of every running turn of
  the tree to it (``LiveToolRefresher.move``), so each agent's next step calls the
  server with the new values.

The shared server starts on its first use in the tree; while a turn of the tree runs,
its fleet is leased, and once the last one ends it is reaped on the normal idle path.

Moving to the new server never cuts a call off: new calls go to the new server, and
the old one keeps answering the calls already running on it and retires once the last
of them ends (``namespace_instances.claim``, typed ``mcp_namespace_instance_retained``).
"""

from __future__ import annotations

import asyncio
import dataclasses
import threading
from collections.abc import Collection, Mapping
from typing import Any

from mcp.shared.exceptions import MCPError

from clio_agent.connectors import overlay, state
from clio_agent.connectors.entries import Entry
from clio_agent.errors import ClioError
from clio_agent.runtime import trace

#: Typed reason: the session's fleet variant could not be resolved (plain fleet used).
VARIANT_UNRESOLVED = "connector_values_variant_unresolved"

_LOCK = threading.Lock()


def _session(app: Any, sid: str) -> Any:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    return sessions.get(sid) if sessions is not None and sid else None


def tree_root(app: Any, sid: str) -> str:
    """The root session of ``sid``'s conversation tree (``sid`` itself for a root)."""

    seen: set[str] = set()
    current = sid
    while current and current not in seen:
        seen.add(current)
        parent = str(getattr(_session(app, current), "parent_session_id", "") or "")
        if not parent or _session(app, parent) is None:
            return current
        current = parent
    return sid


def session_overlay(app: Any, sid: str) -> overlay.Overlay:
    """The conversation tree's checked connector values (``{}`` when it has none)."""

    root = tree_root(app, sid)
    session = _session(app, root)
    metadata = getattr(session, "metadata", None) or {}
    raw = metadata.get(overlay.KEY) if isinstance(metadata, Mapping) else None
    if not raw:
        return {}
    return overlay.validated(raw, state.all_entries(), where=root)


def session_fleet_variant(app: Any, sid: str, root: str) -> str:
    """The variant of the fleet serving ``sid`` at ``root`` ("" for the plain one).

    Its connector values, and its own fleet when its plugin keeps a person's server
    name there (:func:`clio_agent.tools.fleet_own_set.fleet_variant`).
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_server_set,
    )
    from clio_agent.tools.fleet_own_set import fleet_variant  # noqa: PLC0415

    try:
        return fleet_variant(session_server_set(app, sid), root)
    except SessionAgentUnavailable as exc:
        # An agent that does not resolve mounts no plugin servers (its turn fails typed on
        # its own path), so no fleet carries this conversation's values: the plain one.
        trace.event("TOOLS", "%s session=%s (%s)", VARIANT_UNRESOLVED, sid, type(exc).__name__)
        return ""


def session_choice(app: Any, sid: str, found: Entry) -> state.Choice:
    """The person's choice for ``found`` with this conversation's values over it.

    A connector whose inputs a script brought to this conversation is on here
    (:mod:`clio_agent.gact.session_inputs`).
    """

    choice = state.choice(found.id)
    if not sid:
        return choice
    from clio_agent.gact.session_inputs import choice_with, given_secrets  # noqa: PLC0415

    own = session_overlay(app, sid).get(found.id) or {}
    given = given_secrets(app, sid)
    if found.id in given:  # a script brings its inputs: it is on here
        return choice_with(choice, own, given[found.id])
    return dataclasses.replace(choice, values={**choice.values, **own}) if own else choice


def choice_in_effect(found: Entry) -> state.Choice:
    """The choice for ``found`` as the running call's conversation sees it.

    The conversation's values over the person's (:func:`session_choice`) when a
    conversation's tool call is running in this context; the person's choice otherwise
    (a listing made outside any conversation).
    """

    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    sid = str(context.active_tool_session_id() or context.active_session_id() or "")
    if app is None or not sid:
        return state.choice(found.id)
    return session_choice(app, sid, found)


def write_overlay(
    app: Any, sid: str, connector_id: str, changes: Mapping[str, str | None]
) -> dict[str, str]:
    """Apply ``changes`` (checked values; ``None`` clears) to the conversation's overlay."""

    sessions: Any = getattr(getattr(app, "state", None), "sessions", None)
    root = tree_root(app, sid)
    with _LOCK:
        current = session_overlay(app, root)
        mine = overlay.merged(current.get(connector_id, {}), changes)
        if mine:
            current[connector_id] = mine
        else:
            current.pop(connector_id, None)
        sessions.update(root, metadata_patch={overlay.KEY: current})
    trace.event(
        "TOOLS",
        "connector_values_conversation session=%s root=%s connector=%s keys=%s",
        sid,
        root,
        connector_id,
        ",".join(sorted(changes)) or "-",
    )
    return mine


def session_row(app: Any, sid: str, found: Entry) -> dict[str, Any]:
    """The connector's wire row as this conversation sees it (CV-D5).

    ``needs[].value`` is the value in use here; ``needs[].default_value`` the person's
    default; ``needs[].conversation`` whether this conversation set its own.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    own = session_overlay(app, sid).get(found.id, {})
    defaults = state.choice(found.id)
    row = service.row(app, found, session_choice(app, sid, found))
    for need in row["needs"]:
        if need["kind"] in overlay.OVERLAY_KINDS:
            need["default_value"] = defaults.values.get(need["key"])
            need["conversation"] = need["key"] in own
    row["session_id"] = sid
    return row


# ----------------------------------------------------------------- applying


def move_session_fleet(app: Any, sid: str, found: Entry, *, move_turn: bool) -> dict[str, Any]:
    """Build ``sid``'s fleet for its current values and list the connector there.

    Returns ``{status, tool_count, reason}`` (``status`` ``ready``, ``unreachable`` or
    ``not_mounted`` when this conversation's agent does not mount the connector).
    With ``move_turn``, the running turn of this conversation (the caller's context)
    takes the connector's tools from the new fleet from its next step.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _gact_app_context,
        _tool_session_context,
    )
    from clio_agent.tools.mcp_discovery import ensure_namespace  # noqa: PLC0415

    agent = getattr(app.state, "agent", None)
    resolve = getattr(agent, "_active_tool_executor", None)
    if not callable(resolve):
        return {"status": "not_mounted", "tool_count": None, "reason": None}
    with _gact_app_context(app), _tool_session_context(sid, lease_fleet=False):
        executor = resolve()
    spec = (getattr(executor, "_clio_namespace_specs", None) or {}).get(found.id)
    if spec is None:
        trace.event("TOOLS", "connector_values_not_mounted session=%s connector=%s", sid, found.id)
        return {"status": "not_mounted", "tool_count": None, "reason": None}
    try:
        tools = ensure_namespace(found.id, spec)
    except Exception as exc:  # noqa: BLE001 - forwards: the unreachable state's reason
        declared = {"command": spec.command, "url": spec.url}
        reason = service.unreachable_reason(found, declared, f"{type(exc).__name__}: {exc}")
        trace.event("TOOLS", "connector_unreachable connector=%s session=%s", found.id, sid)
        return {"status": "unreachable", "tool_count": None, "reason": reason}
    merge = getattr(executor, "merge_namespace_tools", None)
    if callable(merge):
        merge(found.id, tools)
    if move_turn:
        move_running_turn(found.id, executor)
    move_tree_turns(app, sid, found.id, resolve)
    return {"status": "ready", "tool_count": len(tools), "reason": None}


def move_tree_turns(app: Any, sid: str, namespace: str, resolve: Any) -> int:
    """Move ``namespace`` of the tree's other running turns to their fleet for the new
    values, so none keeps calling (and so restarting) the server they replaced."""

    from clio_agent.gact.agents.clio_react import running_loops  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _gact_app_context,
        _tool_session_context,
    )
    from clio_agent.tools.mcp_discovery import ensure_namespace  # noqa: PLC0415

    root = tree_root(app, sid)
    moved = 0
    for loop in running_loops():
        other = str(getattr(loop, "session", "") or "")
        if not other or other == sid or tree_root(app, other) != root:
            continue
        try:
            with _gact_app_context(app), _tool_session_context(other, lease_fleet=False):
                executor = resolve()
            spec = (getattr(executor, "_clio_namespace_specs", None) or {}).get(namespace)
            if spec is None:
                continue
            merge = getattr(executor, "merge_namespace_tools", None)
            if callable(merge):
                merge(namespace, ensure_namespace(namespace, spec))
        except (ClioError, MCPError, OSError, RuntimeError, ValueError) as exc:  # keeps its tools
            trace.event(
                "TOOLS",
                "connector_values_tree_move_failed session=%s namespace=%s error=%r",
                other,
                namespace,
                exc,
            )
            continue
        if _move_loop(loop, namespace, executor):
            moved += 1
    if moved:
        trace.event(
            "TOOLS",
            "connector_values_tree_moved root=%s namespace=%s turns=%d",
            root,
            namespace,
            moved,
        )
    return moved


def move_running_turn(namespace: str, executor: Any) -> bool:
    """Have the turn running in this context take ``namespace`` from ``executor``."""

    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415

    if not _move_loop(active_loop(), namespace, executor):
        trace.event("TOOLS", "connector_values_no_turn namespace=%s", namespace)
        return False
    return True


def _move_loop(loop: Any, namespace: str, executor: Any) -> bool:
    from clio_agent.gact.agents.live_tool_refresh import LiveToolRefresher  # noqa: PLC0415

    program = getattr(loop, "agent", None)
    refresher = getattr(program, "_clio_tool_refresh", None)
    if refresher is None or not hasattr(refresher, "inner"):
        return False
    if refresher.inner is None:
        refresher.inner = LiveToolRefresher(executor, set())
    refresher.inner.move(namespace, executor)
    return True


def default_keys(metadata: Mapping[str, Any] | None, plain: Mapping[str, Any]) -> dict:
    """The values a card's ``metadata.save_as_default`` keys make the person's defaults."""

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    keys = (metadata or {}).get("save_as_default") or []
    if not isinstance(keys, list) or not all(isinstance(key, str) for key in keys):
        raise service.ConnectorError(
            "connector_default_invalid", "save_as_default must be a list of need keys"
        )
    unknown = sorted(set(keys) - set(plain))
    if unknown:
        raise service.ConnectorError(
            "connector_default_unknown", f"Save as default names no value given: {unknown}"
        )
    return {key: plain[key] for key in keys}


def session_fleet(app: Any, sid: str) -> Any:
    """The fleet ``sid`` resolves to now (built lazily; nothing is started)."""

    from clio_agent.gact.runtime.globals import (  # noqa: PLC0415
        _gact_app_context,
        _tool_session_context,
    )

    resolve = getattr(getattr(app.state, "agent", None), "_active_tool_executor", None)
    if not callable(resolve):
        return None
    with _gact_app_context(app), _tool_session_context(sid, lease_fleet=False):
        return resolve()


async def set_session_values(
    app: Any,
    sid: str,
    connector_id: str,
    values: Mapping[str, Any],
    *,
    by_agent: bool,
    save_as_default: Collection[str] = (),
    move_turn: bool = False,
) -> dict[str, Any]:
    """Set needs for this conversation, or, for keys in ``save_as_default``, as defaults.

    A value saved as default is the person's for every conversation that has not set
    its own, this one included (its own value for that key is cleared). A secret goes
    to the credential store for every conversation (CN8). Returns the conversation's
    row, with ``state`` from the conversation's own fleet and ``moved``: whether this
    conversation's values changed, so it is served by another fleet from now on.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    found = service.entry(connector_id)
    plain, secret = service.check_values(found, values, by_agent=by_agent)
    unknown = sorted(set(save_as_default) - set(plain))
    if unknown:
        raise service.ConnectorError(
            "connector_default_unknown", f"Save as default names no value given: {unknown}"
        )
    before = session_overlay(app, sid).get(found.id, {})
    own: dict[str, str | None] = {
        key: (None if key in save_as_default else value) for key, value in plain.items()
    }
    if secret:
        await asyncio.to_thread(service.secrets.save, found.id, secret)
    after = before
    if own:
        after = await asyncio.to_thread(write_overlay, app, sid, found.id, own)
    defaults = {key: plain[key] for key in save_as_default}
    if defaults:
        await asyncio.to_thread(state.update, found.id, values=defaults)
    if secret or defaults:
        await service.apply(app, found)  # every fleet that follows the defaults
    moved = after != before
    status: dict[str, Any] = {"status": "ready", "tool_count": None, "reason": None}
    if moved and session_choice(app, sid, found).enabled:
        status = await asyncio.to_thread(move_session_fleet, app, sid, found, move_turn=move_turn)
    row = await asyncio.to_thread(session_row, app, sid, found)
    if row["state"]["status"] == "ready" and status["status"] == "unreachable":
        row["state"] = {"status": "unreachable", "needs": [], "reason": status["reason"]}
    if status["status"] == "ready" and status["tool_count"] is not None:
        row["tool_count"] = status["tool_count"]
    row["moved"] = moved
    service.publish_changed(app, found.id, [sid])
    return row
