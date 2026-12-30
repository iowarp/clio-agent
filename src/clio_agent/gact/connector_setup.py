"""The setup card in the conversation (CN5).

When the agent calls a tool of an enabled connector that is not ready (a required
value or secret is empty, its sign-in has no account), the call does not fail. It
waits on its tool thread, after the permission gate allowed it, exactly as a call
waits for a permission (``permission_gate._ask_and_wait``): a pending interaction of
kind ``connector_setup`` is published with the missing rows, and the person answers
it at ``POST /v1/sessions/{sid}/interactions/connector:<id>/respond``:

* ``submit`` with ``values`` (secrets included; a sign-in row completes through the
  sign-in flow first) applies them as Extensions does (CN7, which also rebinds the
  connector's namespace in the fleet this call runs on), and the same call
  continues and returns its result. A submit that leaves a required row empty is
  refused (422) and the card stays.
* ``decline`` returns the typed refusal ``connector_declined`` naming the connector.

Values typed in the card are this conversation's (CV-D5); ``metadata.save_as_default``
names the keys that also become the person's defaults. A secret is always the
person's, for every conversation. The waiting call runs on the fleet its turn
started with, so when the card gave this conversation values of its own the call
does not run with the old ones: it returns the typed
:data:`VALUES_SET_FOR_CONVERSATION`, and the turn's next call of the connector reaches
the conversation's own server.

There is no timeout (plan rule 6): stopping the turn ends the wait, and the call is
recorded as cancelled. The interaction lives in memory beside the permissions: the
values are never stored in it, nor in a question record or a transcript.
"""

from __future__ import annotations

import asyncio
import threading
import uuid
from collections.abc import Callable, Collection, Mapping
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any, Literal

from clio_agent.gact.events import Event
from clio_agent.runtime import trace

if TYPE_CHECKING:
    from clio_agent.gact.interaction_types import PendingInteraction

DECLINED = "connector_declined"
VALUES_SET_FOR_CONVERSATION = "connector_values_set_for_conversation"
PREFIX = "connector:"
#: Server-owned session metadata key storing sanitized resolved card history (never pending/secrets).
RESOLVED_OFFERS_KEY = "resolved_connector_offers"
_MAX_RESOLVED_OFFERS = 100
_RESOLVED_LOCK = threading.Lock()
_RESOLVED_STATUSES = frozenset({"submitted", "declined", "cancelled"})
#: A setup row's status as its pending interaction reads it.
_INTERACTION_STATUS: dict[str, Literal["pending", "answered", "denied"]] = {
    "pending": "pending",
    "submitted": "answered",
    "declined": "denied",
}
#: The card intents that are the agent's offer (connector discovery, plugin discovery).
OFFER_INTENTS = frozenset({"enable", "add_plugin", "values"})


def _rows(app: Any) -> dict[str, dict[str, Any]]:
    rows = getattr(app.state, "connector_setups", None)
    if rows is None:
        rows = app.state.connector_setups = {}
    return rows


def _events(app: Any) -> dict[str, threading.Event]:
    events = getattr(app.state, "connector_setup_events", None)
    if events is None:
        events = app.state.connector_setup_events = {}
    return events


def _publish(app: Any, event_type: str, row: Mapping[str, Any]) -> None:
    from clio_agent.gact.permission_delivery import attended_session_id  # noqa: PLC0415

    bus = getattr(app.state, "bus", None)
    if bus is None:
        return
    owner = str(row["session_id"])
    payload = {
        "session_id": owner,
        "interaction_id": PREFIX + str(row["id"]),
        "connector_id": row["connector_id"],
    }
    for target in {owner, attended_session_id(app, owner)}:
        bus.publish(Event(type=event_type, session_id=target, payload=dict(payload)))


def _denial(message: str, outcome: str = "") -> Any:
    from clio_agent.gact.gate_decision import GateDecision  # noqa: PLC0415

    return GateDecision.deny(message, outcome=outcome)


