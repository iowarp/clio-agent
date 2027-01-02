"""What a page imports by name: the import map of a plugin's npm packages.

A browser does not know what ``import { EditorView } from '@codemirror/view'`` names. An import map
in the page's document says so, for the packages a plugin states and for those they bring along,
each in the version it asks for. :func:`import_map` makes it once, when the packages are installed,
from what each says in its ``package.json``, read as a browser's bundler reads it: ``exports`` with
the conditions ``browser``, ``module``, ``import`` and ``default``, else ``module``, ``browser``
and ``main``.

A name that leads to no module a browser can run is left out: a package for Node.js alone, or one
that has only CommonJS (``require``), as React has. The page then hears from the browser that it
cannot find the name. Such a package needs a build step of its author's, whose output is a file of
the plugin.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any
from urllib.parse import quote

__all__ = ["import_map"]

_CONDITIONS = frozenset({"browser", "module", "import", "default", "production"})
#: The names that say a file is a module, whatever its ending says.
_MODULES = frozenset({"module", "import"})
#: How a file that is a module starts one of its lines, a minified one included.
_IS_MODULE = re.compile(
    r"""(?:^|[;}*/\n])\s*(?:export\s*[{*]|export\s+(?:default|const|let|var|function|class|async)\b"""
    r"""|import\s*["'{*]|import\s+[\w$]+\s*(?:,|from\b))""",
)
_MOST_MATCHES = 5000


def import_map(modules: Path, places: Iterable[str]) -> dict[str, Any]:
    """The import map of the packages in ``modules``.

    Args:
        modules: Their ``node_modules``.
        places: Each package's place, as in the lock (``node_modules/a/node_modules/b``).

    Returns:
        ``imports`` and ``scopes``, with addresses relative to ``modules`` (``./a/index.js``).
    """

    found: dict[str, dict[str, str]] = {}
    for place in places:
        folder = place.removeprefix("node_modules/")
        outer, _, name = folder.rpartition("/node_modules/")
        package = _Package(modules / folder, folder)
        found.setdefault(f"./{outer}/" if outer else "", {}).update(package.exported(name))
        if own := package.internal():
            found.setdefault(f"./{folder}/", {}).update(own)
    imports = found.pop("", {})
    return {"imports": dict(sorted(imports.items())), "scopes": dict(sorted(found.items()))}


class _Package:
    """One installed package, and what of it a page can import."""

    def __init__(self, root: Path, folder: str) -> None:
        self._root, self._folder = root, folder
        try:
            said = json.loads((root / "package.json").read_text(encoding="utf-8-sig"))
        except (OSError, ValueError):
            said = {}
        self._said: Mapping[str, Any] = said if isinstance(said, dict) else {}

    def exported(self, name: str) -> dict[str, str]:
        """Its names, each with its address."""

        exports = self._said.get("exports")
        if exports is None:
            found = {f"{name}/": self._address("")}
            if entry := self._entry():
                found[name] = entry
            return found
        if not isinstance(exports, dict) or not any(key.startswith(".") for key in exports):
            exports = {".": exports}
        rows = self._rows({key: row for key, row in exports.items() if key.startswith(".")})
        return {name + key.removeprefix("."): address for key, address in rows}

    def internal(self) -> dict[str, str]:
        """What its own files import as ``#name``."""

        imports = self._said.get("imports")
        return dict(self._rows(imports)) if isinstance(imports, dict) else {}

    def _rows(self, stated: Mapping[str, Any]) -> Iterator[tuple[str, str]]:
        for key, value in stated.items():
            target, is_module = _chosen(value)
            if target is None or not target.startswith("./"):
                continue
            if "*" not in key:
                if key.endswith("/") and target.endswith("/"):
                    yield key, self._address(target)
                elif address := self._module(target, is_module):
                    yield key, address
            elif key.endswith("/*") and target.endswith("/*"):
                yield key.removesuffix("*"), self._address(target.removesuffix("*"))
            elif target.count("*") == 1:
                yield from self._matching(key, target, is_module)

    def _matching(self, key: str, target: str, is_module: bool) -> Iterator[tuple[str, str]]:
        """Each file a pattern such as ``./lang/*`` for ``./dist/lang/*.js`` stands for."""

        before, _, after = target.removeprefix("./").partition("*")
        start = self._root / before.rpartition("/")[0]
        for count, file in enumerate(sorted(start.rglob("*")) if start.is_dir() else ()):
            path = file.relative_to(self._root).as_posix()
            if count > _MOST_MATCHES:
                return
            if not (path.startswith(before) and path.endswith(after) and file.is_file()):
                continue
            word = path[len(before) : len(path) - len(after)]
            if word and (address := self._module(path, is_module)):
                yield key.replace("*", word), address

    def _entry(self) -> str | None:
        """Where it starts, for a package without ``exports``."""

        browser = self._said.get("browser")
        instead = browser if isinstance(browser, dict) else {}
        named: Sequence[tuple[Any, bool]] = (
            (self._said.get("module"), True),
            (browser if isinstance(browser, str) else None, False),
            (self._said.get("main") or "index.js", False),
        )
        for stated, is_module in named:
            if not isinstance(stated, str):
                continue
            plain = stated.removeprefix("./")
            other = instead.get(f"./{plain}", instead.get(plain))
            if isinstance(other, str):
                plain = other.removeprefix("./")
            for path in (plain, f"{plain}.js", f"{plain.rstrip('/')}/index.js"):
                if address := self._module(path, is_module):
                    return address
        return None

    def _module(self, target: str, is_module: bool) -> str | None:
        """The address of a file, if it is a module a browser can run."""

        file = self._root / target
        if PurePosixPath(target).suffix not in (".js", ".mjs") or not file.is_file():
            return None
        if not is_module and file.suffix != ".mjs":
            text = file.read_text(encoding="utf-8", errors="replace")
            if not _IS_MODULE.search(text):
                return None
        return self._address(target)

    def _address(self, target: str) -> str:
        return "./" + quote(f"{self._folder}/{target.removeprefix('./')}", safe="/@")


def _chosen(value: Any, is_module: bool = False) -> tuple[str | None, bool]:
    """The file a browser takes of an ``exports`` value, and whether it is named a module."""

    if isinstance(value, str):
        return value, is_module
    if isinstance(value, list):
        return next(
            (found for row in value if (found := _chosen(row, is_module))[0]), (None, False)
        )
    if isinstance(value, dict):
        for condition, row in value.items():
            if condition in _CONDITIONS:
                found = _chosen(row, is_module or condition in _MODULES)
                if found[0] is not None:
                    return found
    return None, False
