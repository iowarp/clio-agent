"""``fast_model``: the model of CLIO's helper work, such as titles, judging a goal and
the explorer. Unset, it is the server's choice, else the fast model of the main account."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run, _session
from clio.settings import SettingValue

SETTINGS = {"fast_model": "the model of CLIO's helper work"}
SESSION_KEYS = ("fleet.fast",)


def check(name: str, value: Any) -> Any:
    return _session.helper_model(name, value)


def before_session(run: Run, given: dict[str, Any]) -> None:
    if given.get("fast_model") is not None:
        _session.check_reachable(run, given["fast_model"], "fast_model")


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    model = given.get("fast_model")
    return _session.block({"fleet.fast": _session.model_wire(model)} if model else {})


def server_values(run: Run) -> dict[str, Any]:
    return {"fast_model": _session.shown(_session.effective(run, "fleet.fast"))}


def banner_values(run: Run) -> dict[str, Any]:
    return {"fast_model": _session.shown(_session.for_new_session(run, "fleet.fast"))}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("fast_model")
    if row is None or row.value is None:
        return []
    text = row.value if isinstance(row.value, str) else _session.model_ref(row.value)
    return [("fast model", text, row.source)]


def show(name: str, value: Any) -> str:
    return _session.model_ref(value)