def wait_for_card(app: Any, row: dict[str, Any]) -> bool:
    """Show ``row`` as a card and wait for the person; ``True`` when the turn was stopped.

    No timeout (plan rule 6): only an answer or stopping the turn ends the wait. The
    row's ``status`` says how it was answered.
    """

    from clio_agent.gact.code_task_context import question_cancel_token  # noqa: PLC0415
    from clio_agent.runtime.commitment_activity import track  # noqa: PLC0415

    event = threading.Event()
    _events(app)[row["id"]] = event
    _rows(app)[row["id"]] = row
    _publish(app, "connector.setup.requested", row)
    session_id = str(row["session_id"])
    cancelled = question_cancel_token(app, session_id)
    try:
        with track(True, session_id=session_id):
            while not event.wait(0.1):
                if cancelled is not None and cancelled.is_set():
                    row.update(status="cancelled", updated_at=_now())
                    persist_resolved(app, row)
                    _publish(app, "connector.setup.resolved", row)
                    return True
    finally:
        _events(app).pop(row["id"], None)
    return False


def await_setup(app: Any, session_id: str, connector_id: str, tool_name: str) -> Any:
    """Wait until the connector is ready; ``None`` to continue, else a refusal."""

    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_values import session_choice  # noqa: PLC0415
    from clio_agent.tools.tool_observation import peek_call_identity  # noqa: PLC0415

    found = state.all_entries().get(connector_id)
    if found is None or not state.choice(connector_id).enabled:
        return None
    choice = session_choice(app, session_id, found)
    absent = service.missing(found, choice)
    if not absent:
        return None
    from clio_agent.gact import unattended  # noqa: PLC0415

    if session_id and unattended.is_unattended(app, session_id):
        # A script run has nobody to answer the card: refuse at once, typed, and record it.
        why = f"A person has to give {found.name} {', '.join(n.label for n in absent)}."
        unattended.record_refused(app, session_id, found.id, why)
        return _denial(
            f"{unattended.REASON_NO_PERSON}: {found.name} still needs setup and this run has "
            f"nobody to ask, so {tool_name} was not called. {why}"
        )
    if not session_id:
        return _denial(f"{DECLINED}: {found.name} needs setup and no conversation can show it")
    row = {
        "id": uuid.uuid4().hex[:12],
        "session_id": session_id,
        "connector_id": found.id,
        "connector_name": found.name,
        "tool_name": tool_name,
        # The waiting call's own id: the conversation shows the card's line under its row.
        "invocation_id": peek_call_identity(),
        "missing": [service.need_row(found, choice, need) for need in absent],
        "status": "pending",
        "created_at": datetime.now(timezone.utc).isoformat(),
    }
    if wait_for_card(app, row):
        return _denial(
            f"The call to {tool_name!r} was cancelled while {found.name} waited for setup.",
            outcome="cancelled",
        )
    if row["status"] == "declined":
        return _denial(
            f"{DECLINED}: the person declined to set up the {found.name} connector "
            f"({found.id}), so {tool_name} was not called."
        )
    if row.get("moved_fleet") is not None:
        from clio_agent.gact.connector_values import move_running_turn  # noqa: PLC0415

        move_running_turn(found.id, row.pop("moved_fleet"))
        return _denial(
            f"{VALUES_SET_FOR_CONVERSATION}: {found.name} is set up for this conversation "
            f"and restarted with its values; {tool_name} was not called. Call it again."
        )
    return None


