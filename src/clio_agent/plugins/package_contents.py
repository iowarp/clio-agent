"""What of an author's folder goes in the plugin's package.

The rule: a package has ``plugin.py`` and each file or folder beside it that the class, or a
file that ships, names; a folder ships whole, and what looks like a credential never does.

A name counts where the author wrote it: a path in the class, text or an import in a Python
file, a path in a page, a script, a Markdown or a JSON file. ``Path(__file__).parent / "data"``
names ``data``. A server or a hook that is given ``${PLUGIN_ROOT}`` itself names everything.
What CLIO or a repository finds by its name needs no other (:data:`FOUND_BY_NAME`).

Everything else is left out and said so (:class:`LeftOut`), and nothing is guessed: a file whose
name is only made while the code runs is brought by naming its folder.
"""

from __future__ import annotations

import ast
import json
import os
import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from pathlib import Path, PurePosixPath

from pydantic import BaseModel, ConfigDict

from clio._rules import NAMESPACE
from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.declaration import HookPart, McpServerPart, PluginDeclaration
from clio_agent.plugins.findings import MANIFEST_FILE, Finding, FindingCode
from clio_agent.plugins.package_files import ignored_package_names
from clio_agent.plugins.source import PluginSource

#: Files beside the class that a repository or the marketplace looks for at the top.
AT_THE_TOP = re.compile(
    r"(readme|licen[cs]e|notice|changelog)([.-][^/]*)?|tools\.json|lint-denylist\.txt|\.lint-l3",
    re.IGNORECASE,
)
#: What CLIO finds beside the class by its name.
FOUND_BY_NAME = frozenset({MANIFEST_FILE, "mcp.json", "hooks", "commands", NAMESPACE})


class LeftOutReason(StrEnum):
    """Why a file is not in the package."""

    #: Nothing that ships names it.
    not_named = "not_named"
    #: It looks like a credential. It never ships, named or not.
    credential = "credential"
    #: It belongs to a tool: version control, a cache, an environment, an editor.
    tooling = "tooling"


class LeftOut(BaseModel):
    """A file or folder of the plugin that is not in its package."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Relative to the plugin's root; a folder ends with ``/``.
    path: str
    reason: LeftOutReason


class Contents(BaseModel):
    """What of a plugin's files ships."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    #: Relative to the folder, in name order.
    files: tuple[str, ...]
    left_out: tuple[LeftOut, ...] = ()
    #: A credential that a part names: the plugin would not work without it, or leak it.
    findings: tuple[Finding, ...] = ()


# ------------------------------------------------------------------- what never ships

_TOOL_FOLDERS = frozenset(
    {".hg", ".svn", ".jj", "venv", ".tox", ".nox", ".cache", ".idea", ".vscode", ".vs"}
    | {".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints"}
)
_TOOL_FILES = re.compile(r"\.ds_store|thumbs\.db|desktop\.ini|.*~|\..*\.sw[a-p]", re.IGNORECASE)
_SECRET_FOLDERS = frozenset({".ssh", ".aws", ".gnupg", ".kube", ".azure", ".docker"})
_SECRET_FILES = re.compile(
    r"\.env(?!\.(example|sample|template|dist)$)(\..*)?"
    r"|id_(rsa|dsa|ecdsa|ed25519)(_sk)?"
    r"|.*\.(key|p12|pfx|ppk|jks|keystore|kdbx)"
    r"|[._]netrc|\.npmrc|\.pypirc|\.pgpass|\.htpasswd|\.git-credentials"
    r"|\.?(credentials?|secrets?|[a-z]*[_-]?token|client_secret[^/]*|service[_-]account[^/]*)"
    r"(\.(json|ya?ml|toml|ini|cfg|conf|txt|env))?",
    re.IGNORECASE,
)
#: A private key itself, not text that only speaks of one.
_PRIVATE_KEY = re.compile(
    rb"-----BEGIN [A-Z0-9 ]*PRIVATE KEY( BLOCK)?-----[\s\\nr]+[A-Za-z0-9+/=:,\- \\\r\n]{64}"
)


