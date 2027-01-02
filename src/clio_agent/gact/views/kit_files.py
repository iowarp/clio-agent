"""The kit a plugin's page is made with, served beside the page's own files.

``view-kit.js`` is how the page talks to CLIO, and ``view-kit.css`` CLIO's look for plain HTML.
``view-kit-react.js`` has React and CLIO's own parts, buttons, menus, tables, tooltips and
states, with ``view-kit-react.css``; ``view-kit-mesh.js`` has three.js and CLIO's 3D viewport,
which loads ``draco/`` for a mesh that is compressed with it; ``view-kit-a2ui.js`` draws A2UI
surfaces, with ``view-kit-a2ui.css``; ``view-kit-markdown.js`` draws a Markdown document as the
app's reading view does, with ``view-kit-markdown.css``, and :mod:`clio_agent.gact.documents.browser_pdf`
prints one with it. ``fonts/`` has the typefaces of CLIO's themes, which ``view-kit.css`` imports: a
page cannot reach the app's own. The four scripts share, and load when needed, what is in
``chunks/``. ``page-api.json`` says every call the kit has, for the plugin builder's reference:
``scripts/gen_sdk_reference.py`` writes it there after a new copy.

A page imports it by an address relative to itself, ``./@clio/view-kit.js`` for a page that lies
directly in its folder, and nothing of a plugin is copied for that. The files in ``kit/`` are
the build of gact-tui's ``packages/view-kit``, copied byte for byte
(``tests/test_gact/test_view_contract.py`` compares the two at the pinned gact-tui).

The kit travels with this server and not with the app. What the two must agree on is the
protocol's version (:data:`~clio_agent.gact.views.protocol.VIEW_PROTOCOL_VERSION`), which the
kit names in ``ui/initialize``. So a new desktop app shows a page of an older remote agent as
long as it speaks that version, and says ``protocol_version_unsupported`` when it does not.
"""

from __future__ import annotations

from pathlib import Path

__all__ = ["KIT_FOLDER", "kit_file"]

#: The folder of a page's address that is CLIO's. No plugin's file is served from it.
KIT_FOLDER = "@clio/"

_FILES = Path(__file__).parent / "kit"
_NAMES = frozenset(path.relative_to(_FILES).as_posix() for path in _FILES.rglob("*.*"))


def kit_file(path: str) -> Path | None:
    """The kit's file at ``path``, which starts with :data:`KIT_FOLDER`, or ``None``."""

    name = path.removeprefix(KIT_FOLDER)
    return _FILES / name if name in _NAMES else None
