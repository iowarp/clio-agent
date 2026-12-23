"""``tool_policy``: which tools the agent may call, itself or from code (:class:`ToolPolicy`)."""

from __future__ import annotations

from typing import Any

from clio.policy import ToolPolicy
from clio.run_settings import Run, _session
from clio.settings import SettingValue

SETTINGS = {"tool_policy": "which tools the agent may call, and how (ToolPolicy)"}
SESSION_KEYS = ("tools.callers", "tools.permissions")


def check(name: str, value: Any) -> ToolPolicy:
    if not isinstance(value, ToolPolicy):
        raise TypeError(f"{name} takes ToolPolicy(model=..., code=..., deny=[...]); got {value!r}")
    return value


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    policy = given.get("tool_policy")
    return _session.block(policy.to_settings()) if policy else {}


def server_values(run: Run) -> dict[str, Any]:
    rows = {key: _session.effective(run, key) for key in ("tools.callers", "tools.permissions")}
    return {"tool_policy": {key: value for key, value in rows.items() if value}}


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    row = settings.get("tool_policy")
    return [("tools", str(row.value), row.source)] if row is not None and row.value else []


def show(name: str, value: ToolPolicy) -> Any:
    return value.to_settings()
