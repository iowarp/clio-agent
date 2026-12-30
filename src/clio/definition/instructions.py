"""``instructions``: what the agent's work means, in the author's own words.

One text, added to the agent's prompt: an agent's own after everything its plugins say. A
subclass's instructions follow its parent's.
"""

from __future__ import annotations

import textwrap
from typing import Any

from clio.definition import BOTH, Sink, declared, refuse

ATTRIBUTES = {"instructions": "what the agent's work means, added to its prompt"}
APPLIES_TO = BOTH


def check(owner: type, name: str, value: Any) -> None:
    """``value`` must be text."""

    if not isinstance(value, str):
        raise refuse(owner, f"{owner.__name__}.{name} must be text; got {value!r}")


def content(owner: type, sink: Sink) -> None:
    """One prompt fragment, in the section for what the work is about."""

    if text := _text(owner):
        sink.add(
            "ai.iowarp.clio/prompt/instructions.md",
            f"---\nid: {sink.agent_id}.instructions\nsection: domain\n---\n{text}\n",
        )


def declare(owner: type, name: str) -> dict[str, Any]:
    """The text."""

    return {name: _text(owner)}


def describe(owner: type) -> str:
    """For the banner."""

    return "instructions" if _text(owner) else ""


def _text(owner: type) -> str:
    texts = [textwrap.dedent(value).strip() for _klass, value in declared(owner, "instructions")]
    return "\n\n".join(text for text in texts if text)
