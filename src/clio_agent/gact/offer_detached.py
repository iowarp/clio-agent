"""An offer the turn does not wait for (OD-D1).

``offer_plugin`` waits for Add or Not now when the agent says the request cannot go on
without the plugin (``required``). Otherwise the card stays on screen for the person and
the tool returns at once, so the agent goes on with the work that does not need the
plugin. The result says what the plugin is for (its description and the opening of the
instructions its servers last sent) and that, while the offer waits, the agent does not
do that work some other way (a shell command, a script, another tool): the person's
answer decides how it is done.

When the person answers such a card later, the answer itself is applied as for a waited
card (Add puts the plugin or connector in this conversation; Not now changes nothing),
and the agent is told through the conversation's mail: CLIO-attributed ``attention``
mail, which reaches a running agent at its next step and wakes an idle conversation.
Its tools reach a running turn when the agent offers the plugin again (an offer of a
plugin already here joins it to the turn); the next message's agent has them anyway.

A second offer of the same plugin while its card is pending shows no second card; it
returns the pending one.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from clio_agent.runtime import trace

#: Session metadata key holding pending detached offers across server restarts.
PENDING_OFFERS_KEY = "pending_detached_offers"
#: Detached offer intents that persist across restarts (never ``values`` or waited cards).
_DURABLE_INTENTS = frozenset({"add_plugin", "enable"})
_LOCK = threading.RLock()

#: Typed outcome: the card is on screen and the turn goes on.
OFFER_SHOWN = "plugin_offer_shown"
#: Typed outcome: the same offer's card is already pending in this conversation.
OFFER_PENDING = "plugin_offer_pending"
#: Typed: the person answered a card the turn did not wait for.
OFFER_ANSWERED = "plugin_offer_answered_later"


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _target(row: Mapping[str, Any]) -> str:
    return str(row.get("connector_id") or row.get("plugin_id") or "")


def _safe_offered_values(found: Any, raw: Any) -> dict[str, str]:
    """Filter agent-offered values to non-secret, currently agent-settable plain strings."""

    if found is None or not isinstance(raw, Mapping):
        return {}
    from clio_agent.gact import connector_offer_values  # noqa: PLC0415

    kept: dict[str, str] = {}
    for key, value in raw.items():
        if not isinstance(key, str) or not isinstance(value, str):
            continue
        validated, refusal = connector_offer_values.validate(found, {key: value})
        if refusal is None:
            kept.update(validated)
    return kept


def _durable_record(row: Mapping[str, Any]) -> dict[str, Any] | None:
    """Minimal sanitized record persisted in session metadata (no secrets, form inputs or waiters)."""

    intent = str(row.get("intent") or "").strip()
    offer_id = str(row.get("id") or "").strip()
    session_id = str(row.get("session_id") or "").strip()
    if (
        not row.get("detached")
        or row.get("status") != "pending"
        or intent not in _DURABLE_INTENTS
        or not offer_id
        or not session_id
    ):
        return None
    record: dict[str, Any] = {
        "id": offer_id,
        "session_id": session_id,
        "intent": intent,
        "tool_name": str(row.get("tool_name") or "offer_plugin"),
        "invocation_id": str(row.get("invocation_id") or ""),
        "reason": str(row.get("reason") or "").strip(),
        "created_at": str(row.get("created_at") or _now()),
    }
    if intent == "add_plugin":
        plugin_id = str(row.get("plugin_id") or "").strip()
        if not plugin_id:
            return None
        record["plugin_id"] = plugin_id
        record["plugin_ref"] = str(row.get("plugin_ref") or "").strip()
        return record
    connector_id = str(row.get("connector_id") or "").strip()
    if not connector_id:
        return None
    from clio_agent.connectors import state  # noqa: PLC0415

    found = state.all_entries().get(connector_id)
    if found is None:
        return None
    record["connector_id"] = found.id
    offered = _safe_offered_values(found, row.get("offered_values"))
    if offered:
        record["offered_values"] = offered
    return record


def _write_records(
    app: Any, session_id: str, records: list[dict[str, Any]], *, current: Any
) -> None:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    if sessions is None or records == current:
        return
    sessions.update(session_id, metadata_patch={PENDING_OFFERS_KEY: records})


def persist_pending(app: Any, row: Mapping[str, Any]) -> None:
    """Persist a pending detached offer in its owning session's metadata."""

    record = _durable_record(row)
    if record is None:
        return
    session_id = record["session_id"]
    with _LOCK:
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        session = sessions.get(session_id) if sessions is not None else None
        if session is None:
            return
        meta = session.metadata if isinstance(session.metadata, Mapping) else {}
        current = meta.get(PENDING_OFFERS_KEY)
        existing = (
            [dict(item) for item in current if isinstance(item, Mapping)]
            if isinstance(current, list)
            else []
        )
        target = _target(record)
        updated = [
            item
            for item in existing
            if str(item.get("id") or "") != record["id"]
            and not (str(item.get("intent") or "") == record["intent"] and _target(item) == target)
        ]
        updated.append(record)
        _write_records(app, session_id, updated, current=current)


