"""An unreadable stored transcript is a typed 503, never a bare 500 or an empty list (#1172).

clio-core can list a transcript blob and still fail to serve it. Both transcript
read paths (the whole ledger, :func:`~clio_agent.gact.transcript_projection.materialize_ledger`,
and a bounded page, :func:`~clio_agent.gact.transcript_pages.read_message_page`) run
under :func:`typed_transcript_read`, which turns those blob failures into the
existing :class:`~clio_agent.gact.messages.LedgerReadError` with one of two causes:

* ``storage_unreachable`` -- the store did not answer the read; retrying may work;
* ``transcript_corrupt`` -- the stored bytes cannot be decoded even after the
  framed-length retry (or a message chunk is not a readable chunk record); retrying
  will not help;
* ``arc_store_format_old`` -- a message chunk is in the format of CLIO 0.9.5.1 or older
  (``arc_chunk_format_unsupported``), which this CLIO cannot open: the message says
  how to move the old data aside (:mod:`clio_agent.gact.store_format_boot`);
* ``stored_by_newer_clio`` -- the conversation's tasks are in a format of a later CLIO: it goes
  on once this one is updated.

:func:`install_unreadable_transcript_handler` answers ``503 messages_unavailable``
with that cause on every route that reads a transcript. Blob and tag names stay in
the server log, never in the response.
"""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING

from clio_agent.arc.blob_frame import CORRUPT_BLOB_ERRORS, TRANSIENT_BLOB_ERRORS
from clio_agent.arc.chunk_records import ChunkFormatUnsupportedError
from clio_agent.arc.segment_errors import SegmentReadError
from clio_agent.arc.store_format import ARC_STORE_FORMAT_OLD
from clio_agent.gact.messages import LedgerReadError

#: Stored bytes that cannot become the record, or a segment that cannot be read.
_CORRUPT_ERRORS: tuple[type[Exception], ...] = (*CORRUPT_BLOB_ERRORS, SegmentReadError)

if TYPE_CHECKING:
    from fastapi import FastAPI

logger = logging.getLogger(__name__)

#: The store did not answer the read; retrying may succeed.
STORAGE_UNREACHABLE = "storage_unreachable"
#: The stored transcript cannot be decoded; retrying will not help.
TRANSCRIPT_CORRUPT = "transcript_corrupt"
#: The stored transcript is in the format of CLIO 0.9.5.1 or older (not readable here).
STORE_FORMAT_OLD = ARC_STORE_FORMAT_OLD
#: A newer CLIO stored the conversation in a format this one does not know.
STORED_BY_NEWER_CLIO = "stored_by_newer_clio"
#: The GACT error code a client sees.
MESSAGES_UNAVAILABLE = "messages_unavailable"


def _unreadable(session_id: str, cause: str, exc: Exception) -> LedgerReadError:
    logger.warning(
        "transcript unreadable reason=%s cause=%s session=%s detail=%s",
        MESSAGES_UNAVAILABLE,
        cause,
        session_id,
        exc,
    )
    error = LedgerReadError(f"session {session_id} transcript is unreadable ({cause})")
    error.cause = cause
    return error


def stored_by_newer_clio(session_id: str) -> LedgerReadError:
    """The error of a conversation that only a newer CLIO can go on with."""

    error = LedgerReadError(f"session {session_id} was stored by a newer CLIO")
    error.cause = STORED_BY_NEWER_CLIO
    return error


@contextmanager
def typed_transcript_read(session_id: str) -> Iterator[None]:
    """Raise clio-core blob failures inside the block as a typed :class:`LedgerReadError`."""

    try:
        yield
    except TRANSIENT_BLOB_ERRORS as exc:
        raise _unreadable(session_id, STORAGE_UNREACHABLE, exc) from exc
    except ChunkFormatUnsupportedError as exc:  # before its base class, SegmentReadError
        raise _unreadable(session_id, STORE_FORMAT_OLD, exc) from exc
    except _CORRUPT_ERRORS as exc:
        # A reader that wrapped the old-format failure keeps it as the cause.
        old = isinstance(exc.__cause__, ChunkFormatUnsupportedError)
        raise _unreadable(session_id, STORE_FORMAT_OLD if old else TRANSCRIPT_CORRUPT, exc) from exc


def install_unreadable_transcript_handler(app: "FastAPI") -> None:
    """Serve :class:`LedgerReadError` app-wide as a typed 503 ``messages_unavailable``.

    The session exists and its transcript is known to be stored, so this is neither
    a 404 nor an empty transcript. A corrupt transcript is not recoverable by retry;
    a client can offer to remove the session instead.
    """

    from fastapi import Request  # noqa: PLC0415
    from fastapi.responses import JSONResponse  # noqa: PLC0415

    from clio_agent.gact.types import ErrorEnvelope, ErrorInfo  # noqa: PLC0415

    @app.exception_handler(LedgerReadError)
    async def _messages_unavailable(request: Request, exc: LedgerReadError) -> JSONResponse:
        from clio_agent.gact.store_format_boot import conversation_message  # noqa: PLC0415

        messages = {
            TRANSCRIPT_CORRUPT: "This conversation's stored messages are damaged and cannot be read.",
            STORE_FORMAT_OLD: conversation_message(),
            STORED_BY_NEWER_CLIO: (
                "A newer CLIO wrote this conversation in a form that this one cannot read. Update "
                "CLIO to go on with it. Nothing of it was changed."
            ),
        }
        corrupt = exc.cause in messages  # retrying will not help
        info = ErrorInfo(
            error=MESSAGES_UNAVAILABLE,
            message=messages.get(
                exc.cause or "",
                "This conversation's stored messages cannot be read right now. Retry shortly.",
            ),
            details={"session_id": request.path_params.get("sid"), "cause": exc.cause or None},
            recoverable=not corrupt,
        )
        return JSONResponse(
            status_code=503,
            content=ErrorEnvelope(error=info).model_dump(exclude_none=True),
            headers={} if corrupt else {"Retry-After": "1"},
        )


__all__ = [
    "MESSAGES_UNAVAILABLE",
    "STORAGE_UNREACHABLE",
    "STORED_BY_NEWER_CLIO",
    "STORE_FORMAT_OLD",
    "TRANSCRIPT_CORRUPT",
    "install_unreadable_transcript_handler",
    "stored_by_newer_clio",
    "typed_transcript_read",
]
