"""``plugin_files``: the text of one of the person's plugins, to change or to review it.

The capture reviewer reads a plugin cold. It was once handed the builder's retelling of
each file, and then a folder it had no tool to open. Then the whole plugin came as one result,
which for a page of some length was saved to a file that an agent without file tools cannot open:
it read ``plugin.py`` and nothing else. So the answer fits the room one result has in the model's
window (:mod:`clio_agent.tools.result_room`), and says what to ask for next: a file, from a line.
Every line reaches the model, whatever its window.
"""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio.versions import valid_plugin_id
from clio_agent.tools.result_room import ResultRoom, result_room

#: Files that are not text a reviewer reads.
SKIPPED = (".pyc", ".png", ".jpg", ".jpeg", ".gif", ".whl", ".zip", ".nrrd")
#: The share of the room the files take; the rest is for what is said around them.
_SHARE = 0.85


def _texts(folder: Path) -> tuple[dict[str, str], list[str]]:
    """Every text file under ``folder``, or the one file it is, and the names of the others."""

    files: dict[str, str] = {}
    left_out: list[str] = []
    single = folder.is_file()
    for path in [folder] if single else sorted(p for p in folder.rglob("*") if p.is_file()):
        name = "plugin.py" if single else path.relative_to(folder).as_posix()
        if "__pycache__" in name or path.suffix.lower() in SKIPPED:
            left_out.append(name)
            continue
        try:
            files[name] = path.read_text(encoding="utf-8")
        except (UnicodeDecodeError, OSError):
            left_out.append(name)
    return files, left_out


def fitted(files: dict[str, str], line: int, room: ResultRoom) -> dict[str, Any]:
    """As much of ``files`` as fits ``room``, in order: ``files`` with their text, ``more`` with
    where to read on. The first is read from ``line``."""

    room = replace(room, tokens=int(room.tokens * _SHARE))
    shown: dict[str, str] = {}
    more: list[dict[str, Any]] = []

    def fits(path: str, text: str) -> bool:
        return room.fits(json.dumps({**shown, path: text}))

    for number, (path, text) in enumerate(files.items()):
        lines = text.splitlines(keepends=True)[line - 1 if number == 0 else 0 :]
        start = line if number == 0 else 1
        if not more and fits(path, "".join(lines)):
            shown[path] = "".join(lines)
            continue
        kept = 0
        if not shown:  # one file that is larger than the room: its start, at least a line
            low, high = 1, max(len(lines), 1)
            while low < high:
                middle = (low + high + 1) // 2
                low, high = (
                    (middle, high) if fits(path, "".join(lines[:middle])) else (low, middle - 1)
                )
            kept = low
            shown[path] = "".join(lines[:kept])
        if kept < len(lines):
            more.append({"file": path, "line": start + kept, "lines": len(lines) - kept})
    return {"files": shown, "more": more}


def plugin_files_of(
    app: Any, session_id: str, name: str, file: str = "", line: int = 1
) -> dict[str, Any]:
    """The files of the plugin ``name`` of the person or of the conversation's project, or of the
    version CLIO holds because a mistake kept it from being saved; a typed refusal when there is
    none."""

    from clio_agent.gact.project_plugins import session_plugins  # noqa: PLC0415
    from clio_agent.plugins import authored, authored_changes  # noqa: PLC0415

    name = name.strip()
    plugins = session_plugins(app, session_id)
    folder = plugins.find(name) if name else None
    row = next((it for it in plugins.listed() if it.path == folder), None) if folder else None
    market = row.ref.partition("/")[0] if row else authored.PRIVATE_MARKETPLACE
    recorded = authored.record_name(market, name)
    held = authored_changes.Held({})
    if valid_plugin_id(name):  # else it is the name of a file with a mistake, or none
        held = authored_changes.held_files(plugins.store.root, recorded, session_id, folder)
    if folder is None and not held.draft:
        return {
            "read": False,
            "reason": "plugin_not_found",
            "error": f"the person has no plugin of their own named {name!r}",
        }
    files, left_out = _texts(folder) if folder is not None else ({}, [])
    if held.draft:
        files = dict(sorted(held.files.items()))
    if file:
        if file not in files:
            return {
                "read": False,
                "reason": "file_not_there",
                "error": f"{name} has no text file {file!r}. It has {', '.join(sorted(files))}",
            }
        files = {file: files[file]}
    found = fitted(files, max(line, 1) if file else 1, result_room())
    if found["more"]:
        found["read_on"] = (
            "This is not all of it. Call plugin_files again for each row of more, with its file "
            "and line."
        )
    return {
        "read": True,
        "plugin": name,
        **({"not_saved": "These files have a mistake and were not saved."} if held.draft else {}),
        **found,
        "not_text": left_out,
    }


__all__ = ["fitted", "plugin_files_of"]
