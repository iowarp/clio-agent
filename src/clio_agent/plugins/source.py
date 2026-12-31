"""What a plugin is on disk: one file, a folder, or a package.

:class:`PluginSource` finds which of the four forms a path has, lists its files and says which
of them can run something, and looks up the paths an author wrote. It reads names and folders
only: what the files say is for :mod:`clio_agent.plugins.class_reader`.

==================  =====================================================================
Form                Where its ``Plugin`` class is
==================  =====================================================================
``file``            ``lab_safety.py``: the file itself
``folder``          ``lab-safety/plugin.py``, with its other files beside it
``package``         ``plugin.json`` and ``ai.iowarp.clio/source/plugin.py``: what export writes
``released``        ``plugin.json`` and no class: parts are found by the folders they are in
==================  =====================================================================

:attr:`PluginSource.root` is what is installed, digested and trusted. :attr:`PluginSource.base`
is the plugin's folder as its author sees it: a path in the class and a relative import start
there, and so does ``file`` of a part and of a finding. In a package that has a class it is
``source/``; a file of the package around it is named from ``root``.
"""

from __future__ import annotations

import hashlib
import os
from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import Any

from clio._rules import NAMESPACE, within
from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode
from clio_agent.plugins.package_files import outside_link, package_files

#: The name of the file that holds the class in a folder.
CLASS_FILE = "plugin.py"
#: Where a package keeps the author's folder, unchanged.
SOURCE_FOLDER = f"{NAMESPACE}/source"
#: The folders of ``ai.iowarp.clio/`` that hold the Python parts of a package without a class.
PYTHON_FOLDERS = ("tools", "hooks", "data", "subagents", "flows", "peers")


class SourceForm(StrEnum):
    """The forms a plugin has on disk."""

    file = "file"
    folder = "folder"
    package = "package"
    released = "released"


class SourceProblem(ValueError):
    """A path that is no plugin, or that a plugin may not name; ``finding`` says why."""

    def __init__(self, finding: Finding) -> None:
        super().__init__(f"{finding.message} {finding.fix}".strip())
        self.finding = finding


@dataclass(frozen=True)
class SourceFile:
    """One file of a plugin."""

    #: Relative to :attr:`PluginSource.root`, with ``/``.
    path: str
    #: It can run something, so a change to it is a change of code.
    code: bool


