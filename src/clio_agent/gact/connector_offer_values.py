"""Values an offer carries, and an offer in a run with nobody to answer (HS3, HS6).

``offer_plugin(plugin, reason, values={need: value})`` lets the agent fill the agent-settable
needs of the connector it offers. The values are checked as ``set_connector_value`` checks
them (:func:`clio_agent.gact.connectors_service.check_values` with ``by_agent=True``), so an
offer cannot carry a secret, a sign-in, an unknown need or a need the person alone sets. They
are shown on the card (each need row has ``offered``) and kept on the card row
(``offered_values``): the card sends back only what the person *changed*, so on Add the values
applied are the offered ones with what the person sent over them, an empty string clearing an
offered value. Nothing starts, probes or restarts a server before Add.

In a script run (:mod:`clio_agent.gact.unattended`) no card is shown: an offer that a person
would have to answer returns ``unattended_no_person`` at once and is recorded on the run's
root. An offer for a connector that is on and complete just adds it to the conversation.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from typing import Any

from clio_agent.gact import unattended

#: Typed error: ``values`` given where no connector's needs can take them.
VALUES_NOT_APPLICABLE = "offer_values_not_applicable"
#: Typed error: ``values`` for a need the ``needs`` argument did not ask for.
VALUES_NOT_ASKED = "offer_values_not_asked"
#: Typed refusal: nobody is there to answer the card (a script run).
NO_PERSON = unattended.REASON_NO_PERSON


def not_applicable(why: str) -> dict[str, Any]:
    """The typed argument error for ``values`` that cannot apply (``why`` says where)."""

    return {
        "error": VALUES_NOT_APPLICABLE,
        "message": f"values only fill a connector's needs when {why}; they were not offered.",
    }


def settable(found: Any) -> list[dict[str, Any]]:
    """The needs an offer may fill: ``[{key, label, required}]``, keys and labels only.

    The agent cannot guess a need's key (the label is what a person reads), so every place
    that shows it a connector it could offer, and the refusal of a key it got wrong, names
    these. A secret, a sign-in and a need only the person sets are not among them.
    """

    return [
        {"key": need.key, "label": need.label, "required": bool(need.required)}
        for need in found.needs
        if need.agent_settable and need.kind not in ("sign-in", "secret")
    ]


def validate(found: Any, values: Mapping[str, Any]) -> tuple[dict[str, str], dict[str, Any] | None]:
    """``(offered, refusal)``: the checked values, or the typed refusal that ends the offer.

    The refusal is :func:`clio_agent.gact.connectors_service.check_values`'s own code and
    sentence (a secret, a sign-in, an unknown key, a need the agent may not set, a value that
    is not valid), with no card.
    """

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415

    try:
        plain, _secret = service.check_values(found, values, by_agent=True)
    except service.ConnectorError as exc:
        can = settable(found)
        listed = "; ".join(f"{row['key']} ({row['label']})" for row in can) if can else None
        return {}, {
            "refusal": exc.code,
            "connector": found.id,
            "connector_name": found.name,
            "values_refused": sorted(str(key) for key in values),
            "settable": can,
            "message": f"{exc} "
            + (
                f"The values you can offer for {found.name} are, by key: {listed}."
                if listed
                else f"{found.name} has no value you can offer; the person sets them."
            )
            + " Nothing was offered.",
        }
    return {key: value for key, value in plain.items() if value}, None


def with_offered(rows: list[dict[str, Any]], offered: Mapping[str, str]) -> list[dict[str, Any]]:
    """The card's need rows, each with an offered value carrying ``offered``."""

    return [
        {**row, "offered": offered[row["key"]]} if row["key"] in offered else row for row in rows
    ]


def applied(offered: Mapping[str, str], sent: Mapping[str, Any]) -> dict[str, Any]:
    """The values Add applies: the offered ones, over which what the person sent goes."""

    return {**offered, **sent}


def outcome(offered: Mapping[str, str], sent: Mapping[str, Any]) -> dict[str, Any]:
    """What became of each offered value: kept, changed (to what) or cleared."""

    cleared = sorted(key for key in offered if key in sent and sent[key] in (None, ""))
    changed = {
        key: str(sent[key]).strip()
        for key in offered
        if key in sent and sent[key] not in (None, "") and str(sent[key]).strip() != offered[key]
    }
    kept = [key for key in offered if key not in cleared and key not in changed]
    return {"offered": dict(offered), "kept": sorted(kept), "changed": changed, "cleared": cleared}


