"""What makes a ``SKILL.md`` a usable skill: its name and description.

The plugin loader applies these to a plugin's skills, and the Python SDK to the skills a
script brings, so a script hears about a bad skill where it defines its agent.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

SKILL_FILE = "SKILL.md"
_SKILL_NAME_RE = re.compile(r"^[a-z0-9](?:[a-z0-9]|-(?=[a-z0-9]))*$")


def skill_identity(meta: Mapping[str, Any] | None) -> tuple[str, str]:
    """The name and description in a ``SKILL.md``'s frontmatter; empty when absent."""

    meta = meta or {}
    return str(meta.get("name") or ""), str(meta.get("description") or "").strip()


def skill_problem(name: str, description: str, *, folder: str | None = None) -> str:
    """Why a skill cannot be used, or ``""``; with ``folder``, the name must match it."""

    if not name:
        return f"{SKILL_FILE} has no name"
    if folder is not None and name != folder:
        return f"name {name!r} does not match its directory {folder!r}"
    if len(name) > 64 or not _SKILL_NAME_RE.match(name):
        return f"name {name!r} must be lowercase letters, digits and single hyphens"
    if not description:
        return f"{SKILL_FILE} has no description"
    return ""


__all__ = ["SKILL_FILE", "skill_identity", "skill_problem"]
