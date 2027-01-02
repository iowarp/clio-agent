"""One plugin file on disk, and the versions of it CLIO keeps.

What runs is never the file a person edits but a copy of it, made when CLIO noticed the change.
A version is one folder of the plugin store, named by its files and its packages, and never
written again::

    snapshots/<place>/<digest>/
        package/            the plugin as a package (plugins/packager.py): what is loaded
        declaration.json    what its files state, read without running them
        card.json           the card the person accepted; absent until they do
        pylock.toml         its Python packages (plugins/environment_lock.py). A version whose
                            packages were not looked up yet has none
        npm-lock.json       its npm packages (plugins/npm_lock.py), in the same way; absent
                            too for a plugin that needs none

A folder of another host's format (a Claude Code plugin, or skills alone) has no class and no
card: its ``package/`` is a copy, and there is no ``declaration.json``.
"""

from __future__ import annotations

import hashlib
import json
import os
import uuid
from collections.abc import Callable, Iterable
from contextlib import suppress
from dataclasses import dataclass, replace
from pathlib import Path

from pydantic import ValidationError

from clio_agent.platform_paths import (
    atomic_write_text,
    remove_tree,
    rename_extended,
    win_extended_path,
)
from clio_agent.plugins.card import Card
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import PluginDeclaration
from clio_agent.plugins.environment_errors import PluginPackagesError
from clio_agent.plugins.environment_lock import LOCK_FILE, Lock, resolve
from clio_agent.plugins.findings import Finding, FindingCode, ManifestError
from clio_agent.plugins.installations import PackageLock
from clio_agent.plugins.loader import PluginLoadError, load_plugin, tree_digests
from clio_agent.plugins.marketplace import detect_format, read_marketplace
from clio_agent.plugins.npm_lock import NPM_LOCK_FILE, NpmLock
from clio_agent.plugins.package_contents import LeftOut
from clio_agent.plugins.package_files import outside_link, source_stamp
from clio_agent.plugins.packager import PackageFiles, pack, tree, write_file
from clio_agent.plugins.records import Diagnostic, PluginRecord
from clio_agent.plugins.source import CLASS_FILE, PluginSource, SourceProblem

PACKAGE = "package"
DECLARATION_FILE = "declaration.json"
CARD_FILE = "card.json"
#: Bumped when reading the same files gives something else: every file is then read again.
FILE_READER = 1


@dataclass(frozen=True)
class Locks:
    """The packages kept with a version; ``None`` where they were not looked up, or it has none."""

    python: Lock | None = None
    npm: NpmLock | None = None


@dataclass(frozen=True)
class FileReading:
    """What CLIO read of one plugin file."""

    #: Its name in the folder it is in: ``lab_safety.py`` or ``lab-safety``.
    name: str
    stamp: str
    #: The digest of everything in it, whether or not it ships.
    source: str
    #: The plugin's id; empty when it cannot be told.
    plugin: str = ""
    #: The version made of it, not trusted; ``None`` with a mistake in :attr:`diagnostics`.
    record: PluginRecord | None = None
    diagnostics: tuple[Diagnostic, ...] = ()
    left_out: tuple[LeftOut, ...] = ()


def plugin_files(folder: Path) -> dict[str, Path]:
    """The plugin files in a folder, by name: each ``.py`` file, and each folder.

    What starts with a dot or an underscore is nobody's plugin, and neither is any other file,
    such as a ``README.md`` beside them.
    """

    try:
        with os.scandir(win_extended_path(folder.absolute())) as entries:
            names = sorted(
                entry.name
                for entry in entries
                if entry.name[0] not in "._"
                and (entry.name.endswith(".py") or entry.is_dir() or entry.is_junction())
            )
    except (FileNotFoundError, NotADirectoryError):
        return {}
    return {name: folder / name for name in names}


def stamp_of(path: Path) -> str:
    """The version of a plugin file by its files' names, sizes and times: "maybe changed"."""

    try:
        return f"{FILE_READER}:{source_stamp(path)}"
    except OSError:
        return ""  # gone, or being written: it is read again


