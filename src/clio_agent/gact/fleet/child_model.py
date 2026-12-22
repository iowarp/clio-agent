"""Choose a child session's model from its parent, its resolution and the caller's ask."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any

from clio.model import Requires
from clio_agent.gact.fleet.entries import FleetEntry, project_fleet
from clio_agent.gact.fleet.selection import (
    MODEL_CHOICE_KEY,
    ChoiceSource,
    ModelChoice,
    ModelSelectionRefused,
    choose_model,
)

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.sessions import Session
    from clio_agent.plugins.resolve import Resolution


def fleet_entries(app: "FastAPI", *, needed: bool) -> list[FleetEntry]:
    """The fleet's entries from the provider catalog the server last read.

    Raises:
        ModelSelectionRefused: ``model_catalog_not_read`` when a choice needs the
            fleet and the server has not read its provider catalog yet.
    """

    catalog = getattr(app.state, "provider_catalog", None)
    if not isinstance(catalog, dict):
        if needed:
            raise ModelSelectionRefused(
                "model_catalog_not_read",
                "the server has not read its provider catalog yet; retry in a moment",
            )
        return []
    return project_fleet(catalog)[1]


def caller_model(app: "FastAPI", parent: "Session") -> dict[str, str]:
    """The model the caller runs on: its pinned model, else the server's active one."""

    model = dict(parent.model or {})
    if model.get("provider_id") and model.get("model_id"):
        return {"provider_id": model["provider_id"], "model_id": model["model_id"]}
    from clio_agent.gact.providers.config import _active_lm_model_ref  # noqa: PLC0415

    active = _active_lm_model_ref(app)
    return {"provider_id": active["provider_id"], "model_id": active["model_id"]}


def choose_child_model(
    app: "FastAPI",
    parent: "Session",
    child: "Resolution",
    *,
    explicit: str,
    same_agent: bool,
    chooser: ChoiceSource = "explicit",
    target: str = "",
) -> ModelChoice:
    """The child's model choice; ``same_agent`` (a flow run of the caller's own agent)
    skips preferences, since the caller already runs that agent. ``chooser`` is
    who named ``explicit`` (``"person"`` for a model the person picked). ``target`` is the
    id the caller spawned, which the session's ``fleet.subagents`` may name a model for."""

    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    named = session_value("fleet.subagents", session_id=parent.id, app=app) or {}
    setting = None if same_agent else named.get(target)
    section: dict[str, Any] = dict(getattr(child, "model", None) or {})
    chain = [] if same_agent else list(section.get("prefers_chain") or [])
    needed = bool(explicit.strip() or setting or chain or section.get("requires"))
    return choose_model(
        fleet_entries(app, needed=needed),
        explicit=explicit,
        prefers_chain=chain,
        requires=Requires.from_dict(section.get("requires") or {}),
        attribution=dict(section.get("attribution") or {}),
        inherited=caller_model(app, parent),
        explicit_source=chooser,
        setting=setting,
        session_id=parent.id,
        app=app,
    )


def accepted_model(app: "FastAPI", accepted: dict[str, Any]) -> dict[str, Any]:
    """``{"model": <model_choice>}`` for an accepted spawn, so the caller sees which
    model its child runs on and why; empty when nothing was accepted."""

    from clio_agent.gact.fleet.selection import MODEL_CHOICE_KEY  # noqa: PLC0415

    session = app.state.sessions.get(str(accepted.get("session_id") or ""))
    choice = (getattr(session, "metadata", None) or {}).get(MODEL_CHOICE_KEY)
    return {"model": choice} if choice else {}


async def warm_model_catalog(app: "FastAPI") -> None:
    """Read the provider catalog once if the server has not yet, so a child's model
    can be checked. A provider that cannot be reached is a row of the catalog, not
    an error; anything else that fails the read fails the spawn with its cause."""

    if isinstance(getattr(app.state, "provider_catalog", None), dict):
        return
    from clio_agent.gact.provider_catalog_snapshot import read_catalog  # noqa: PLC0415

    await read_catalog(app)


def recorded_choice(app: Any, child_session_id: str) -> dict[str, Any] | None:
    """The ``model_choice`` a child session recorded when it was created, if any."""

    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(child_session_id) if sessions is not None and child_session_id else None
    choice = (getattr(session, "metadata", None) or {}).get(MODEL_CHOICE_KEY)
    return dict(choice) if isinstance(choice, dict) else None


__all__ = [
    "accepted_model",
    "caller_model",
    "choose_child_model",
    "fleet_entries",
    "recorded_choice",
    "warm_model_catalog",
]
