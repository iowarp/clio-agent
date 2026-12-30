"""The data functions the open pages follow, and what each read.

A row is kept by the read that asked to follow, with what the function read then
(:mod:`clio_agent.plugin_host._reads`). It is told about once: the app then reads again, which
keeps another row, or no longer follows, and there is nothing to take back.
"""

from __future__ import annotations

import hashlib
import json
import threading
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from collections.abc import Collection

    from clio_agent.gact.views.openings import OpenView
    from clio_agent.gact.views.protocol import DataParams
    from clio_agent.plugin_host._reads import Read

__all__ = ["Followed", "Follows", "followed"]


@dataclass(eq=False)
class Followed:
    """One followed function of one opening."""

    view: OpenView
    name: str
    key: str
    reads: tuple[Read, ...]
    #: The last event of the workspace's conversations when its reads were looked at;
    #: ``None``: not yet.
    looked: float | None = None


class Follows:
    """What the open pages follow, by opening and key."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._rows: dict[tuple[str, str], Followed] = {}

    def keep(self, view: OpenView, asked: DataParams, reads: tuple[Read, ...]) -> str:
        """Keep what a followed function read; the key it is told about with."""
        text = json.dumps([asked.name, asked.args], sort_keys=True, ensure_ascii=False)
        key = hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()[:16]
        with self._lock:
            self._rows[view.opening.id, key] = Followed(view, asked.name, key, reads)
        return key

    def of(self, opening: str) -> list[Followed]:
        """What the page of ``opening`` follows."""
        with self._lock:
            return [row for (of, _key), row in self._rows.items() if of == opening]

    def told(self, row: Followed) -> bool:
        """Take a row away, to tell of it; ``False`` when it was read again meanwhile."""
        at = (row.view.opening.id, row.key)
        with self._lock:
            if self._rows.get(at) is not row:
                return False
            del self._rows[at]
            return True

    def keep_only(self, openings: Collection[str]) -> None:
        """Forget what the pages of other openings followed."""
        with self._lock:
            self._rows = {at: row for at, row in self._rows.items() if at[0] in openings}


def followed(app: Any) -> Follows:
    """The app's rows, made on first use."""
    rows = getattr(app.state, "view_follows", None)
    if rows is None:
        rows = app.state.view_follows = Follows()
    return rows