def source_digest(path: Path) -> str:
    """The digest of everything in a plugin file."""

    if path.is_file():
        return hashlib.sha256(path.read_bytes()).hexdigest()
    return hashlib.sha256("".join(tree_digests(path)).encode()).hexdigest()


def read_file(
    store_root: Path, market: str, path: Path, locks: Callable[[str], Iterable[Locks]]
) -> FileReading:
    """Read the plugin file at ``path`` without running it, and keep the version it is now.

    ``locks`` gives the packages accepted for a plugin: a version that still has the same list
    of requirements keeps them.
    A mistake is in ``diagnostics`` of the reading, named by its place in the person's own
    file. Nothing is kept then.
    """

    stamp = stamp_of(path)  # before reading: a change made meanwhile is noticed the next time
    if path.is_symlink() or path.is_junction():
        problem = _outside(path.name, "is a link")
        return FileReading(path.name, stamp, "", diagnostics=(problem,))
    try:
        source, kind = source_digest(path), detect_format(path)
    except OSError as exc:
        return FileReading(path.name, "", "", diagnostics=(_unreadable(path.name, exc),))
    reading = FileReading(path.name, stamp, source)
    try:
        if kind == "plugin":
            return _read_plugin(store_root, market, path, reading, locks)
        if kind in ("claude-code-plugin", "skills"):
            return _read_copy(store_root, market, path, reading)
    except (SourceProblem, ManifestError) as exc:
        return replace(reading, diagnostics=(exc.finding.diagnostic(path.name),))
    except PluginLoadError as exc:
        return replace(reading, diagnostics=(exc.diagnostic(path.name),))
    except OSError as exc:
        return replace(reading, stamp="", diagnostics=(_unreadable(path.name, exc),))
    nothing = Finding(
        code=FindingCode.plugin_class_missing,
        message=f"There is no plugin in {path.name}.",
        fix=f"Put a {CLASS_FILE} with a Plugin class in it, or a package with plugin.json.",
    )
    return replace(reading, diagnostics=(nothing.diagnostic(path.name),))


def _read_plugin(
    store_root: Path,
    market: str,
    path: Path,
    reading: FileReading,
    locks: Callable[[str], Iterable[Locks]],
) -> FileReading:
    seen = load_plugin(path, marketplace=market, trusted=False)
    reading = replace(reading, plugin=seen.id)
    if seen.errors:
        return replace(reading, diagnostics=tuple(seen.errors))
    source = PluginSource.at(path)
    declaration = PluginClassReader().read(source)
    packed = pack(declaration, source)
    left_out = packed.left_out
    if packed.findings:
        rows = tuple(finding.diagnostic(seen.id) for finding in packed.findings)
        return replace(reading, diagnostics=rows, left_out=left_out)
    root = _write(store_root, market, packed.files, _still(declaration, locks(seen.id)))
    record = load_version(root, market, seen.id, trusted=False)
    # The package is what was read last: a file saved in between is judged by its version.
    return replace(
        reading,
        plugin=record.id,
        record=None if record.errors else record,
        diagnostics=tuple(record.errors or _warnings(seen)),
        left_out=left_out,
    )


def _still(declaration: PluginDeclaration, locks: Iterable[Locks]) -> Locks:
    """The packages accepted for the lists of requirements the plugin still has."""

    before, npm = list(locks), declaration.npm_requirements
    python = [row.python for row in before if row.python is not None]
    other = [row.npm for row in before if row.npm is not None]
    return Locks(
        next(
            (lock for lock in python if lock.covers(declaration.requirements)),
            _no_packages(declaration),
        ),
        next((lock for lock in other if npm and lock.covers(npm)), None),
    )


