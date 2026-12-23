"""``sandbox``: whether what the agent runs stays inside the operating system's write fence.

The fence is on or off for a whole server, decided when it starts, so this is a launch
setting. ``sandbox=False`` runs on a server started without it; ``sandbox=True`` asks for
one that has it, and stops where this machine cannot enforce one.
"""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run
from clio.settings import SettingValue

_READ_TIMEOUT_S = 180.0
SETTINGS = {"sandbox": "whether commands are fenced into the workspace (True or False)"}


def check(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} is True or False; got {value!r}")
    return value


def launch_settings(given: dict[str, Any]) -> dict[str, Any]:
    from clio_agent.client.launch import SANDBOX_KEY  # noqa: PLC0415

    asked = given.get("sandbox")
    return {} if asked is None else {SANDBOX_KEY: asked}


def launched(run: Run, given: dict[str, Any]) -> None:
    """Put the fence's real state in the run's settings, whoever chose it.

    Raises:
        ServerSetupError: The run asks for the fence and this server has none.
    """

    from clio_agent.client.connection import ServerSetupError  # noqa: PLC0415

    # A server still busy with its own start can take a while over its first answers.
    row = run.client._request("GET", "/v1/system/sandbox", timeout=_READ_TIMEOUT_S).json()
    if given.get("sandbox") is True and not row.get("active"):
        raise ServerSetupError(
            f"{run.agent.__name__} asks for sandbox=True, and this server's commands run "
            f"without a write fence: {row.get('detail') or row.get('reason')}. Leave sandbox= "
            "out to run without one, or set the fence up (clio sandbox status says how)."
        )
    asked = run.settings.get("sandbox")
    source = asked.source if asked is not None and asked.value is not None else "server"
    run.settings["sandbox"] = SettingValue(_state(row), source)


def _state(row: dict[str, Any]) -> str:
    if row.get("active"):
        return f"on ({row.get('mechanism') or 'mechanism not reported'})"
    reason = str(row.get("reason") or "")
    return "off" if reason in ("", "disabled_by_config") else f"off ({reason})"


def banner(settings: dict[str, SettingValue]) -> list[tuple[str, str, str]]:
    return [("sandbox", str(row.value), row.source) for row in settings.values()]
