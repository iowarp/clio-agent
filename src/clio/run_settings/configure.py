"""``configure``: other inputs for the agent's plugins, for an instance or a run.

``Chemist(configure=[ase(orca=Path("/opt/orca_6/orca"))])`` gives ``ase`` that input in place
of the class's. A nearer layer's inputs are merged over the ones behind it, input by input.
They reach the session's own servers and no other conversation (:mod:`clio.run_inputs`).
"""

from __future__ import annotations

from typing import Any

from clio import run_inputs
from clio.marketplace.objects import MarketplacePlugin
from clio.settings import SettingValue

SETTINGS = {"configure": "inputs of the agent's plugins, by calling each: [ase(orca=...)]"}


def check(name: str, value: Any) -> run_inputs.PluginInputs:
    if isinstance(value, dict):  # already merged from several layers
        return value
    if not isinstance(value, list | tuple):
        raise TypeError(f"{name} takes a list of plugins with their inputs; got {value!r}")
    for entry in value:
        if not isinstance(entry, MarketplacePlugin):
            raise TypeError(
                f"{name} takes plugins called with their inputs, such as "
                f"[ase(orca=...)]; got {entry!r}"
            )
        if not entry.given:
            raise ValueError(f"{name} names {entry.id} without an input: call it with one")
    return run_inputs.merged(value)


def combine(name: str, nearer: Any, farther: Any) -> run_inputs.PluginInputs:
    behind, ahead = check(name, farther), check(name, nearer)
    return {key: {**behind.get(key, {}), **ahead.get(key, {})} for key in {**behind, **ahead}}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("configure")
    if row is None or not row.value:
        return []
    given = [f"{plugin}({', '.join(values)})" for plugin, values in row.value.items()]
    return [("inputs", ", ".join(given), row.source)]


def show(name: str, value: run_inputs.PluginInputs) -> dict[str, dict[str, str]]:
    return run_inputs.shown(value)