def clear_pending(app: Any, session_id: str, offer_id: str) -> None:
    """Remove a resolved or cancelled detached offer from its owning session's metadata."""

    if not session_id or not offer_id:
        return
    with _LOCK:
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        session = sessions.get(session_id) if sessions is not None else None
        if session is None:
            return
        meta = session.metadata if isinstance(session.metadata, Mapping) else {}
        current = meta.get(PENDING_OFFERS_KEY)
        if not isinstance(current, list):
            return
        updated = [
            dict(item)
            for item in current
            if isinstance(item, Mapping) and str(item.get("id") or "") != offer_id
        ]
        _write_records(app, session_id, updated, current=current)


def _hydrate_record(
    app: Any, session_id: str, raw: Any
) -> tuple[str, dict[str, Any] | None, dict[str, Any] | None, str]:
    """Revalidate one persisted detached offer against live eligibility and build its passive row."""

    if not isinstance(raw, Mapping):
        return "drop", None, None, "malformed_record"
    offer_id = str(raw.get("id") or "").strip()
    owner = str(raw.get("session_id") or "").strip()
    intent = str(raw.get("intent") or "").strip()
    if not offer_id or owner != session_id or intent not in _DURABLE_INTENTS:
        return "drop", None, None, "invalid_or_foreign_owner"
    from clio_agent.gact import connector_offer, plugin_offer, unattended  # noqa: PLC0415

    if unattended.is_unattended(app, session_id):
        return "drop", None, None, "unattended_session"
    created_at = str(raw.get("created_at") or _now())
    reason = str(raw.get("reason") or "").strip()
    invocation_id = str(raw.get("invocation_id") or "")
    tool_name = str(raw.get("tool_name") or plugin_offer.TOOL_NAME)

    if intent == plugin_offer.INTENT:
        plugin_id = str(raw.get("plugin_id") or "").strip()
        plugin_ref = str(raw.get("plugin_ref") or "").strip()
        if not plugin_id or not plugin_ref:
            return "drop", None, None, "missing_plugin_identity"
        from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

        plugin_service(app).ready()
        here = plugin_offer._here(app, session_id)
        if here is None:
            return "skip", None, None, "agent_unresolved"
        if plugin_id in here:
            return "drop", None, None, "already_in_conversation"
        rec = next(
            (
                item
                for item in plugin_offer.library(app)
                if item.id == plugin_id and plugin_offer._ref(item) == plugin_ref
            ),
            None,
        )
        if rec is None:
            return "drop", None, None, "plugin_ineligible"
        resolved_ref = plugin_offer._ref(rec)
        _refs, ref, agent_name = connector_offer.session_agent(app, session_id)
        rebuilt: dict[str, Any] = {
            "id": offer_id,
            "intent": plugin_offer.INTENT,
            "session_id": session_id,
            "connector_id": "",
            "connector_name": rec.id,
            "plugin_id": rec.id,
            "plugin_ref": resolved_ref,
            "description": plugin_offer.summary(rec.description),
            "reason": reason,
            "agent_ref": ref,
            "agent_name": agent_name,
            "tool_name": tool_name,
            "invocation_id": invocation_id,
            "missing": [],
            "status": "pending",
            "detached": True,
            "created_at": created_at,
        }
        canonical: dict[str, Any] = {
            "id": offer_id,
            "session_id": session_id,
            "intent": plugin_offer.INTENT,
            "tool_name": tool_name,
            "invocation_id": invocation_id,
            "reason": reason,
            "created_at": created_at,
            "plugin_id": rec.id,
            "plugin_ref": resolved_ref,
        }
        return "ok", rebuilt, canonical, ""

    connector_id = str(raw.get("connector_id") or "").strip()
    if not connector_id:
        return "drop", None, None, "missing_connector_id"
    from clio_agent.connectors import desktop_availability, state  # noqa: PLC0415
    from clio_agent.gact import (  # noqa: PLC0415
        connector_offer_values,
        connector_values,
    )
    from clio_agent.gact import (
        connectors_service as service,
    )

    found = state.all_entries().get(connector_id)
    if found is None:
        return "drop", None, None, "connector_not_found"
    if desktop_availability.unavailable(found) is not None:
        return "drop", None, None, "connector_unavailable_on_desktop"
    here_connectors = connector_offer.conversation_connectors(app, session_id)
    if here_connectors is None:
        return "skip", None, None, "agent_unresolved"
    choice = state.choice(found.id)
    if bool(here_connectors.get(found.id)) and choice.enabled:
        return "drop", None, None, "already_enabled_in_conversation"
    safe_offered = _safe_offered_values(found, raw.get("offered_values"))
    effective_choice = connector_values.session_choice(app, session_id, found)
    _refs, ref, agent_name = connector_offer.session_agent(app, session_id)
    rebuilt = {
        "id": offer_id,
        "intent": "enable",
        "session_id": session_id,
        "connector_id": found.id,
        "connector_name": found.name,
        "description": found.description,
        "reason": reason,
        "agent_ref": ref,
        "agent_name": agent_name,
        "connector_enabled": choice.enabled,
        "tool_name": tool_name,
        "invocation_id": invocation_id,
        "missing": connector_offer_values.with_offered(
            [
                service.need_row(found, effective_choice, need)
                for need in found.needs
                if need.kind != "sign-in"
            ],
            safe_offered,
        ),
        "offered_values": safe_offered,
        "asks_sign_in": any(need.kind == "sign-in" for need in found.needs),
        "status": "pending",
        "detached": True,
        "created_at": created_at,
    }
    canonical = {
        "id": offer_id,
        "session_id": session_id,
        "intent": "enable",
        "tool_name": tool_name,
        "invocation_id": invocation_id,
        "reason": reason,
        "created_at": created_at,
        "connector_id": found.id,
    }
    if safe_offered:
        canonical["offered_values"] = safe_offered
    return "ok", rebuilt, canonical, ""


