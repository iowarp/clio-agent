"""``clio/file/save``: a page saves the edits of the person by itself, as an editor does.

``PUT .../openings/{opening}/file`` takes the whole file as its body. It is for the page whose
plugin lists ``save_changes``, or that the person allowed it: they typed in the page, so they are
the author, as when they press Save (:mod:`clio_agent.gact.views.save`, which writes it).

What the page edited is named by its version, and nothing is written over another one. Where a
proposal asks the person which of two files to keep, this answers ``file_changed``: the page reads
the newer version, puts its edits into it and saves again. So two who write the same file, the
person and the agent, both keep what they wrote.
"""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
from typing import TYPE_CHECKING, Any

from pydantic import RootModel

from clio.host import Capability
from clio_agent.gact.views.contract import PageSaved, SaveRequest
from clio_agent.gact.views.protocol import (
    MAX_PROPOSAL_BYTES,
    Count,
    FileTarget,
    ProposalState,
    Summary,
    ViewErrorReason,
    ViewProtocolError,
    read_model,
)

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView

__all__ = ["save_file"]


class _Target(RootModel[FileTarget]):
    """The file a query names."""


class _Summary(RootModel[Summary]):
    """What changed, in one sentence."""


class _Size(RootModel[Count]):
    """How many bytes the body has."""


def _may(app: Any, view: OpenView) -> None:
    """Refuse a page that may not save by itself."""
    from clio_agent.gact.views.capabilities import page_capabilities  # noqa: PLC0415

    off = next((row for row in view.opening.off if row.request == "clio/file/save"), None)
    if off is not None:
        raise ViewProtocolError(ViewErrorReason.off, f"clio/file/save is off here: {off.reason}.")
    source = view.source
    if Capability.save_changes not in page_capabilities(
        app, source.plugin, source.capabilities, view.opening.session_id
    ):
        raise ViewProtocolError(
            ViewErrorReason.refused,
            f"{view.opening.title} may not save without asking.",
            "List Capability.save_changes in the plugin's capabilities, or ask the person with "
            "view.allow('save_changes'). Without it, offer the file with view.propose().",
        )


async def save_file(
    app: Any, view: OpenView, query: Mapping[str, str], *, version: str, body: AsyncIterator[bytes]
) -> PageSaved:
    """Write one file of the view, when it is still the version the page edited.

    Args:
        app: The app.
        view: The opening.
        query: The fields of a ``FileTarget``, ``summary``, and ``size`` in bytes.
        version: The version that was edited; empty for a companion that was not there.
        body: The file.

    Raises:
        ViewProtocolError: ``file_changed`` when it is another version by now, ``refused`` or
            ``off`` for a page or a file that may not be saved so, ``too_large``,
            ``invalid_request``, or ``unavailable`` when the disk did not take it. Nothing was
            written.
    """
    from clio_agent.gact.views.proposals import Proposal, receive  # noqa: PLC0415 - a cycle
    from clio_agent.gact.views.save import place_of, review, save  # noqa: PLC0415

    fields = dict(query)
    summary = read_model(_Summary, "summary", fields.pop("summary", "")).root
    given = fields.pop("size", "")
    size = read_model(_Size, "size", int(given) if given.isdecimal() else given).root
    target = read_model(_Target, "file", fields).root
    if size > MAX_PROPOSAL_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large, f"A file saved by a page is at most {MAX_PROPOSAL_BYTES}."
        )
    await asyncio.to_thread(_may, app, view)
    place = await asyncio.to_thread(place_of, app, view, target, version or None)
    edited = Proposal(summary, [(place, size)])
    try:
        await receive(edited.files[0], body)

        def write() -> PageSaved:
            shown = review(edited)
            outcome = save(app, view, edited, SaveRequest(review=shown.review, keep=None))
            if outcome.state is ProposalState.conflict:
                raise ViewProtocolError(
                    ViewErrorReason.file_changed,
                    f"{place.path.name} has changed since the page read it.",
                )
            return PageSaved(file=outcome.files[0], message=outcome.message)

        return await asyncio.to_thread(write)
    finally:
        edited.close()
