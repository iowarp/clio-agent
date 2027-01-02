"""The npm packages of a plugin's page: waiting for them, serving them, and their names.

A plugin's ``npm_requirements`` are installed beside CLIO's other data
(:mod:`clio_agent.plugins.npm_packages`). Its pages, and no other plugin's, have them at
``@packages/<name>/<file>`` in the folder they are served from, so nothing of the page's content
policy changes for them: a style sheet or a font is named by that address. A module is imported by
its name alone. The browser looks a name up in the page's import map, which CLIO writes into the
document as the first thing in its head, and which the document's policy allows by its hash; no
other inline script runs.

A page whose packages are not there yet is not opened. What asks for it hears how far they are
(``view_packages_preparing``), and asks again.
"""

from __future__ import annotations

import base64
import hashlib
import json
import re
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.gact.views.contract import ViewOpeningRefusal
from clio_agent.gact.views.kit_files import KIT_FOLDER, kit_file
from clio_agent.gact.views.page_source import PageSource, PageSourceError
from clio_agent.plugins.view_pages import view_file

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.plugins.npm_packages import InstalledNpm

__all__ = [
    "PACKAGES_FOLDER",
    "document_with_imports",
    "page_packages",
    "served_file",
    "unresolved_note",
]

#: The folder of a page's address with its plugin's npm packages.
PACKAGES_FOLDER = "@packages/"
_HEAD = re.compile(r"<head(?:\s[^>]*)?>|<html(?:\s[^>]*)?>|<!doctype[^>]*>", re.IGNORECASE)
#: How a browser says that it does not know a name a page imports (Chromium).
_UNRESOLVED = re.compile(r'Failed to resolve module specifier "([^"]+)"')
_COUNTED = re.compile(r"(\d+) of (\d+)")


def page_packages(app: Any, source: PageSource, *, wait: bool) -> InstalledNpm | None:
    """The npm packages of the plugin of ``source``; ``None`` when it needs none.

    Args:
        app: The app.
        source: The page.
        wait: Wait until they are there, for what CLIO shows itself. The app asks again instead.

    Raises:
        PageSourceError: ``view_packages_preparing``, with how many of them are there in its
            ``details``; ``view_packages_failed``, after which asking again tries again.
    """

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415 - heavy
    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415
    from clio_agent.plugins.npm_locks import npm_lock_for  # noqa: PLC0415
    from clio_agent.plugins.npm_packages import NpmPackages  # noqa: PLC0415
    from clio_agent.plugins.personal_versions import version_id  # noqa: PLC0415

    needs = source.npm_requirements
    if not needs:
        return None
    marketplace, plugin = source.plugin
    kept, ref = NpmPackages(), f"{marketplace}/{plugin}"
    try:
        store = plugin_service(app).store
        lock = npm_lock_for(store, marketplace, plugin, source.root, needs)
        version = version_id(source.root)
        if wait:
            return kept.prepare(ref, version, lock)
        answer = kept.under_way(ref, version, lock)
        if answer is None:
            return kept.prepare(ref, version, lock)
    except PluginPackagesError as exc:
        raise PageSourceError(ViewOpeningRefusal.view_packages_failed, str(exc)) from exc
    if answer["status"] == "failed":
        raise PageSourceError(ViewOpeningRefusal.view_packages_failed, answer["message"])
    counted = _COUNTED.search(answer["progress_text"])
    raise PageSourceError(
        ViewOpeningRefusal.view_packages_preparing,
        answer["message"],
        {"done": int(counted[1]), "total": int(counted[2])} if counted else {},
    )


def served_file(view: OpenView, path: str) -> Path | None:
    """The file at ``path`` of a page's address, or ``None``: the kit's, one of its plugin's npm
    packages, or the page's own."""

    if path.startswith(KIT_FOLDER):
        return kit_file(path)
    if path.startswith(PACKAGES_FOLDER):
        if view.npm is None:
            return None
        return view_file(view.npm.modules, path.removeprefix(PACKAGES_FOLDER))
    return view_file(view.source.folder, path)


def unresolved_note(view: OpenView, said: str) -> str:
    """What an author does about a name the browser did not find, where that is of a package the
    plugin has: it has no module for browsers."""

    found = _UNRESOLVED.search(said)
    if found is None or view.npm is None:
        return ""
    name = found[1]
    package = "/".join(name.split("/")[: 2 if name.startswith("@") else 1])
    if not (view.npm.modules / package).is_dir():
        return ""
    return (
        f". The package {package} is there, and has no module for browsers under this name: it is "
        "CommonJS or for Node.js. Take another package, or bundle it in a build of your own and "
        "put the output beside the page."
    )


def document_with_imports(view: OpenView, path: str, content: bytes) -> tuple[bytes, str]:
    """The page's document with the import map of its packages in it, and the source that has its
    policy allow that. Anything else is given back as it is, with no source."""

    if view.npm is None or path != view.source.entry:
        return content, ""
    top = "../" * path.count("/") or "./"

    def placed(names: dict[str, str]) -> dict[str, str]:
        return {
            name: f"{top}{PACKAGES_FOLDER}{at.removeprefix('./')}" for name, at in names.items()
        }

    found = view.npm.imports
    stated = {
        "imports": placed(found["imports"]),
        "scopes": {
            f"{top}{PACKAGES_FOLDER}{scope.removeprefix('./')}": placed(names)
            for scope, names in found["scopes"].items()
        },
    }
    text = json.dumps(stated, separators=(",", ":")).replace("<", "\\u003c")
    digest = base64.b64encode(hashlib.sha256(text.encode()).digest()).decode()
    page = content.decode("utf-8", "surrogateescape")
    head = max((found.end() for found in _HEAD.finditer(page)), default=0)
    page = f'{page[:head]}<script type="importmap">{text}</script>{page[head:]}'
    return page.encode("utf-8", "surrogateescape"), f"'sha256-{digest}'"
