"""What of a plugin's folder never leaves this computer, and whether the plugin uses it.

A folder a person works in holds more than the plugin: version control, caches, virtual
environments, editor files, and what looks like a credential. :func:`shareable` leaves these
out and says so; :func:`credentials_named` finds a file that would need one.
"""

from __future__ import annotations

import ast
import os
import re
from collections.abc import Iterable, Iterator
from enum import StrEnum
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from clio_agent.platform_paths import win_extended_path
from clio_agent.plugins.package_files import ignored_package_names


class NeverShared(StrEnum):
    """Why a file or folder is never shared."""

    #: It looks like a credential.
    credential = "credential"
    #: It belongs to a tool: version control, a cache, an environment, an editor.
    tooling = "tooling"


class LeftOut(NamedTuple):
    """A file or folder that is not shared; a folder's path ends with ``/``."""

    path: str
    reason: NeverShared


_TOOL_FOLDERS = frozenset(
    {".hg", ".svn", ".jj", "venv", ".tox", ".nox", ".cache", ".idea", ".vscode", ".vs"}
    | {".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints"}
)
_TOOL_FILES = re.compile(
    r"\.ds_store|thumbs\.db|desktop\.ini|.*~|\..*\.sw[a-p]|.*\.pyo", re.IGNORECASE
)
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


def never_shared(path: Path, *, is_folder: bool, ignored: bool = False) -> NeverShared | None:
    """Why a file or folder is never shared, or ``None``.

    Args:
        path: The file or folder.
        is_folder: Which of the two it is.
        ignored: A snapshot of a plugin leaves it out by its name.
    """

    if is_folder:
        name = path.name.casefold()
        if name in _SECRET_FOLDERS:
            return NeverShared.credential
        # What a virtual environment is called is the person's own choice.
        if ignored or name in _TOOL_FOLDERS or (path / "pyvenv.cfg").is_file():
            return NeverShared.tooling
        return None
    if ignored or _TOOL_FILES.fullmatch(path.name):
        return NeverShared.tooling
    if _SECRET_FILES.fullmatch(path.name) or _PRIVATE_KEY.search(_bytes(path)):
        return NeverShared.credential
    return None


def shareable(root: Path) -> tuple[list[str], list[LeftOut]]:
    """The files of a folder that may be shared, and what may not, in name order.

    A link is among the files, whatever it leads to, and is not followed: the caller decides.
    """

    files: list[str] = []
    left: list[LeftOut] = []
    pending = [""]
    while pending:
        folder = pending.pop()
        with os.scandir(win_extended_path((root / folder).absolute())) as entries:
            rows = [
                (entry.name, entry.is_symlink(), entry.is_dir(follow_symlinks=False))
                for entry in entries
            ]
        ignored = ignored_package_names(str(root / folder), [name for name, _, _ in rows])
        for name, is_link, is_folder in rows:
            path = f"{folder}{name}"
            if is_link:
                files.append(path)
                continue
            reason = never_shared(root / path, is_folder=is_folder, ignored=name in ignored)
            if reason is not None:
                left.append(LeftOut(f"{path}/" if is_folder else path, reason))
            elif is_folder:
                pending.append(f"{path}/")
            else:
                files.append(path)
    return sorted(files), sorted(left)


# ------------------------------------------------------------------- what the plugin uses

#: Files that can name others. A Markdown file tells people of a ``.env``; it reads none.
_NAMING = frozenset(
    {".py", ".html", ".htm", ".js", ".mjs", ".cjs", ".jsx", ".ts", ".tsx", ".css", ".svg"}
    | {".json", ".toml", ".yaml", ".yml", ".sh", ".bash", ".ps1", ".cmd", ".bat", ""}
)
_ROOT = re.compile(r"\$\{(?:CLAUDE_)?PLUGIN_ROOT(?::-[^}]*)?\}")
_WORD = re.compile(r"[^\s\"'`()<>\[\]{}|,;=\\]+")


def credentials_named(
    root: Path, files: Iterable[str], left_out: Iterable[LeftOut]
) -> dict[str, str]:
    """Each credential of the folder that a shared file names, and the first file that does.

    A name counts from the file's own folder or from ``root``. In a Python file it is a
    string, not a comment or a docstring.
    """

    secrets = [row.path.rstrip("/") for row in left_out if row.reason is NeverShared.credential]
    found: dict[str, str] = {}
    if not secrets:
        return found
    for file in files:
        path = PurePosixPath(file)
        if path.suffix.lower() not in _NAMING or (root / file).is_symlink():
            continue
        text = _bytes(root / file).decode("utf-8", errors="replace")
        for name in _strings(text) if path.suffix.lower() == ".py" else [text]:
            for word in _WORD.findall(_ROOT.sub(".", name)):
                for start in (path.parent, PurePosixPath()):
                    named = os.path.normpath((start / word).as_posix()).replace(os.sep, "/")
                    for secret in secrets:
                        if named == secret or named.startswith(f"{secret}/"):
                            found.setdefault(secret, file)
    return found


def _strings(text: str) -> Iterator[str]:
    try:
        module = ast.parse(text)
    except (SyntaxError, ValueError):
        return  # the plugin check says what is wrong with it
    for node in ast.walk(module):
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant):
            node.value.value = None
        elif isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value


def _bytes(path: Path) -> bytes:
    with open(win_extended_path(path.absolute()), "rb") as file:
        return file.read()


__all__ = ["LeftOut", "NeverShared", "credentials_named", "never_shared", "shareable"]
