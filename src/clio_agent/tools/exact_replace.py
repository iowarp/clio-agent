"""Replace one exact passage of a text: how every tool of CLIO's changes a part.

A tool that holds a text the agent wrote takes ``old_string`` and ``new_string`` instead of
the whole text again. The match is exact and must be unique; nothing is guessed or
fuzzy-matched, so a passage that is missing or occurs twice is refused by name.
"""

from __future__ import annotations

__all__ = ["ExactReplaceError", "replace_exact"]


class ExactReplaceError(ValueError):
    """The passage cannot be replaced; ``code`` names why, and nothing was changed."""

    def __init__(self, code: str, message: str, occurrences: int = 0) -> None:
        super().__init__(message)
        self.code = code
        self.occurrences = occurrences


def replace_exact(
    text: str, old_string: str, new_string: str, *, where: str, replace_all: bool = False
) -> tuple[str, int]:
    """Return ``text`` with ``old_string`` replaced, and how many passages were.

    Args:
        text: The text as it stands.
        old_string: The passage to replace, exactly as ``text`` has it.
        new_string: What takes its place.
        where: What ``text`` is, for the message ("notes.md", "component 'map' /title").
        replace_all: Replace every occurrence instead of requiring exactly one.

    Raises:
        ExactReplaceError: ``old_string`` is empty, missing or ambiguous, or nothing changes.
    """

    if not old_string:
        raise ExactReplaceError("old_string_empty", "old_string must not be empty")
    if old_string == new_string:
        raise ExactReplaceError("no_change", "old_string and new_string are identical")
    count = text.count(old_string)
    if count == 0:
        raise ExactReplaceError("old_string_not_found", f"old_string was not found in {where}")
    if count > 1 and not replace_all:
        raise ExactReplaceError(
            "old_string_not_unique",
            f"old_string occurs {count} times in {where}; include more surrounding text to "
            "make it unique",
            count,
        )
    return text.replace(old_string, new_string), count
