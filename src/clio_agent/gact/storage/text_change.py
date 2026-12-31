"""The change a write to a connected source makes: a passage, or the whole text.

``knowledge_edit`` and ``connected_data_write`` take the same arguments for it, named as the
file tools name theirs: ``old_string``/``new_string`` for a part, ``content`` or
``content_path`` for the whole.
"""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from clio_agent.gact import context
from clio_agent.gact.agents.tool_instrumentation import declare_structured_content
from clio_agent.gact.session_text_file import one_text
from clio_agent.tools.exact_replace import replace_exact

__all__ = ["CHANGE_ARGS", "text_change", "with_diff"]

#: The arguments as the model is shown them.
CHANGE_ARGS: dict[str, dict[str, Any]] = {
    "old_string": {
        "type": "string",
        "description": "The passage to replace, exactly as it stands; it must occur once.",
    },
    "new_string": {"type": "string", "description": "What takes its place."},
    "content": {"type": "string", "description": "The complete text."},
    "content_path": {
        "type": "string",
        "description": "Instead of content: a workspace file that holds the complete text.",
    },
}


def text_change(
    path: str, old_string: str, new_string: str, content: str | None, content_path: str
) -> Callable[[str], str]:
    """The change as a function of the text as it stands.

    Raises:
        ValueError: A passage and a whole text were both given, or neither was.
    """

    if old_string:
        if content is not None or content_path.strip():
            raise ValueError("pass old_string with new_string, or content or content_path")
        return lambda before: replace_exact(before, old_string, new_string, where=path)[0]
    if content is None and not content_path.strip():
        raise ValueError(
            "pass old_string with new_string for a part, or content or content_path for the whole"
        )
    text = one_text(context.active_app(), context.active_session_id() or "", content, content_path)
    return lambda _before: text


def with_diff(row: dict[str, Any]) -> dict[str, Any]:
    """Give the person's view the difference; the model, which wrote the change, reads the rest."""

    declare_structured_content(row)
    return {key: value for key, value in row.items() if key != "unified_diff"}
