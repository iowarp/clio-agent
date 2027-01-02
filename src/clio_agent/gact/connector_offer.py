"""Connector discovery: the agent offers to add a connector to this conversation.

A request can need a connector this conversation does not have ("show me this VTK file
in 3D" while the 3D viewer's connector is off, or on but not added here). The agent
learns which connectors it could offer from the ``session_facts_plugins`` piece of the
session facts (:func:`clio_agent.gact.plugin_offer.offerable_facts`): every connector
whose plugin this conversation does not have, on or off, beside the plugins it could
take. It offers one with the native tool ``offer_plugin(plugin, reason)``
(:mod:`clio_agent.gact.plugin_offer`), whose connector case is this module
(:func:`offer_connector`). CLIO never adds a connector by itself.

The offer is the in-conversation setup card (CN5, one way to ask): a pending
interaction of kind ``connector_setup`` with ``intent: enable`` with the connector's
logo, description, the agent's reason, whether the connector is on, and its needs
(sign-in rows excepted: the first call asks for those through the same card). The
call waits on its tool thread with no timeout (plan rule 6); stopping the turn ends it.

* **Add** (``submit``): the values typed are saved, the connector is turned on if it
  was off (installed and readied: CLIO connects and lists its tools), and its plugin
  joins *this* conversation's delta (:func:`.connector_follow.add_to_conversation`,
  the plugin-change ``note`` mode). The connector's namespace is then mounted in the
  running turn's fleet (:func:`clio_agent.gact.connector_rebind.join_namespace`) and
  the turn's tool refresh takes it, so its tools are callable from the agent's next
  step in the same turn. No other conversation changes (CN10 *Amended*).
* **Not now** (``decline``): the typed refusal ``connector_offer_declined`` naming the
  connector (``refusal``, not ``error``: the offer was answered, the tool did not
  fail; its row reads declined). Nothing changes and nothing is retried.

The row reads "Offer <connector>"; expansion shows the agent's reason, what the
person chose and the tools that joined, or the typed refusal.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any

from clio_agent.connectors import desktop_availability
from clio_agent.runtime import trace

#: The tool that makes the offer: ``offer_plugin``, whose connector case is this module.
TOOL_NAME = "offer_plugin"
#: Typed refusal: the person answered "Not now".
OFFER_DECLINED = "connector_offer_declined"
#: Typed outcome: the turn was stopped while the card waited.
OFFER_CANCELLED = "connector_offer_cancelled"
#: Serializes joins into the running turn's tool refresher (parallel offers).
_JOIN_LOCK = threading.Lock()


# ------------------------------------------------------------- what is offerable


#: What resolving the workspace fleet raises when it cannot be built now: a server set
#: that does not resolve (``ValueError``), a typed mount or preparation failure
#: (``RuntimeError``: ``PrepareError``, the launcher-cache lock; ``TimeoutError``:
#: ``NoProgressTimeout``) or the workspace folder (``OSError``). The join is best-effort:
#: the tools arrive with the next message, and the result says why (``join_reason``).
#: Anything else is a fault and raises.
FLEET_RESOLVE_ERRORS: tuple[type[Exception], ...] = (OSError, RuntimeError, ValueError)


def _session(app: Any, session_id: str) -> Any:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    return sessions.get(session_id) if sessions is not None and session_id else None


def session_agent(
    app: Any, session_id: str, resolution: Any = None
) -> tuple[tuple[str, ...], str, str]:
    """``(refs, ref, name)`` of the session's agent, as the card names it.

    ``resolution`` is the agent's, for a caller that has it. One that pins it must pass it:
    reading it here brings the conversation up to date first, which pins it again.
    """

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        AGENT_REF_KEY,
        SessionAgentUnavailable,
        session_resolution,
    )

    session = _session(app, session_id)
    ref = str(((getattr(session, "metadata", None) or {}).get(AGENT_REF_KEY)) or "")
    try:
        if resolution is None and session is not None:
            resolution = session_resolution(app, session_id)
        agent = resolution.agent if resolution is not None else {}
    except (SessionAgentUnavailable, RuntimeError) as exc:
        trace.event("TOOLS", "connector_offer_agent_unresolved session=%s (%s)", session_id, exc)
        agent = {}
    refs = tuple(
        dict.fromkeys(
            r for r in (ref, str(agent.get("ref") or ""), str(agent.get("extends") or "")) if r
        )
    )
    return refs, ref or str(agent.get("ref") or ""), str(agent.get("name") or ref)


def conversation_connectors(app: Any, session_id: str) -> dict[str, list[str]] | None:
    """The connectors this conversation has, with their plugin ids; None when its agent
    cannot be resolved (typed in the trace)."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    if _session(app, session_id) is None:
        trace.event("TOOLS", "connector_offer_no_session session=%s", session_id)
        return None
    try:
        resolution = session_resolution(app, session_id)
    except (SessionAgentUnavailable, RuntimeError) as exc:
        trace.event("TOOLS", "connector_offer_agent_unresolved session=%s (%s)", session_id, exc)
        return None
    return followed_by(resolution.plugins)


