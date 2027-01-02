"""``clio/file/propose``: the edited files a page offers, kept until the person decides.

Nothing here writes a file of the person. A page's proposal is kept beside the server's other
temporary files: its description first, then each file's bytes as one request body. The app then
shows what saving would change, and what the person presses decides: Save
(:func:`clio_agent.gact.views.save.save`) or not, on every approval mode, because no approval of
the agent is one of these.

One proposal of a view waits at a time. A newer one takes its place once it is complete, so what
the person is looking at does not go while its successor is on its way. A view that ends takes
its proposals with it.
"""

from __future__ import annotations

import asyncio
import tempfile
import threading
from collections.abc import AsyncIterator, Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from uuid import uuid4

from fastapi import FastAPI, Request, Response

from clio_agent.gact.views.contract import SaveRequest, ViewProposalRequest
from clio_agent.gact.views.protocol import (
    MAX_PROPOSAL_BYTES,
    ProposalState,
    ViewErrorReason,
    ViewProtocolError,
)
from clio_agent.gact.views.save import Place, place_of, review, save

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable

    from clio_agent.gact.views.openings import OpenView

__all__ = ["Proposal", "Proposals", "proposals", "receive", "register_proposal_routes"]

#: How much of a file is in memory while it arrives.
_PIECE = 4 * 1024 * 1024


@dataclass
class _File:
    """One proposed file: where it goes, and its bytes once they are here."""

    place: Place
    size: int
    source: Path
    arrived: bool = False


class Proposal:
    """The edited files of one view, and the page's sentence about them."""

    def __init__(self, summary: str, files: Iterable[tuple[Place, int]]) -> None:
        self.id = uuid4().hex
        self.summary = summary
        self._folder = tempfile.TemporaryDirectory(prefix="clio-proposal-")
        self.files = [
            _File(place, size, Path(self._folder.name) / str(index))
            for index, (place, size) in enumerate(files)
        ]

    @property
    def complete(self) -> bool:
        """Every file has arrived."""
        return all(file.arrived for file in self.files)

    def close(self) -> None:
        """Forget the bytes."""
        self._folder.cleanup()


class Proposals:
    """What the open views of one server propose."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._of: dict[str, list[Proposal]] = {}

    def add(self, opening: str, proposal: Proposal) -> None:
        """Keep a new one. An older one that never arrived whole goes."""
        self._replace(opening, proposal, lambda old: old.complete)

    def arrived(self, opening: str, proposal: Proposal) -> None:
        """``proposal`` is complete: it takes the place of the one before it."""
        self._replace(opening, proposal, lambda old: False)

    def _replace(self, opening: str, proposal: Proposal, stays: Callable[[Proposal], bool]) -> None:
        with self._lock:
            rows = [row for row in self._of.get(opening, []) if row is not proposal]
            self._of[opening] = [*(row for row in rows if stays(row)), proposal]
        for row in rows:
            if not stays(row):
                row.close()

    def get(self, opening: str, proposal: str) -> Proposal:
        """The proposal of a view.

        Raises:
            ViewProtocolError: ``not_found``: it was saved, dropped or replaced.
        """
        with self._lock:
            for row in self._of.get(opening, []):
                if row.id == proposal:
                    return row
        raise ViewProtocolError(
            ViewErrorReason.not_found, "These changes are not waiting any more. Offer them again."
        )

    def drop(self, opening: str, proposal: str) -> None:
        """Forget one. One that is gone is no fault."""
        with self._lock:
            rows = self._of.get(opening, [])
            gone = [row for row in rows if row.id == proposal]
            self._of[opening] = [row for row in rows if row.id != proposal]
        for row in gone:
            row.close()

    def keep_only(self, openings: Iterable[str]) -> None:
        """Forget those of the views that have ended."""
        lasting = set(openings)
        with self._lock:
            ended = [self._of.pop(key) for key in self._of.keys() - lasting]
        for rows in ended:
            for row in rows:
                row.close()

    def close(self, opening: str) -> None:
        """A view was closed."""
        with self._lock:
            rows = self._of.pop(opening, [])
        for row in rows:
            row.close()


def proposals(app: Any) -> Proposals:
    """The app's proposals, made on first use."""
    kept = getattr(app.state, "view_proposals", None)
    if kept is None:
        kept = app.state.view_proposals = Proposals()
    return kept


