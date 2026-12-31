"""The plugin views of an exported conversation: each one's page, beside what the page read.

While the export is prepared, the app has each view draw once, out of sight, in an opening made
for that (``for_export`` of :class:`~clio_agent.gact.views.contract.ViewOpeningRequest`). What the
page read comes with the app's snapshot, as other recorded reads do, so what is taken out of those
(rewound turns, document passages, addresses) is taken out of them too. The page's own files are
added here: those it loaded, and no more, from the installed plugin and from the page library.
"""

from __future__ import annotations

import hashlib
import logging
from collections.abc import Mapping
from pathlib import PurePosixPath
from typing import TYPE_CHECKING, Any

from clio_agent.gact.session_export_document_media import _DOCUMENT_EXTENSIONS
from clio_agent.gact.views.kit_files import KIT_FOLDER, kit_file
from clio_agent.gact.views.openings import OpenView, view_openings
from clio_agent.gact.views.page_files import media_type
from clio_agent.plugins.view_pages import view_file

if TYPE_CHECKING:
    from fastapi import FastAPI

__all__ = ["with_saved_views"]

logger = logging.getLogger(__name__)


def _page(view: OpenView, files: dict[str, bytes]) -> list[dict[str, str]]:
    """What the page of ``view`` loaded; each content goes into ``files`` once."""

    rows = []
    for path in sorted(view.loaded or ()):
        kit = path.startswith(KIT_FOLDER)
        target = kit_file(path) if kit else view_file(view.source.folder, path)
        if target is None:
            continue  # it asked for a file that is not there, and does so in the export too
        content = target.read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        files[digest] = content
        rows.append({"path": path, "type": media_type(target), "sha256": digest})
    return rows


def _unsaved(view: Mapping[str, Any], reason: str, message: str) -> dict[str, Any]:
    opening = view["opening"]
    return {
        "view": opening["view"],
        "title": opening["title"],
        "source": view.get("source"),
        "reason": reason,
        "message": message,
    }


def with_saved_views(
    app: FastAPI, snapshot: dict[str, Any], *, omit_documents: bool
) -> dict[str, Any]:
    """Add the page files of the snapshot's ``views``, as ``page_files`` by digest.

    A view that cannot be shown offline moves to ``unsaved_views`` with why, which the review
    says at the file or tab it is of.

    Args:
        app: The app, whose openings the views were drawn in.
        snapshot: The app's snapshot, after everything that is not to be exported was taken out.
        omit_documents: The person left the documents' contents out: no view of one is kept.
    """

    views, unsaved = [], list(snapshot.get("unsaved_views") or [])
    files: dict[str, bytes] = {}
    for view in snapshot.get("views") or []:
        opening = view["opening"]
        name = str((opening.get("file") or {}).get("name") or "")
        if omit_documents and PurePosixPath(name).suffix.lower() in _DOCUMENT_EXTENSIONS:
            message = "You left the contents of documents out of this export."
            unsaved.append(_unsaved(view, "documents_omitted", message))
            continue
        opened = view_openings(app).get(app, str(opening["id"]))
        page = _page(opened, files) if opened is not None else []
        if opened is None or all(row["path"] != opened.source.entry for row in page):
            message = (
                "Its plugin was turned off or updated while the export was made. Export again."
            )
            unsaved.append(_unsaved(view, "view_closed", message))
            logger.warning("export without a view: view=%s reason=view_closed", opening["view"])
            continue
        views.append({**view, "entry": opened.source.entry, "page": page})
    return {**snapshot, "views": views, "unsaved_views": unsaved, "page_files": files}