def restore_pending(
    app: Any, session_id: str, *, publish_pruned: bool = False
) -> list[dict[str, Any]]:
    """Hydrate still-eligible persisted detached offers into memory and prune stale ones."""

    if not session_id:
        return []
    from clio_agent.gact.connector_setup import _events, _publish, _rows  # noqa: PLC0415

    with _LOCK:
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        session = sessions.get(session_id) if sessions is not None else None
        if session is None:
            return []
        meta = session.metadata if isinstance(session.metadata, Mapping) else {}
        raw_records = meta.get(PENDING_OFFERS_KEY)
        if not raw_records:
            return []
        if not isinstance(raw_records, list):
            _write_records(app, session_id, [], current=raw_records)
            return []

        rows = _rows(app)
        events = _events(app)
        kept: list[dict[str, Any]] = []
        restored: list[dict[str, Any]] = []
        seen_ids: set[str] = set()
        seen_targets: set[tuple[str, str]] = set()

        for entry in raw_records:
            offer_id = str(entry.get("id") or "").strip() if isinstance(entry, Mapping) else ""
            existing = rows.get(offer_id) if offer_id else None
            if existing is not None:
                if existing.get("session_id") != session_id or not existing.get("detached"):
                    trace.event(
                        "TOOLS",
                        "plugin_offer_restore_dropped session=%s id=%s reason=foreign_card",
                        session_id,
                        offer_id,
                    )
                    continue
                if existing.get("status") != "pending" or offer_id in events:
                    trace.event(
                        "TOOLS",
                        "plugin_offer_restore_dropped session=%s id=%s reason=already_resolved",
                        session_id,
                        offer_id,
                    )
                    continue
            outcome, rebuilt, canonical, reason = _hydrate_record(app, session_id, entry)
            # Add changes the resolution before the responder publishes its receipt. A
            # simultaneous interaction refresh must not prune the row out from under it.
            if existing is not None and existing.get("responding"):
                kept.append(dict(entry))
                continue
            if outcome == "drop":
                trace.event(
                    "TOOLS",
                    "plugin_offer_restore_dropped session=%s id=%s reason=%s",
                    session_id,
                    offer_id,
                    reason,
                )
                if (
                    existing is not None
                    and existing.get("detached")
                    and existing.get("status") == "pending"
                    and offer_id not in events
                ):
                    popped = rows.pop(offer_id, None)
                    if publish_pruned and popped is not None:
                        _publish(
                            app,
                            "connector.setup.resolved",
                            {**popped, "status": "cancelled", "updated_at": _now()},
                        )
                continue
            if outcome == "skip":
                trace.event(
                    "TOOLS",
                    "plugin_offer_restore_skipped session=%s id=%s reason=%s",
                    session_id,
                    offer_id,
                    reason,
                )
                if isinstance(entry, Mapping):
                    kept.append(dict(entry))
                continue
            assert rebuilt is not None and canonical is not None
            target = _target(rebuilt)
            target_key = (str(rebuilt["intent"]), target)
            conflict = any(
                row.get("session_id") == session_id
                and row.get("status") == "pending"
                and _target(row) == target
                and row.get("id") != offer_id
                for row in list(rows.values())
            )
            if offer_id in seen_ids or target_key in seen_targets or conflict:
                trace.event(
                    "TOOLS",
                    "plugin_offer_restore_dropped session=%s id=%s reason=duplicate_pending_target",
                    session_id,
                    offer_id,
                )
                continue
            seen_ids.add(offer_id)
            seen_targets.add(target_key)
            if existing is None:
                rows[offer_id] = rebuilt
                trace.event(
                    "TOOLS",
                    "plugin_offer_restored target=%s session=%s id=%s",
                    target,
                    session_id,
                    offer_id,
                )
            else:
                for field in (
                    "connector_name",
                    "description",
                    "agent_ref",
                    "agent_name",
                    "missing",
                    "connector_enabled",
                    "asks_sign_in",
                    "offered_values",
                ):
                    if field in rebuilt:
                        existing[field] = rebuilt[field]
            kept.append(canonical)
            restored.append(rows[offer_id])

        _write_records(app, session_id, kept, current=raw_records)
        return restored