def _read_copy(store_root: Path, market: str, path: Path, reading: FileReading) -> FileReading:
    if (link := outside_link(path)) is not None:
        name = link.relative_to(path).as_posix()
        return replace(reading, diagnostics=(_outside(name, "is a link that leaves its folder"),))
    root = _write(store_root, market, tree(path), described=False)
    record = load_version(root, market, path.name, trusted=False)
    return replace(
        reading,
        plugin=record.id,
        record=None if record.errors else record,
        diagnostics=tuple(record.errors or _warnings(record)),
    )


def _warnings(record: PluginRecord) -> list[Diagnostic]:
    """What is worth saying of a plugin that works. That it waits is said by its state."""

    return [row for row in record.diagnostics if row.code != "plugin_untrusted"]


def _outside(name: str, what: str) -> Diagnostic:
    return Finding(
        code=FindingCode.plugin_path_outside,
        message=f"`{name}` {what}.",
        file=name,
        fix="Put a copy there in place of the link.",
    ).diagnostic(name)


def _unreadable(name: str, exc: OSError) -> Diagnostic:
    fix = "Check the permissions of the file and its folder."
    message = f"{name} cannot be read: {exc.strerror or exc}"
    return Diagnostic("error", "plugin_file_unreadable", message, name, name, 0, fix)


# --------------------------------------------------------------------- the versions


def write_version(store_root: Path, market: str, source: PluginSource) -> Path:
    """Keep the version a plugin's files are now.

    Returns:
        Its package: what :attr:`~.records.PluginRecord.root` of its record names.

    Raises:
        SourceProblem: The plugin holds a link that leaves its folder.
        ManifestError: Its ``plugin.json`` is not valid.
    """

    declaration = PluginClassReader().read(source)
    files = pack(declaration, source).files
    return _write(store_root, market, files, Locks(_no_packages(declaration)))


def with_locks(store_root: Path, market: str, root: Path, locks: Locks) -> Path:
    """The version whose package is ``root``, kept again with the packages of ``locks``."""

    return _write(store_root, market, tree(root), locks)


def _no_packages(declaration: PluginDeclaration) -> Lock | None:
    """The lock of a plugin without requirements, which needs no package index."""

    if declaration.requirements:
        return None
    try:
        return resolve(())
    except PluginPackagesError:
        return None  # there are no packages for this kind of computer: its environment says so


def lock_of(root: Path) -> Lock | None:
    """The packages kept with a version; ``None`` when they were not looked up."""

    if root.name != PACKAGE:
        return None
    try:
        return Lock.parse((root.parent / LOCK_FILE).read_text(encoding="utf-8"))
    except (OSError, PluginPackagesError):
        return None


def npm_lock_of(root: Path) -> NpmLock | None:
    """The npm packages kept with a version; ``None`` when it has none or they were not looked
    up."""

    if root.name != PACKAGE:
        return None
    try:
        return NpmLock.parse((root.parent / NPM_LOCK_FILE).read_text(encoding="utf-8"))
    except (OSError, PluginPackagesError):
        return None


def locks_of(root: Path) -> Locks:
    """All packages kept with a version."""

    return Locks(lock_of(root), npm_lock_of(root))


def _write(
    store_root: Path,
    market: str,
    files: PackageFiles,
    locks: Locks = Locks(),
    *,
    described: bool = True,
) -> Path:
    digest = hashlib.sha256()
    for path, file in sorted(files.items()):
        digest.update(f"{path}\0{int(file.executable)}\0{len(file.data)}\0".encode())
        digest.update(file.data)
    kept: dict[str, PackageLock | None] = {LOCK_FILE: locks.python, NPM_LOCK_FILE: locks.npm}
    for lock in filter(None, kept.values()):
        digest.update(lock.digest.encode())
    target = store_root / "snapshots" / market / digest.hexdigest()[:16]
    package = target / PACKAGE
    if target.is_dir():
        return package
    staging = target.with_name(f"{target.name}.partial-{uuid.uuid4().hex[:12]}")
    try:
        for path, file in files.items():
            write_file(staging / PACKAGE / path, file)
        if described:
            stated = PluginClassReader().read(PluginSource.at(staging / PACKAGE))
            (staging / DECLARATION_FILE).write_text(stated.model_dump_json(), encoding="utf-8")
        for name, said in kept.items():
            if said is not None:
                (staging / name).write_text(said.text, encoding="utf-8", newline="\n")
        rename_extended(staging, target)
    except OSError:
        with suppress(OSError):
            remove_tree(staging)
        if not target.is_dir():
            raise
        # Another process kept the same version first: its copy is identical.
    return package


