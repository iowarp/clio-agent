"""A line the server prints on its own process's output.

A server inside a script's process (``app.state.owns_process`` is false) shares that
output with the script, so there the line goes to the server's log instead.
"""

from __future__ import annotations

import logging
from typing import Any

logger = logging.getLogger(__name__)


def process_notice(app: Any, text: str) -> None:
    """Print ``text`` when the server owns its process, else log it."""

    if getattr(app.state, "owns_process", True):
        print(f"[clio-agent-gact] {text}", flush=True)
    else:
        logger.info("%s", text)


__all__ = ["process_notice"]
