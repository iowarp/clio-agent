"""``instructions``: what the agent's work means, in the script's own words.

One text, added to the agent's prompt after everything its plugins say. A subclass's
instructions follow its parent's.
"""

from __future__ import annotations

import textwrap
from typing import TYPE_CHECKING, Any

from clio.definition import declared

if TYPE_CHECKING:
    from clio.script_plugin import ScriptPlugin

ATTRIBUTES = {"instructions": "what the agent's work means, added to its prompt"}


def check(cls: type, name: str, value: Any) -> None:
    """``value`` must be text."""

    from clio.agent import AgentDefinitionError  # noqa: PLC0415 - import cycle

    if not isinstance(value, str):
        raise AgentDefinitionError(f"{cls.__name__}.{name} must be text; got {value!r}")


def content(cls: type, plugin: ScriptPlugin) -> None:
    """One prompt fragment, in the section for what the work is about."""

    if text := _text(cls):
        plugin.add(
            "ai.iowarp.clio/prompt/instructions.md",
            f"---\nid: {plugin.agent_id}.instructions\nsection: domain\n---\n{text}\n",
        )


def describe(cls: type) -> str:
    """For the banner."""

    return "instructions" if _text(cls) else ""


def _text(cls: type) -> str:
    texts = [textwrap.dedent(value).strip() for _klass, value in declared(cls, "instructions")]
    return "\n\n".join(text for text in texts if text)