def restore_pending_safely(
    app: Any, session_id: str, *, publish_pruned: bool = False
) -> list[dict[str, Any]]:
    """Restore persisted detached offers, logging structured degradation if stores are unreadable."""

    from clio_agent.connectors.state import ConnectorStateError  # noqa: PLC0415
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    try:
        return restore_pending(app, session_id, publish_pruned=publish_pruned)
    except (StoreError, ConnectorStateError, OSError, RuntimeError, ValueError) as exc:
        trace.event(
            "TOOLS",
            "plugin_offer_restore_failed session=%s error=%s",
            session_id,
            type(exc).__name__,
        )
        return []


def pending_offer(app: Any, session_id: str, target: str) -> dict[str, Any] | None:
    """The pending offer card of ``target`` in this conversation, if one is on screen."""

    from clio_agent.gact.connector_setup import OFFER_INTENTS, _rows  # noqa: PLC0415

    restore_pending_safely(app, session_id)
    for row in list(_rows(app).values()):
        if (
            row["session_id"] == session_id
            and row.get("intent") in OFFER_INTENTS
            and row["status"] == "pending"
            and _target(row) == target
        ):
            return row
    return None


def show(app: Any, row: dict[str, Any]) -> dict[str, Any]:
    """Put ``row`` on screen without waiting; the result the tool returns."""

    from clio_agent.gact.connector_setup import _publish, _rows  # noqa: PLC0415

    with _LOCK:
        row["detached"] = True
        _rows(app)[row["id"]] = row
        persist_pending(app, row)
    _publish(app, "connector.setup.requested", row)
    trace.event(
        "TOOLS",
        "plugin_offer_shown target=%s session=%s",
        _target(row),
        row["session_id"],
    )
    return shown_result(row, outcome=OFFER_SHOWN)


#: How much of the offered plugin's recorded server instructions the result carries.
INSTRUCTIONS_OPENING_CHARS = 1200


def offered_instructions(row: Mapping[str, Any]) -> str:
    """The opening of the instructions the offered plugin's servers last sent, else ""."""

    from clio_agent.plugins.recorded_instructions import plugin_instructions  # noqa: PLC0415

    texts: list[str] = []
    for plugin in dict.fromkeys(str(v) for v in (row.get("plugin_id"), _target(row)) if v):
        try:
            text = plugin_instructions(plugin).strip()
        except (OSError, ValueError) as exc:  # the offer stands without them
            trace.event("TOOLS", "plugin_offer_instructions_unread plugin=%s (%s)", plugin, exc)
            continue
        if text and text not in texts:
            texts.append(text)
    opening = "\n".join(texts)
    if len(opening) <= INSTRUCTIONS_OPENING_CHARS:
        return opening
    return opening[:INSTRUCTIONS_OPENING_CHARS].rsplit(" ", 1)[0] + " ..."


