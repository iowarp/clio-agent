"""``max_turns`` and ``max_budget_usd``: what a run may use, over its whole session tree.
``timeout`` is kept by the client and so belongs to :mod:`clio.running`."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run, positive
from clio.settings import SettingValue

SETTINGS = {
    "max_turns": "the most model steps a run may take",
    "max_budget_usd": "the most a run may spend",
}
FIXED = ("max_turns", "max_budget_usd")


def check(name: str, value: Any) -> int | float:
    return positive(name, value, whole=name == "max_turns")


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    return {name: value for name, value in given.items() if value is not None}


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    limits = run.session.session.metadata.get("run_limits") or {}
    return {name: limits.get(name) for name in SETTINGS}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    texts = {"max_turns": "{} turns", "max_budget_usd": "${:.2f}"}
    kept = {name: row for name, row in settings.items() if row.value is not None}
    if not kept:
        return []
    sources = dict.fromkeys(row.source for row in kept.values())
    text = ", ".join(texts[name].format(row.value) for name, row in kept.items())
    return [("limits", text, ", ".join(sources))]
