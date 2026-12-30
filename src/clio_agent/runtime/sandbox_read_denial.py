"""A fenced call refused a read: the read rules' side of boundary diagnosis.

With the rule "read anywhere" turned off, a fenced command reads only its permitted
folders and what it needs to run (:func:`clio_agent.runtime.read_rules.fence_read_spec`).
A denial on a path outside those is a folder the person can allow, so it gets the same
folder card as a blocked write, with a reason that says reading was refused. A path a
Block rule names (stored sign-in tokens and API keys) is never a folder to allow. A path an
Ask rule names (CLIO's own folders) is asked for by itself, to read only.
"""

from __future__ import annotations

import json
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from clio_agent.runtime import read_rules

#: A fenced call could not read outside its permitted folders (reading anywhere is off).
KIND_READ_DENIED = "read_denied"


def unreadable(
    paths: Sequence[str], write_roots: Sequence[Path | str], profile: str = "shell"
) -> list[str]:
    """The ``paths`` a fenced child of ``profile`` may not read without a folder grant."""
    if not paths:
        return []
    permitted = (*write_roots, *read_rules.caller_permitted(profile))
    ask = read_rules.ACTION_ASK
    return [p for p in paths if read_rules.read_decision(p, permitted).action == ask]


def asked_for(path: Path | str) -> bool:
    """Whether an Ask read rule names ``path``: the person is asked for that path itself."""
    return read_rules.read_decision(path).asked_for


def blocked(path: Path | str) -> bool:
    """Whether a Block read rule names ``path``: closed to every child, never a grant."""
    return read_rules.read_decision(path).action == read_rules.ACTION_BLOCK


def read_denied_message(
    roots: Sequence[str], *, seam: Literal["shell", "script", "tool"] = "shell"
) -> str:
    """What the model reads when the fence refused a read outside the permitted folders."""
    access = f"access_paths={json.dumps(list(roots))}"
    named = ", ".join(roots)
    if seam == "shell":
        retry = f"Run the command again with {access} and an access_reason"
    else:
        retry = (
            f"Scripts cannot ask for folders: do this read with a shell_bash call that "
            f"declares {access} and an access_reason"
        )
    if any(asked_for(root) for root in roots):
        return (
            f"CLIO's sandbox blocked this read: {named} is CLIO's own, and the person is asked "
            f"before it is read. {retry}."
        )
    return (
        "CLIO's sandbox blocked this read: reading outside the permitted folders is turned "
        f"off, and {named} is not permitted. {retry}; CLIO will ask the person to approve "
        "the folder first."
    )


__all__ = ["KIND_READ_DENIED", "asked_for", "blocked", "read_denied_message", "unreadable"]
