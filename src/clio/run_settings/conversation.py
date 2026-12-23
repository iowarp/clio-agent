"""``conversation``: ``science`` or ``coding``. Science adds the scientific-method and
science-log plugins to any agent."""

from __future__ import annotations

from typing import Any

from clio.run_settings import Run
from clio.settings import Conversation
from clio_agent.client.names import named

SETTINGS = {"conversation": "science or coding (Conversation)"}


def check(name: str, value: Any) -> Conversation:
    return named(name, value, Conversation)


def session_fields(given: dict[str, Any]) -> dict[str, Any]:
    chosen = given.get("conversation")
    return {"conversation_mode": str(chosen)} if chosen else {}


def server_values(run: Run) -> dict[str, Any]:
    assert run.session is not None
    return {"conversation": getattr(run.session.session, "conversation_mode", None)}