def shareable(root: Path) -> Contents:
    """Every file of a folder but those that never ship: for a package as it is."""

    files: list[str] = []
    left: list[LeftOut] = []
    pending = [""]
    while pending:
        folder = pending.pop()
        with os.scandir(win_extended_path((root / folder).absolute())) as entries:
            rows = sorted(((entry.name, entry.is_dir()) for entry in entries))
        ignored = ignored_package_names(str(root / folder), [name for name, _ in rows])
        for name, is_folder in rows:
            path = f"{folder}{name}"
            reason = _never(root / path, is_folder, name in ignored)
            if reason is not None:
                left.append(LeftOut(path=f"{path}/" if is_folder else path, reason=reason))
            elif is_folder:
                pending.append(f"{path}/")
            else:
                files.append(path)
    return Contents(files=tuple(sorted(files)), left_out=_in_order(left))


def _never(path: Path, is_folder: bool, ignored: bool) -> LeftOutReason | None:
    """Why a file or folder never ships, or ``None``."""

    if is_folder:
        name = path.name.casefold()
        if name in _SECRET_FOLDERS:
            return LeftOutReason.credential
        # What a virtual environment is called is the person's own choice.
        if ignored or name in _TOOL_FOLDERS or (path / "pyvenv.cfg").is_file():
            return LeftOutReason.tooling
        return None
    if ignored or _TOOL_FILES.fullmatch(path.name):
        return LeftOutReason.tooling
    if _SECRET_FILES.fullmatch(path.name) or _PRIVATE_KEY.search(_bytes(path)):
        return LeftOutReason.credential
    return None


# ------------------------------------------------------------------------ what is named

#: Files that can name others. A name in any other kind is not looked for.
_TEXT = frozenset(
    {".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".svg"}
    | {".json", ".md", ".toml", ".yaml", ".yml", ".sh", ".bash", ".ps1", ".cmd", ".bat", ""}
)
_ROOT = re.compile(r"\$\{(?:CLAUDE_)?PLUGIN_ROOT(?::-[^}]*)?\}")
_WORD = re.compile(r"[^\s\"'`()<>\[\]{}|,;=\\]+")


def contents(declaration: PluginDeclaration, own: PluginSource) -> Contents:
    """What of the author's folder ships (see the module docstring).

    Args:
        declaration: What the folder declares.
        own: The author's folder; a single file ships by itself.
    """

    if own.class_file and own.name:
        if (reason := _never(own.root / own.name, False, False)) is not None:
            itself = LeftOut(path=own.name, reason=reason)
            return Contents(files=(), left_out=(itself,), findings=(_leaks(own.name, own.name),))
        return Contents(files=(own.name,))
    root = own.root
    there = shareable(root)
    by_top: dict[str, list[str]] = {}
    for path in there.files:
        by_top.setdefault(path.partition("/")[0], []).append(path)
    wanted: dict[str, None] = {}

    def name_it(path: str) -> None:
        if (top := path.partition("/")[0]) in by_top:
            wanted.setdefault(top)

    name_it(own.class_file)
    for top in by_top:
        if top in FOUND_BY_NAME or AT_THE_TOP.fullmatch(top):
            wanted.setdefault(top)
    for path in _declared(declaration):
        name_it(path)
    for _file, word in _started(declaration):
        if word == ".":
            wanted |= dict.fromkeys(by_top)  # it works in the plugin's folder itself
        name_it(word)
    read = 0
    while read < len(wanted):
        top = list(wanted)[read]
        read += 1
        for file in by_top[top]:
            for path in _named_in(root, file):
                name_it(path)
    left = [
        *there.left_out,
        *(
            LeftOut(
                path=top if [top] == paths else f"{top}/",
                reason=LeftOutReason.not_named,
            )
            for top, paths in by_top.items()
            if top not in wanted
        ),
    ]
    files = tuple(path for path in there.files if path.partition("/")[0] in wanted)
    took = Contents(files=files, left_out=_in_order(left))
    found = credentials_named(declaration, root, took, own.class_file)
    return took.model_copy(update={"findings": found})


def credentials_named(
    declaration: PluginDeclaration, root: Path, took: Contents, class_file: str = ""
) -> tuple[Finding, ...]:
    """The credentials that a part, or a file that ships, uses.

    Args:
        declaration: What the plugin declares.
        root: The folder ``took`` is of.
        took: What ships, and what does not.
        class_file: Where the parts name their paths; empty for a package without a class.
    """

    credentials = [
        row.path.rstrip("/") for row in took.left_out if row.reason is LeftOutReason.credential
    ]
    if not credentials:
        return ()
    named = [(class_file, path) for path in _declared(declaration)]
    named += _started(declaration)
    # A Markdown file tells people of a ``.env``; it does not read one.
    named += [
        (file, path)
        for file in took.files
        if not file.endswith(".md")
        for path in _named_in(root, file)
    ]
    found: dict[str, Finding] = {}
    for file, path in named:
        for secret in credentials:
            if path == secret or path.startswith(f"{secret}/"):
                found.setdefault(secret, _leaks(secret, file))
    return tuple(found.values())


def _started(declaration: PluginDeclaration) -> Iterator[tuple[str, str]]:
    """What the plugin's servers and command hooks are started with, and where that is written.

    A path is from the plugin's folder; ``.`` is the folder itself.
    """

    given = [(part.file, json.dumps(part.entry)) for part in declaration.of(McpServerPart)]
    given += [(part.file, " ".join(part.command)) for part in declaration.of(HookPart)]
    for file, text in given:
        rooted = _ROOT.search(text) is not None
        for word in _WORD.findall(_ROOT.sub(".", text)):
            path = PurePosixPath(word).as_posix()
            if path != "." or rooted or word == "./":  # a lone ``.`` is where the server runs
                yield file, path


def _declared(declaration: PluginDeclaration) -> Iterator[str]:
    """The paths the parts are read from or name."""

    for part in declaration.parts:
        for key in ("file", "path", "prompt_file", "page", "host"):
            if value := getattr(part, key, ""):
                yield value
        yield str(getattr(part, "launcher", "")).partition(":")[0]
        if isinstance(part, McpServerPart):
            yield from part.files
    yield from declaration.catalogs


def _named_in(root: Path, file: str) -> Iterator[str]:
    """The files and folders of the plugin a file names, from the plugin's folder.

    A name is looked for beside the file first, as a page or an import does, then from the
    plugin's folder.
    """

    path = PurePosixPath(file)
    suffix = path.suffix.lower()
    if suffix != ".py" and suffix not in _TEXT:
        return
    text = _bytes(root / file).decode("utf-8", errors="replace")
    names = _python_names(text) if suffix == ".py" else _text_names(text)
    for name in dict.fromkeys(names):
        if not name or len(name) > 400 or not name.isprintable() or name.startswith(("/", "~")):
            continue
        for start in (path.parent, PurePosixPath()):
            found = os.path.normpath((start / name).as_posix()).replace(os.sep, "/")
            if found in ("", ".") or found.startswith("../") or found == "..":
                continue
            if os.path.lexists(win_extended_path((root / found).absolute())):
                yield found
                break


def _python_names(text: str) -> Iterator[str]:
    """The text and the imports of a Python file. A comment or a docstring names nothing."""

    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError):
        return  # the reader says what is wrong with it
    for node in ast.walk(module):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            node.value.value = None
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield _ROOT.sub(".", node.value)
        elif isinstance(node, ast.Import):
            for alias in node.names:
                yield from _module_paths("", alias.name)
        elif isinstance(node, ast.ImportFrom):
            up = "../" * max(node.level - 1, 0)
            yield from _module_paths(up, node.module or "")
            for alias in node.names:
                yield from _module_paths(up, ".".join(filter(None, (node.module, alias.name))))


