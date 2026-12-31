"""Writing and removing the person's plugin files from the app.

A person may do both in a file manager too: :class:`~clio_agent.plugins.personal.PersonalPlugins`
notices the change either way. What is here only does it for them. A new file starts as one of the
examples the builder has (:mod:`clio_agent.plugins.examples`) and waits like any other: no line of
it runs before the person accepted it.
"""

from __future__ import annotations

import ast
import shutil
from pathlib import Path
from typing import Any

from clio_agent.plugins.examples import Example, example_files, started, write_started
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.plugins.personal_state import Place
from clio_agent.plugins.source import CLASS_FILE
from clio_agent.plugins.store import StoreError

__all__ = ["example_rows", "remove", "start_from_example"]


def example_rows() -> list[dict[str, Any]]:
    """The examples a plugin can start from: ``{id, description, files, file_type}``.

    ``file_type`` says that it opens files of a type the person can name.
    """

    rows = []
    for example in Example:
        files = example_files(example)
        whole = ast.parse(files[CLASS_FILE])
        (plugin,) = [row for row in whole.body if isinstance(row, ast.ClassDef)]
        rows.append(
            {
                "id": example.name,
                "description": " ".join((ast.get_docstring(plugin) or "").split()),
                "files": list(files),
                "file_type": example is Example.viewer,
            }
        )
    return rows


def start_from_example(
    files: PersonalPlugins, place: Place, name: str, example: str, file_type: str = ""
) -> str:
    """Write a new plugin that starts as ``example``, and answer its reference.

    Args:
        files: The places there are.
        place: The one to write it to.
        name: The plugin's id, such as ``lab-notes``.
        example: The name of an :class:`~clio_agent.plugins.examples.Example`.
        file_type: For a viewer, the type of the files it opens, such as ``.cif``.

    Raises:
        StoreError: ``plugin_place_not_there``, ``example_not_found``, ``plugin_name_invalid`` or
            ``plugin_file_taken``.
    """

    folder = files.folders().get(place.value)
    if folder is None:
        raise StoreError(
            "plugin_place_not_there",
            "plugins cannot be saved there: open the project first, or ask who manages this CLIO",
        )
    if example not in Example.__members__:
        known = ", ".join(Example.__members__)
        raise StoreError("example_not_found", f"no example {example!r}: choose one of {known}")
    try:
        written = started(name, Example[example], file_type)
    except ValueError as exc:
        raise StoreError("plugin_name_invalid", str(exc)) from exc
    try:
        path = write_started(written, Path(folder), name)
    except FileExistsError as exc:
        raise StoreError("plugin_file_taken", str(exc)) from exc
    files.refresh()
    return next(row.ref for row in files.listed() if row.path == path)


def remove(files: PersonalPlugins, ref: str) -> str:
    """Delete a plugin's file or folder, which takes the plugin out of every conversation from
    its next message on.

    Returns:
        The path that was deleted.

    Raises:
        StoreError: ``plugin_not_installed``; ``plugin_file_not_removed``: the computer refused.
    """

    row = next((row for row in files.listed() if row.ref == ref), None)
    if row is None:
        raise StoreError("plugin_not_installed", f"{ref!r} is no plugin file here")
    try:
        if row.path.is_dir() and not row.path.is_symlink():
            shutil.rmtree(row.path)
        else:
            row.path.unlink(missing_ok=True)
    except OSError as exc:
        raise StoreError(
            "plugin_file_not_removed", f"{row.path} could not be removed: {exc}"
        ) from exc
    files.refresh()
    return str(row.path)
