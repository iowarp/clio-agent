"""Whose words a turn answers, and what they are."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio.hooks.words import PromptSource

if TYPE_CHECKING:
    from clio_agent.gact.turn_state import TurnState

#: The metadata of a message that says what hooks made of it (``user_prompt.Judged``). Only the
#: server writes it.
PROMPT_KEY = "hook_prompt"
#: The metadata of a turn that a plugin's ``hook.follow_up`` started: the behavior's name.
FOLLOW_UP_KEY = "plugin_follow_up"
#: How many turns in a row plugins have started, that one included.
PLUGIN_TURNS_KEY = "plugin_turns"

#: Whose a text is that CLIO wrote into the conversation, by the source it recorded.
_SENDERS = {
    "delegation": PromptSource.parent,
    "peer": PromptSource.parent,
    "schedule": PromptSource.schedule,
    "loop": PromptSource.schedule,
    "hook": PromptSource.plugin,
}
#: What a message has in its metadata when the person's own arrangement sent it.
_ARRANGED = ("scheduled", "loop_id", "goal_id")
#: The input that starts a turn, when it is somebody's words and not news of some work.
_WRITTEN = frozenset({"human", "composer", "goal", "loop", "schedule"})


def source_of(app: Any, session_id: str, message: Any = None) -> PromptSource:
    """Who sent ``message``, or sends the one that is about to be accepted."""

    from clio_agent.gact.agents.resolution import FROM_SCRIPT_KEY  # noqa: PLC0415 - app layer
    from clio_agent.gact.unattended import UNATTENDED_KEY, run_root  # noqa: PLC0415

    metadata: Mapping[str, Any] = getattr(message, "metadata", None) or {}
    if message is None or message.role == "user":
        if metadata.get("author") == "agent":  # the note of an agent that forked itself
            return PromptSource.parent
        root = run_root(app, session_id)
        told = getattr(root, "metadata", None) or {}
        scripted = told.get(FROM_SCRIPT_KEY) or told.get(UNATTENDED_KEY)
        return PromptSource.script if scripted else PromptSource.person
    if any(metadata.get(key) for key in _ARRANGED):
        return PromptSource.schedule
    said = next((part.source for part in message.parts if part.type == "injection"), "")
    return _SENDERS.get(str(said or ""), PromptSource.person)


def typed_text(state: TurnState) -> str:
    """The words the turn answers; empty when nobody wrote any, such as when a task ended."""

    if state.user_msg.role == "user":
        parts = [part.text for part in state.user_msg.parts if part.type == "text" and part.text]
        return "\n".join(parts).strip() or state.user_text
    metadata = state.user_msg.metadata or {}
    if metadata.get(FOLLOW_UP_KEY):
        return state.user_text
    from clio_agent.gact import context  # noqa: PLC0415 - app layer

    history = getattr(state.app.state, "task_history", None)
    identity = context.current_turn().input_notification_id
    if history is None or not identity:
        return ""
    item = history.mail_item(state.sid, identity)
    if item is None:
        return ""
    if item.kind in _WRITTEN:
        return state.user_text
    if item.kind in ("delegation", "peer"):
        value = history.read_content(item.content)
        given = value if isinstance(value, Mapping) else {}
        return str(given.get("assignment") or given.get("text") or "")
    return ""


__all__ = ["FOLLOW_UP_KEY", "PLUGIN_TURNS_KEY", "PROMPT_KEY", "source_of", "typed_text"]