def words(found_name: str, labels: Mapping[str, str], shown: Mapping[str, Any]) -> str:
    """One sentence for the result: which offered values stood and which the person changed."""

    parts = []
    if shown["kept"]:
        parts.append(
            "kept " + ", ".join(f"{labels[k]} = {shown['offered'][k]}" for k in shown["kept"])
        )
    if shown["changed"]:
        parts.append(
            "changed "
            + ", ".join(
                f"{labels[k]} to {v} (offered {shown['offered'][k]})"
                for k, v in shown["changed"].items()
            )
        )
    if shown["cleared"]:
        parts.append("cleared " + ", ".join(labels[k] for k in shown["cleared"]))
    return f"Of the values offered for {found_name}, the person " + "; ".join(parts) + "."


# ------------------------------------------------------------- a run with nobody there


def _absent(app: Any, session_id: str, found: Any, offered: Mapping[str, str]) -> list[Any]:
    """The required needs still without a value here once ``offered`` is applied (a
    sign-in is asked for at the first call, never here)."""

    from clio_agent.gact import connectors_service as service  # noqa: PLC0415
    from clio_agent.gact.connector_values import session_choice  # noqa: PLC0415

    choice = session_choice(app, session_id, found)
    choice = dataclasses.replace(choice, values={**choice.values, **offered})
    return [need for need in service.missing(found, choice) if need.kind != "sign-in"]


def unfilled(
    app: Any, session_id: str, found: Any, offered: Mapping[str, str]
) -> list[dict[str, Any]]:
    """What the card asked a person for and had no value for: ``[{key, label, help,
    agent_settable}]``, the required needs (a sign-in is not on the card) still empty once
    ``offered`` is applied. ``agent_settable`` is whether an offer's ``values`` may fill it:
    a secret never is."""

    can = {row["key"] for row in settable(found)}
    return [
        {
            "key": need.key,
            "label": need.label,
            "help": need.help,
            "agent_settable": need.key in can,
        }
        for need in _absent(app, session_id, found, offered)
    ]


def unfilled_words(found: Any, rows: list[dict[str, Any]]) -> str:
    """One sentence for a result that ends with the card unanswered: what it asked for and
    had no value for, which of it the agent may set, and the entry's own ``requires``."""

    if not rows:
        return ""
    asked = [
        f"{row['label']} (key `{row['key']}`)"
        + (
            ", which you may set by offering with `values`"
            if row["agent_settable"]
            else ", which only the person can give"
        )
        for row in rows
    ]
    said = f" Its card asked them for a value it did not have: {'; '.join(asked)}."
    return said + (f" {found.requires}" if found.requires else "")


def unattended_refusal(
    app: Any, session_id: str, found: Any, reason: str, offered: Mapping[str, str]
) -> dict[str, Any] | None:
    """The refusal for an offer a person would have to answer, else ``None`` (add it).

    A person has to answer when the connector is not on, or is on and still needs a value
    the offered ones do not give. It is recorded on the run's root.
    """

    from clio_agent.gact.connector_values import session_choice  # noqa: PLC0415

    if not session_choice(app, session_id, found).enabled:
        todo = [f"add {found.name} in a conversation (Extensions, or accept an offer for it)"]
        absent: list[Any] = []
    else:
        absent = _absent(app, session_id, found, offered)
        if not absent:
            return None
        todo = [f"give {found.name} {', '.join(need.label for need in absent)}"]
    if found.outside_sandbox:
        todo.append(
            f"allow {found.name}'s server to run outside CLIO's sandbox when asked "
            "(its declaration says it needs that)"
        )
    why = "A person has to " + ", and ".join(todo) + "."
    unattended.record_refused(app, session_id, found.id, why)
    return {
        "refusal": NO_PERSON,
        "connector": found.id,
        "connector_name": found.name,
        "reason": reason,
        "needs_missing": [need.key for need in absent],
        "message": f"{found.name} was not added: this run was started from a script and nobody "
        f"is there to answer the offer. {why} Then run this again.",
    }


__all__ = [
    "NO_PERSON",
    "VALUES_NOT_APPLICABLE",
    "VALUES_NOT_ASKED",
    "applied",
    "not_applicable",
    "outcome",
    "settable",
    "unattended_refusal",
    "unfilled",
    "unfilled_words",
    "validate",
    "with_offered",
    "words",
]
