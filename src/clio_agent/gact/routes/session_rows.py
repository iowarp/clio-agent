"""Session-list row helpers for the ``/v1/sessions`` route.

Everything that shapes stored session rows into a listing response: the
archive-bucket (gact-tui audit E-14) and fork-lineage (#232) filters, and the
stored-row -> wire-model conversion.

Extracted from :mod:`clio_agent.gact.routes.sessions` to keep that route module
under its size ratchet (#774), following the ``routes/mcp_rows.py`` precedent
(#1111). Deliberately not in ``gact/sessions.py``: that module owns the
*stored* ``Session`` dataclass, and this converts to the *wire* ``Session`` —
same name, different type.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from typing import Any

from pydantic import ValidationError

from clio_agent.gact.types import Session

__all__ = ["rows_to_wire"]

logger = logging.getLogger(__name__)


def rows_to_wire(rows: Iterable[Any]) -> list[Session]:
    """Convert stored session rows to wire models, one row at a time.

    Deliberately NOT a list comprehension. It was one, and that is why #1171
    returned 500 for the ENTIRE listing when a single stored row carried a mode
    the wire model no longer accepted: the exception escaped the comprehension
    and took every other session with it.

    A row that still cannot be built after normalization is omitted and logged
    rather than failing the request. Losing one session from a listing is
    recoverable; losing all of them is not.
    """

    out: list[Session] = []
    for row in rows:
        try:
            out.append(Session(**row.to_wire()))
        except ValidationError as exc:
            errors = exc.errors()
            logger.warning(
                "session_row_unreadable id=%s reason=%s (row omitted from listing)",
                getattr(row, "id", "<unknown>"),
                errors[0].get("msg") if errors else exc,
            )
    return out
