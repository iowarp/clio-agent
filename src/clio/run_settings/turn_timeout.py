"""``turn_timeout``: how long a turn may show no progress before the server stops it.
``timeout`` is the other limit: the most a whole run may take."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run, _session, positive
from clio.settings import SettingValue

SETTINGS = {"turn_timeout": "the most seconds a turn may go without progress"}
SESSION_KEYS = ("limits.turn_timeout_s",)


def check(name: str, value: Any) -> int | float:
    return positive(name, value)


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    if "turn_timeout" not in given:
        return {}
    # The server writes "no limit" as 0.
    return _session.block({"limits.turn_timeout_s": given["turn_timeout"] or 0})


def server_values(run: Run) -> dict[str, Any]:
    return {"turn_timeout": _session.effective(run, "limits.turn_timeout_s") or None}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("turn_timeout")
    if row is None:
        return []
    text = "no limit" if row.value is None else f"{row.value:g} s without progress"
    return [("turn limit", text, row.source)]