def shown_result(row: Mapping[str, Any], *, outcome: str) -> dict[str, Any]:
    """What the agent is told about a card on screen that the turn does not wait for."""

    name = str(row.get("connector_name") or _target(row))
    again = outcome == OFFER_PENDING
    description = str(row.get("description") or "").strip()
    instructions = offered_instructions(row)
    result: dict[str, Any] = {
        "outcome": outcome,
        "plugin": _target(row),
        "plugin_name": name,
        "reason": row.get("reason", ""),
        "offered": True,
    }
    if offered := row.get("offered_values"):  # the card shows these filled in (HS3)
        result["values_offered"] = dict(offered)
    if description:
        result["description"] = description
    if instructions:
        result["instructions"] = instructions
    said = " and ".join(
        part
        for part, present in (("description", description), ("instructions", instructions))
        if present
    )
    result["message"] = (
        f"The offer of {name} is {'already ' if again else ''}on screen for the person. "
        + (
            f"Its {said} here {'say' if ' and ' in said else 'says'} what it is for and how "
            "that work is done. "
            if said
            else ""
        )
        + f"While the offer waits, do not do {name}'s work some other way (a shell "
        "command, a script, another tool or a substitute you make): the person's answer "
        "decides how it is done. Go on only with the work that does not need it. If they "
        "add it, you are told, and its tools join when you offer it again."
    )
    return result


def _asked_for(app: Any, row: Mapping[str, Any]) -> str:
    """What a declined connector card had asked the person for and had no value for, as
    the sentence the waited-for offer's result carries; "" for a plugin or a full card."""

    from clio_agent.connectors import state  # noqa: PLC0415
    from clio_agent.gact import connector_offer_values as values  # noqa: PLC0415

    found = state.all_entries().get(str(row.get("connector_id") or ""))
    if found is None:
        return ""
    offered = dict(row.get("offered_values") or {})
    return values.unfilled_words(
        found, values.unfilled(app, str(row["session_id"]), found, offered)
    )


def answered_text(row: Mapping[str, Any], asked: str = "") -> str:
    """The note the agent gets when the person answers a card it did not wait for.

    ``asked`` is what a declined card had asked for and had no value for (:func:`_asked_for`).
    """

    name = str(row.get("connector_name") or _target(row))
    if row.get("status") == "submitted":
        shown = row.get("values_outcome")
        values = (
            f" Of the values you offered, kept: {', '.join(shown['kept']) or 'none'}; changed: "
            f"{', '.join(f'{k} to {v}' for k, v in shown['changed'].items()) or 'none'}; "
            f"cleared: {', '.join(shown['cleared']) or 'none'}."
            if shown
            else ""
        )
        return (
            f"The person added {name} ({_target(row)}), which you offered earlier in this "
            f"conversation (your reason: {row.get('reason') or 'none given'}).{values} Its skills "
            f"and instructions are in this conversation now; to use its tools in this turn, "
            f"call offer_plugin with plugin {_target(row)!r} again, which joins them. "
            "Use it where it improves what you have done or are doing."
        )
    return (
        f"The person chose not to add {name} ({_target(row)}), which you offered earlier "
        f"in this conversation. Nothing changed.{asked}"
    )


def tell_agent(app: Any, row: Mapping[str, Any]) -> None:
    """Send the answer of a card the turn did not wait for to the conversation's mail."""

    from clio_agent.arc.task_types import MailItem  # noqa: PLC0415

    history = getattr(app.state, "task_history", None)
    session_id = str(row["session_id"])
    if history is None:
        trace.event(
            "TOOLS",
            "%s undelivered reason=no_task_history target=%s session=%s",
            OFFER_ANSWERED,
            _target(row),
            session_id,
        )
        return
    asked = "" if row.get("status") == "submitted" else _asked_for(app, row)
    with history.serialized():
        content = history.write_content(session_id, answered_text(row, asked))
        history.record_mail(
            MailItem(
                id="mail_" + uuid4().hex,
                recipient_session=session_id,
                kind="attention",
                content=content,
                created_at=_now(),
            )
        )
    trace.event(
        "TOOLS",
        "%s status=%s target=%s session=%s",
        OFFER_ANSWERED,
        row.get("status"),
        _target(row),
        session_id,
    )
