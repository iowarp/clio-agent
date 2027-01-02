"""A fenced call refused a read: the read rules' side of boundary diagnosis.

With the rule "read anywhere" turned off, a fenced command reads only its permitted
folders and what it needs to run (:func:`clio_agent.runtime.read_rules.fence_read_spec`).
A denial on a path outside those is a folder the person can allow, so it gets the same
folder card as a blocked write, with a reason that says reading was refused. A path a
Block rule names (stored sign-in tokens and API keys) is never a folder to allow. A path an
Ask rule names (CLIO's own folders, the person's keys and sign-ins) is asked for by itself, to
read only.

A program that misses a key or sign-in of the person's seldom says so: Git reports that it has
no user name, ssh that no key was accepted. :func:`missed_sign_ins` finds which closed file it
went without (:func:`.sign_ins.missed`), so the agent reads what to ask for.
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from clio_agent.runtime import read_rules, sign_ins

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


def opened_by_answer(path: Path | str) -> bool:
    """Whether the person allowed reading ``path``, which a rule asks about."""
    return read_rules.opened_by_answer(path)


def made_since(path: Path | str, began: float) -> bool:
    """Whether ``path`` is in something that appeared beside a sign-in of the person's after
    ``began``: a fence on Linux shows a running child nothing new there
    (:mod:`.sandbox_linux_reads`)."""
    real = Path(path).resolve()
    places = [one.path for one in sign_ins.sign_ins()]
    for part in (real, *real.parents):
        if any(place.is_relative_to(part.parent) for place in places):
            try:
                return part.stat().st_ctime >= began
            except OSError:
                return False  # it is gone again
    return False


def made_since_message(paths: Sequence[str]) -> str:
    """What the model reads when a script's Python could not read what is newer than it."""
    return (
        f"{kept_from(paths)} This script's Python was started before, and the sandbox lets a "
        "running program read nothing that appears later beside the person's keys. Nobody has to "
        "be asked: read it with a file tool or a shell_bash call."
    )


def blocked(path: Path | str) -> bool:
    """Whether a Block read rule names ``path``: closed to every child, never a grant."""
    return read_rules.read_decision(path).action == read_rules.ACTION_BLOCK


def sign_in_folder(path: Path | str) -> str:
    """The sign-in ``path`` is in, as the person is asked about it: all their SSH keys, not the
    one a program tried first. ``""`` for any other path."""
    found = sign_ins.sign_in_at(path)
    return str(found.path) if found is not None and asked_for(path) else ""


def closed_sign_in(path: Path | str, *, of_plugin: bool) -> bool:
    """Whether ``path`` is a key or sign-in of the person's that is closed to a server."""
    return sign_ins.sign_in_at(path) is not None and (of_plugin or asked_for(path))


def missed_sign_ins(text: str, command: str, *, failed: bool) -> list[str]:
    """The closed sign-ins ``command`` went without, by the ``text`` its programs printed."""
    return [str(path) for path in sign_ins.missed(text, command, asked_for, failed=failed)]


#: What a shell, ``env``, Python and CLIO's own helper say of a program they could not start: by
#: its name, which the ``PATH`` leads to a file, or by its path.
_NO_START = (
    re.compile(
        r"(?:^|[\s:‘'\"])([^\s:‘’'\"]+)[’'\"]?: (?:\[Errno 13\] )?"
        r"(?:permission denied|operation not permitted|command not found|not found|bad interpreter)",
        re.IGNORECASE | re.MULTILINE,
    ),
    re.compile(r"command not found: ([^\s:]+)$", re.MULTILINE),
    re.compile(r"\[Errno (?:2|13)\][^:\n]*: ['\"]([^'\"\n]+)['\"]"),
)


def unreadable_programs(text: str) -> list[str]:
    """The closed files of the programs that ``text`` says could not be started.

    A fence shows a closed folder empty, or refuses it, so a shell says no more than the bare
    name, and a script whose interpreter is closed reads as closed itself.
    """
    found: dict[str, None] = {}
    for name in (match.group(1) for said in _NO_START for match in said.finditer(text)):
        program = Path(name) if os.path.isabs(name) else _on_path(name)
        if program is None or not program.is_file():
            continue
        found.update((str(one), None) for one in (program, *_interpreter(program)) if _closed(one))
    return list(found)


def _closed(path: Path) -> bool:
    return asked_for(path) or blocked(path)


def _on_path(name: str) -> Path | None:
    """The file the ``PATH`` leads to, as it does outside the fence."""
    found = shutil.which(name) if "/" not in name else None
    return Path(found) if found else None


