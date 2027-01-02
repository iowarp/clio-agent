"""What is wrong with the pages of a plugin, read from their files.

A page that cannot start shows nothing, and says so only in the browser. The usual mistakes can
be seen in its files: a script written inside the page, which its content policy
(:mod:`clio_agent.gact.views.policy`) never runs, a file that is not there or not in the page's
folder, a script that imports a package the plugin does not state, and one from a host the plugin does not list.
"""

from __future__ import annotations

import re
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path, PurePosixPath
from posixpath import normpath
from typing import TYPE_CHECKING
from urllib.parse import unquote, urlsplit

from clio._npm import parse_npm
from clio_agent.plugins.records import Diagnostic
from clio_agent.plugins.view_pages import declared_views, plugin_folder, view_file

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord

__all__ = ["page_diagnostics"]

#: What a script names in an ``import`` or ``export ... from`` that starts a line.
_IMPORT = re.compile(
    r"""^[ \t]*(?:import\s*|(?:import|export)\b[^'"();=]*?\bfrom\s*)(['"])([^'"\n]+)\1""",
    re.MULTILINE,
)
#: Types of an inline script that is no code, such as data for the page.
_NO_CODE = ("application/json", "application/ld+json", "text/plain")
_KIT_FIX = (
    "Import the kit from `./@clio/view-kit.js`, counted from the page, and put a library's own "
    "file beside the page."
)


class _Page(HTMLParser):
    """The scripts, the other files and the mistakes of one HTML file."""

    def __init__(self) -> None:
        super().__init__()
        #: What it loads: the address, its line, and whether it is a module's script.
        self.loads: list[tuple[str, int, bool]] = []
        self.wrong: list[tuple[str, int, str, str]] = []
        self._script_at = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        line = self.getpos()[0]
        given = {name: value or "" for name, value in attrs}
        for name in given:
            if name.startswith("on"):
                self.wrong.append(
                    (
                        "page_script_inline",
                        line,
                        f"The `{name}` of <{tag}> never runs: a page's code is in files only.",
                        f"Set it in the page's script: element.{name} = ...",
                    )
                )
        if tag == "script":
            if "src" in given:
                self.loads.append((given["src"], line, given.get("type") == "module"))
            elif given.get("type", "") not in _NO_CODE:
                self._script_at = line
        elif tag == "link" and "stylesheet" in given.get("rel", "").split():
            self.loads.append((given.get("href", ""), line, False))
        elif tag == "img" and given.get("src"):
            self.loads.append((given["src"], line, False))

    def handle_data(self, data: str) -> None:
        if self._script_at and data.strip():
            self.wrong.append(
                (
                    "page_script_inline",
                    self._script_at,
                    "This script is written inside the page, where it never runs.",
                    'Put it in a file beside the page: <script type="module" src="page.js">.',
                )
            )
            self._script_at = 0

    def handle_endtag(self, tag: str) -> None:
        if tag == "script":
            self._script_at = 0


class _Checked:
    """One page and what it loads."""

    def __init__(self, folder: Path, page: str, record: PluginRecord) -> None:
        self.folder = folder
        self.network = record.network
        self.plugin = record.id
        #: The npm packages its pages import by name.
        self.packages = {parse_npm(text).name for text in record.npm_requirements}
        #: The folder that is served: nothing outside it is there for the page.
        top = PurePosixPath(page).parts
        self.served = f"{top[0]}/" if len(top) > 1 else ""
        self.seen: set[str] = set()

    def row(self, code: str, file: str, line: int, message: str, fix: str) -> Diagnostic:
        return Diagnostic("error", code, message, self.plugin, file, line, fix)

    def page(self, name: str) -> Iterator[Diagnostic]:
        path = view_file(self.folder, name)
        if path is None:
            return  # the reader says so
        page = _Page()
        page.feed(path.read_text(encoding="utf-8", errors="replace"))
        for code, line, message, fix in page.wrong:
            yield self.row(code, name, line, message, fix)
        for address, line, module in page.loads:
            yield from self._load(address, name, line, script=module)

    def _load(self, address: str, by: str, line: int, *, script: bool) -> Iterator[Diagnostic]:
        """What is wrong with ``address``, named in the file ``by``, and, with ``script``, with
        the module there."""

        url = urlsplit(address)
        if url.scheme in ("http", "https") or url.netloc:
            if url.netloc.lower() not in self.network:
                yield Diagnostic(
                    "warning",
                    "page_host_not_listed",
                    f"The page loads from {url.netloc}, which the plugin does not list.",
                    self.plugin,
                    by,
                    line,
                    f'Add it to the class: network = ["{url.netloc}"], or put the file beside '
                    "the page.",
                )
            return
        if url.scheme:
            return  # data: and blob:
        beside = PurePosixPath(by).parent.as_posix()
        name = normpath(f"{beside}/{unquote(url.path)}")
        # The kit's folder is CLIO's, at the top of what is served.
        if name.startswith(f"{self.served}@clio/"):
            from clio_agent.gact.views.kit_files import kit_file  # noqa: PLC0415 - the server's

            if kit_file(name.removeprefix(self.served)) is None:
                message = f"The kit has no file `{address}`."
                yield self.row("page_file_missing", by, line, message, _KIT_FIX)
            return
        if name.startswith(f"{self.served}@packages/"):
            inside = name.removeprefix(f"{self.served}@packages/")
            if not self._stated(inside):
                yield self._unstated(by, line, _package_of(inside))
            return
        found = view_file(self.folder, name) if name.startswith(self.served) else None
        if found is None or url.path.startswith("/"):
            where = self.served or "the plugin's folder"
            yield self.row(
                "page_file_missing",
                by,
                line,
                f"The page has no file `{address}`.",
                f"Put it in {where}, which is all a page is given, or correct the path.",
            )
        elif script and name not in self.seen:
            self.seen.add(name)
            yield from self._script(found, name)

    def _script(self, path: Path, name: str) -> Iterator[Diagnostic]:
        text = path.read_text(encoding="utf-8", errors="replace")
        for found in _IMPORT.finditer(text):
            address = found[2]
            line = text.count("\n", 0, found.start(2)) + 1
            if address.startswith((".", "/")) or "://" in address:
                yield from self._load(address, name, line, script=True)
            elif not self._stated(address):
                yield self._unstated(name, line, _package_of(address))

    def _stated(self, name: str) -> bool:
        return _package_of(name) in self.packages

    def _unstated(self, by: str, line: int, package: str) -> Diagnostic:
        return self.row(
            "page_import_unresolved",
            by,
            line,
            f"The page imports `{package}`, which the plugin does not state.",
            f'Add it to the class with its version: npm_requirements = ["{package}@1.2.3"], if '
            "it is an npm package made for browsers. " + _KIT_FIX,
        )


def _package_of(name: str) -> str:
    """The package a name is of: ``@lab/plot/line.js`` is of ``@lab/plot``."""

    return "/".join(name.split("/")[: 2 if name.startswith("@") else 1])


def page_diagnostics(record: PluginRecord) -> list[Diagnostic]:
    """What keeps a page of the plugin from working, as far as its files show."""

    views = declared_views(record)
    folder = plugin_folder(Path(record.root))
    pages = [tab.page for tab in views.tabs] + [viewer.page for viewer in views.viewers]
    return [
        row
        for page in dict.fromkeys(filter(None, pages))
        for row in _Checked(folder, page, record).page(page)
    ]
