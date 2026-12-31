"""Which plugin's code, or which page, makes the call that runs in this context.

A plugin's own behaviors do not see a call its code makes, so it cannot wait on itself: the hook
engine reads :data:`CALLING_PLUGIN`. A call a person makes on a page (:data:`CALLING_PAGE`) is
seen by every behavior, and its question and its record name the page. Only the standard library
is needed here.
"""

from __future__ import annotations

from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import asdict, dataclass
from typing import Any


@dataclass(frozen=True)
class CallingPage:
    """The page a person used, for the question about its call and the call's record."""

    #: ``<plugin>/<view>``, the page's title and its plugin's.
    view: str
    title: str
    plugin: str
    plugin_title: str

    def wire(self) -> dict[str, str]:
        """As it is in a permission row (``asked_by``) and in a call's metadata (``page``)."""

        return asdict(self)


CALLING_PLUGIN: ContextVar[str] = ContextVar("clio_calling_plugin", default="")
CALLING_PAGE: ContextVar[CallingPage | None] = ContextVar("clio_calling_page", default=None)
#: The conversation's tools for ``host.tools`` in a page's call, where no agent's loop has them.
PAGE_TOOLS: ContextVar[Mapping[str, Any] | None] = ContextVar("clio_page_tools", default=None)


@contextmanager
def called_by(plugin: str) -> Iterator[None]:
    """Make the calls inside this block those of ``plugin``."""

    token = CALLING_PLUGIN.set(plugin)
    try:
        yield
    finally:
        CALLING_PLUGIN.reset(token)


__all__ = ["CALLING_PAGE", "CALLING_PLUGIN", "PAGE_TOOLS", "CallingPage", "called_by"]
