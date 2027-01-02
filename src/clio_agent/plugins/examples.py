"""The whole plugins CLIO shows an author: the ``examples/`` of the builder's skill.

They are one set of files for two readers. The builder's references name them, so the model
loads what works, and ``clio-agent plugin new`` starts a plugin from one. ``tests/test_plugins/test_builder_examples.py`` checks and packages each.
"""

from __future__ import annotations

import re
from enum import StrEnum
from pathlib import Path

from clio._rules import id_from
from clio.versions import valid_plugin_id
from clio_agent.plugins.commands import BUILTIN_ROOT
from clio_agent.plugins.source import CLASS_FILE

__all__ = ["EXAMPLES", "Example", "example_files", "started", "write_started"]

EXAMPLES = BUILTIN_ROOT / "builder" / "skills" / "capture" / "examples"
_CLASS = re.compile(r"^class (\w+)\(Plugin\):$", re.MULTILINE)
_TITLE = re.compile(r"^    title = .*\n\n?", re.MULTILINE)


class Example(StrEnum):
    """The example of a kind of plugin, by its file or folder."""

    tab = "notes-tab"
    viewer = "table-viewer"
    tool = "beam_profile.py"
    behavior = "ask_first.py"
    #: A tab whose page imports an npm package.
    npm = "formula-tab"


def example_files(example: Example) -> dict[str, str]:
    """Each file of ``example`` with its text; one that is a single file is ``plugin.py``."""

    path = EXAMPLES / example.value
    if path.is_file():
        return {CLASS_FILE: path.read_text(encoding="utf-8")}
    names = sorted(file for file in path.rglob("*") if file.is_file() and file.suffix != ".pyc")
    names.sort(key=lambda file: file.name != CLASS_FILE)
    return {file.relative_to(path).as_posix(): file.read_text(encoding="utf-8") for file in names}


def started(name: str, example: Example, extension: str = "") -> dict[str, str]:
    """The files of a new plugin ``name`` that starts as ``example``.

    Args:
        name: The new plugin's id.
        example: What it starts as.
        extension: For a viewer, the type of the files it opens, such as ``.cif``.

    Raises:
        ValueError: ``name`` is no id, or ``extension`` is no file type.
    """

    if not valid_plugin_id(name):
        raise ValueError(f"{name!r} is not a name for a plugin: write one such as lab-notes")
    files = example_files(example)
    words = [word for word in re.split(r"[^a-z0-9]+", name) if word]
    of_class = "".join(word.capitalize() for word in words)
    of_class = f"Plugin{of_class}" if of_class[0].isdigit() else of_class
    text = _TITLE.sub("", files[CLASS_FILE], count=1)
    text = _CLASS.sub(f"class {of_class}(Plugin):", text)
    if id_from(of_class) != name:  # else the id comes from the class name
        text = re.sub(
            r'(^class \w+\(Plugin\):\n    """.*?"""\n\n?)',
            lambda found: f'{found[0].rstrip()}\n\n    id = "{name}"\n',
            text,
            count=1,
            flags=re.MULTILINE | re.DOTALL,
        )
    if extension:
        ending = extension.lower().lstrip("*").lstrip(".")
        if not re.fullmatch(r"[a-z0-9][a-z0-9.+-]*", ending):
            raise ValueError(f"{extension!r} is not a file type: write one such as .cif")
        text = text.replace("*.csv", f"*.{ending}").replace("``.csv``", f"``.{ending}``")
        text = text.replace("a CSV file", f"a .{ending} file")
    return {**files, CLASS_FILE: text}


def write_started(files: dict[str, str], folder: Path, name: str) -> Path:
    """Write a new plugin into ``folder``: one file when it is one, else a folder.

    Raises:
        FileExistsError: Something of that name is there.
    """

    single = folder / f"{name.replace('-', '_')}.py"
    whole = folder / name
    for there in (single, whole):
        if there.exists() or there.is_symlink():
            raise FileExistsError(f"{there} is there already. Choose another name, or remove it.")
    target = single if len(files) == 1 else whole
    for path, text in files.items():
        file = target if target is single else target / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8", newline="\n")
    return target
