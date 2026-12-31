"""Plugins Clio writes among the person's own, with who wrote each version.

``make_plugin`` writes a plugin into the person's ``my-plugins/`` folder
(:mod:`clio_agent.plugins.personal`), where the UI's Create a skill, Upload and Compose a plugin
write too (:mod:`clio_agent.plugins.local`). In the store, ``<store>/authorship/<name>.json``
records every version Clio wrote: the conversation, the digest and file hashes of
exactly what it wrote, the plugin it is a variation of, and the diff from the version
before. A plugin counts as Clio-authored only while its folder still matches the last
version's digest: a file edited any other way makes it the person's.

* Writing the name of a plugin Clio wrote makes its next version.
* A plugin the person wrote, uploaded or changed can be rewritten too, where its file is. They
  are asked about the change like about any, and what they had is put back when they say no
  (:func:`put_back`).
* A name another marketplace (or CLIO itself) provides is ``name_taken_by_marketplace``:
  a change to someone else's plugin is written as the person's variation, under a new
  name, with ``variation_of`` naming the original, which is never edited.

The review is read from the files without importing them (the plugin may not be
trusted yet): each flow's id, description and drawn ``shape``, each tool, hook and
script binding with what it says it does, the tool servers it starts, and what the code
reaches directly, from its imports and calls.
"""

from __future__ import annotations

import ast
import difflib
import hashlib
import json
import shutil
from collections.abc import Callable, Iterable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path, PurePosixPath
from typing import Any

from clio.versions import valid_plugin_id
from clio_agent.platform_paths import remove_tree
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import (
    FlowPart,
    HookPart,
    Part,
    PluginDeclaration,
    SubagentPart,
    ToolPart,
)
from clio_agent.plugins.loader import is_text_file
from clio_agent.plugins.personal_state import MY_PLUGINS, PROJECT_PREFIX, my_plugins_folder
from clio_agent.plugins.source import (
    CLASS_FILE,
    SOURCE_FOLDER,
    PluginSource,
    SourceForm,
    SourceProblem,
)

#: The marketplace every plugin the person owns lands in (UI and ``make_plugin``).
PRIVATE_MARKETPLACE = MY_PLUGINS
#: What a module reaches when it imports one of these (top-level names).
_REACH_IMPORTS = {
    "files": {"os", "pathlib", "shutil", "io", "tempfile", "glob", "fileinput"},
    # ``os`` can run commands too (os.system), so it counts as both.
    "commands": {"os", "subprocess", "pty", "multiprocessing"},
    "network": {"socket", "http", "urllib", "requests", "httpx", "aiohttp", "ftplib", "smtplib"},
    "dynamic code": {"importlib", "ctypes", "pickle", "marshal"},
}
#: Builtin calls that reach the same things without an import.
_REACH_CALLS = {"open": "files", "eval": "dynamic code", "exec": "dynamic code"}
_REACH_CALLS |= {"__import__": "dynamic code", "compile": "dynamic code"}
#: The review carries the source files up to this many characters in all.
_REVIEW_SOURCE_LIMIT = 100_000
#: A recorded diff keeps this many characters; the rest is counted, not kept.
_DIFF_LIMIT = 200_000


class AuthoredError(ValueError):
    """A plugin that cannot be written as given; ``reason`` is the typed cause."""

    def __init__(self, reason: str, message: str, **details: Any) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = details


def private_root(store_root: Path) -> Path:
    """The folder of the person's own plugins."""

    return my_plugins_folder(store_root)


def plugin_folder(store_root: Path, name: str) -> Path:
    """Where Clio writes the plugin ``name``."""

    return private_root(store_root) / name


def in_place(market: str) -> bool:
    """Whether the plugins of ``market`` are plugin files, which Clio may have written."""

    return market == PRIVATE_MARKETPLACE or market.startswith(PROJECT_PREFIX)


def record_name(market: str, plugin: str) -> str:
    """What the record of who wrote a plugin file goes by: its id, with its project's before it,
    so that two projects can have a plugin of one name."""

    return plugin if market == PRIVATE_MARKETPLACE else f"{market}/{plugin}"


def move_record(store_root: Path, plugin: str, old: str, new: str) -> None:
    """The file of a plugin moved from one place to the other: who wrote it goes along."""

    was, now = record_name(old, plugin), record_name(new, plugin)
    for path_of in (_record_path, _before_path):
        there = path_of(store_root, was)
        if there.exists():
            target = path_of(store_root, now)
            remove_tree(target) if target.is_dir() else target.unlink(missing_ok=True)
            target.parent.mkdir(parents=True, exist_ok=True)
            there.rename(target)


