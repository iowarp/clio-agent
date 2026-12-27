"""``effort``: how hard the model thinks. Sent with every message."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run
from clio.settings import Effort
from clio_agent.client.names import named

SETTINGS = {"effort": "how hard the model thinks (Effort)"}


def check(name: str, value: Any) -> Effort:
    return named(name, value, Effort)


def message_fields(given: dict[str, Any]) -> dict[str, Any]:
    effort = given.get("effort")
    return {"behavior": {"reasoning_effort": str(effort)}} if effort else {}


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    metadata = run.session.session.metadata
    # A level without a recorded source is a leftover the server does not apply either.
    chosen = metadata.get("effort_source") == "user"
    return {"effort": metadata.get("effort") if chosen else None}