def _propose(app: Any, view: OpenView, asked: ViewProposalRequest) -> Proposal:
    off = next((row for row in view.opening.off if row.request == "clio/file/propose"), None)
    if off is not None:
        raise ViewProtocolError(
            ViewErrorReason.off, f"clio/file/propose is off here: {off.reason}."
        )
    if sum(file.size for file in asked.files) > MAX_PROPOSAL_BYTES:
        raise ViewProtocolError(
            ViewErrorReason.too_large, f"A proposal is at most {MAX_PROPOSAL_BYTES} bytes together."
        )
    files = [(place_of(app, view, row.target, row.version), row.size) for row in asked.files]
    if len({place.path for place, _ in files}) != len(files):
        raise ViewProtocolError(
            ViewErrorReason.invalid_request, "Two of the proposed files are the same file."
        )
    return Proposal(asked.summary, files)


async def receive(file: _File, body: AsyncIterator[bytes]) -> None:
    """Write one file's bytes as they come, and no more than were announced."""
    received, piece = 0, bytearray()

    def write(data: bytes, *, first: bool) -> None:
        with file.source.open("wb" if first else "ab") as out:
            out.write(data)

    first = True
    async for chunk in body:
        received += len(chunk)
        if received > file.size:
            break
        piece += chunk
        if len(piece) >= _PIECE:
            await asyncio.to_thread(write, bytes(piece), first=first)
            first = False
            piece.clear()
    if received != file.size:
        raise ViewProtocolError(
            ViewErrorReason.invalid_request,
            f"The file was said to have {file.size} bytes, and other than that arrived.",
        )
    await asyncio.to_thread(write, bytes(piece), first=first)
    file.arrived = True


def register_proposal_routes(
    app: FastAPI,
    of_workspace: Callable[[str, str], Awaitable[OpenView]],
    json: Callable[[Request], Awaitable[Any]],
    failure: Callable[[ViewProtocolError], Exception],
) -> None:
    """Register the routes of an opening's proposals.

    Args:
        app: The app.
        of_workspace: The opening of a workspace, or the error that it has ended.
        json: A request's body as JSON.
        failure: The answer for what a proposal is refused for.
    """

    base = "/v1/workspaces/{workspace}/views/openings/{opening}/proposals"

    @app.post(base, status_code=201)
    async def propose_view_files(workspace: str, opening: str, request: Request) -> dict[str, Any]:
        view = await of_workspace(workspace, opening)
        try:
            asked = ViewProposalRequest.decode(await json(request))
            made = await asyncio.to_thread(_propose, app, view, asked)
        except ViewProtocolError as exc:
            raise failure(exc) from exc
        proposals(app).add(opening, made)
        return {"proposal": made.id}

    @app.put(base + "/{proposal}/files/{index}", status_code=204)
    async def put_proposed_file(
        workspace: str, opening: str, proposal: str, index: int, request: Request
    ) -> Response:
        await of_workspace(workspace, opening)
        try:
            files = proposals(app).get(opening, proposal).files
            if not 0 <= index < len(files):
                raise ViewProtocolError(
                    ViewErrorReason.not_found, f"The proposal has {len(files)} files."
                )
            await receive(files[index], request.stream())
        except ViewProtocolError as exc:
            raise failure(exc) from exc
        return Response(status_code=204)

    @app.get(base + "/{proposal}")
    async def review_view_proposal(workspace: str, opening: str, proposal: str) -> dict[str, Any]:
        await of_workspace(workspace, opening)
        try:
            kept = _whole(opening, proposal)
            shown = await asyncio.to_thread(review, kept)
        except ViewProtocolError as exc:
            raise failure(exc) from exc
        proposals(app).arrived(opening, kept)
        return shown.encode()

    @app.post(base + "/{proposal}/save")
    async def save_view_proposal(
        workspace: str, opening: str, proposal: str, request: Request
    ) -> dict[str, Any]:
        view = await of_workspace(workspace, opening)
        try:
            asked = SaveRequest.decode(await json(request))
            kept = _whole(opening, proposal)
            outcome = await asyncio.to_thread(save, app, view, kept, asked)
        except ViewProtocolError as exc:
            raise failure(exc) from exc
        if outcome.state is ProposalState.saved:
            proposals(app).drop(opening, proposal)
        return outcome.encode()

    @app.delete(base + "/{proposal}", status_code=204)
    async def drop_view_proposal(workspace: str, opening: str, proposal: str) -> Response:
        await of_workspace(workspace, opening)
        proposals(app).drop(opening, proposal)
        return Response(status_code=204)

    def _whole(opening: str, proposal: str) -> Proposal:
        kept = proposals(app).get(opening, proposal)
        if not kept.complete:
            raise ViewProtocolError(
                ViewErrorReason.invalid_request, "Not every proposed file has arrived."
            )
        return kept