def _record_path(store_root: Path, name: str) -> Path:
    return store_root / "authorship" / f"{name}.json"


def _relative(path: str) -> PurePosixPath:
    relative = PurePosixPath(path)
    # Checked as POSIX but written with the native path: a backslash, a drive or a
    # stream (``:``) would climb out of the folder on Windows.
    native_escape = "\\" in path or ":" in path
    if native_escape or relative.is_absolute() or not relative.parts or ".." in relative.parts:
        raise AuthoredError("path_outside_plugin", f"{path!r} is not a path inside the plugin")
    return relative


def _files(folder: Path) -> list[Path]:
    """The files of a plugin; ``folder`` is the file itself for one that is a single file."""

    if folder.is_file():
        return [folder]
    return sorted(
        p
        for p in folder.rglob("*")
        if p.is_file() and "__pycache__" not in p.relative_to(folder).parts
    )


def file_hashes(folder: Path) -> dict[str, str]:
    """Each file's sha256, by its path inside ``folder`` (caches excluded)."""

    return {_name(p, folder): hashlib.sha256(p.read_bytes()).hexdigest() for p in _files(folder)}


def _name(path: Path, folder: Path) -> str:
    """The path of a file inside its plugin. A plugin of one file has it as ``plugin.py``."""

    return CLASS_FILE if path == folder else path.relative_to(folder).as_posix()


def folder_digest(folder: Path) -> str:
    """The digest of every file under ``folder`` (names and contents), caches excluded."""

    digest = hashlib.sha256()
    for relative, sha in sorted(file_hashes(folder).items()):
        digest.update(relative.encode() + b"\0")
        digest.update(bytes.fromhex(sha))
    return digest.hexdigest()


def history(store_root: Path, name: str) -> dict[str, Any] | None:
    """Every version Clio wrote of ``name``, or ``None`` when Clio never wrote it."""

    try:
        record = json.loads(_record_path(store_root, name).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, json.JSONDecodeError) as exc:
        raise AuthoredError(
            "authorship_unreadable", f"the authorship record of {name!r} cannot be read: {exc}"
        ) from exc
    return record if isinstance(record, dict) and record.get("versions") else None


def authorship(store_root: Path, name: str, folder: Path | None = None) -> dict[str, Any] | None:
    """The last version Clio wrote of ``name`` while ``folder`` (default: its folder among the
    person's plugins; the copy that runs, to check what runs) still matches it."""

    record = history(store_root, name)
    folder = folder if folder is not None else plugin_folder(store_root, name)
    if record is None or not folder.exists():
        return None
    latest = dict(record["versions"][-1])
    if folder_digest(folder) != latest.get("digest") and not _package_of(folder, latest):
        return None
    return {"name": name, **latest, "versions": len(record["versions"])}


def _package_of(folder: Path, version: dict[str, Any]) -> bool:
    """Whether the package in ``folder`` was made of the files of ``version``: every file of the
    author's in it is one of those, unchanged. What the packager makes beside them counts for
    nothing, and neither does a file it left out."""

    source = folder / SOURCE_FOLDER
    if not (source / CLASS_FILE).is_file():
        return False
    wrote = version.get("files") or {}
    return all(wrote.get(path) == sha for path, sha in file_hashes(source).items())


def _diff(before: dict[str, str], after: dict[str, str]) -> dict[str, Any]:
    added = sorted(set(after) - set(before))
    removed = sorted(set(before) - set(after))
    changed = sorted(k for k in set(before) & set(after) if before[k] != after[k])
    chunks: list[str] = []
    for path in [*changed, *added, *removed]:
        lines = difflib.unified_diff(
            before.get(path, "").splitlines(keepends=True),
            after.get(path, "").splitlines(keepends=True),
            fromfile=f"a/{path}" if path in before else "/dev/null",
            tofile=f"b/{path}" if path in after else "/dev/null",
        )
        # A file may end without a line break, and the next line of the difference may not.
        chunks.extend(line if line.endswith("\n") else f"{line}\n" for line in lines)
    text = "".join(chunks)
    executable = sorted(p for p in [*added, *removed, *changed] if not is_text_file(p))
    return {
        "added": added,
        "removed": removed,
        "changed": changed,
        "executable_changed": executable,
        "unified": text[:_DIFF_LIMIT],
        "unified_truncated": max(0, len(text) - _DIFF_LIMIT),
    }


