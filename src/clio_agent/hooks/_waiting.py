"""What hooks gave before the turn that reads it: kept on the conversation until then.

``session_start`` and ``subagent_start`` run when there is no turn yet, so their context waits
for the first one. When a hook has a message wait for the person's answer, what the other hooks
made of that message waits with it, under the message's own id: the turn that runs after a yes
does not ask the hooks again.

It is one entry of the conversation's metadata, :data:`WAITING_KEY`.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.injections import fired
from clio_agent.tools.harness_notes import HOOK_MARKER

WAITING_KEY = "hook_waiting"


@dataclass(frozen=True)
class Shaped:
    """What hooks made of a message that waits for the person's answer."""

    context: str = ""
    #: The message as they left it; ``None``: nothing changed it.
    text: str | None = None


def add_context(sessions: Any, session_id: str, text: str) -> None:
    """Have the conversation's next turn read ``text``. ``sessions`` is the server's store."""

    if text:
        waiting = _waiting(sessions, session_id)
        _keep(sessions, session_id, {**waiting, "context": [*waiting.get("context", []), text]})


def hold(sessions: Any, session_id: str, input_id: str, shaped: Shaped) -> None:
    """Keep what hooks made of the message ``input_id`` while it waits."""

    held = {"input": input_id, "context": shaped.context, "text": shaped.text}
    _keep(sessions, session_id, {**_waiting(sessions, session_id), "held": held})


def take_context(sessions: Any, session_id: str) -> str:
    """The context that waits for a turn. It is forgotten here."""

    waiting = _waiting(sessions, session_id)
    if "context" not in waiting:
        return ""
    found = waiting.pop("context")
    _keep(sessions, session_id, waiting or None)
    return "\n".join(found)


def take_held(sessions: Any, session_id: str, input_id: str) -> Shaped:
    """What was held for the message ``input_id``.

    It is forgotten here, and so is what was held for another one, which was refused or
    withdrawn.
    """

    waiting = _waiting(sessions, session_id)
    if "held" not in waiting:
        return Shaped()
    held = waiting.pop("held")
    _keep(sessions, session_id, waiting or None)
    if not input_id or held.get("input") != input_id:
        return Shaped()
    return Shaped(str(held.get("context") or ""), held.get("text"))


def as_injection(text: str) -> list[tuple[str, str]]:
    """``text`` as an addition to a turn, or none. Each one is news, also in the same words."""

    return [("hook", fired(f"{HOOK_MARKER}{text}"))] if text else []


def _waiting(sessions: Any, session_id: str) -> dict[str, Any]:
    session = sessions.get(session_id) if session_id else None
    found = (getattr(session, "metadata", None) or {}).get(WAITING_KEY)
    return dict(found) if isinstance(found, Mapping) else {}


def _keep(sessions: Any, session_id: str, waiting: dict[str, Any] | None) -> None:
    sessions.update(session_id, metadata_patch={WAITING_KEY: waiting})


__all__ = [
    "WAITING_KEY",
    "Shaped",
    "add_context",
    "as_injection",
    "hold",
    "take_context",
    "take_held",
]
