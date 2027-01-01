"""The last line of a CLIO server that does not start, and how another program reads it.

``clio-agent serve`` checks what it cannot run without before it starts anything. When one is
missing it prints ``CLIO cannot start (<typed reason>): <what is wrong and what to do>`` and
exits. Whoever started the server (the SDK, the desktop app, ``clio start``) finds the reason in
that line.
"""

from __future__ import annotations

import re

_LINE = re.compile(r"^CLIO cannot start \((?P<reason>[a-z_]+)\): (?P<message>.+)$", re.MULTILINE)


def refusal_line(reason: str, message: str) -> str:
    """The last line of a server that cannot start: the typed reason and the message."""
    return f"CLIO cannot start ({reason}): {message}"


def read_refusal(output: str) -> tuple[str, str] | None:
    """The typed reason and the message of the refusal in ``output``, or None without one."""
    found = list(_LINE.finditer(output))
    return (found[-1]["reason"], found[-1]["message"].strip()) if found else None


__all__ = ["read_refusal", "refusal_line"]