def changes(before: Path | None, after: Path) -> dict[str, Any]:
    """What one version of a plugin changes in the files of another (``None``: there is none),
    as the author has them: without what the packager makes beside them."""

    def written(root: Path) -> dict[str, str]:
        source = root / SOURCE_FOLDER
        return read_texts(source if (source / CLASS_FILE).is_file() else root)

    return _diff(written(before) if before else {}, written(after))


def read_texts(folder: Path, *, only_text: bool = False) -> dict[str, str]:
    """The files of a plugin with their text, by their paths inside it. ``only_text``: without
    those that are not text, such as a picture."""

    return {
        _name(p, folder): p.read_text(encoding="utf-8", errors="replace")
        for p in _files(folder)
        if not only_text or _is_text(p)
    }


def write(
    store_root: Path,
    name: str,
    files: dict[str, str],
    session_id: str,
    *,
    variation_of: str = "",
    taken_elsewhere: str = "",
    where: Path | None = None,
    market: str = PRIVATE_MARKETPLACE,
    others: Mapping[str, bytes] | None = None,
    checked: Callable[[Path], None] | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Write ``name`` among the person's plugins, or where its file is.

    The plugin is replaced as a whole, so a new version leaves no stale file behind; only files
    that are not text, which a model cannot send, stay unless ``others`` has them. What the person themselves had there is
    kept until they answered (:func:`put_back`).

    Args:
        store_root: The plugin store.
        name: The plugin.
        files: Each file's path inside the plugin, with its text.
        session_id: The conversation it is written in.
        variation_of: The plugin it is a variation of.
        taken_elsewhere: The marketplace that already provides a plugin ``name`` (the caller
            reads the installed records); such a name is refused.
        where: The file or folder the plugin is in now, when it is there under another name, or
            in a project.
        market: The marketplace of the place ``where`` is in.
        others: Files that are not text, by their paths.
        checked: Given the folder of the new version before anything of the person's is touched;
            what it raises leaves everything as it was.

    Returns:
        Where it is, and the new version. ``rewrote_person`` says that what was there was the
        person's.

    Raises:
        AuthoredError: It cannot be written as given.
    """

    if not valid_plugin_id(name):
        raise AuthoredError("invalid_plugin_name", f"{name!r} is not a valid plugin name")
    if CLASS_FILE not in files:
        raise AuthoredError(
            "plugin_class_missing",
            f"a plugin is a file named {CLASS_FILE} with one Plugin class, and beside it the "
            f"files the class names. There is no {CLASS_FILE} in files",
        )
    if taken_elsewhere:
        raise AuthoredError(
            "name_taken_by_marketplace",
            f"{name!r} is a plugin of the {taken_elsewhere} marketplace. Its original is never "
            "edited: write the person's variation under a new name, with variation_of set to "
            f"{taken_elsewhere}/{name}",
            marketplace=taken_elsewhere,
        )
    relatives = {_relative(path): text for path, text in files.items()}
    old = where if where is not None else plugin_folder(store_root, name)
    if old.is_symlink():
        raise AuthoredError(
            "plugin_path_outside",
            f"{old.name} in {old.parent} is a link. Clio does not write through one: ask the "
            "person to put the files themselves there",
        )
    folder = old
    pictures = {_relative(path): content for path, content in (others or {}).items()}
    if old.is_file() and (pictures or set(files) != {CLASS_FILE}):
        folder = old.parent / name  # it has other files now
    recorded = record_name(market, name)
    record = history(store_root, recorded)
    before = read_texts(old) if old.exists() else {}
    rewrote = bool(before) and authorship(store_root, recorded, old) is None
    staging = folder.parent / f".{name}.writing"
    remove_tree(staging)
    if old.is_dir():
        for path in _files(old):
            if (held := path.relative_to(old).as_posix()) not in files and not _is_text(path):
                (staging / held).parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(path, staging / held)
    for relative, text in relatives.items():
        target = staging / Path(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8", newline="\n")
    for relative, content in pictures.items():
        target = staging / Path(*relative.parts)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)
    if checked is not None:
        try:
            checked(staging)
        except BaseException:
            remove_tree(staging)
            raise
    versions = list(record["versions"]) if record else []
    version = {
        "session_id": session_id,
        "digest": folder_digest(staging),
        "files": file_hashes(staging),
        "written_at": datetime.now(UTC).isoformat(),
        "variation_of": variation_of or (versions[-1].get("variation_of", "") if versions else ""),
        "diff": _diff(before, read_texts(staging)) if before else None,
        "rewrote_person": rewrote,
    }
    versions.append(version)
    # An authorship version is its position in the plugin's history, counting from 1.
    version["version"] = len(versions)
    if rewrote:
        _keep_before(store_root, recorded, old)
    # The record comes first: whoever sees the new files sees that Clio wrote them.
    _save(store_root, recorded, versions)
    if old.is_file():
        old.unlink()
    else:
        remove_tree(old)
    if folder.suffix == ".py" and folder == old:
        (staging / CLASS_FILE).replace(folder)
        remove_tree(staging)
    else:
        staging.rename(folder)
    return folder, version


def _is_text(path: Path) -> bool:
    try:
        path.read_bytes().decode("utf-8")
    except UnicodeDecodeError:
        return False
    return True


# ------------------------------------------------------- what the person had before


def _before_path(store_root: Path, name: str) -> Path:
    return store_root / "authorship" / f"{name}.before"


def _keep_before(store_root: Path, name: str, old: Path) -> None:
    """Keep the person's own files that are about to be rewritten, under their own name."""

    kept = _before_path(store_root, name)
    remove_tree(kept)
    kept.mkdir(parents=True)
    if old.is_file():
        shutil.copy2(old, kept / old.name)
    else:
        shutil.copytree(old, kept / old.name, symlinks=True)


def forget_before(store_root: Path, name: str) -> None:
    """The person accepted what Clio made of their plugin: what they had is not kept."""

    remove_tree(_before_path(store_root, name))


def put_back(store_root: Path, plugin: str, market: str, root: Path) -> bool:
    """Put back the files the person had before Clio rewrote them.

    Args:
        store_root: The plugin store.
        plugin: The plugin.
        market: The marketplace of the place its file is in.
        root: That place's folder.

    Returns:
        Whether it did. It does not when Clio rewrote nothing of theirs, nor when they changed
        the files since: then what is there is theirs.
    """

    name = record_name(market, plugin)
    kept = _before_path(store_root, name)
    held = next(iter(kept.iterdir()), None) if kept.is_dir() else None
    if held is None:
        return False
    there = next(
        (
            path
            for path in (root / held.name, root / plugin)
            if authorship(store_root, name, path) is not None
        ),
        None,
    )
    if there is not None:
        if there.is_file():
            there.unlink()
        else:
            remove_tree(there)
        shutil.move(held, root / held.name)
    remove_tree(kept)
    return there is not None


def _save(store_root: Path, name: str, versions: list[dict[str, Any]]) -> None:
    path = _record_path(store_root, name)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"name": name, "versions": versions}, indent=2), encoding="utf-8")


