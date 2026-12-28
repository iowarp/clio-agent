"""``subagent_models``: the model of each subagent the main agent starts without naming one.

The keys are subagents (``delegation.subagents.explore``), peers (``ClioCoder``) or the ids
the agent starts them by; the values are models, or :data:`~clio.policy.Main` for the main
agent's. A nearer layer's dict is merged into the ones behind it, key by key.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio.external import ExternalAgent
from clio.marketplace.objects import SubagentRef
from clio.policy import Main
from clio.run_settings import Run, _session
from clio.settings import SettingValue
from clio.subagent import Subagent

SETTINGS = {"subagent_models": "the model of each subagent, by subagent"}
SESSION_KEYS = ("fleet.subagents",)


def _by_id(name: str, value: Any) -> dict[str, Any]:
    if not isinstance(value, Mapping):
        raise TypeError(f"{name} takes a dict of subagent to model; got {value!r}")
    models: dict[str, Any] = {}
    for key, model in value.items():
        if isinstance(key, SubagentRef):
            subagent = key.name
        elif isinstance(key, Subagent):
            subagent = key.id
        elif isinstance(key, type) and issubclass(key, ExternalAgent) and key.subagent:
            subagent = key.subagent
        elif isinstance(key, str) and key.strip():
            subagent = key
        else:
            raise TypeError(
                f"a key of {name} is a subagent (delegation.subagents.explore), a peer "
                f"(ClioCoder) or the id it is started by; got {key!r}"
            )
        if subagent in models:
            raise ValueError(f"{name} names the subagent {subagent!r} twice")
        models[subagent] = (
            model if model is Main else _session.helper_model(f"{name}[{subagent!r}]", model)
        )
    return models


def check(name: str, value: Any) -> dict[str, Any]:
    return _by_id(name, value)


def combine(name: str, nearer: Any, farther: Any) -> dict[str, Any]:
    return {**_by_id(name, farther), **_by_id(name, nearer)}


def before_session(run: Run, given: dict[str, Any]) -> None:
    models = (given.get("subagent_models") or {}).values()
    # Two subagents on one model are one question to the server.
    for model in {_session.model_ref(m): m for m in models if m is not Main}.values():
        _session.check_reachable(run, model, "subagent_models")


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    models = given.get("subagent_models") or {}
    wire = {
        subagent: "main" if model is Main else _session.model_wire(model)
        for subagent, model in models.items()
    }
    return _session.block({"fleet.subagents": wire} if wire else {})


def server_values(run: Run) -> dict[str, Any]:
    models = _session.effective(run, "fleet.subagents")
    return {"subagent_models": {key: _session.shown(model) for key, model in models.items()}}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("subagent_models")
    if row is None or not row.value:
        return []
    models = show("subagent_models", row.value)
    return [("subagents", ", ".join(f"{key}: {ref}" for key, ref in models.items()), row.source)]


def show(name: str, value: dict[str, Any]) -> dict[str, str]:
    return {key: "main" if m is Main else _session.model_ref(m) for key, m in value.items()}
