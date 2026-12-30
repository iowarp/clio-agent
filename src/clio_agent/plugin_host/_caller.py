"""Which plugin's code makes the call that runs in this context.

A plugin's own behaviors do not see it, so it cannot wait on itself. The hook engine reads
:data:`CALLING_PLUGIN`. Only the standard library is needed here.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

CALLING_PLUGIN: ContextVar[str] = ContextVar("clio_calling_plugin", default="")


@contextmanager
def called_by(plugin: str) -> Iterator[None]:
    """Make the calls inside this block those of ``plugin``."""

    token = CALLING_PLUGIN.set(plugin)
    try:
        yield
    finally:
        CALLING_PLUGIN.reset(token)


__all__ = ["CALLING_PLUGIN", "called_by"]
