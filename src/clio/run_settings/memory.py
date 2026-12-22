"""``memory``: ``False`` for no long-term memory and no recall of past sessions, for the
session and its subagents, for good."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run

SETTINGS = {"memory": "whether the run uses long-term memory"}
FIXED = ("memory",)


def check(name: str, value: Any) -> bool:
    if not isinstance(value, bool):
        raise TypeError(f"{name} is True or False; got {value!r}")
    return value


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    from clio_agent.client.run_api import MEMORY_OFF  # noqa: PLC0415 - the client's code

    return {"metadata": {MEMORY_OFF: True}} if given.get("memory") is False else {}


def server_values(run: Run) -> dict[str, Any]:
    from clio_agent.client.run_api import MEMORY_OFF  # noqa: PLC0415 - the client's code

    assert run.session is not None
    if run.session.session.metadata.get(MEMORY_OFF):
        return {"memory": False}
    rows = run.client._request("GET", "/v1/settings/runtime").json().get("settings") or []
    return {"memory": next((r["value"] for r in rows if r.get("key") == "memory.enabled"), None)}