def _interpreter(program: Path) -> tuple[Path, ...]:
    try:
        with program.open("rb") as file:
            first = file.readline(256)
    except OSError:
        return ()
    words = first[2:].decode("utf-8", "replace").split() if first.startswith(b"#!") else []
    if words and Path(words[0]).name == "env":
        words = [str(_on_path(word) or "") for word in words[1:] if not word.startswith("-")]
    return (Path(words[0]),) if words and Path(words[0]).is_file() else ()


def programs_message(
    paths: Sequence[str],
    roots: Sequence[str],
    *,
    seam: Literal["shell", "script", "tool"] = "shell",
) -> str:
    """What the model reads when a program did not start since the fence closes its file."""
    then = _ask_first(roots, seam) if roots else "The read rules close it to every command."
    return f"{kept_from(paths)} That program did not start for this reason alone. {then}"


def missed_message(
    paths: Sequence[str], *, seam: Literal["shell", "script", "tool"] = "shell"
) -> str:
    """What the model reads when a program had no sign-in because the fence closed its file."""
    named = ", ".join(sign_ins.spoken(path, "the person's") or path for path in paths)
    return (
        f"CLIO's sandbox kept this from reading {named}, so the program had no sign-in to use. "
        "Do not report the sign-in as missing or wrong. " + _ask_first(paths, seam)
    )


def kept_from(paths: Sequence[str]) -> str:
    """What the model must know first: the path is there, whatever the program printed."""
    named = ", ".join(_named(path) for path in paths)
    one = len(paths) == 1
    return (
        f"CLIO's sandbox kept this from reading {named}, which {'exists' if one else 'exist'}. A "
        "'No such file or directory' or 'Permission denied' about it is the sandbox's: do not "
        f"report {'it' if one else 'them'} as missing, empty or locked."
    )


def _named(path: str) -> str:
    what = sign_ins.sign_in_at(path)
    return f"{path} (the person's {what.what})" if what is not None else path


def passed_over_message(paths: Sequence[str]) -> str:
    """For a command that only came across a closed path, such as a search of the disk."""
    return (
        f"{kept_from(paths)} The results leave out what is inside. If the request needs "
        "something there, name that path in a command or a file tool: CLIO asks the person first."
    )


def read_denied_message(
    roots: Sequence[str], *, seam: Literal["shell", "script", "tool"] = "shell"
) -> str:
    """What the model reads when the fence refused a read outside the permitted folders."""
    if any(asked_for(root) for root in roots):
        return f"{kept_from(roots)} {_ask_first(roots, seam)}"
    return (
        "CLIO's sandbox blocked this read: reading outside the permitted folders is turned "
        f"off, and {', '.join(roots)} is not permitted. {_retry(roots, seam)}; CLIO will ask the "
        "person to approve the folder first."
    )


def _ask_first(roots: Sequence[str], seam: Literal["shell", "script", "tool"]) -> str:
    return (
        f"The person is asked whether you may read it. {_retry(roots, seam)}: that call "
        "waits for their answer, and reads it if they allow."
    )


def _retry(roots: Sequence[str], seam: Literal["shell", "script", "tool"]) -> str:
    access = f"access_paths={json.dumps(list(roots))}"
    if seam == "shell":
        return f"Run the command again with {access} and an access_reason"
    return (
        f"Scripts cannot ask for folders: do this read with a shell_bash call that "
        f"declares {access} and an access_reason"
    )


def server_message(paths: Sequence[str], *, of_plugin: bool) -> str:
    """What the model reads when a connector's server named a sign-in that is closed to it."""
    if of_plugin:
        return (
            f"{kept_from(paths)} CLIO keeps the person's keys and sign-ins from plugins, whatever "
            "you were allowed. Do what needs it with a shell_bash command, which asks the person."
        )
    return (
        f"{kept_from(paths)} To ask the person, call shell_bash with "
        f"access_paths={json.dumps(list(paths))} and an access_reason. If they allow it for this "
        "workspace, this server can read it once it has restarted."
    )


__all__ = [
    "KIND_READ_DENIED",
    "asked_for",
    "blocked",
    "closed_sign_in",
    "kept_from",
    "made_since",
    "made_since_message",
    "missed_message",
    "missed_sign_ins",
    "opened_by_answer",
    "passed_over_message",
    "programs_message",
    "read_denied_message",
    "server_message",
    "sign_in_folder",
    "unreadable",
    "unreadable_programs",
]
