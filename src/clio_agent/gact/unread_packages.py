"""What a review of a plugin does not cover: the packages it asks for.

"Have CLIO review it" reads the plugin's own files. The packages it installs are other people's code,
often far more of it, and nobody read them. So the review says which they are and where the plugin
uses them, as facts CLIO found itself and not as the model's words
(:attr:`~clio_agent.gact.trust_question.PluginReview.unread`), and the model is told the same.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING

from pydantic import BaseModel, ConfigDict

from clio._npm import parse_npm
from clio_agent.plugins.package_files import package_files
from clio_agent.plugins.view_pages import plugin_folder

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

__all__ = ["PackageKind", "UnreadPackage", "told_to_the_model", "unread_packages"]

_SCRIPTS = frozenset({".js", ".mjs", ".cjs", ".ts", ".html"})
#: A name in `import ... from 'x'`, `import 'x'`, `import('x')` or `require('x')`, and one in an
#: address below `@packages/`.
_NAMED = re.compile(
    r"""(?:\bfrom\s*|\bimport\s*\(?\s*|\brequire\s*\(\s*)["']([^"'./][^"']*)["']"""
    r"""|@packages/((?:@[\w.~-]+/)?[\w.~-]+)"""
)


class PackageKind(StrEnum):
    """Which registry a package is from."""

    python = "python"
    npm = "npm"


class UnreadPackage(BaseModel):
    """One package the plugin states, whose code the review did not read."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: PackageKind
    #: As the plugin states it: ``katex@0.16.11``, ``pymatgen>=2026.1``.
    package: str
    #: The files of its pages that import it, and its other files that do. Only for npm.
    pages: tuple[str, ...] = ()
    programs: tuple[str, ...] = ()


def unread_packages(record: PluginRecord) -> tuple[UnreadPackage, ...]:
    """The packages a version states, the npm ones with the files that import them."""

    used = dict(_imports(record)) if record.npm_requirements else {}
    npm = []
    for text in record.npm_requirements:
        name = parse_npm(text).name
        files = [(file, page) for file, (page, names) in used.items() if name in names]
        npm.append(
            UnreadPackage(
                kind=PackageKind.npm,
                package=text,
                pages=tuple(file for file, page in files if page),
                programs=tuple(file for file, page in files if not page),
            )
        )
    python = (UnreadPackage(kind=PackageKind.python, package=it) for it in record.requirements)
    return (*npm, *python)


def _imports(record: PluginRecord) -> Iterator[tuple[str, tuple[bool, set[str]]]]:
    """Each script of the plugin: whether it is a page's, and the packages it names."""

    folder = plugin_folder(Path(record.root))
    if not folder.is_dir():
        return
    pages = {page for page in record.pages if page}
    tops = {page.partition("/")[0] for page in pages if "/" in page}
    for path in sorted(package_files(folder)):
        if path.suffix not in _SCRIPTS:
            continue
        file = path.relative_to(folder).as_posix()
        names = {
            "/".join(name.split("/")[: 2 if name.startswith("@") else 1])
            for found in _NAMED.finditer(path.read_text(encoding="utf-8", errors="replace"))
            if (name := found[1] or found[2])
        }
        yield file, (file in pages or file.partition("/")[0] in tops, names)


def told_to_the_model(packages: tuple[UnreadPackage, ...]) -> str:
    """The same for the request, so that its words do not claim more; empty for none."""

    if not packages:
        return ""
    rows = []
    for it in packages:
        where = ", ".join((*it.pages, *it.programs))
        rows.append(f"- {it.package} ({it.kind.value}){f', imported in {where}' if where else ''}")
    return (
        "It installs these packages. Their code is not here and nobody read it, and the person is "
        "told so. Say what the plugin uses each for, and nothing of what is in it:\n"
        + "\n".join(rows)
    )
