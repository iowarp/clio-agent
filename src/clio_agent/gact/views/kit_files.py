"""The kit a plugin's page is made with, served beside the page's own files.

``view-kit.js`` is how the page talks to CLIO, and ``view-kit.css`` CLIO's look for plain HTML.
``view-kit-react.js`` has React and CLIO's own parts, buttons, menus, tables, tooltips and
states, with ``view-kit-react.css``.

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
_NAMES = frozenset(path.name for path in _FILES.iterdir())


def kit_file(path: str) -> Path | None:
    """The kit's file at ``path``, which starts with :data:`KIT_FOLDER`, or ``None``."""

    name = path.removeprefix(KIT_FOLDER)
    return _FILES / name if name in _NAMES else None