def followed_by(plugins: Any) -> dict[str, list[str]]:
    """The connectors a resolution's plugin rows follow, with those plugins' ids."""

    out: dict[str, list[str]] = {}
    for row in plugins:
        if row.get("follows"):
            out.setdefault(str(row["follows"]), []).append(str(row["id"]))
    return out


def offerable(app: Any, session_id: str) -> list[Any]:
    """The connectors whose plugin this conversation does not have, on or off, by name."""

    here = conversation_connectors(app, session_id)
    if here is None:
        return []
    return offerable_beside(here)


def offerable_beside(here: Mapping[str, Any]) -> list[Any]:
    """The connectors offerable beside ``here`` (connector id -> its plugins present)."""

    from clio_agent.connectors import state  # noqa: PLC0415

    on = {cid for cid, choice in state.choices().items() if choice.enabled}
    # A plugin of the agent that declares a connector's clio-kit server keeps its skills
    # while the connector is off, but not the server (LZ-D8): still offerable to enable.
    return sorted(
        (found for cid, found in state.all_entries().items() if cid not in here or cid not in on),
        key=lambda found: found.name.casefold(),
    )


def _brief(found: Any) -> dict[str, Any]:
    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact.connector_offer_values import settable  # noqa: PLC0415

    return {
        "id": found.id,
        "name": found.name,
        "description": found.description,
        "enabled": state.choice(found.id).enabled,
        "requires": found.requires or None,
        **({"settable": can} if (can := settable(found)) else {}),
    }


def _match(entries: Mapping[str, Any], connector: str) -> Any:
    wanted = connector.strip().casefold()
    for found in entries.values():
        if wanted in {found.id.casefold(), found.name.casefold()}:
            return found
    return None


# ------------------------------------------------------------------ the card


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _card_row(
    app: Any, session_id: str, found: Any, reason: str, offered: Mapping[str, str] | None = None
) -> dict[str, Any]:
    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_offer_values import with_offered  # noqa: PLC0415
    from clio_agent.tools.tool_observation import peek_call_identity  # noqa: PLC0415

    _refs, ref, name = session_agent(app, session_id)
    choice = state.choice(found.id)
    return {
        "id": uuid.uuid4().hex[:12],
        "intent": "enable",
        "session_id": session_id,
        "connector_id": found.id,
        "connector_name": found.name,
        "description": found.description,
        "reason": reason.strip(),
        "agent_ref": ref,
        "agent_name": name,
        # On already: the card only adds it to this conversation.
        "connector_enabled": choice.enabled,
        "tool_name": TOOL_NAME,
        "invocation_id": peek_call_identity(),
        # Every need but a sign-in, which only exists once its connection does: the
        # first call of an enabled connector asks for it through the same card (CN5).
        "missing": with_offered(
            [
                service.need_row(found, choice, need)
                for need in found.needs
                if need.kind != "sign-in"
            ],
            offered or {},
        ),
        # What the agent offered, kept here: the card sends back only what the person
        # changed, so Add applies these under that (HS3).
        "offered_values": dict(offered or {}),
        "asks_sign_in": any(need.kind == "sign-in" for need in found.needs),
        "status": "pending",
        "created_at": _now(),
    }