def record_first(
    store_root: Path, name: str, folder: Path, *, session_id: str, written_at: str
) -> None:
    """Record that Clio wrote what is in ``folder``, for a plugin from before these records."""

    version = {
        "version": 1,
        "session_id": session_id,
        "digest": folder_digest(folder),
        "files": file_hashes(folder),
        "written_at": written_at,
        "variation_of": "",
        "diff": None,
        "migrated_from": "authored",
    }
    _save(store_root, name, [version])


def note_installed(store_root: Path, name: str, executable_digest: str) -> None:
    """Record the executable digest the store computed for the last version."""

    record = history(store_root, name)
    if record is None:
        return
    record["versions"][-1]["executable_digest"] = executable_digest
    _record_path(store_root, name).write_text(json.dumps(record, indent=2), encoding="utf-8")


def note_accepted(store_root: Path, name: str, **how: Any) -> None:
    """Record on the last version who accepted it: ``turn``, ``content``, and ``with_version`` when
    it was taken under the yes to an earlier version of the same turn."""

    record = history(store_root, name)
    if record is None:
        return
    record["versions"][-1]["accepted"] = {"at": datetime.now(UTC).isoformat(), **how}
    _save(store_root, name, record["versions"])


def changed_since(store_root: Path, name: str, trusted_digest: str) -> list[str] | None:
    """Executable files that differ from the last version whose executable parts were
    trusted (``trusted_digest``); ``None`` when no version Clio wrote was trusted."""

    record = history(store_root, name)
    if record is None or not trusted_digest:
        return None
    trusted = next(
        (v for v in reversed(record["versions"]) if v.get("executable_digest") == trusted_digest),
        None,
    )
    if trusted is None:
        return None
    now, then = record["versions"][-1].get("files") or {}, trusted.get("files") or {}
    return sorted(
        p for p in set(now) | set(then) if now.get(p) != then.get(p) and not is_text_file(p)
    )


# ------------------------------------------------------------------ the review


