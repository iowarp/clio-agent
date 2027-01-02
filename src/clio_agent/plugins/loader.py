"""Load a plugin into a :class:`PluginRecord`, from its files and without running them.

A plugin is a file, a folder with ``plugin.py``, or an Agent Plugins 1.0.0 package
(:mod:`.source`). :class:`~.class_reader.PluginClassReader` reads what it declares: the class's
lists, or in a released package each part in the folder of its kind. This module adds what
only a package's text files hold::

    plugin.json, skills/, mcp.json, hooks/hooks.json
    ai.iowarp.clio/prompt/, commands/, workflows/, kernel/

and the digests trust is kept by. Nothing here imports the plugin: a record lists the parts
of a plugin nobody has accepted, which is what the trust step shows, and
:mod:`~clio_agent.plugins.code` is where an accepted one runs.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import dataclasses
import hashlib
import json
import os
import re
from collections.abc import Collection, Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePath, PurePosixPath
from typing import Any

from clio._rules import skill_identity, skill_problem
from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.class_parts import SKILL_FIX
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.commands import read_commands
from clio_agent.plugins.compose import settings_named
from clio_agent.plugins.declaration import PluginDeclaration, PluginKind
from clio_agent.plugins.findings import Finding, FindingCode, ManifestError
from clio_agent.plugins.frontmatter import FrontmatterError, split_frontmatter
from clio_agent.plugins.library import is_library_manifest, library_skills
from clio_agent.plugins.manifest import (
    NAMESPACE,
    clio_extension,
    read_manifest,
    read_mcp_config,
    within,
)
from clio_agent.plugins.package_files import package_files
from clio_agent.plugins.record_parts import record_parts
from clio_agent.plugins.records import (
    FRAGMENT_SECTIONS,
    FRAGMENT_SESSIONS,
    FRAGMENT_WHEN_KEYS,
    SCRIPT_MARKETPLACE,
    CommandRecord,
    Diagnostic,
    FragmentRecord,
    PluginRecord,
    Severity,
    SkillRecord,
)
from clio_agent.plugins.script_declarations import peer_record, script_declaration
from clio_agent.plugins.source import (
    CLASS_FILE,
    PYTHON_FOLDERS,
    PluginSource,
    SourceForm,
    SourceProblem,
)
from clio_agent.plugins.subagent_files import read_subagents
from clio_agent.plugins.workflows import read_workflows

#: Files whose change needs the trust step again (design: executable parts).
_EXECUTABLE_GLOBS = ("mcp.json", ".mcp.json", "hooks/hooks.json", f"{NAMESPACE}/**/*.py")
#: Files that only describe or instruct: a change to them applies without the trust
#: step. Every other file counts as executable, since an MCP server or hook command
#: can run any file in the package through ``${PLUGIN_ROOT}``.
_TEXT_SUFFIXES = frozenset(
    {".md", ".markdown", ".txt", ".rst", ".png", ".jpg", ".jpeg", ".gif", ".webp", ".svg"}
)
_TEXT_FILES = frozenset({"plugin.json", ".claude-plugin/plugin.json", "LICENSE", "LICENSE.txt"})


class PluginLoadError(ValueError):
    """The plugin cannot be loaded at all: there is none, or its manifest is not valid."""

    def diagnostic(self, plugin: str = "") -> Diagnostic:
        """What is wrong, as a row of a stored record. Of a :class:`ManifestError` or a
        :class:`SourceProblem` it is the finding itself, with its file and what to do."""

        finding = getattr(self.__cause__, "finding", None)
        if finding is not None:
            return finding.diagnostic(plugin)
        return Diagnostic("error", "plugin_invalid", str(self), plugin)


_ROOT_TOKENS = ("${PLUGIN_ROOT}", "${CLAUDE_PLUGIN_ROOT}")
#: ``scheme://`` or a pip/uv VCS requirement (``git+…``): a URL, never split on ``:``.
_URL = re.compile(r"^(?:[A-Za-z][A-Za-z0-9+.\-]*://|git\+)")


def _path_pieces(text: str) -> Iterator[str]:
    """The pieces of a server's command, arg, env or cwd text that may name a path.

    Words split on whitespace and ``=,;``; a word that is not a URL also splits on
    ``:`` (``PATH``-style lists). A URL names no file, except a local ``file:`` URL.
    """

    for word in re.split(r"[\s=,;]+", text):
        if not word:
            continue
        if _URL.match(word):
            if word[:5].lower() == "file:":
                from urllib.parse import urlsplit  # noqa: PLC0415
                from urllib.request import url2pathname  # noqa: PLC0415

                parts = urlsplit(word)
                if parts.netloc in ("", "localhost") and parts.path:
                    yield url2pathname(parts.path)
            continue
        yield from (piece for piece in word.split(":") if piece)


def _drive(path: PurePath) -> str:
    return path.drive.replace("/", "\\").casefold()


def _network_share(path: PurePath) -> bool:
    """Whether ``path`` is on a network share (a UNC drive; only Windows paths have one)."""

    drive = _drive(path)
    if drive.startswith(("\\\\?\\", "\\\\.\\")):
        return drive[4:].startswith("unc\\")
    return drive.startswith("\\\\")


def referenced_files(root: Path, servers: Mapping[str, Mapping[str, Any]]) -> set[Path]:
    """Files under ``root`` that an MCP server's command, args, env or cwd names.

    Such a file runs whatever its name, so it is executable for the digest; a named
    folder makes every file under it executable.
    """

    texts: list[str] = []
    for entry in servers.values():
        texts += [str(entry.get("command") or ""), str(entry.get("cwd") or "")]
        texts += [str(arg) for arg in entry.get("args") or ()]
        texts += [str(value) for value in (entry.get("env") or {}).values()]
    found: set[Path] = set()
    for text in texts:
        for token in _ROOT_TOKENS:
            text = text.replace(token, str(root))
        for piece in _path_pieces(text):
            candidate = Path(piece) if Path(piece).is_absolute() else root / piece
            # Resolving another network share asks that host, which can block for many
            # seconds, and no share names a file inside a local plugin root.
            if _network_share(candidate) and _drive(candidate) != _drive(root):
                continue
            if not within(root, candidate):
                continue
            if candidate.is_file():
                found.add(candidate.resolve())
            elif candidate.is_dir() and candidate.resolve() != root.resolve():
                found.update(p.resolve() for p in candidate.rglob("*") if p.is_file())
    return found


def is_text_file(relative: str) -> bool:
    """Whether a package file only describes, by its name (:func:`tree_digests`' rule)."""
    return PurePosixPath(relative).suffix.lower() in _TEXT_SUFFIXES or relative in _TEXT_FILES


def _access_stated(manifest: Path) -> bytes:
    """What a manifest lets the plugin's code reach, as text to digest; empty for nothing.

    The card shows it at the moment of trust, so a version that states other hosts, sign-ins
    or capabilities is asked about again, like one with other code.
    """
    try:
        ext = json.loads(manifest.read_text(encoding="utf-8"))["extensions"]["ai.iowarp.clio"]
        stated = {key: ext[key] for key in ("capabilities", "network", "sign_ins") if ext.get(key)}
    except (KeyError, TypeError, AttributeError, ValueError, OSError):
        return b""  # it states none, or is no manifest, which the reader says
    return json.dumps(stated, sort_keys=True).encode() if stated else b""


def tree_digests(
    root: Path,
    executable_globs: Iterable[str] = _EXECUTABLE_GLOBS,
    referenced: Iterable[Path] = (),
) -> tuple[str, str]:
    """Return ``(executable_digest, text_digest)`` over the package files.

    A file is text when its suffix or name says it only describes (``_TEXT_SUFFIXES``,
    ``_TEXT_FILES``) and neither an ``executable_globs`` pattern nor ``referenced``
    (:func:`referenced_files`, a hook's argv) names it; everything else, including a
    server binary or a helper script, is executable.
    """

    named: set[Path] = {Path(path).resolve() for path in referenced}
    for pattern in executable_globs:
        named.update(path.resolve() for path in root.glob(pattern) if path.is_file())
    exec_hash = hashlib.sha256()
    text_hash = hashlib.sha256()
    for path in sorted(package_files(root)):
        relative = path.relative_to(root).as_posix()
        text = path.suffix.lower() in _TEXT_SUFFIXES or relative in _TEXT_FILES
        target = exec_hash if not text or (named and path.resolve() in named) else text_hash
        target.update(relative.encode("utf-8") + b"\0")
        target.update(file_digest(path))
        if relative == "plugin.json" and target is text_hash:
            exec_hash.update(_access_stated(path))
    return exec_hash.hexdigest(), text_hash.hexdigest()


#: Within :func:`hashing_once`, each file's ``(size, mtime_ns, sha256)`` by absolute path.
_FILE_HASHES: contextvars.ContextVar[dict[str, tuple[int, int, bytes]] | None] = (
    contextvars.ContextVar("clio_plugin_file_hashes", default=None)
)


@contextlib.contextmanager
def hashing_once() -> Iterator[None]:
    """Read and hash each unchanged package file once, for the length of an install.

    An install digests the same files several times (the marketplace, its snapshot's
    name, each plugin untrusted and then trusted). Every read is a file open, which
    real-time antivirus scans; on Windows these were most of the default marketplace's
    install. A file is re-read when its size or modification time changed.
    """

    token = _FILE_HASHES.set({}) if _FILE_HASHES.get() is None else None
    try:
        yield
    finally:
        if token is not None:
            _FILE_HASHES.reset(token)


def file_digest(path: Path) -> bytes:
    """The SHA-256 of ``path``'s bytes, read once per unchanged file in :func:`hashing_once`."""

    key = os.path.abspath(path)
    ext = win_extended_path(key)
    memo = _FILE_HASHES.get()
    if memo is None:
        with open(ext, "rb") as fh:
            return hashlib.sha256(fh.read()).digest()
    known = memo.get(key)
    if known is not None:
        stat = os.stat(ext)
        if known[:2] == (stat.st_size, stat.st_mtime_ns):
            return known[2]
    with open(ext, "rb") as fh:
        # On a cold read, get metadata from the file we hash, not a second path lookup.
        stat = os.fstat(fh.fileno())
        digest = hashlib.sha256(fh.read()).digest()
    memo[key] = (stat.st_size, stat.st_mtime_ns, digest)
    return digest


def carry_digests(source: Path, copy: Path) -> None:
    """Give ``copy`` (a copy of ``source`` that keeps modification times) its digests.

    Only a file whose source is unchanged since it was hashed, and whose copy has its
    size and modification time, takes its source's digest without being read.
    """

    memo = _FILE_HASHES.get()
    if not memo:
        return
    prefix = os.path.join(os.path.abspath(source), "")
    target = os.path.abspath(copy)
    for key, (size, mtime, digest) in list(memo.items()):
        if not key.startswith(prefix):
            continue
        copied = os.path.join(target, key[len(prefix) :])
        try:
            now, there = os.stat(win_extended_path(key)), os.stat(win_extended_path(copied))
        except OSError:
            continue
        if (now.st_size, now.st_mtime_ns) == (size, mtime) == (there.st_size, there.st_mtime_ns):
            memo[copied] = (size, mtime, digest)


def read_skills(
    root: Path, plugin: str, only: Sequence[str] | None = None
) -> tuple[list[SkillRecord], list[Diagnostic]]:
    """The plugin's skills: every folder under ``skills/``, or exactly the folders
    ``only`` names (a Claude Code marketplace entry's ``skills`` list)."""

    out: list[SkillRecord] = []
    diagnostics: list[Diagnostic] = []

    def wrong(code: str, message: str, file: str, line: int, fix: str) -> None:
        severity: Severity = "error" if code == "skills_invalid" else "warning"
        diagnostics.append(Diagnostic(severity, code, message, plugin, file, line, fix))

    if only is not None:
        children = []
        for relative in only:
            child = (root / relative).resolve()
            if not within(root, child) or not os.path.isfile(
                win_extended_path((child / "SKILL.md").absolute())
            ):
                message = f"listed skill {relative!r} is not a skill folder"
                fix = "Put a SKILL.md there, or correct the path."
                wrong("skill_missing", message, relative, 0, fix)
                continue
            children.append(child)
    else:
        skills_dir = root / "skills"
        ext_skills = win_extended_path(skills_dir.absolute())
        if not os.path.exists(ext_skills):
            return [], []
        if not os.path.isdir(ext_skills) or not within(root, skills_dir):
            fix = "Make it a folder that holds one folder for each skill."
            wrong("skills_invalid", "skills is not a directory", "skills", 0, fix)
            return [], diagnostics
        children = sorted(skills_dir / name for name in os.listdir(ext_skills))
    for child in children:
        skill_file = child / "SKILL.md"
        ext_child = win_extended_path(child.absolute())
        ext_skill = win_extended_path(skill_file.absolute())
        if not os.path.isdir(ext_child) or not os.path.isfile(ext_skill):
            continue
        file = os.path.relpath(skill_file, root).replace(os.sep, "/")
        if not within(root, skill_file):
            fix = "Put a copy there in place of the link."
            wrong("skill_outside_root", f"skill {child.name} escapes", file, 0, fix)
            continue
        try:
            with open(ext_skill, encoding="utf-8") as fh:
                raw_skill = fh.read()
            meta, _ = split_frontmatter(raw_skill)
        except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
            wrong("skill_invalid", f"skill {child.name}: {exc}", file, 1, SKILL_FIX)
            continue
        name, description = skill_identity(meta)
        # A skill installed on its own is the plugin's root, held in a folder
        # named by its content digest: only skills under skills/ match a folder.
        own_root = child.resolve() == root.resolve()
        problem = skill_problem(name, description, folder=None if own_root else child.name)
        if problem:
            wrong("skill_invalid", f"skill {child.name}: {problem}", file, 1, SKILL_FIX)
            continue
        if len(description) > 1024:
            # Over the Agent Skills limit, but the skill itself is fine: keep it, say so.
            message = (
                f"skill {child.name}: description is {len(description)} characters, "
                "over the 1024 the Agent Skills format allows"
            )
            wrong("skill_description_long", message, file, 1, "Shorten its description.")
        out.append(SkillRecord(id=name, description=description, path=str(skill_file)))
    return out, diagnostics


def _settings_in_prompts(
    fragments: Iterable[FragmentRecord], settings: Collection[str], plugin: str
) -> list[Diagnostic]:
    """What is wrong with each ``{{env.NAME}}`` of a prompt that is no setting of the plugin."""

    rows = []
    for fragment in fragments:
        for name in settings_named(fragment.body):
            if name in settings:
                continue
            message = f"The prompt `{fragment.id}` uses {{{{env.{name}}}}}, and nothing fills it."
            finding = Finding(
                code=FindingCode.plugin_variable_undeclared,
                message=message,
                file=Path(fragment.path).name,
                fix=f"List a Setting called {name}, or take it out. A prompt never has a secret "
                "or a variable of CLIO's environment.",
            )
            rows.append(finding.diagnostic(plugin))
    return rows


def _fragments(clio_dir: Path, plugin: str) -> tuple[list[FragmentRecord], list[Diagnostic]]:
    """The prompt fragments below ``prompt/``: its files that name a ``section``."""

    prompt_dir = clio_dir / "prompt"
    fragments: list[FragmentRecord] = []
    diagnostics: list[Diagnostic] = []

    def wrong(relative: str, problem: str, fix: str) -> None:
        file, message = f"{NAMESPACE}/{relative}", f"{relative}: {problem}"
        diagnostics.append(Diagnostic("error", "fragment_invalid", message, plugin, file, 1, fix))

    ext_prompt_dir = win_extended_path(prompt_dir.absolute())
    if not os.path.isdir(ext_prompt_dir):
        return fragments, diagnostics
    md_paths: list[Path] = []
    for directory, _dirs, files in os.walk(ext_prompt_dir):
        rel = os.path.relpath(directory, ext_prompt_dir)
        logical_dir = prompt_dir if rel == os.curdir else prompt_dir / rel
        for name in files:
            if name.endswith(".md"):
                md_paths.append(logical_dir / name)
    for path in sorted(md_paths):
        relative = path.relative_to(clio_dir).as_posix()
        try:
            with open(win_extended_path(path.absolute()), encoding="utf-8") as fh:
                raw_text = fh.read()
            meta, body = split_frontmatter(raw_text)
        except (OSError, UnicodeDecodeError, FrontmatterError) as exc:
            wrong(relative, str(exc), "Correct the block between the two --- lines, which is YAML.")
            continue
        if meta is None or "section" not in meta:
            continue  # the text of a subagent's prompt
        fragment_id = str(meta.get("id") or "")
        section = str(meta.get("section") or "")
        when = meta.get("when") or {}
        problem = ""
        if not fragment_id.startswith(f"{plugin}."):
            problem = f"fragment id {fragment_id!r} must start with '{plugin}.'"
        elif section not in FRAGMENT_SECTIONS:
            problem = f"section {section!r} must be one of {', '.join(FRAGMENT_SECTIONS)}"
        elif section in ("guidelines", "rendering") and plugin != "core":
            problem = f"only the core plugin contributes the {section} section"
        elif not isinstance(when, dict) or set(when) - FRAGMENT_WHEN_KEYS:
            problem = f"when may hold only {', '.join(sorted(FRAGMENT_WHEN_KEYS))}"
        elif str(when.get("session") or "") not in FRAGMENT_SESSIONS:
            problem = f"when.session must be one of {', '.join(sorted(FRAGMENT_SESSIONS - {''}))}"
        if problem:
            wrong(relative, problem, "Correct it in the block between the two --- lines.")
            continue
        fragments.append(
            FragmentRecord(
                id=fragment_id,
                section=section,
                body=body.strip(),
                path=str(path),
                when_tools=tuple(str(t) for t in when.get("tools") or ()),
                when_plugins=tuple(str(p) for p in when.get("plugins") or ()),
                generate=str(meta.get("generate") or ""),
                when_session=str(when.get("session") or ""),
                when_providers=tuple(str(p) for p in when.get("providers") or ()),
                when_models=tuple(str(m) for m in when.get("models") or ()),
            )
        )
    return fragments, diagnostics


@dataclasses.dataclass(frozen=True)
class _Reading:
    """What a plugin's files say: the same for every marketplace, trusted or not."""

    declaration: PluginDeclaration
    #: The fields of the record.
    fields: dict[str, Any]
    diagnostics: tuple[Diagnostic, ...]
    has_python: bool


#: Within :func:`loading_once`, the folder holding immutable packages and what they say.
_READINGS: contextvars.ContextVar[tuple[str, dict[str, _Reading]] | None] = contextvars.ContextVar(
    "clio_plugin_readings", default=None
)


@contextlib.contextmanager
def loading_once(immutable: Path) -> Iterator[None]:
    """Read each package below ``immutable`` once, however many times it loads.

    An install loads a package before its digests are trusted and again after. Below
    ``immutable`` (the store's content-addressed snapshots, never written after their copy)
    what was read the first time is used again.
    """

    prefix = os.path.join(os.path.abspath(immutable), "")
    token = _READINGS.set((prefix, {})) if _READINGS.get() is None else None
    try:
        yield
    finally:
        if token is not None:
            _READINGS.reset(token)


def _read_once(source: PluginSource, marketplace: str) -> _Reading:
    if marketplace == SCRIPT_MARKETPLACE:  # only a script has functions to answer with
        return _read(source, scripted=True)
    memo = _READINGS.get()
    key = str(source.path)
    if memo is not None and key.startswith(memo[0]):
        if key not in memo[1]:
            memo[1][key] = _read(source)
        return memo[1][key]
    return _read(source)


def _manifest(source: PluginSource) -> tuple[dict[str, Any], dict[str, Any], list[Diagnostic]]:
    """The manifest, its ``ai.iowarp.clio`` object, and warnings about it."""

    if source.manifest is None:
        return {}, {}, []
    try:
        manifest, diagnostics = read_manifest(source.root)
        stated = dict((manifest.get("extensions") or {}).get(NAMESPACE) or {})
        library = is_library_manifest(stated)
        return (
            manifest,
            stated if library else clio_extension(manifest, manifest["name"]),
            diagnostics,
        )
    except ManifestError as exc:
        raise PluginLoadError(str(exc)) from exc


def _read(source: PluginSource, *, scripted: bool = False) -> _Reading:
    from clio_agent.plugins import kernel_bindings  # noqa: PLC0415

    manifest, ext, diagnostics = _manifest(source)
    try:
        own = script_declaration(source) if scripted else None
    except ValueError as exc:
        raise PluginLoadError(str(exc)) from exc
    declaration = own.declaration if own else PluginClassReader().read(source)
    plugin = declaration.id
    released = source.form is SourceForm.released
    diagnostics += [
        # A released part in the folder of another kind is used as what it is.
        finding.diagnostic(
            plugin,
            "warning"
            if released and finding.code is FindingCode.plugin_part_wrong_kind
            else "error",
        )
        for finding in declaration.findings
    ]
    library = ext if is_library_manifest(ext) else None
    if library is not None:
        ext = {}
    fields, problems = record_parts(
        source, declaration, ext, schemas=own.schemas if own is not None else None
    )
    diagnostics += problems
    bindings, problems = kernel_bindings.load(source.root, ext.get("kernel_bindings"), plugin)
    diagnostics += problems
    fragments: list[FragmentRecord] = []
    if source.form is not SourceForm.file:
        diagnostics += read_mcp_config(source.root, plugin)[1]
        diagnostics += read_skills(source.root, plugin)[1]
        if library is not None:
            diagnostics += library_skills(source.root, plugin, library)[1]
        clio_dir = source.root / NAMESPACE
        fragments, problems = _fragments(clio_dir, plugin)
        diagnostics += problems
        commands: dict[str, CommandRecord] = {}
        for folder in source.command_folders:
            found, problems = read_commands(folder, plugin)
            diagnostics += problems
            if released:
                commands |= {row.path: row for row in found}
            else:  # an exported package has the same command for another host too
                known = {row.id for row in (*commands.values(), *fields["commands"])}
                commands |= {row.path: row for row in found if row.id not in known}
        fields["commands"] = (*commands.values(), *fields["commands"])
        fields["workflows"], problems = read_workflows(clio_dir / "workflows", plugin)
        diagnostics += problems
        # A package's hooks/hooks.json is Claude Code's hook file, read the same way.
        from clio_agent.plugins.claude_code import _hooks as hooks_file  # noqa: PLC0415

        hooks, problems, _scripts = hooks_file(source.root, plugin)
        diagnostics += problems
        fields["hooks"] = (*fields["hooks"], *hooks)
        diagnostics += read_subagents(clio_dir, plugin)[1]
    if declaration.instructions:
        path = str(source.locate(source.class_file))
        fragments.append(
            FragmentRecord(f"{plugin}.instructions", "domain", declaration.instructions, path)
        )
    diagnostics += _settings_in_prompts(fragments, [row.id for row in fields["settings"]], plugin)
    executable, text = source.digests(fields["mcp_servers"])
    diagnostics += _workflow_state(ext.get("workflow_state"), plugin)
    fields |= {
        "version": declaration.version or "0.0.0",
        "description": declaration.description,
        "kind": declaration.kind.value,
        "requires": declaration.requires,
        "members": declaration.members,
        "model": declaration.model,
        "prefers": declaration.prefers,
        "fragments": tuple(fragments),
        "workflows": tuple(fields.get("workflows", ())),
        "kernel_bindings": bindings,
        "network": declaration.network,
        "capabilities": tuple(word.value for word in declaration.capabilities),
        "requirements": declaration.requirements,
        "npm_requirements": declaration.npm_requirements,
        "runtimes": tuple(word.value for word in declaration.runtimes),
        "workflow_state": ext.get("workflow_state"),
        "executable_digest": executable,
        "text_digest": text,
        "keywords": declaration.keywords,
        "category": declaration.category,
        "follows": str(ext.get("follows") or ""),
        "platforms": declaration.platforms,
        "pages": tuple(row.page for row in (*fields["tabs"], *fields["viewers"])),
    }
    if own is not None:
        fields["peers"] = own.peers
    clio_dir = source.root / NAMESPACE
    has_python = not released or any(
        path.name != "__init__.py"
        for folder in PYTHON_FOLDERS
        for path in (clio_dir / folder).glob("*.py")
    )
    return _Reading(
        declaration,
        fields,
        _once(diagnostics),
        has_python or (clio_dir / CLASS_FILE).is_file(),
    )


def _once(rows: Iterable[Diagnostic]) -> tuple[Diagnostic, ...]:
    """``rows`` without what the class reader and a reader of text files both say."""

    kept: dict[tuple[str, int, str], Diagnostic] = {}
    for row in rows:
        kept.setdefault((row.file, row.line, row.message.rstrip(".")), row)
    return tuple(kept.values())


def _workflow_state(value: Any, plugin: str) -> list[Diagnostic]:
    """What is wrong with the manifest's ``workflow_state``."""

    if value is None:
        return []
    from clio_agent.gact.workflow_state.schema import WorkflowStateSchema  # noqa: PLC0415

    try:
        WorkflowStateSchema.model_validate(value)
    except ValueError as exc:
        message = f"workflow_state does not match the workflow_state schema: {exc}"
        fix = "Correct workflow_state in plugin.json."
        return [
            Diagnostic("error", "workflow_state_invalid", message, plugin, "plugin.json", 0, fix)
        ]
    return []


def load_plugin(root: Path, *, marketplace: str = "", trusted: bool) -> PluginRecord:
    """The record of the plugin at ``root``, a file, a folder or a package.

    Args:
        root: Where it is.
        marketplace: Where it comes from.
        trusted: The person accepted these files. Until then ``python_pending`` says that its
            code may not run; its parts are listed either way.

    Raises:
        PluginLoadError: There is no plugin there, or its manifest is not valid.
    """

    try:
        source = PluginSource.at(root)
    except SourceProblem as exc:
        raise PluginLoadError(str(exc)) from exc
    reading = _read_once(source, marketplace)
    plugin = reading.declaration.id
    # Each record owns its tables: a record's consumers may adjust them in place.
    fields = copy.deepcopy(reading.fields)
    diagnostics = list(reading.diagnostics)
    if marketplace == SCRIPT_MARKETPLACE:
        # A peer of a script says itself where it is, and is the script's for each run.
        complete = []
        for peer in fields["peers"]:
            try:
                complete.append(peer_record(peer))
            except ValueError as exc:
                message = f"peer {peer['id']!r}: {exc}"
                diagnostics.append(Diagnostic("error", "script_peer_invalid", message, plugin))
        fields["peers"] = tuple(complete)
    pending = reading.has_python and not trusted
    if pending:
        diagnostics.append(
            Diagnostic(
                "warning",
                "plugin_untrusted",
                "None of its Python runs until the plugin is trusted",
                plugin,
            )
        )
    record = PluginRecord(
        id=plugin,
        format="agent-plugins",
        root=str(source.path),
        marketplace=marketplace,
        diagnostics=tuple(diagnostics),
        python_pending=pending,
        **fields,
    )
    if reading.declaration.kind is PluginKind.pack:
        if problem := _pack_problem(record):
            record = dataclasses.replace(record, diagnostics=(*record.diagnostics, problem))
    return record


def _pack_problem(record: PluginRecord) -> Diagnostic | None:
    """A pack is a list of other plugins, and has parts of its own in no form."""

    content = [
        name
        for name, present in (
            ("skills", record.skills),
            ("MCP servers", record.mcp_servers),
            ("tools", record.tools),
            ("hooks", record.hooks),
            ("subagents", record.subagents),
            ("peers", record.peers),
            ("flows", record.flows),
        )
        if present
    ]
    if record.members and not content:
        return None
    message = (
        f"a pack holds only membership, but this one has {', '.join(content)}"
        if content
        else "a pack must list its members"
    )
    fix = "Put its parts in a plugin, and list that one as a member."
    return Diagnostic("error", "pack_invalid", message, record.id, "", 0, fix if content else "")


__all__ = [
    "PluginLoadError",
    "carry_digests",
    "file_digest",
    "hashing_once",
    "is_text_file",
    "load_plugin",
    "loading_once",
    "read_skills",
    "referenced_files",
    "tree_digests",
]
