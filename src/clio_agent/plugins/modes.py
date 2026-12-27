"""Conversation modes and the plugin layers they bring to a session.

A conversation runs in a mode (``science`` or ``coding``). Each mode can declare
a layer of plugins that joins whatever agent the conversation runs:

* ``science`` adds ``scientific-method`` and ``science-log`` (plus anything they
  require). Agents that already carry them (such as ``ScienceAgent`` subclasses)
  keep their own agent-layer provenance without duplicates. An agent defined with no
  plugins at all (``clio/barebone``) stays without any, whatever the mode.
* ``coding`` carries no plugin layer yet; the registry stays open so a coding
  layer can be added later without changing the resolution or session model.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Literal

ConversationMode = Literal["science", "coding"]

DEFAULT_CONVERSATION_MODE: ConversationMode = "science"
CONVERSATION_MODES: frozenset[str] = frozenset({"science", "coding"})


@dataclass(frozen=True)
class ModeLayer:
    """One conversation mode and the plugin layer it adds to an agent."""

    id: ConversationMode
    label: str
    provenance_label: str
    plugins: tuple[str, ...] = ()


MODE_LAYERS: Mapping[ConversationMode, ModeLayer] = {
    "science": ModeLayer(
        id="science",
        label="Science mode",
        provenance_label="From Science mode",
        plugins=("scientific-method", "science-log"),
    ),
    "coding": ModeLayer(
        id="coding",
        label="Coding mode",
        provenance_label="From Coding mode",
        plugins=(),
    ),
}


def normalize_conversation_mode(value: object) -> ConversationMode:
    """Map a stored or optional conversation mode onto a valid wire value."""

    if value == "coding":
        return "coding"
    return DEFAULT_CONVERSATION_MODE


def parse_conversation_mode(value: object) -> ConversationMode:
    """Strictly validate a client-supplied conversation mode."""

    if value == "science":
        return "science"
    if value == "coding":
        return "coding"
    raise ValueError(
        f"conversation_mode must be one of {sorted(CONVERSATION_MODES)}, got {value!r}"
    )


def mode_layer(mode: str | None) -> ModeLayer | None:
    """Return the :class:`ModeLayer` for ``mode``, or ``None`` when unset."""

    if not mode:
        return None
    if mode == "science":
        return MODE_LAYERS["science"]
    if mode == "coding":
        return MODE_LAYERS["coding"]
    raise ValueError(f"conversation_mode must be one of {sorted(CONVERSATION_MODES)}, got {mode!r}")


def mode_provenance_label(mode_id: str) -> str:
    """Human-readable badge label for a plugin brought by a conversation mode."""

    if mode_id == "science":
        return MODE_LAYERS["science"].provenance_label
    if mode_id == "coding":
        return MODE_LAYERS["coding"].provenance_label
    return f"From {mode_id} mode"


__all__ = [
    "CONVERSATION_MODES",
    "DEFAULT_CONVERSATION_MODE",
    "MODE_LAYERS",
    "ConversationMode",
    "ModeLayer",
    "mode_layer",
    "mode_provenance_label",
    "normalize_conversation_mode",
    "parse_conversation_mode",
]