def _of_class(folder: Path) -> PluginDeclaration | None:
    """What the plugin in ``folder`` states, when it has a class; its parts then name their
    files from ``folder``."""

    try:
        source = PluginSource.at(folder)
    except SourceProblem:
        return None
    if source.form is SourceForm.released:
        return None
    stated = PluginClassReader().read(source)
    parts = tuple(
        part.model_copy(
            update={"file": source.locate(part.file).relative_to(source.root).as_posix()}
        )
        if part.file
        else part
        for part in stated.parts
    )
    return stated.model_copy(update={"parts": parts})


def _in_file(folder: Path, relative: str) -> tuple[Sequence[Part], bool]:
    """The parts a file of a package without a class declares, and whether all could be read."""

    source = PluginSource(folder.resolve(), SourceForm.released)
    parts, findings = PluginClassReader().module(source, relative)
    return parts, not findings


def _rows(parts: Iterable[Part]) -> dict[str, list[dict[str, Any]]]:
    """The flows, tools, hooks and subagents among ``parts``, as a review lists them."""

    found: dict[str, list[dict[str, Any]]] = {
        "flows": [],
        "tools": [],
        "hooks": [],
        "subagents": [],
    }
    for part in parts:
        about = {"description": part.description, "file": part.file}
        if isinstance(part, FlowPart):
            found["flows"].append({"id": part.name, "shape": part.shape, **about})
        elif isinstance(part, ToolPart) and not part.native:
            found["tools"].append({"name": part.name, "read_only": bool(part.read_only), **about})
        elif isinstance(part, HookPart):
            tools = part.tool_pattern or ", ".join(part.tools)
            found["hooks"].append(
                {"id": part.name, "event": part.point.value, "tools": tools, **about}
            )
        elif isinstance(part, SubagentPart):
            found["subagents"].append({"id": part.name, **about})
    return found


def _reach(tree: ast.Module) -> set[str]:
    reached: set[str] = set()
    for node in ast.walk(tree):
        modules: list[str] = []
        if isinstance(node, ast.Import):
            modules = [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.module and not node.level:
            modules = [node.module]
        for module in modules:
            top = module.split(".", 1)[0]
            reached |= {kind for kind, names in _REACH_IMPORTS.items() if top in names}
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            kind = _REACH_CALLS.get(node.func.id)
            if kind:
                reached.add(kind)
    return reached


def _json(folder: Path, relative: str) -> dict[str, Any]:
    try:
        value = json.loads((folder / relative).read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return value if isinstance(value, dict) else {}


def review(folder: Path) -> dict[str, Any]:
    """What a person reviews before trusting the plugin in ``folder``, read without importing it."""

    manifest = _json(folder, "plugin.json")
    stated = _of_class(folder)
    parts = _rows(stated.parts if stated else ())
    reach: set[str] = set()
    unreadable: list[str] = []
    sources: dict[str, str] = {}
    executable: list[str] = []
    budget = _REVIEW_SOURCE_LIMIT
    for path in _files(folder):
        relative = path.relative_to(folder).as_posix()
        if not is_text_file(relative):
            executable.append(relative)
        text = path.read_text(encoding="utf-8", errors="replace")
        if budget > 0:
            sources[relative] = text[:budget]
            budget -= len(text)
        if path.suffix != ".py":
            continue
        try:
            tree = ast.parse(text)
        except SyntaxError:
            unreadable.append(relative)
            continue
        if stated is None:
            declared, readable = _in_file(folder, relative)
            if not readable:
                unreadable.append(relative)
            for kind, rows in _rows(
                part.model_copy(update={"file": relative}) for part in declared
            ).items():
                parts[kind].extend(rows)
        reach |= _reach(tree)
    clio = (manifest.get("extensions") or {}).get("ai.iowarp.clio") or {}
    bindings = [
        {
            "name": name,
            "source": str(row.get("source") or ""),
            "requires": row.get("requires") or [],
        }
        for name, row in (clio.get("kernel_bindings") or {}).items()
        if isinstance(row, dict)
    ]
    servers = sorted(
        {
            *_json(folder, "mcp.json").get("mcpServers", {}),
            *_json(folder, ".mcp.json").get("mcpServers", {}),
        }
    )
    return {
        "name": str(manifest.get("name") or (stated.id if stated else folder.name)),
        "version": str(manifest.get("version") or (stated.version if stated else "")),
        "description": str(manifest.get("description") or (stated.description if stated else "")),
        **parts,
        "bindings": bindings,
        "servers": servers,
        "executable_files": [p for p in executable if p != "plugin.json"],
        # Read from the code: what it reaches directly, beyond asking Clio's agents.
        "reach": sorted(reach),
        "unreadable": unreadable,
        "files": sources,
        "files_truncated": budget < 0,
    }