async def answer(
    app: Any,
    row: dict[str, Any],
    action: str,
    values: Mapping[str, Any],
    metadata: Mapping[str, Any],
) -> None:
    """Answer an offer card: ``submit`` adds the connector to this conversation (turning
    it on first when it is off), ``decline`` refuses. ``metadata.save_as_default`` names
    the values that become the person's defaults; the others are this conversation's."""

    from clio_agent.connectors import secrets, state  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_follow import (  # noqa: PLC0415
        ConnectorAddError,
        add_to_conversation,
    )
    from clio_agent.gact.connector_setup import SetupResponseError  # noqa: PLC0415

    if action == "decline":
        row.update(status="declined", updated_at=_now())
        return
    if action != "submit":
        raise SetupResponseError(422, "validation_error", "action must be submit or decline")
    from clio_agent.gact import connector_offer_values as offer_values  # noqa: PLC0415

    sent = dict(values or {})
    # The person's changes over the agent's offered values (HS3); an empty one clears.
    values = offer_values.applied(row.get("offered_values") or {}, sent)
    try:
        found = service.entry(row["connector_id"])
        plain, secret = service.check_values(found, values or {}, by_agent=False)
    except service.ConnectorError as exc:
        raise SetupResponseError(exc.status, exc.code, str(exc)) from None
    if row.get("offered_values"):
        row["values_outcome"] = offer_values.outcome(row["offered_values"], sent)
    from clio_agent.gact.connector_values import (  # noqa: PLC0415
        default_keys,
        session_choice,
        write_overlay,
    )

    try:
        defaults = default_keys(metadata, plain)  # CV-D5: the rest is this conversation's
    except service.ConnectorError as exc:
        raise SetupResponseError(exc.status, exc.code, str(exc)) from None
    sid = str(row["session_id"])
    # What the person actually gave: a card can ask for more than they fill in.
    row["given"] = sorted(key for key, value in (values or {}).items() if value not in (None, ""))
    if row.get("intent") == "values":
        # The connector is already on here: its values reach this conversation the way the
        # setup card's do, by moving the conversation to a fleet that has them.
        from clio_agent.gact.connector_outside import ask_in_conversation  # noqa: PLC0415
        from clio_agent.gact.connector_values import set_session_values  # noqa: PLC0415

        # Its server restarts with these values: where it runs is asked first, once.
        await asyncio.to_thread(ask_in_conversation, app, sid, found.id, "turn_on")
        try:
            await set_session_values(
                app, sid, found.id, values or {}, by_agent=False, save_as_default=list(defaults)
            )
        except service.ConnectorError as exc:
            raise SetupResponseError(exc.status, exc.code, str(exc)) from None
        row.update(status="submitted", enabled_now=False, plugins=[], updated_at=_now())
        trace.event(
            "TOOLS",
            "connector_values_given connector=%s keys=%s",
            found.id,
            ",".join(row["given"]),
        )
        return
    if secret:
        await asyncio.to_thread(secrets.save, found.id, secret)
    if defaults:
        await asyncio.to_thread(state.update, found.id, values=defaults)
    own = {key: value for key, value in plain.items() if key not in defaults}
    if own:
        await asyncio.to_thread(write_overlay, app, sid, found.id, own)
    absent = [
        need
        for need in await asyncio.to_thread(service.missing, found, session_choice(app, sid, found))
        if need.kind != "sign-in"
    ]
    if absent:
        raise SetupResponseError(
            422,
            "connector_setup_incomplete",
            f"{found.name} still needs: {', '.join(need.label for need in absent)}",
            missing=[need.key for need in absent],
        )
    enabled_now = not state.choice(found.id).enabled
    from clio_agent.gact.connector_outside import ask_in_conversation  # noqa: PLC0415

    # Before its server first starts for this: where it runs, asked once (nothing is
    # asked for a connector that declares nothing, has a decision, or has nobody to ask).
    await asyncio.to_thread(ask_in_conversation, app, sid, found.id, "turn_on")
    try:
        if enabled_now:
            await service.enable(app, found.id)
        elif defaults or secret:  # a conversation's own values reach only its fleet (CV-D5)
            await service.apply(app, found)
    except service.ConnectorError as exc:
        raise SetupResponseError(exc.status, exc.code, str(exc)) from None
    try:
        plugins = await asyncio.to_thread(
            add_to_conversation, app, str(row["session_id"]), found.id
        )
    except ConnectorAddError as exc:
        raise SetupResponseError(422, exc.reason, str(exc)) from None
    row.update(status="submitted", enabled_now=enabled_now, plugins=plugins, updated_at=_now())
    trace.event(
        "TOOLS",
        "connector_offer_accepted connector=%s enabled_now=%s plugins=%s",
        found.id,
        enabled_now,
        ",".join(plugins),
    )


# ------------------------------------------------------- joining the running turn


