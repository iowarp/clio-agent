"""A plugin the agent wrote to disk, handed over as a folder.

The agent writes a plugin's files to its scratch folder to try them. Sending all of them again as an
argument cost a minute of the model's time, so ``make_plugin`` and ``try_plugin_page`` take the
folder: a path in the conversation's scratch folder or in its workspace. CLIO reads it under the
person's read rules, as its file tools read. Hidden files and caches stay out, and a file that may
not be read, a link too, refuses the folder by its name.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from pathlib import Path
from typing import NamedTuple

from clio_agent.plugins.authored import AuthoredError
from clio_agent.plugins.source import CLASS_FILE
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError

__all__ = ["SourceFolder", "read_folder", "write_folder"]

#: More than this is no plugin, but a folder of something else.
_MOST_FILES = 300
_MOST_BYTES = 32 * 1024 * 1024
_NOT_PLUGIN = frozenset({"__pycache__", "node_modules"})


class SourceFolder(NamedTuple):
    """The files of a folder, by their paths in it."""

    texts: dict[str, str]
    #: Those that are not text, such as a picture.
    others: dict[str, bytes]


def _roots() -> tuple[Path, ...]:
    """The folders it may be in: the workspace's, then the conversation's scratch folder."""

    from clio_agent.runtime.session_scratch import active_scratch_dir  # noqa: PLC0415
    from clio_agent.tools.file_policy import relative_base  # noqa: PLC0415

    return tuple(root.resolve() for root in (relative_base(), active_scratch_dir()) if root)


def _found(given: str) -> Path:
    """The folder a path names."""

    roots, path = _roots(), Path(given.strip()).expanduser()
    if not path.is_absolute():
        path = next((root / path for root in roots if (root / path).is_dir()), path)
    if not path.is_absolute():
        raise AuthoredError(
            "folder_not_found",
            f"There is no folder {given!r} in the workspace or in this conversation's scratch "
            "folder. Give its full path.",
        )
    # A script's own name of the scratch folder may be a short link to it.
    path = path.resolve()
    if not any(path.is_relative_to(root) for root in roots):
        raise AuthoredError(
            "folder_outside",
            f"{path} is neither in the workspace nor in this conversation's scratch folder "
            f"({', '.join(map(str, roots))}). Write the plugin's files there.",
        )
    if not path.exists():
        raise AuthoredError(
            "folder_not_found",
            f"There is no folder {path} yet. The calls of one step run at the same time: if the "
            "call that writes it was in this step, give the folder again now.",
        )
    return path


def _inside(folder: Path) -> Iterator[Path]:
    for at, folders, files in os.walk(folder):
        folders[:] = sorted(
            name for name in folders if not name.startswith(".") and name not in _NOT_PLUGIN
        )
        yield from (Path(at) / name for name in sorted(files) if not name.startswith("."))


def read_folder(given: str) -> SourceFolder:
    """The files of the plugin in a folder of the active conversation.

    Args:
        given: The folder's path; a relative one is in the workspace, or in the scratch folder.

    Raises:
        AuthoredError: ``folder_not_found``, ``folder_outside``, ``plugin_class_missing``,
            ``folder_too_large``, or the reason a file of it may not be read.
    """

    policy, folder = FileAccessPolicy.from_env(), _found(given)
    texts: dict[str, str] = {}
    others: dict[str, bytes] = {}
    size = 0
    try:
        folder = policy.validate_read_directory(str(folder), field="from_folder")
        if not (folder / CLASS_FILE).is_file():
            there = ", ".join(sorted(row.name for row in folder.iterdir())[:12]) or "nothing"
            raise AuthoredError(
                "plugin_class_missing",
                f"There is no {CLASS_FILE} in {folder}. It has {there}. Give the folder that "
                f"holds the plugin's {CLASS_FILE}.",
            )
        for number, path in enumerate(_inside(folder), start=1):
            file = policy.validate_read(str(path), field="from_folder", loads_whole_file=True)
            size += file.stat().st_size
            if number > _MOST_FILES or size > _MOST_BYTES:
                raise AuthoredError(
                    "folder_too_large",
                    f"{folder} has more than {_MOST_FILES} files or {_MOST_BYTES >> 20} MB. Give a "
                    "folder with the plugin's files alone.",
                )
            name, content = path.relative_to(folder).as_posix(), file.read_bytes()
            try:
                texts[name] = content.decode("utf-8")
            except UnicodeDecodeError:
                others[name] = content
    except FilePolicyError as exc:
        raise AuthoredError(exc.code, f"{exc.message} {exc.next_action}") from exc
    except OSError as exc:
        raise AuthoredError("folder_unreadable", f"{folder} cannot be read: {exc}") from exc
    return SourceFolder(texts, others)


def write_folder(files: SourceFolder, folder: Path) -> None:
    """Write a copy of the files to a new folder."""

    contents = {name: text.encode() for name, text in files.texts.items()} | files.others
    for name, content in contents.items():
        target = folder / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