def _module_paths(up: str, module: str) -> Iterator[str]:
    if module:
        inside = module.replace(".", "/")
        yield f"{up}{inside}.py"
        yield f"{up}{inside}"


def _text_names(text: str) -> Iterator[str]:
    """The paths in a text: words with a ``/`` or a ``.``, so that prose names nothing."""

    for word in _WORD.findall(_ROOT.sub(".", text)):
        plain = word.partition("?")[0].partition("#")[0].rstrip(".:!")
        if "/" in plain or "." in plain:
            yield plain


def _leaks(path: str, file: str) -> Finding:
    return Finding(
        code=FindingCode.plugin_names_credential,
        message=f"`{path}` looks like a credential, so it is not in the package, and the plugin "
        "uses it.",
        file=file,
        fix='Name the secret instead, as Secret.env("DOCS_TOKEN"), which the person gives, and '
        f"move `{path}` out of the plugin's folder. If it is no credential, rename it.",
    )


def _in_order(rows: Iterable[LeftOut]) -> tuple[LeftOut, ...]:
    return tuple(sorted(rows, key=lambda row: row.path))


def _bytes(path: Path) -> bytes:
    with open(win_extended_path(path.absolute()), "rb") as file:
        return file.read()


__all__ = [
    "AT_THE_TOP",
    "Contents",
    "LeftOut",
    "LeftOutReason",
    "contents",
    "credentials_named",
    "shareable",
]