def join_running_turn(
    app: Any, connector_id: str, *, plugin_server: bool = False
) -> tuple[list[str], str]:
    """Give the running turn the connector's tools; ``(tool names, typed reason)``.

    The tools are callable from the agent's next step: the namespace is mounted in the
    turn's fleet and the turn's per-step tool refresh takes it whole. Where they are is
    the prompt build's rule (:func:`.agents.deferred_tools.place_server`): listed, or
    behind ``search_tools`` when the server declares ``defer`` or its schemas are too
    large to list. With ``plugin_server`` the namespace is an MCP server a plain plugin
    added to this conversation declares (:mod:`.plugin_offer`): it has no saved
    connection, and joins with the spec the conversation's server set declares.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415
    from clio_agent.gact.agents.live_tool_refresh import LiveToolRefresher  # noqa: PLC0415
    from clio_agent.gact.connector_rebind import (  # noqa: PLC0415
        ConnectorJoinError,
        conversation_spec,
        fleet_root_of,
        join_namespace,
    )

    program = getattr(active_loop(), "agent", None)
    refresher = getattr(program, "_clio_tool_refresh", None)
    if program is None or refresher is None or not hasattr(refresher, "inner"):
        return [], "connector_join_no_turn"
    inner = refresher.inner
    executor = getattr(inner, "executor", None)
    agent = getattr(app.state, "agent", None)
    if executor is None:
        from clio_agent.gact.agents.builders import (  # noqa: PLC0415
            _active_base_agent_tool_executor,
        )

        try:
            executor = _active_base_agent_tool_executor(agent)
        except FLEET_RESOLVE_ERRORS as exc:
            trace.event("TOOLS", "connector_join_fleet_unavailable (%s)", type(exc).__name__)
            return [], "connector_join_fleet_unavailable"
    saved = {} if plugin_server else service.saved_connection(connector_id)
    if saved is None:
        return [], "connector_join_no_connection"
    from clio_agent.gact.connector_values import session_fleet, session_overlay  # noqa: PLC0415

    sid = _session_id()
    own = (
        session_fleet(app, sid)
        if not plugin_server and connector_id in session_overlay(app, sid)
        else None
    )
    target = own or executor  # CV-D5: values of this conversation's own join its own fleet
    # CV-N3: the spec the conversation's server set declares, as the fleet will mount it.
    declared = conversation_spec(app, sid, connector_id, fleet_root_of(agent, target))
    if plugin_server and declared is None:
        return [], "plugin_join_undeclared"
    try:
        tools = join_namespace(agent, target, connector_id, saved, spec=declared)
    except ConnectorJoinError as exc:
        trace.event("TOOLS", "%s connector=%s", exc.reason, connector_id)
        return [], exc.reason
    with _JOIN_LOCK:
        # Offers made in parallel in one step each join here. The turn's refresher is
        # read again now: the first join of a turn that took no namespace whole makes
        # it, and the others take their namespace in that same one (a refresher made
        # per call would keep only the last join's tools).
        inner = refresher.inner
        if inner is None:
            inner = LiveToolRefresher(executor, set())
            refresher.inner = inner
        if own is not None and own is not inner.executor:
            inner.move(connector_id, own)
        else:
            inner.take(connector_id)
        _place(app, sid, program, connector_id, own or inner.executor)
    return sorted(tools), ""


def _place(app: Any, sid: str, program: Any, namespace: str, executor: Any) -> str:
    """Where the joined namespace's tools go: the prompt build's rule, measured on the
    tools as the agent will take them (:func:`.agents.deferred_tools.place_server`)."""
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415
    from clio_agent.gact.agents.deferred_tools import (  # noqa: PLC0415
        place_server,
        plugin_descriptions,
    )
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )

    try:
        resolution = session_resolution(app, sid)
    except (SessionAgentUnavailable, RuntimeError):
        resolution = None
    row = (getattr(resolution, "mcp_servers", None) or {}).get(namespace) or {}
    plugin_text = plugin_descriptions(resolution)
    prefix = f"{namespace}_"
    every: list[Any] = list(getattr(executor, "to_dspy_tools", list)())
    tools = {str(t.name): t for t in every if str(t.name).startswith(prefix)}
    placement = place_server(program, namespace, tools, row, plugin_text)
    loop = active_loop()
    if loop is not None and loop.agent is program:
        loop.tools = loop._listed_tools()
    return placement


# -------------------------------------------------------------------- the tool


def _session_id() -> str:
    from clio_agent.gact import context  # noqa: PLC0415

    return str(context.active_tool_session_id() or context.active_session_id() or "")


def state_words(status: Mapping[str, Any]) -> str:
    """A connector's state in the offer result's words; an unreachable one says why."""

    kind = status.get("status")
    if kind == "unreachable":
        error = status.get("error")
        said = error.get("message") if isinstance(error, Mapping) else None
        return f"not reachable: {said or status.get('reason') or 'no reason given'}"
    if kind == "needs":
        return f"waiting for: {', '.join(status.get('needs') or ())}"
    return "ready" if kind == "ready" else str(kind)


#: The join reason of a conversation's own server that did not list its tools: it did not
#: start, and the listing says nothing more than its exception's class.
JOIN_LISTING_FAILED = "connector_join_listing_failed"


async def _diagnosed(app: Any, found: Any, result: dict[str, Any]) -> dict[str, Any]:
    """An offer result whose server did not start in this conversation, with why.

    The join only knows that listing failed. The server is checked once more with this
    conversation's values (:func:`.connectors_service.probe`), the check that reads the
    process's exit code and its first error line (``mcp_process_exited``), and the result
    and the conversation's row carry what it found instead of "ready".
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_values import session_choice, session_row  # noqa: PLC0415

    sid = _session_id()
    if result.get("join_reason") != JOIN_LISTING_FAILED or not sid:
        return result
    await service.probe(app, found, session_choice(app, sid, found), force=True)
    status = (await asyncio.to_thread(session_row, app, sid, found))["state"]
    if status.get("status") != "unreachable":
        return result
    was = state_words(result.get("state") or {})
    now = state_words(status)
    result["state"] = status
    result["message"] = result["message"].replace(
        f"The connector is {was}.", f"The connector is {now}.", 1
    )
    if f"The connector is {now}." not in result["message"]:
        result["message"] += f" The connector is {now}."
    return result