async def retry_after_setup(
    app: Any, context: Any, spec: Any, tool_name: str, error: BaseException
) -> bool:
    """A connector's call the server refused for want of a sign-in waits for its card.

    The server can reject what CLIO holds after the call was allowed (it revoked the
    sign-in on its side; the refresh is refused). The call then waits for the same
    setup card as a call made while not ready, on a worker thread in the call's own
    context. ``True``: set up again, run the call once more. A decline raises the
    typed ``connector_declined`` refusal.
    """

    from clio_agent.connectors.listing import held_for_setup  # noqa: PLC0415

    connector = str(getattr(spec, "connector", "") or "")
    # A call routed through the proxy loses the error's type; the refused sign-in was
    # forgotten (``DurableOAuthProvider``), so CLIO's own record then says what is missing.
    # Judged in the call's own context: the conversation's values are what its server ran with.
    if not connector or not await asyncio.to_thread(context.run, held_for_setup, connector, error):
        return False

    def wait() -> Any:
        from clio_agent.gact.runtime.globals import _resolve_tool_session  # noqa: PLC0415

        session_id, _session = _resolve_tool_session(app)
        return await_setup(app, str(session_id or ""), connector, tool_name)

    trace.event("TOOLS", "connector_sign_in_refused connector=%s tool=%s", connector, tool_name)
    refusal = await asyncio.to_thread(context.run, wait)
    if refusal is not None:
        raise PermissionError(getattr(refusal, "message", "") or str(refusal)) from error
    return True


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def with_connector_setup(app: Any, gate: Callable[..., Any] | None) -> Callable[..., Any] | None:
    """``gate`` followed, for an allowed call of a connector's tool, by :func:`await_setup`."""

    if gate is None:
        return None

    def gated(name: str, args: Mapping[str, Any], context: Mapping[str, Any] | None = None) -> Any:
        from clio_agent.gact.gate_decision import GateDecision  # noqa: PLC0415
        from clio_agent.tools.execution import _invoke_permission_gate  # noqa: PLC0415

        decision = GateDecision.of(_invoke_permission_gate(gate, name, args, context))
        if decision.answered:
            return decision  # answered in the tool's place: its connector is not used
        if decision != "allow" or not context or context.get("kind") != "external_mcp":
            return decision
        from clio_agent.gact.runtime.globals import _resolve_tool_session  # noqa: PLC0415

        session_id, _session = _resolve_tool_session(app)
        refusal = await_setup(app, str(session_id or ""), name.partition("_")[0], name)
        if refusal is not None:
            return refusal
        from clio_agent.gact.connector_outside import fenced_notice  # noqa: PLC0415

        if notice := fenced_notice(app, name):  # unattended and fenced: said, not silent
            return decision.replaced(note="\n\n".join(filter(None, (decision.note, notice))))
        return decision

    return gated


# ----------------------------------------------------------- the interaction


