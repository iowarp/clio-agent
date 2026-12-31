"""Changes to a plugin CLIO writes, applied to the version it holds.

After the first version CLIO sends what is to change, not every file again: an exact replacement in
a file, a file as a whole, or a file that is to go. A change is exact or it is refused, as in the
file tools (:mod:`clio_agent.tools.fs_edit`): text that is not there, or is there more than once,
comes back with the line, and nothing of the call is applied.

A version with a mistake is not saved, but it is held, so that the mistake too is corrected with a
change: ``<store>/authorship/<name>.draft.json``, beside the record of who wrote the plugin. It is
held for the conversation that wrote it, until a version is saved, the plugin's files are others,
or it is written anew.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping, Sequence
from difflib import SequenceMatcher
from pathlib import Path
from typing import Any, NamedTuple

from pydantic import BaseModel, ConfigDict, ValidationError, model_validator

from clio_agent.plugins.authored import AuthoredError, folder_digest, read_texts

__all__ = [
    "Held",
    "PluginChange",
    "applied",
    "drop_draft",
    "held_files",
    "hold_draft",
    "read_changes",
    "unchanged_characters",
]

#: The most of a line shown in a finding.
_LINE_CHARS = 160


class PluginChange(BaseModel):
    """One change to one file, in exactly one of its three forms."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    #: The file, as it is named in the plugin.
    path: str
    #: A replacement: this exact text, which is there once unless ``replace_all`` is set...
    old_string: str | None = None
    #: ...becomes this.
    new_string: str | None = None
    replace_all: bool = False
    #: The file as a whole: a new one, or one written anew.
    content: str | None = None
    #: The file goes.
    remove: bool = False

    @model_validator(mode="after")
    def _one_form(self) -> PluginChange:
        replaces = self.old_string is not None or self.new_string is not None
        if replaces and (self.old_string is None or self.new_string is None):
            raise ValueError("a replacement has both old_string and new_string")
        if replaces + (self.content is not None) + self.remove != 1:
            raise ValueError(
                "a change has old_string and new_string, or content, or remove: true, and only "
                "one of these"
            )
        return self


def read_changes(rows: Sequence[Mapping[str, Any]]) -> list[PluginChange]:
    """The changes a call gave.

    Raises:
        AuthoredError: ``change_not_applied``: one is in none of the three forms.
    """

    found: list[PluginChange] = []
    findings: list[dict[str, Any]] = []
    for number, row in enumerate(rows, start=1):
        # A model may write out what it leaves empty.
        given = {key: value for key, value in dict(row).items() if value is not None}
        try:
            found.append(PluginChange.model_validate(given))
        except ValidationError as exc:
            error = exc.errors(include_url=False, include_input=False)[0]
            where = ".".join(str(part) for part in error["loc"])
            said = error["msg"].removeprefix("Value error, ")
            findings.append(
                {
                    "change": number,
                    "file": str(row.get("path") or ""),
                    "problem": f"{where}: {said}" if where else said,
                    "code": "change_invalid",
                }
            )
    if findings:
        raise _refused(findings)
    return found


def applied(held: Mapping[str, str], changes: Sequence[PluginChange]) -> dict[str, str]:
    """The files of ``held`` with ``changes`` made, one after the other.

    Raises:
        AuthoredError: ``change_not_applied``, with each change that cannot be made in
            ``findings``. Then none is.
    """

    files = dict(held)
    findings: list[dict[str, Any]] = []
    for number, change in enumerate(changes, start=1):
        if finding := _apply(files, change):
            findings.append({"change": number, "file": change.path, **finding})
    if findings:
        raise _refused(findings)
    return files


def _refused(findings: list[dict[str, Any]]) -> AuthoredError:
    return AuthoredError(
        "change_not_applied",
        "None of the changes was made. Correct those in findings and send all of this call's "
        "changes again.",
        findings=findings,
    )


def _apply(files: dict[str, str], change: PluginChange) -> dict[str, Any] | None:
    """Make one change; what keeps it from being made, instead."""

    if change.content is not None:
        files[change.path] = change.content
        return None
    text = files.get(change.path)
    if text is None:
        return {
            "problem": f"The plugin has no file {change.path}. It has {', '.join(sorted(files))}.",
            "code": "file_not_there",
        }
    if change.remove:
        del files[change.path]
        return None
    old, new = change.old_string or "", change.new_string or ""
    if not old or old == new:
        said = "old_string is empty." if not old else "old_string and new_string are the same."
        return {"problem": said, "code": "change_invalid"}
    count = text.count(old)
    if count == 0:
        return {**_nearest(text, old), "code": "old_string_not_found"}
    if count > 1 and not change.replace_all:
        lines = [text.count("\n", 0, at) + 1 for at in _places(text, old)]
        return {
            "line": lines[0],
            "problem": f"old_string is there {count} times, at lines "
            f"{', '.join(map(str, lines[:10]))}.",
            "fix": "Add the lines around the one you mean, or set replace_all.",
            "code": "old_string_not_unique",
        }
    files[change.path] = text.replace(old, new)
    return None