def _turned_on(
    app: Any, found: Any, *, enabled_now: bool, already: bool, plugins: list[str]
) -> dict[str, Any]:
    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.agents.deferred_tools import (  # noqa: PLC0415
        FOUND_WITH_SEARCH,
        placement_sentence,
        running_placement,
        with_joined_entry,
    )
    from clio_agent.tools.mcp_server_instructions import instructions_for  # noqa: PLC0415

    tools, reason = join_running_turn(app, found.id)
    placement = running_placement(found.id)
    from clio_agent.gact.connector_values import session_row  # noqa: PLC0415

    # The state as this conversation sees it: its own values over the person's (CV-D5).
    row = (
        session_row(app, _session_id(), found)
        if _session_id()
        else service.row(app, found, state.choice(found.id))
    )
    status = row["state"]
    words = state_words(status)
    if already:
        said = f"{found.name} is already in this conversation"
    elif enabled_now:
        said = f"The person turned on {found.name} and added it to this conversation"
    else:
        said = f"The person added {found.name} to this conversation"
    if tools:
        said += "; " + placement_sentence(tools, tools if placement == FOUND_WITH_SEARCH else ())
    elif reason:
        said += f"; its tools could not join this turn ({reason}) and arrive with the next message"
    result: dict[str, Any] = {
        "connector": found.id,
        "connector_name": found.name,
        "enabled": True,
        "enabled_now": enabled_now,
        "already_on": already,
        "state": status,
        "tool_count": row.get("tool_count"),
        "tools": tools,
        "tools_placement": placement,
        "plugins": plugins,
        "message": f"{said}. The connector is {words}.",
    }
    if reason:
        result["join_reason"] = reason
    if found.desktop:  # the desktop it was added on (HS2)
        result["desktop"] = desktop_availability.desktop_of(found)
    joined = _joined(app, plugins)
    skills = [skill for item in joined for skill in item["skills"]]
    if joined:
        result["joined"] = [
            {**item, "skills": [skill["id"] for skill in item["skills"]]} for item in joined
        ]
    if skills:
        result["skills"] = skills
    if joined and not already:
        result["message"] += (
            " Joined this conversation only; their skills load with load_skill from your next step:"
        )
        for item in joined:
            by = f" (required by {item['required_by']})" if item["required_by"] else ""
            ids = ", ".join(skill["id"] for skill in item["skills"]) or "no skills"
            result["message"] += f"\n- {item['plugin']}{by}: {ids}"
    elif skills:  # loadable in this turn (CF-D6)
        result["message"] += (
            " Its skills load with load_skill from your next step: "
            f"{', '.join(skill['id'] for skill in skills)}."
        )
    if text := instructions_for(found.id):
        result["instructions"] = text
    if placement == FOUND_WITH_SEARCH:
        result["message"] = with_joined_entry(result["message"], tools)
    return result


def _joined(app: Any, plugins: list[str]) -> list[dict[str, Any]]:
    """The plugins that came with the connector, its followers and what they require, each
    with the skills it brings this conversation (:func:`.connector_follow.joined_with`)."""

    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415
        SessionAgentUnavailable,
        session_resolution,
    )
    from clio_agent.gact.connector_follow import joined_with  # noqa: PLC0415

    sid = _session_id()
    if not plugins or not sid or _session(app, sid) is None:
        return []
    try:
        return joined_with(session_resolution(app, sid), plugins)
    except (SessionAgentUnavailable, RuntimeError) as exc:
        trace.event("TOOLS", "connector_offer_skills_unavailable session=%s (%s)", sid, exc)
        return []


