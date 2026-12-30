"""The one place that runs a plugin's own code.

Listing, checking, reviewing and resolving a plugin read its files
(:mod:`clio_agent.plugins.class_reader`) and import none of them. What runs an accepted
plugin's code comes here:

* :func:`load_code` gives every function and class a plugin declares, by its part. It is what
  runs a plugin's tools, hooks, commands and data functions.
* :func:`load_attribute` and :func:`import_file` give one of them, or one file, for a caller
  that runs a single module in the server: a flow, a peer's launcher and the ``@host_call``
  functions of a kernel binding.

Where the code of a plugin runs depends on where the plugin comes from: :func:`home_of` says
it, and ``_LOADERS`` has the way for each :class:`CodeHome`.
"""

from __future__ import annotations

import hashlib
import importlib
import sys
import traceback
import types
from collections.abc import Callable, Mapping
from enum import StrEnum
from pathlib import Path
from typing import Any

from clio._rules import NAMESPACE, within
from clio_agent.plugins.declaration import PartKind, PluginDeclaration
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.source import PluginSource

#: The parts of an accepted plugin's code, by kind and name.
PluginCode = Mapping[tuple[PartKind, str], Any]


class PluginCodeError(ValueError):
    """An accepted plugin's code cannot be used; ``finding`` says what is wrong and where."""

    def __init__(self, finding: Finding) -> None:
        super().__init__(finding.message)
        self.finding = finding


class CodeHome(StrEnum):
    """Where a plugin's code runs."""

    #: Imported into the server.
    server = "server"


def home_of(marketplace: str) -> CodeHome:
    """Where the code of a plugin of ``marketplace`` runs. Today that is the server for all."""

    del marketplace
    return CodeHome.server


def load_code(
    source: PluginSource, declaration: PluginDeclaration, *, marketplace: str = ""
) -> PluginCode:
    """What the declared parts of an accepted plugin are, by ``(kind, name)``.

    Only what the declaration names is looked up. Importing a file cannot add a part, and a
    part's powers stay the ones that were read.

    Args:
        source: The plugin's files.
        declaration: What was read from them (:class:`~.class_reader.PluginClassReader`).
        marketplace: Where the plugin comes from, for :func:`home_of`.

    Raises:
        PluginCodeError: A file raised while it was imported, or a listed part is not there.
    """

    return _LOADERS[home_of(marketplace)](source, declaration)


def _load_in_server(source: PluginSource, declaration: PluginDeclaration) -> PluginCode:
    found: dict[tuple[PartKind, str], Any] = {}
    for part in declaration.parts:
        if not part.attr or part.kind not in _HOLDS or getattr(part, "native", False):
            continue  # data: there is nothing to look up
        value = _attribute(source, source.locate(part.file), part.attr)
        if not _is_a(value, part.kind):
            raise PluginCodeError(
                Finding(
                    code=FindingCode.plugin_part_missing,
                    message=f"`{part.attr}` is no {part.kind.value} once {part.file} has run.",
                    file=part.file,
                    line=part.line,
                    fix="Define it once, at the top level, and do not change it afterwards.",
                )
            )
        found[part.kind, part.name] = value
    return found


_LOADERS: Mapping[CodeHome, Callable[[PluginSource, PluginDeclaration], PluginCode]] = {
    CodeHome.server: _load_in_server,
}


def load_attribute(root: str | Path, module: str, attr: str) -> Any:
    """``attr`` of one Python file of the plugin at ``root``.

    Args:
        root: Where the plugin is: ``PluginRecord.root``.
        module: The file, as the plugin's record names it: from the folder its Python is in
            (:attr:`~.source.PluginSource.python_root`).
        attr: The top-level name in it.

    Raises:
        PluginCodeError: The file raised while it was imported, or has no such name.
        SourceProblem: There is no plugin at ``root``.
    """

    source = PluginSource.at(root)
    return _attribute(source, source.python_root / module, attr)


def _attribute(source: PluginSource, path: Path, attr: str) -> Any:
    module = import_file(source, path)
    try:
        return getattr(module, attr)
    except AttributeError:
        file = source.relative(path)
        raise PluginCodeError(
            Finding(
                code=FindingCode.plugin_part_missing,
                message=f"`{attr}` is not in {file} once the file has run.",
                file=file,
                fix="Define it at the top level of the file.",
            )
        ) from None


def import_file(source: PluginSource, path: Path) -> types.ModuleType:
    """Import one Python file of a plugin into this process.

    The folder a plugin's Python is in becomes a private package, so its files can import each
    other relatively. Imports are kept for each folder, and an installed plugin's folder
    changes with its version.

    Raises:
        PluginCodeError: The file is not the plugin's, or it raised while it was imported.
    """

    file = source.relative(path)
    # A package with a class may keep Python its manifest names beside ``source/``.
    folder = next(
        (f for f in (source.python_root, source.root / NAMESPACE) if within(f, path)), None
    )
    parts = path.relative_to(folder).with_suffix("").parts if folder else ()
    if folder is None or path.suffix != ".py" or any("." in part for part in parts):
        raise PluginCodeError(
            Finding(
                code=FindingCode.plugin_path_outside,
                message=f"`{file}` is not a Python file in the plugin's folder.",
                file=file,
                fix="Put it in the plugin's folder, under a name Python can import.",
            )
        )
    digest = hashlib.sha256(str(folder.resolve()).encode("utf-8")).hexdigest()[:16]
    package = f"_clio_plugin_{digest}"
    for depth in range(len(parts)):
        name = ".".join((package, *parts[:depth]))
        if name not in sys.modules:
            made = types.ModuleType(name)
            made.__path__ = [str(folder.joinpath(*parts[:depth]))]
            made.__package__ = name
            sys.modules[name] = made
    try:
        return importlib.import_module(".".join((package, *parts)))
    except Exception as exc:
        raise PluginCodeError(_import_problem(source, file, exc)) from exc


def _import_problem(source: PluginSource, file: str, exc: Exception) -> Finding:
    """That ``file`` raised ``exc`` while it was imported, at the plugin's own last line."""

    line = 0
    if isinstance(exc, SyntaxError) and exc.filename:
        frames = [(exc.filename, exc.lineno or 0)]
    else:
        frames = [
            (row.filename, row.lineno or 0) for row in traceback.extract_tb(exc.__traceback__)
        ]
    for name, at in frames:
        if Path(name).is_relative_to(source.root):
            file, line = source.relative(Path(name)), at
    detail = traceback.format_exception_only(type(exc), exc)[-1].strip()
    return Finding(
        code=FindingCode.plugin_import_failed,
        message=f"{file} could not be imported: {detail}",
        file=file,
        line=line,
        fix="Correct that line. The plugin's code is used again once the file can be imported.",
    )


#: The attribute of a ``Plugin`` class that lists each kind of part with code.
_HOLDS = {
    PartKind.tool: "tools",
    PartKind.hook: "hooks",
    PartKind.command: "commands",
    PartKind.data: "data",
    PartKind.flow: "flows",
}


def _is_a(value: Any, kind: PartKind) -> bool:
    """Whether ``value`` is what a list of that kind of part holds."""

    from clio.definition import Owner, _lists, attributes  # noqa: PLC0415 - loads every module

    return _lists.is_a(value, attributes(Owner.plugin)[_HOLDS[kind]].HOLDS)


__all__ = [
    "CodeHome",
    "PluginCode",
    "PluginCodeError",
    "home_of",
    "import_file",
    "load_attribute",
    "load_code",
]