def _places(text: str, part: str) -> Iterator[int]:
    at = text.find(part)
    while at >= 0:
        yield at
        at = text.find(part, at + len(part))


def _nearest(text: str, old: str) -> dict[str, Any]:
    """Where the text that is not there almost is: the lines that agree but for their spaces,
    and the first that does not."""

    lines, wanted = text.splitlines(), old.strip("\n").splitlines()
    first = next((number for number, line in enumerate(wanted) if line.strip()), None)
    missing = {
        "problem": "old_string is not in the file.",
        "fix": "Read the file with plugin_files, and copy the text exactly.",
    }
    if first is None:
        return missing
    wanted = wanted[first:]
    starts = [n for n, line in enumerate(lines) if line.strip() == wanted[0].strip()]
    if not starts:
        return missing

    def agrees(start: int) -> int:
        pairs = zip(lines[start:], wanted, strict=False)
        return next(
            (n for n, (one, other) in enumerate(pairs) if one.strip() != other.strip()),
            min(len(lines) - start, len(wanted)),
        )

    start = max(starts, key=agrees)
    same = agrees(start)
    at = start + same
    if same == len(wanted):
        said = "The lines are there, but their spaces differ from old_string."
        at = start
    elif at >= len(lines):
        said = "The file ends before old_string does."
        at = len(lines) - 1
    else:
        said = f"old_string starts at line {start + 1}, and then line {at + 1} differs."
    shown = lines[at][:_LINE_CHARS]
    return {
        "line": at + 1,
        "problem": f"old_string is not in the file. {said}",
        "fix": f"Line {at + 1} is: {shown}",
    }


def unchanged_characters(before: Mapping[str, str], after: Mapping[str, str]) -> int:
    """How many characters of ``after`` stand in lines ``before`` has already."""

    kept = 0
    for path, text in after.items():
        old = before.get(path)
        if old is None:
            continue
        if old == text:
            kept += len(text)
            continue
        one, two = old.splitlines(keepends=True), text.splitlines(keepends=True)
        for block in SequenceMatcher(None, one, two, autojunk=False).get_matching_blocks():
            kept += sum(map(len, two[block.b : block.b + block.size]))
    return kept


# ------------------------------------------------------------- a version with a mistake


def _draft_path(store_root: Path, recorded: str) -> Path:
    return store_root / "authorship" / f"{recorded}.draft.json"


def _saved(folder: Path | None) -> str:
    return folder_digest(folder) if folder is not None and folder.exists() else ""


class Held(NamedTuple):
    """The files a change is made to."""

    files: dict[str, str]
    #: They are those of a version that was not saved.
    draft: bool = False
    #: What that version was given as a variation of.
    variation_of: str = ""


def hold_draft(
    store_root: Path,
    recorded: str,
    session_id: str,
    saved: Path | None,
    files: dict[str, str],
    variation_of: str = "",
) -> None:
    """Hold a version that was not saved.

    Args:
        store_root: The plugin store.
        recorded: What the plugin goes by there (:func:`~.authored.record_name`).
        session_id: The conversation that wrote it.
        saved: The plugin's file or folder now, if it has one.
        files: The version.
        variation_of: The plugin it is a variation of.
    """

    path = _draft_path(store_root, recorded)
    path.parent.mkdir(parents=True, exist_ok=True)
    held = {
        "session_id": session_id,
        "over": _saved(saved),
        "variation_of": variation_of,
        "files": files,
    }
    path.write_text(json.dumps(held), encoding="utf-8")


def held_files(store_root: Path, recorded: str, session_id: str, saved: Path | None) -> Held:
    """The files a change is made to: those of a version that was not saved, while the conversation
    holds one, else the plugin's as they are.

    Raises:
        AuthoredError: ``authorship_unreadable``.
    """

    try:
        draft = json.loads(_draft_path(store_root, recorded).read_text(encoding="utf-8"))
    except FileNotFoundError:
        draft = {}
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthoredError(
            "authorship_unreadable",
            f"what CLIO holds of {recorded!r} cannot be read: {exc}. Give every file in files",
        ) from exc
    if draft.get("session_id") == session_id and draft.get("over") == _saved(saved):
        return Held(dict(draft["files"]), True, str(draft.get("variation_of") or ""))
    there = saved is not None and saved.exists()
    return Held(read_texts(saved, only_text=True) if there and saved is not None else {})


def drop_draft(store_root: Path, recorded: str) -> None:
    """A version was saved: the one with the mistake is not held any more."""

    _draft_path(store_root, recorded).unlink(missing_ok=True)