def _stopped(
    found: Any, reason: str, when: str, unfilled: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    """The offer's result when the person stopped the turn (``when`` names the moment);
    ``unfilled`` is what an unanswered card had asked for and had no value for."""

    from clio_agent.gact.connector_offer_values import unfilled_words  # noqa: PLC0415

    return {
        "error": OFFER_CANCELLED,
        "outcome": "cancelled",
        "connector": found.id,
        "connector_name": found.name,
        "reason": reason,
        "message": f"The turn was stopped {when.format(name=found.name)}."
        + unfilled_words(found, unfilled or []),
        **({"unfilled": unfilled} if unfilled else {}),
    }


async def _turned_on_unless_stopped(
    app: Any, found: Any, reason: str, **kwargs: Any
) -> dict[str, Any]:
    """:func:`_turned_on`, or the cancelled result when Stop ended its join's wait."""

    from clio_agent.errors import CancellationError  # noqa: PLC0415
    from clio_agent.gact.connector_outside import ask_after_failed_start  # noqa: PLC0415

    try:
        # A server that did not start inside the sandbox, with nobody having decided where
        # it runs: asked now, the agent touching the connector being the first chance.
        await ask_after_failed_start(app, _session_id(), found)
        result = await asyncio.to_thread(_turned_on, app, found, **kwargs)
        return await _diagnosed(app, found, result)
    except CancellationError:
        trace.event("TOOLS", "connector_join_stopped connector=%s", found.id)
        return _stopped(found, reason, "while {name}'s tools were joining it")


async def _apply_offered_here(
    app: Any, session_id: str, found: Any, offered: Mapping[str, str]
) -> dict[str, Any] | None:
    """Give this conversation the offered values of a connector that is on (what
    ``set_connector_value`` lets the agent do); a typed refusal dict, or ``None``."""

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_values import set_session_values  # noqa: PLC0415

    try:
        await set_session_values(app, session_id, found.id, offered, by_agent=True, move_turn=True)
    except service.ConnectorError as exc:
        return {
            "refusal": exc.code,
            "connector": found.id,
            "connector_name": found.name,
            "message": str(exc),
        }
    return None


async def _add_unattended(
    app: Any, session_id: str, found: Any, reason: str, offered: Mapping[str, str]
) -> dict[str, Any]:
    """A connector that is on and complete joins this conversation of a script run, with
    no card (HS6); recorded on the run's root like any approval."""

    from clio_agent.gact import unattended  # noqa: PLC0415
    from clio_agent.gact.connector_follow import (  # noqa: PLC0415
        ConnectorAddError,
        add_to_conversation,
    )

    if offered and (refused := await _apply_offered_here(app, session_id, found, offered)):
        return refused
    try:
        plugins = await asyncio.to_thread(add_to_conversation, app, session_id, found.id)
    except ConnectorAddError as exc:
        return {"error": exc.reason, "connector": found.id, "message": str(exc)}
    await asyncio.to_thread(
        unattended.record_approved,
        app,
        session_id,
        f"Add {found.name} to this conversation",
        {"connector": found.id, "values": sorted(offered)},
    )
    result = await _turned_on_unless_stopped(
        app, found, reason, enabled_now=False, already=False, plugins=list(plugins)
    )
    return {**result, "reason": reason}


def _values_told(found: Any, row: Mapping[str, Any]) -> dict[str, Any]:
    """The result's account of the offered values: kept, changed, cleared."""

    from clio_agent.gact import connector_offer_values as offer_values  # noqa: PLC0415

    shown = dict(row["values_outcome"])
    labels = {key: (found.need(key).label if found.need(key) else key) for key in shown["offered"]}
    return {**shown, "message": offer_values.words(found.name, labels, shown)}


async def offer_connector(
    connector: str = "",
    reason: str = "",
    *,
    required: bool = True,
    values: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Offer to add a connector to this conversation; wait for Add or Not now, or, when
    the request does not need it (``required`` false), show the card and return
    (:mod:`clio_agent.gact.offer_detached`).

    ``offer_plugin``'s connector case (:mod:`clio_agent.gact.plugin_offer`).
    """

    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.connector_setup import wait_for_card  # noqa: PLC0415

    app = context.active_app()
    session_id = _session_id()
    if app is None or not session_id:
        return {
            "error": "connector_offer_no_conversation",
            "message": "No conversation can show the offer.",
        }
    offer = await asyncio.to_thread(offerable, app, session_id)
    briefs = [_brief(found) for found in offer]
    if not connector.strip():
        return {
            "offerable": briefs,
            "message": f"{len(briefs)} connector{'s' if len(briefs) != 1 else ''} "
            "the person can add to this conversation.",
        }
    entries = state.all_entries()
    found = _match(entries, connector)
    if found is None:
        return {
            "error": "connector_not_found",
            "message": f"No connector {connector!r}.",
            "offerable": briefs,
        }
    why = await asyncio.to_thread(desktop_availability.unavailable, found)
    if why is not None:  # this computer cannot run it: said at once, no card (HS2)
        trace.event(
            "TOOLS", "connector_offer_unavailable connector=%s reason=%s", found.id, why.reason
        )
        return desktop_availability.offer_refusal(found, why)
    offered: dict[str, str] = {}
    if values:
        from clio_agent.gact import connector_offer_values as offer_values  # noqa: PLC0415

        offered, refusal = offer_values.validate(found, values)
        if refusal is not None:  # a secret, a sign-in, an unknown need: no card (HS3)
            trace.event(
                "TOOLS",
                "connector_offer_values_refused connector=%s reason=%s",
                found.id,
                refusal["refusal"],
            )
            return refusal
    here = await asyncio.to_thread(conversation_connectors, app, session_id)
    present = (here or {}).get(found.id) or []
    if present and state.choice(found.id).enabled:
        if offered and (refused := await _apply_offered_here(app, session_id, found, offered)):
            return refused
        return await _turned_on_unless_stopped(
            app, found, reason, enabled_now=False, already=True, plugins=present
        )
    from clio_agent.gact import unattended  # noqa: PLC0415

    if await asyncio.to_thread(unattended.is_unattended, app, session_id):
        from clio_agent.gact import connector_offer_values as offer_values  # noqa: PLC0415

        # Nobody to answer a card: add what is on and complete, else say what a person does.
        refusal = await asyncio.to_thread(
            offer_values.unattended_refusal, app, session_id, found, reason, offered
        )
        if refusal is not None:
            trace.event("TOOLS", "connector_offer_unattended_refused connector=%s", found.id)
            return refusal
        return await _add_unattended(app, session_id, found, reason, offered)
    from clio_agent.gact import offer_detached  # noqa: PLC0415

    pending = await asyncio.to_thread(offer_detached.pending_offer, app, session_id, found.id)
    if pending is not None and pending.get("detached"):
        return desktop_availability.with_desktop(
            found, offer_detached.shown_result(pending, outcome=offer_detached.OFFER_PENDING)
        )
    row = await asyncio.to_thread(_card_row, app, session_id, found, reason, offered)
    trace.event(
        "TOOLS",
        "connector_offered connector=%s session=%s values=%s",
        found.id,
        session_id,
        ",".join(sorted(offered)) or "-",
    )
    if not required:
        return desktop_availability.with_desktop(
            found, await asyncio.to_thread(offer_detached.show, app, row)
        )
    from clio_agent.gact import connector_offer_values as offer_values  # noqa: PLC0415

    if await asyncio.to_thread(wait_for_card, app, row):
        asked = await asyncio.to_thread(offer_values.unfilled, app, session_id, found, offered)
        return _stopped(found, reason, "while the offer of {name} waited", asked)
    if row["status"] != "submitted":
        asked = await asyncio.to_thread(offer_values.unfilled, app, session_id, found, offered)
        # The offer was made and answered: "Not now" is the person's refusal, not the
        # tool failing, so it is a typed ``refusal`` the row shows as declined.
        return desktop_availability.with_desktop(
            found,
            {
                "refusal": OFFER_DECLINED,
                "connector": found.id,
                "connector_name": found.name,
                "reason": reason,
                "message": f"The person chose not to add {found.name} ({found.id}) now. "
                "Nothing changed." + offer_values.unfilled_words(found, asked),
                **({"unfilled": asked} if asked else {}),
            },
        )
    result = await _turned_on_unless_stopped(
        app,
        found,
        reason,
        enabled_now=bool(row.get("enabled_now")),
        already=False,
        plugins=list(row.get("plugins") or ()),
    )
    if result.get("error") == OFFER_CANCELLED:
        return result
    if row.get("values_outcome"):  # which offered values stood, which the person changed
        told = _values_told(found, row)
        result["values"] = {key: told[key] for key in ("offered", "kept", "changed", "cleared")}
        result["message"] += " " + told["message"]
    if row.get("plugins"):  # its plugin's own tools join this turn (turn_rebuild)
        from clio_agent.gact.agents.turn_rebuild import (  # noqa: PLC0415
            DEFAULT_APPLY,
            join_running_turn,
            joined_message,
        )

        turn = await asyncio.to_thread(
            join_running_turn, app, session_id, str(row.get("apply") or DEFAULT_APPLY)
        )
        result["apply"] = turn.get("apply")
        result["tools"] = sorted({*(result.get("tools") or ()), *(turn.get("joined") or ())})
        if said := joined_message(turn):
            result["message"] += " " + said
    return {**result, "reason": reason}


# --------------------------------------------------------------- presentation


#: The row's line for an offer that showed no card: the sentence is the "Not offered"
#: block's; the typed reason stays in the call's technical details.
_NOT_OFFERED = "Not offered"

_DESKTOP_WORDS = {
    "x11": "X11 session",
    "wayland": "Wayland session",
    "windows": "Windows session",
    "macos": "macOS session",
    "none": "No desktop session",
}


def _desktop_block(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """The computer's desktop, when the result carries it (HS2)."""

    fact = row.get("desktop")
    if not isinstance(fact, Mapping) or not fact.get("kind"):
        return None
    kind = str(fact["kind"])
    text = _DESKTOP_WORDS.get(kind, kind)
    if fact.get("reachable") is False and kind != "none":
        text += ", not reachable"
    return {"id": "desktop", "type": "text", "label": "Desktop", "text": text}


def _need_labels(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, str]:
    """``{need key: label}`` of the connector the call names."""

    from clio_agent.connectors import state  # noqa: PLC0415

    named = str(row.get("connector") or args.get("connector") or args.get("plugin") or "")
    found = _match(state.all_entries(), named) if named else None
    return {need.key: need.label for need in found.needs} if found is not None else {}


def _offered_block(args: Mapping[str, Any], row: Mapping[str, Any]) -> dict[str, Any] | None:
    """The values the agent suggested with the card, one ``<need label>: <value>`` a line."""

    told = row.get("values") if isinstance(row.get("values"), Mapping) else None
    asked = told["offered"] if told else args.get("values")
    if not isinstance(asked, Mapping) or not asked:
        return None
    labels = _need_labels(args, row)
    lines = [f"{labels.get(str(key), key)}: {value}" for key, value in asked.items()]
    return {"id": "values", "type": "text", "label": "Suggested", "text": "\n".join(lines)}


def present(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    """One row: Offer <connector>; the reason, then what the person chose.

    "Not now" is an answered offer, so the call keeps its success mark; the answer
    block and the card's own line ("not now") say what the person chose."""

    row = structured if isinstance(structured, Mapping) else result
    row = row if isinstance(row, Mapping) else {}
    name = str(row.get("connector_name") or args.get("connector") or "")
    # The row reads "Offer <connector>": the subject is the connector's own block.
    blocks: list[dict[str, Any]] = [
        {"id": "connector", "type": "text", "text": name or "connector"},
    ]
    # "Why" is the agent's reason for offering. A refusal's own ``reason`` is its typed
    # code, which stays in the call's technical details.
    said = args.get("reason") or ("" if row.get("refusal") else row.get("reason"))
    if reason := str(said or ""):
        blocks.append({"id": "reason", "type": "text", "label": "Why", "text": reason})
    if offered_block := _offered_block(args, row):
        blocks.append(offered_block)
    if desktop_block := _desktop_block(row):
        blocks.append(desktop_block)
    if "offerable" in row and not row.get("error"):
        listed = row.get("offerable") or []
        blocks.append(
            {
                "id": "offerable",
                "type": "text",
                "label": "Can be added",
                "text": "\n".join(
                    f"{item.get('name')} ({'on' if item.get('enabled') else 'off'}): "
                    f"{item.get('description')}"
                    for item in listed
                )
                or "None",
            }
        )
        blocks[0] = {"id": "listed", "type": "text", "text": "connectors to offer"}
        return {
            "action": "List",
            "subject": "listed",
            "summary": str(row.get("message") or ""),
            "blocks": blocks,
        }
    error = str(row.get("error") or "")
    if row.get("refusal") == OFFER_DECLINED:
        blocks.append({"id": "outcome", "type": "text", "label": "Answer", "text": "Not now"})
        if asked := [r for r in row.get("unfilled") or [] if isinstance(r, Mapping)]:
            blocks.append(
                {
                    "id": "unfilled",
                    "type": "text",
                    "label": "Card",
                    "text": "Asked for "
                    + ", ".join(str(r.get("label") or r.get("key")) for r in asked)
                    + ", with nothing filled in",
                }
            )
        return {
            "action": "Offer",
            "subject": "connector",
            "summary": str(row.get("message") or ""),
            "blocks": blocks,
        }
    if row.get("refusal") == desktop_availability.OFFER_REFUSAL:
        blocks.append(
            {
                "id": "outcome",
                "type": "text",
                "severity": "warning",
                "text": str(row.get("message") or ""),
            }
        )
        return {
            "action": "Offer",
            "subject": "connector",
            "status": "degraded",  # not offered: no success tick
            "summary": _NOT_OFFERED,
            "blocks": blocks,
        }
    if refusal := str(row.get("refusal") or ""):  # a typed refusal that showed no card
        blocks.append(
            {
                "id": "outcome",
                "type": "text",
                "severity": "warning",
                "text": str(row.get("message") or refusal),
            }
        )
        unattended_refusal = refusal == "unattended_no_person"
        return {
            "action": "Offer",
            "subject": "connector",
            **({"status": "degraded"} if unattended_refusal else {}),
            "summary": _NOT_OFFERED,
            "blocks": blocks,
        }
    if error:
        blocks.append(
            {
                "id": "outcome",
                "type": "text",
                "label": "Not offered",
                "severity": "error",
                "text": str(row.get("message") or error),
                "detail": error,
            }
        )
        if row.get("offerable"):
            blocks.append(
                {
                    "id": "offerable",
                    "type": "text",
                    "label": "Can be added",
                    "text": "\n".join(str(item.get("name")) for item in row["offerable"]),
                }
            )
        return {
            "action": "Offer",
            "subject": "connector",
            "status": "cancelled" if row.get("outcome") == "cancelled" else "failed",
            "summary": str(row.get("message") or ""),
            "blocks": blocks,
        }
    blocks.append(
        {
            "id": "outcome",
            "type": "text",
            "label": "Answer",
            "text": "Already here"
            if row.get("already_on")
            else ("Turned on and added" if row.get("enabled_now") else "Added"),
        }
    )
    told = row.get("values") if isinstance(row.get("values"), Mapping) else None
    if told and (told.get("changed") or told.get("cleared")):
        # The person changed what the agent suggested: said in words, not only shown.
        blocks[-1]["text"] += ". " + str(told.get("message") or "")
    blocks.append({"id": "scope", "type": "text", "label": "Where", "text": "This conversation"})
    status = told if isinstance(told := row.get("state"), Mapping) else {}
    tools = [str(name) for name in row.get("tools") or []]
    blocks.append(
        {
            "id": "tools",
            "type": "text",
            "label": f"Tools ({len(tools)})" if tools else "Tools",
            "text": "\n".join(tools) if tools else str(row.get("join_reason") or "None yet"),
            **({"severity": "warning"} if not tools else {}),
        }
    )
    if skills := [s for s in row.get("skills") or [] if isinstance(s, Mapping)]:
        blocks.append(
            {
                "id": "skills",
                "type": "text",
                "label": f"Skills ({len(skills)})",
                "text": "\n".join(
                    f"{skill.get('id')}: {skill.get('description') or ''}".rstrip(": ")
                    for skill in skills
                ),
            }
        )
    if status.get("status") == "unreachable":
        blocks.append(
            {
                "id": "state",
                "type": "text",
                "label": "Can't be reached",
                "severity": "error",
                "text": str(status.get("reason") or ""),
            }
        )
    return {
        "action": "Offer",
        "subject": "connector",
        "summary": str(row.get("message") or ""),
        "blocks": blocks,
    }


def present_start(args: Mapping[str, Any]) -> dict[str, Any]:
    """While the card waits: "Offer <connector>" with the agent's reason."""

    name = str(args.get("connector") or "")
    if not name:
        return {
            "action": "List",
            "subject": "listed",
            "summary": "",
            "blocks": [{"id": "listed", "type": "text", "text": "connectors to offer"}],
        }
    blocks: list[dict[str, Any]] = [{"id": "connector", "type": "text", "text": name}]
    if reason := str(args.get("reason") or ""):
        blocks.append({"id": "reason", "type": "text", "label": "Why", "text": reason})
    if offered_block := _offered_block(args, {}):
        blocks.append(offered_block)
    return {"action": "Offer", "subject": "connector", "summary": "", "blocks": blocks}
