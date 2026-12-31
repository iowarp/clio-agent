"""What a Claude model takes in a request of the Anthropic Messages API, by its version.

The API refuses a field a model does not take, and its Models API does not say which it takes.
Each table names the first version of a family that has a trait; later ones keep it. A name that
is no Claude model has none of them.

Sources, read 2026-12-30: https://platform.claude.com/docs/en/build-with-claude/ (``thinking``,
``preserved-thinking/prefix-checks``, ``mid-conversation-system-messages``), the migration
guides of the models, and
https://platform.claude.com/docs/en/agents-and-tools/tool-use/fine-grained-tool-streaming.
"""

from __future__ import annotations

import re
from collections.abc import Mapping

_MODEL = re.compile(r"claude-(opus|sonnet|haiku|fable|mythos)-(\d+)(?:[-.](\d{1,2}))?(?!\d)")

_NEWEST = (5, 5)
_CHECKS = {"opus": _NEWEST, "sonnet": _NEWEST, "haiku": _NEWEST, "fable": (5, 1), "mythos": (5, 1)}
_APPENDS = {
    "opus": (4, 8),
    "sonnet": _NEWEST,
    "haiku": _NEWEST,
    "fable": (5, 0),
    "mythos": (5, 0),
}
_EFFORT = {"opus": (4, 6), "sonnet": (4, 6), "haiku": _NEWEST, "fable": (5, 0), "mythos": (5, 0)}
_XHIGH = {**_EFFORT, "opus": (4, 7), "sonnet": (5, 0)}
_THINKS_UNASKED = {**_EFFORT, "opus": (5, 0), "sonnet": (5, 0)}
#: How a model that thinks unasked is told not to. One that is not here always thinks.
_OFF = {
    ("opus", (5, 0)): "disabled",
    ("sonnet", (5, 0)): "disabled",
    ("sonnet", (5, 5)): "between_tools",
    ("haiku", (5, 5)): "disabled",
}


def _version(model: str) -> tuple[str, tuple[int, int]] | None:
    found = _MODEL.search(model.lower())
    return (found[1], (int(found[2]), int(found[3] or 0))) if found else None


def _since(model: str, first: Mapping[str, tuple[int, int]]) -> bool:
    version = _version(model)
    return version is not None and version[1] >= first[version[0]]


def checks_history(model: str) -> bool:
    """Whether ``model`` checks each thinking block against the conversation before it."""

    return _since(model, _CHECKS)


def appends_changes(model: str) -> bool:
    """Whether ``model`` takes a change of instructions or tools as an appended message."""

    return _since(model, _APPENDS)


def effort_levels(model: str) -> tuple[str, ...]:
    """The levels of ``output_config.effort``; none for a model that takes a token budget."""

    if not _since(model, _EFFORT):
        return ()
    return ("low", "medium", "high", *(("xhigh",) if _since(model, _XHIGH) else ()), "max")


def streams_arguments(model: str) -> bool:
    """Whether ``model`` sends a tool's arguments while it writes them, when the tool asks.

    Every Claude model does. Another model behind the same API may refuse the field.
    """

    return _version(model) is not None


def thinking_off(model: str) -> str | None:
    """The ``thinking.type`` that has ``model`` not think.

    ``""``: it does not think unless asked. ``None``: it always thinks, and the API refuses a
    request that says otherwise.
    """

    if not _since(model, _THINKS_UNASKED):
        return ""
    version = _version(model)
    return _OFF.get(version) if version is not None else None


__all__ = [
    "appends_changes",
    "checks_history",
    "effort_levels",
    "streams_arguments",
    "thinking_off",
]