@dataclass(frozen=True)
class PluginSource:
    """A plugin's files. Make one with :meth:`at`."""

    #: The folder that holds the files: a single file's own folder, which is not the plugin's.
    root: Path
    form: SourceForm
    #: The single file's name; empty for a folder or a package.
    name: str = ""

    @classmethod
    def at(cls, path: str | os.PathLike[str]) -> PluginSource:
        """The plugin at ``path``: a ``.py`` file, a folder or a package.

        Raises:
            SourceProblem: There is no plugin there.
        """

        if not os.fspath(path):  # it would be the folder the server was started in
            raise SourceProblem(
                Finding(
                    code=FindingCode.plugin_class_missing,
                    message="No path was given to read a plugin from.",
                    fix="Give the path of a .py file or of a folder.",
                )
            )
        given = Path(path)
        root = given.resolve()
        if _is_file(root) and root.suffix == ".py":
            if root.name == CLASS_FILE:
                return cls.at(root.parent)
            return cls(root.parent, SourceForm.file, root.name)
        if _is_file(root / CLASS_FILE):
            return cls(root, SourceForm.folder)
        if _is_file(root / MANIFEST_FILE):
            has_class = _is_file(root / SOURCE_FOLDER / CLASS_FILE)
            return cls(root, SourceForm.package if has_class else SourceForm.released)
        raise SourceProblem(
            Finding(
                code=FindingCode.plugin_class_missing,
                message=f"There is no plugin in {given.name or given}.",
                fix=f"Give a .py file with a Plugin class, a folder with {CLASS_FILE}, or a "
                f"package with {MANIFEST_FILE}.",
            )
        )

    @property
    def base(self) -> Path:
        """The plugin's folder as its author sees it (see the module docstring)."""

        return self.root / SOURCE_FOLDER if self.form is SourceForm.package else self.root

    @property
    def python_root(self) -> Path:
        """The folder the plugin's Python is in: where a relative import of it stays."""

        return self.root / NAMESPACE if self.form is SourceForm.released else self.base

    @property
    def command_folders(self) -> tuple[Path, ...]:
        """The folders whose Markdown files are commands. With a class that is ``commands/``
        too: another host reads it, so an author may write it."""

        if self.form is SourceForm.file:
            return ()
        inside = self.root / NAMESPACE
        starts = (inside,) if self.form is SourceForm.released else (self.base, inside, self.root)
        return tuple(dict.fromkeys(start / "commands" for start in starts))

    @property
    def path(self) -> Path:
        """What :meth:`at` finds this plugin by: its file, or its folder."""

        return self.root / self.name if self.form is SourceForm.file else self.root

    @property
    def class_file(self) -> str:
        """The file with the class, relative to :attr:`base`; empty when it has none."""

        if self.form is SourceForm.released:
            return ""
        return self.name if self.form is SourceForm.file else CLASS_FILE

    @property
    def manifest(self) -> Path | None:
        """Its ``plugin.json``, when it has one."""

        path = self.root / MANIFEST_FILE
        return path if self.form is not SourceForm.file and _is_file(path) else None

    # ------------------------------------------------------------- code and text

    def files(self, servers: Mapping[str, Mapping[str, Any]] | None = None) -> list[SourceFile]:
        """Every file, in name order, and whether it is code or text.

        A file is text when its name says it only describes (Markdown, a picture, the
        manifest) and no MCP server runs it. Everything else is code.

        Args:
            servers: The entries of the plugin's MCP servers by name, for the files they run.
                Default: those of ``mcp.json``.
        """

        from clio_agent.plugins.loader import is_text_file  # noqa: PLC0415 - it reads this

        if self.form is SourceForm.file:
            return [SourceFile(self.name, True)]
        named = self._named(servers)
        rows = [(path.relative_to(self.root).as_posix(), path) for path in package_files(self.root)]
        return [
            SourceFile(relative, not is_text_file(relative) or path.resolve() in named)
            for relative, path in sorted(rows)
        ]

    def digests(self, servers: Mapping[str, Mapping[str, Any]] | None = None) -> tuple[str, str]:
        """The digest of the code and of the text, as trust keeps them.

        Args:
            servers: As for :meth:`files`.
        """

        from clio_agent.plugins.loader import tree_digests  # noqa: PLC0415 - it reads this

        if self.form is SourceForm.file:
            code = hashlib.sha256(self.name.encode("utf-8") + b"\0")
            code.update(hashlib.sha256((self.root / self.name).read_bytes()).digest())
            return code.hexdigest(), hashlib.sha256().hexdigest()
        return tree_digests(self.root, referenced=self._named(servers))

    def _named(self, servers: Mapping[str, Mapping[str, Any]] | None) -> set[Path]:
        """The files the MCP servers of the plugin run."""

        from clio_agent.plugins.loader import referenced_files  # noqa: PLC0415 - it reads this
        from clio_agent.plugins.manifest import read_mcp_config  # noqa: PLC0415

        if servers is None:
            servers = read_mcp_config(self.root, "")[0]
        return referenced_files(self.root, servers)

    # --------------------------------------------------------------------- paths

    def resolve(self, written: str, *, file: str = "", line: int = 0) -> Path:
        """The file or folder an author named with ``written``, which need not exist.

        Args:
            written: The path as the author wrote it, relative to :attr:`base`.
            file: Where it is written, for the finding.
            line: The line there.

        Raises:
            SourceProblem: It is not in the plugin's folder.
        """

        def refuse(message: str, fix: str) -> SourceProblem:
            return SourceProblem(
                Finding(
                    code=FindingCode.plugin_path_outside,
                    message=message,
                    file=file,
                    line=line,
                    fix=fix,
                )
            )

        if self.form is SourceForm.file:
            folder = self.name.removesuffix(".py").replace("_", "-")
            raise refuse(
                f"`{written}` is a path, and this plugin is a single file with no folder.",
                f"Make a folder {folder}/, put this file in it as {CLASS_FILE}, and put "
                f"`{written}` beside it.",
            )
        plain = PurePosixPath(written)
        path = self.base / written
        if (
            not written.strip()
            or not written.isprintable()
            or plain.is_absolute()
            or ".." in plain.parts
            or "\\" in written
            or ":" in written
            or written.startswith("~")
            or not within(self.base, path)
        ):
            raise refuse(
                f"`{written}` is not in the plugin's folder.",
                "Copy it into the plugin's folder, and write its path from there, such as "
                "skills/report.",
            )
        return path

    def relative(self, path: Path) -> str:
        """``path`` as a part or a finding names it: from :attr:`base`, else from the root."""

        for start in (self.base, self.root):
            if path.is_relative_to(start):
                return path.relative_to(start).as_posix()
        return path.name

    def locate(self, relative: str) -> Path:
        """The file a part or a finding names (the reverse of :meth:`relative`)."""

        path = self.base / relative
        return path if path.exists() else self.root / relative

    def outside_link(self) -> Finding | None:
        """The first link that leaves the plugin's folder, or that is a folder: none may."""

        found = None if self.form is SourceForm.file else outside_link(self.root)
        if found is None:
            return None
        name = self.relative(found)
        return Finding(
            code=FindingCode.plugin_path_outside,
            message=f"`{name}` is a link to something outside the plugin's folder, or to a folder.",
            file=name,
            fix="Put a copy there in place of the link.",
        )


def _is_file(path: Path) -> bool:
    return os.path.isfile(win_extended_path(path.absolute()))


__all__ = [
    "CLASS_FILE",
    "PYTHON_FOLDERS",
    "SOURCE_FOLDER",
    "PluginSource",
    "SourceFile",
    "SourceForm",
    "SourceProblem",
]