def load_version(root: Path, market: str, plugin: str, *, trusted: bool) -> PluginRecord:
    """The record of a kept version.

    Raises:
        PluginLoadError: It cannot be loaded.
        OSError: It is not on disk any more.
    """

    if detect_format(root) == "plugin":
        return load_plugin(root, marketplace=market, trusted=trusted)
    contents = read_marketplace(root, trusted=trusted, name_hint=plugin)
    if len(contents.plugins) != 1:
        raise PluginLoadError(f"{plugin}: not one plugin")
    return replace(contents.plugins[0], marketplace=market)


def version_id(root: str | Path) -> str:
    """What names a version: the folder of the store it is in."""

    path = Path(root)
    if path.name == PACKAGE:
        return path.parent.name
    # Kept by a CLIO from before ``my-plugins/``: in one copy of all of them, or alone.
    return path.parent.parent.name if path.parent.name == "plugins" else path.name


def is_version(root: str | Path, version: str) -> bool:
    """Whether the version kept at ``root`` is the one named ``version``, or that one with the
    packages that were found for it since, which name it anew."""

    path = Path(root)
    if version_id(path) == version:
        return True
    if path.name != PACKAGE:
        return False
    kept = {it.name: it for it in path.parent.parent.iterdir()}.get(version)
    if kept is None or not (kept / PACKAGE).is_dir():
        return False
    if not _had_fewer(kept, path.parent):
        return False
    return tree_digests(kept / PACKAGE) == tree_digests(path)


def _had_fewer(kept: Path, now: Path) -> bool:
    """Whether the version ``now`` only adds to the packages of ``kept``."""

    return all(
        not (kept / name).is_file()
        or ((now / name).is_file() and (kept / name).read_bytes() == (now / name).read_bytes())
        for name in (LOCK_FILE, NPM_LOCK_FILE)
    )


def declaration_of(record: PluginRecord) -> PluginDeclaration | None:
    """What the version of ``record`` states, as it was read when it was kept.

    ``None`` for a plugin of another host's format, which has none.
    """

    if record.format != "agent-plugins":
        return None
    root = Path(record.root)
    if root.name == PACKAGE:
        with suppress(OSError, ValidationError):  # kept by a CLIO that wrote it another way
            text = (root.parent / DECLARATION_FILE).read_text(encoding="utf-8")
            return PluginDeclaration.model_validate_json(text)
    return PluginClassReader().read(PluginSource.at(root))


def keep_card(root: str | Path, card: Card | None) -> None:
    """Keep the card a person accepted beside its version."""

    if card is not None and Path(root).name == PACKAGE:
        atomic_write_text(Path(root).parent / CARD_FILE, card.model_dump_json())


def left_out_rows(rows: Iterable[LeftOut]) -> list[dict[str, str]]:
    """What of a plugin file is not in its version, as the state and the API carry it."""

    return [json.loads(row.model_dump_json()) for row in rows]


__all__ = [
    "CARD_FILE",
    "DECLARATION_FILE",
    "PACKAGE",
    "FileReading",
    "Locks",
    "declaration_of",
    "is_version",
    "keep_card",
    "left_out_rows",
    "load_version",
    "lock_of",
    "locks_of",
    "npm_lock_of",
    "plugin_files",
    "read_file",
    "source_digest",
    "stamp_of",
    "version_id",
    "with_locks",
    "write_version",
]
