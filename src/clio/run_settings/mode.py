"""``mode``: ``edit`` works; ``plan`` reads and proposes, and changes nothing."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run
from clio.settings import Mode
from clio_agent.client.names import named

SETTINGS = {"mode": "edit or plan (Mode)"}


def check(name: str, value: Any) -> Mode:
    return named(name, value, Mode)


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    return {"mode": str(given["mode"])} if given.get("mode") else {}


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    return {"mode": run.session.session.mode}
