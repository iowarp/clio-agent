"""``sampling``: temperature, seed and the like, for the agent and its subagents
(:class:`Sampling`)."""

from __future__ import annotations

from typing import Any

from clio.policy import Sampling
from clio.run_settings import Run, _session
from clio.settings import SettingValue

SETTINGS = {"sampling": "how the model picks its words (Sampling)"}
SESSION_KEYS = ("sampling",)


def check(name: str, value: Any) -> Sampling:
    if not isinstance(value, Sampling):
        raise TypeError(f"{name} takes Sampling(temperature=..., seed=...); got {value!r}")
    return value


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    values = given["sampling"].to_dict() if given.get("sampling") else {}
    return _session.block({"sampling": values} if values else {})


def server_values(run: Run) -> dict[str, Any]:
    return {"sampling": _session.effective(run, "sampling")}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("sampling")
    values = row.value.to_dict() if row is not None and row.value else {}
    if row is None or not values:
        return []
    return [
        ("sampling", ", ".join(f"{key} {value:g}" for key, value in values.items()), row.source)
    ]


def show(name: str, value: Sampling) -> dict[str, float | int]:
    return value.to_dict()
