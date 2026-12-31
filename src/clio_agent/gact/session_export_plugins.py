"""What the plugins of an exported conversation put in the export.

A plugin with a data function named ``export`` (:data:`EXPORT`) says it itself: a text in Markdown,
which the document shows as a section of its own without any script, and the data the JSON export
has for people's own scripts. Any other plugin that kept records in the conversation has those in
the JSON export, as it wrote them. Both are under the plugin's name, in the transcript's
``plugins``, and nothing a rewind took is in either.
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from dataclasses import asdict
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.session_export_document import DocumentRenderer

__all__ = ["EXPORT", "exported_plugins", "plugin_sections"]

logger = logging.getLogger(__name__)

#: The data function an export asks a plugin for. It answers ``None``, or a mapping with ``text``
#: (Markdown) and ``data`` (anything JSON has), either or both.
EXPORT = "export"
#: What a document that also opens the plugins' views shows of one text. Unit: characters.
_SHORT_TEXT = 40_000


def exported_plugins(
    app: FastAPI, sid: str, conversations: Sequence[str]
) -> tuple[dict[str, dict[str, Any]], list[dict[str, Any]]]:
    """What each plugin has in the export of ``sid``, by its id, and what could not be read.

    Args:
        app: The app.
        sid: The conversation that is exported.
        conversations: That one, and those below it that are in the export.
    """

    from clio_agent.gact.data_sources import (  # noqa: PLC0415
        DataSourceError,
        conversation_plugins,
        data_now,
    )
    from clio_agent.gact.views.catalog import plugin_title  # noqa: PLC0415
    from clio_agent.plugin_host._record_store import standing_records  # noqa: PLC0415

    found: dict[str, dict[str, Any]] = {
        plugin: {"title": plugin, "records": [_row(record) for record in records]}
        for plugin, records in standing_records(app, conversations).items()
    }
    issues: list[dict[str, Any]] = []
    asked: set[str] = set()
    for record in conversation_plugins(app, sid):
        if record.id in asked:
            continue
        asked.add(record.id)
        if record.id in found:
            found[record.id]["title"] = plugin_title(record)
        if all(part.id != EXPORT for part in record.data):
            continue
        try:
            given = _checked(data_now(app, sid, record, EXPORT, {}))
        except DataSourceError as exc:
            issues.append(
                {"reason": "plugin_export_failed", "plugin": record.id, "message": str(exc)}
            )
            logger.warning("export without a plugin's own: plugin=%s error=%s", record.id, exc)
            continue
        if given is not None:
            kept = {} if "data" in given else found.get(record.id, {})
            found[record.id] = {**kept, "title": plugin_title(record), **given}
    return found, issues


def _row(record: Any) -> dict[str, Any]:
    row = asdict(record)
    del row["undone"]
    return row


def _checked(given: Any) -> dict[str, Any] | None:
    """What a plugin's ``export`` answered, or the error that says what it answers instead."""

    from clio_agent.gact.data_sources import DataSourceError  # noqa: PLC0415

    if given is None:
        return None
    if (
        not isinstance(given, Mapping)
        or not given
        or not set(given) <= {"text", "data"}
        or not isinstance(given.get("text", ""), str)
    ):
        message = (
            f'the data function "{EXPORT}" gives None, or {{"text": Markdown, "data": ...}} with '
            "either or both"
        )
        raise DataSourceError("plugin_export_invalid", message, 502)
    return dict(given)


def plugin_sections(
    transcript: Mapping[str, Any], renderer: DocumentRenderer, *, whole: bool = True
) -> tuple[str, str]:
    """The sections of the document that plugins gave as text, and the links to them.

    Args:
        transcript: The exported transcript.
        renderer: What turns their Markdown into HTML. HTML in it stays text.
        whole: Without it, a long text is cut: the review that opens has the plugin's view.
    """

    from clio_agent.gact.session_export_document import escape  # noqa: PLC0415

    sections, links = [], []
    for plugin, given in (transcript.get("plugins") or {}).items():
        text = given.get("text")
        if not text:
            continue
        cut = not whole and len(text) > _SHORT_TEXT
        if cut:
            text = text[: text.rfind("\n", 0, _SHORT_TEXT) + 1 or _SHORT_TEXT]
        more = (
            '<p class="meta">This is its beginning. The rest is in the review this file opens, '
            "which needs JavaScript.</p>"
            if cut
            else ""
        )
        name, title = escape(f"plugin-{plugin}"), escape(given["title"])
        links.append(f'<a href="#{name}">{title}</a>')
        sections.append(
            f'<section id="{name}" class="export-section"><h2>{title}</h2><article>'
            f"{renderer.text(text)}{more}</article></section>"
        )
    return "".join(sections), "".join(links)
