"""Explicit ownership of FastMCP's kept-alive transports."""

import logging
from collections.abc import Awaitable, Callable
from typing import Any, cast

logger = logging.getLogger(__name__)

#: The bound on closing one server's client. Above the SDK's own shielded stop of a stdio
#: server (close stdin, wait 2 s, kill its tree, reap 2 s), so the bound never cuts that
#: stop part-way and leaves the tree running.
SERVER_CLOSE_S = 8.0
#: The bound on closing the executor's own client after its namespaces.
CLIENT_CLOSE_S = 5.0
#: The bound on a whole executor close: its namespaces close together, then its client.
#: A caller that waits on the close from outside waits this long, never less: stopping
#: the executor's loop before then kills the shielded stops still running on it.
EXECUTOR_CLOSE_S = SERVER_CLOSE_S + CLIENT_CLOSE_S + 1.0


async def disconnect_owned_transport(transport: Any) -> None:
    """End a transport owned by this runtime, including its stdio process."""
    disconnect = getattr(transport, "disconnect", None)
    if callable(disconnect):
        await cast(Callable[[], Awaitable[None]], disconnect)()


async def close_mcp_context(context: Any, *, owns_transport: bool = False) -> None:
    """Exit a client and release its owned transport even if client exit fails."""
    try:
        await context.__aexit__(None, None, None)
    finally:
        if owns_transport:
            await disconnect_owned_transport(getattr(context, "transport", None))


def log_close_failure(what: str, exc: BaseException) -> None:
    """Report a failed bounded close without hiding possible surviving processes."""
    reason = "mcp_close_timeout" if isinstance(exc, TimeoutError) else "mcp_close_failed"
    logger.warning("MCP %s close failed reason=%s error=%r", what, reason, exc)