def _sanitized_resolved_record(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Minimal sanitized resolved card record persisted in session metadata.

    Never stores secrets, form inputs, offered values, missing-field rows, or live waiters.
    """

    status = str(row.get("status") or "")
    row_id = str(row.get("id") or "").strip()
    session_id = str(row.get("session_id") or "").strip()
    intent = str(row.get("intent") or "").strip()
    if status not in _RESOLVED_STATUSES or not row_id or not session_id:
        return None
    if intent == "agent_needs":
        return None
    return {
        "id": row_id,
        "session_id": session_id,
        "intent": intent,
        "status": status,
        "connector_id": str(row.get("connector_id") or ""),
        "connector_name": str(row.get("connector_name") or ""),
        "plugin_id": str(row.get("plugin_id") or ""),
        "plugin_ref": str(row.get("plugin_ref") or ""),
        "description": str(row.get("description") or ""),
        "reason": str(row.get("reason") or ""),
        "agent_ref": str(row.get("agent_ref") or ""),
        "agent_name": str(row.get("agent_name") or ""),
        "tool_name": str(row.get("tool_name") or ""),
        "invocation_id": str(row.get("invocation_id") or ""),
        "asks_sign_in": bool(row.get("asks_sign_in")),
        "connector_enabled": bool(row.get("connector_enabled")),
        **({"detached": True} if row.get("detached") else {}),
        "created_at": str(row.get("created_at") or _now()),
        "updated_at": str(row.get("updated_at") or row.get("created_at") or _now()),
    }


def persist_resolved(app: Any, row: Mapping[str, Any]) -> None:
    """Durably record a resolved setup/offer card in its owning session's metadata."""

    record = _sanitized_resolved_record(row)
    if record is None:
        return
    session_id = record["session_id"]
    with _RESOLVED_LOCK:
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        if sessions is None:
            return
        session = sessions.get(session_id)
        if session is None:
            return
        meta = session.metadata if isinstance(session.metadata, Mapping) else {}
        current = meta.get(RESOLVED_OFFERS_KEY)
        existing = (
            [dict(item) for item in current if isinstance(item, Mapping)]
            if isinstance(current, list)
            else []
        )
        updated = [item for item in existing if str(item.get("id") or "") != record["id"]]
        updated.append(record)
        if len(updated) > _MAX_RESOLVED_OFFERS:
            updated = updated[-_MAX_RESOLVED_OFFERS:]
        if updated != current:
            sessions.update(session_id, metadata_patch={RESOLVED_OFFERS_KEY: updated})


def _project_row(
    app: Any, row: Mapping[str, Any], *, force_resolved: bool = False
) -> PendingInteraction:
    """Project one live or persisted connector setup row to a ``PendingInteraction``."""

    from clio_agent.gact.interaction_types import (  # noqa: PLC0415
        PendingInteraction,
        PendingInteractionSource,
    )
    from clio_agent.gact.permission_delivery import attended_session_id  # noqa: PLC0415

    raw_status = str(row.get("status") or "")
    pending = (not force_resolved) and raw_status == "pending"
    status: Literal["pending", "answered", "denied", "cancelled"] = (
        _INTERACTION_STATUS.get(raw_status) or "cancelled"
    )
    if force_resolved and status == "pending":
        status = "cancelled"
    # The agent's offer: of a connector (``enable``) or of a plugin (``add_plugin``).
    offer = row.get("intent") in OFFER_INTENTS
    missing = row.get("missing") if isinstance(row.get("missing"), list) else []
    owner_sid = str(row["session_id"])
    row_id = str(row["id"])
    connector_id = str(row.get("connector_id") or "")
    connector_name = str(row.get("connector_name") or row.get("plugin_id") or "")
    tool_name = str(row.get("tool_name") or "")
    created_at = str(row.get("created_at") or "")
    return PendingInteraction(
        id=PREFIX + row_id,
        kind="connector_setup",
        owner_session_id=owner_sid,
        attended_session_id=attended_session_id(app, owner_sid),
        status=status,
        title=_offer_title(row) if offer else f"Set up {connector_name}",
        prompt=f"The agent offers {connector_name}: {row.get('reason') or ''}".strip()
        if offer
        else f"{tool_name} waits for {connector_name} to be set up.",
        requires_human_response=pending,
        source=PendingInteractionSource(
            protocol="mcp",
            tool_name=tool_name,
            invocation_id=str(row.get("invocation_id") or ""),
        ),
        created_at=created_at,
        revision=str(row.get("updated_at") or created_at),
        payload={
            "interaction_id": PREFIX + row_id,
            "connector_id": connector_id,
            "connector_name": connector_name,
            **_logo_urls(connector_id),
            "missing": missing,
            "tool_name": tool_name,
            # Connector discovery (CD-1 to CD-8): the agent offers to add a
            # connector to this conversation; the card adds it, turning it on
            # first when it is off (``connector_offer``).
            **(
                {
                    "intent": row["intent"],
                    **_plugin_fields(row),
                    **({"detached": True} if row.get("detached") else {}),
                    "description": row.get("description") or "",
                    "reason": row.get("reason") or "",
                    "agent_ref": row.get("agent_ref") or "",
                    "agent_name": row.get("agent_name") or "",
                    "asks_sign_in": bool(row.get("asks_sign_in")),
                    "connector_enabled": bool(row.get("connector_enabled")),
                }
                if offer
                else {}
            ),
        },
        actions=["submit", "decline"] if pending else [],
    )


def projected(app: Any, owners: set[str]) -> list[Any]:
    """The connector setup rows of ``owners`` as pending interactions."""

    from clio_agent.gact import agent_needs  # noqa: PLC0415

    out = []
    for row in list(_rows(app).values()):
        if row["session_id"] not in owners:
            continue
        if row.get("intent") == agent_needs.INTENT:  # the agent-load card (LZ-D2)
            out.append(agent_needs.interaction(app, row))
            continue
        out.append(_project_row(app, row))
    return out


def projected_resolved_history(
    app: Any,
    owners: set[str],
    *,
    exclude_ids: Collection[str] = (),
) -> list[Any]:
    """Read-only projection of persisted resolved setup/offer cards across restarts.

    Never inserts into ``app.state.connector_setups``, never re-offers, and never
    replays side effects. Enforces strict owning-session checks and deduplicates
    against ``exclude_ids``.
    """

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None:
        return []
    seen: set[str] = set(exclude_ids)
    out: list[Any] = []
    for sid in sorted(owners):
        session = sessions.get(sid)
        meta = getattr(session, "metadata", None) if session is not None else None
        raw_rows = meta.get(RESOLVED_OFFERS_KEY) if isinstance(meta, Mapping) else None
        if not isinstance(raw_rows, list):
            continue
        for item in raw_rows:
            if not isinstance(item, Mapping):
                continue
            row_id = str(item.get("id") or "").strip()
            owner_sid = str(item.get("session_id") or "").strip()
            status = str(item.get("status") or "")
            if not row_id or owner_sid != sid or status not in _RESOLVED_STATUSES:
                continue
            interaction_id = PREFIX + row_id
            if interaction_id in seen:
                continue
            seen.add(interaction_id)
            out.append(_project_row(app, item, force_resolved=True))
    return out


def _offer_title(row: Mapping[str, Any]) -> str:
    if row.get("intent") == "values":
        raw_missing = row.get("missing")
        missing = raw_missing if isinstance(raw_missing, list) else []
        labels = ", ".join(
            str(need.get("label") or need.get("key"))
            for need in missing
            if isinstance(need, Mapping)
        )
        return f"{row['connector_name']}: add {labels}?"
    return f"Add {row['connector_name']} to this conversation"


def _plugin_fields(row: Mapping[str, Any]) -> dict[str, Any]:
    """A plugin offer's own fields (``plugin_offer``); none for a connector's."""

    if row.get("intent") != "add_plugin":
        return {}
    return {"plugin_id": row.get("plugin_id") or "", "plugin_ref": row.get("plugin_ref") or ""}


def _logo_urls(connector_id: str) -> dict[str, str | None]:
    from clio_agent.connectors import state  # noqa: PLC0415

    found = state.all_entries().get(connector_id) if connector_id else None
    return found.logo_urls() if found is not None else {"logo_url": None}


class SetupResponseError(ValueError):
    def __init__(self, status: int, code: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.status, self.code, self.details = status, code, details


async def respond(
    app: Any,
    scope: set[str],
    interaction_id: str,
    action: str,
    values: Mapping[str, Any],
    metadata: Mapping[str, Any] | None = None,
) -> PendingInteraction:
    """Answer a setup card; returns the updated row's interaction.

    An offer card (``intent: enable``) is answered by :func:`.connector_offer.answer`:
    ``submit`` adds the connector to this conversation, turning it on if it is off.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact import offer_detached  # noqa: PLC0415

    row_id = interaction_id.removeprefix(PREFIX)
    existing = _rows(app).get(row_id)
    eligible = False
    if existing is None or existing.get("detached"):
        for owner in sorted(scope):
            if existing is not None and existing["session_id"] != owner:
                continue
            restored = await asyncio.to_thread(offer_detached.restore_pending_safely, app, owner)
            if any(item["id"] == row_id for item in restored):
                eligible = True
                break
    row = _rows(app).get(row_id)
    if row is None or row["session_id"] not in scope:
        raise SetupResponseError(404, "not_found", f"interaction not found: {interaction_id}")
    if row["status"] != "pending" or row.get("responding"):
        raise SetupResponseError(409, "interaction_resolved", "interaction is already resolved")
    if row.get("detached") and action == "submit" and not eligible:
        raise SetupResponseError(
            409, "plugin_offer_unconfirmed", "The offer could not be verified. Refresh and retry."
        )
    row["responding"] = True
    try:
        if row.get("intent") in ("enable", "add_plugin") and action == "submit":
            from clio_agent.gact.agents.turn_rebuild import apply_mode  # noqa: PLC0415

            try:  # how the plugin joins the running turn (now, compact or note)
                row["apply"] = apply_mode(metadata)
            except ValueError as exc:
                raise SetupResponseError(422, "validation_error", str(exc)) from None
        if row.get("intent") == "agent_needs":
            from clio_agent.gact import agent_needs  # noqa: PLC0415

            await agent_needs.answer(app, row, action, values, metadata or {})
        elif row.get("intent") in ("enable", "values"):  # "values": connector_needs_offer
            from clio_agent.gact.connector_offer import answer  # noqa: PLC0415

            await answer(app, row, action, values, metadata or {})
        elif row.get("intent") == "add_plugin":
            from clio_agent.gact import plugin_offer  # noqa: PLC0415

            await plugin_offer.answer(app, row, action)
        elif action == "decline":
            row.update(status="declined", updated_at=_now())
        elif action == "submit":
            from clio_agent.gact.connector_outside import ask_in_conversation  # noqa: PLC0415
            from clio_agent.gact.connector_values import (  # noqa: PLC0415
                default_keys,
                session_choice,
                session_fleet,
                set_session_values,
            )

            sid = str(row["session_id"])
            found = service.entry(row["connector_id"])
            absent = await asyncio.to_thread(
                service.missing, found, session_choice(app, sid, found)
            )
            # The server first starts from this answer: where it runs is asked first, once.
            await asyncio.to_thread(ask_in_conversation, app, sid, found.id, "turn_on")
            if values:
                try:
                    plain, _secret = service.check_values(found, values, by_agent=False)
                    defaults = default_keys(metadata, plain)
                    updated = await set_session_values(
                        app, sid, found.id, values, by_agent=False, save_as_default=list(defaults)
                    )
                except service.ConnectorError as exc:
                    raise SetupResponseError(exc.status, exc.code, str(exc)) from None
                if updated.get("moved"):  # values of its own: another fleet serves it now
                    row["moved_fleet"] = await asyncio.to_thread(session_fleet, app, sid)
                absent = await asyncio.to_thread(
                    service.missing, found, session_choice(app, sid, found)
                )
            elif not absent:
                # Signed in through the sign-in flow: the waiting call's fleet reconnects to it
                # (a connection that failed for want of a sign-in is not reused).
                await service.apply(app, found)
            if absent:
                raise SetupResponseError(
                    422,
                    "connector_setup_incomplete",
                    f"{found.name} still needs: {', '.join(need.label for need in absent)}",
                    missing=[need.key for need in absent],
                )
            row.update(status="submitted", updated_at=_now())
        else:
            raise SetupResponseError(422, "validation_error", "action must be submit or decline")
        if row["status"] != "pending":
            await asyncio.to_thread(persist_resolved, app, row)
        if row.get("detached") and row["status"] != "pending":
            await asyncio.to_thread(
                offer_detached.clear_pending, app, str(row["session_id"]), str(row["id"])
            )
        _publish(app, "connector.setup.resolved", row)
        event = _events(app).get(row["id"])
        if event is not None:
            event.set()
        if row.get("detached"):  # nobody waits: the agent hears of it through its mail
            await asyncio.to_thread(offer_detached.tell_agent, app, row)
        return next(
            item for item in projected(app, {row["session_id"]}) if item.id == PREFIX + row["id"]
        )
    finally:
        row.pop("responding", None)
