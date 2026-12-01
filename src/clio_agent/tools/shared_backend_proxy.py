"""A gateway proxy whose shared backend ends with its last connected client.

Every in-memory client of a FastMCP server enters ``_lifespan_manager``. FastMCP
reference-counts those entries, but the user lifespan belongs to the first entrant
and closes when that entrant exits, even while later entrants are connected. A
lifespan that ends the proxy's shared stdio backend would then cut every call still
in flight through another client ("Connection closed"). This proxy counts its own
connected clients and ends the backend when the last one leaves.
"""

import threading
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

import anyio
from fastmcp.server.providers.proxy import FastMCPProxy

from clio_agent.tools.mcp_client_lifecycle import disconnect_owned_transport


class SharedBackendProxy(FastMCPProxy):
    """Proxy one kept-alive backend transport for any number of concurrent clients."""

    def __init__(self, *, backend: Any, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self._clio_backend = backend
        self._clio_clients = 0
        self._clio_clients_lock = threading.Lock()

    @asynccontextmanager
    async def _lifespan_manager(self) -> AsyncIterator[None]:
        with self._clio_clients_lock:
            self._clio_clients += 1
        try:
            async with super()._lifespan_manager():
                yield
        finally:
            with self._clio_clients_lock:
                self._clio_clients -= 1
                last = self._clio_clients == 0
            if last:
                with anyio.CancelScope(shield=True):
                    await disconnect_owned_transport(self._clio_backend)
