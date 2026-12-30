"""The one place that runs a plugin's own code.

Listing, checking, reviewing and resolving a plugin read its files
(:mod:`clio_agent.plugins.class_reader`) and import none of them. What runs an accepted
plugin's code comes here:

* :func:`load_code` gives every function and class a plugin declares, by its part. For a plugin
  whose code runs in a process of its own that is where to find each (:class:`WorkerPart`), and
  nothing is imported here.
* :func:`load_attribute` and :func:`import_file` give one of them, or one file, for a caller
  that runs a single module in the server: a flow, a peer's launcher and the ``@host_call``
  functions of a kernel binding.

Where the code of a plugin runs depends on where the plugin comes from: :func:`home_of` says
it, and ``_LOADERS`` has the way for each :class:`CodeHome`. What runs a part is
:mod:`clio_agent.plugins.running`.
"""

from __future__ import annotations

import traceback
import types
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio._rules import NAMESPACE, within
from clio_agent.plugins._importing import import_under, raised_at
from clio_agent.plugins.declaration import PartKind, PluginDeclaration
from clio_agent.plugins.findings import Finding, FindingCode
from clio_agent.plugins.source import PluginSource

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution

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
    #: A process of the plugin's own (:mod:`clio_agent.hooks._workers`).
    worker = "worker"


def home_of(marketplace: str, requirements: Iterable[str] = ()) -> CodeHome:
    """Where the code of a plugin of ``marketplace`` runs.

    That is the server for CLIO's own plugins and a process of its own for every other. One of
    CLIO's that needs Python packages (``requirements``) has a process too: the server cannot
    import them.
    """

    from clio_agent.plugins.compose import PRODUCT_MARKETPLACES  # noqa: PLC0415 - it loads much

    ours = marketplace in PRODUCT_MARKETPLACES and not tuple(requirements)
    return CodeHome.server if ours else CodeHome.worker


def home_in(resolution: Resolution, plugin: str) -> CodeHome:
    """Where the code of ``plugin`` runs, for a conversation with ``resolution``.

    Raises:
        LookupError: The conversation does not have it.
    """

    row = next((row for row in resolution.plugins if row["id"] == plugin), None)
    if row is None:
        raise LookupError(f"the conversation has no plugin {plugin!r}")
    return home_of(str(row.get("marketplace") or ""), row.get("requirements") or ())


@dataclass(frozen=True)
class WorkerPart:
    """A part of a plugin whose code runs in a process of its own: where that finds it."""

    kind: PartKind
    name: str
    #: Its file, from the folder the plugin's Python is in.
    module: str
    #: Its name in the file.
    attr: str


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

    return _LOADERS[home_of(marketplace, declaration.requirements)](source, declaration)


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


def _parts_of_worker(source: PluginSource, declaration: PluginDeclaration) -> PluginCode:
    return {
        (part.kind, part.name): WorkerPart(
            part.kind,
            part.name,
            source.locate(part.file).relative_to(source.python_root).as_posix(),
            part.attr,
        )
        for part in declaration.parts
        if part.attr and part.kind in _IN_WORKER
    }


_LOADERS: Mapping[CodeHome, Callable[[PluginSource, PluginDeclaration], PluginCode]] = {
    CodeHome.server: _load_in_server,
    CodeHome.worker: _parts_of_worker,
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
    try:
        return import_under(folder, parts)
    except Exception as exc:
        raise PluginCodeError(_import_problem(source, file, exc)) from exc


def _import_problem(source: PluginSource, file: str, exc: Exception) -> Finding:
    """That ``file`` raised ``exc`` while it was imported, at the plugin's own last line."""

    line = 0
    if at := raised_at(source.root, exc):
        file, line = source.relative(at[0]), at[1]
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


#: The parts whose code runs where the plugin's does. The others with code (a flow, a peer's
#: launcher, the ``@host_call`` functions of a kernel binding) run in the server, whoever wrote
#: them, and the plugin's card says so.
_IN_WORKER = frozenset({PartKind.tool, PartKind.hook, PartKind.command, PartKind.data})


def _is_a(value: Any, kind: PartKind) -> bool:
    """Whether ``value`` is what a list of that kind of part holds."""

    from clio.definition import Owner, _lists, attributes  # noqa: PLC0415 - loads every module

    return _lists.is_a(value, attributes(Owner.plugin)[_HOLDS[kind]].HOLDS)


__all__ = [
    "CodeHome",
    "PluginCode",
    "PluginCodeError",
    "WorkerPart",
    "home_in",
    "home_of",
    "import_file",
    "load_attribute",
    "load_code",
]
