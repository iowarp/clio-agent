"""The HTTP client CLIO gives a remote MCP server's transport.

The MCP library's own client, trusting the certificates CLIO trusts
(:mod:`clio_agent.runtime.certificates`).
"""

from __future__ import annotations

from typing import Any

import httpx2
from mcp.shared._httpx_utils import MCP_DEFAULT_SSE_READ_TIMEOUT, MCP_DEFAULT_TIMEOUT

from clio_agent.runtime.certificates import tls_context


def mcp_http_client(
    headers: dict[str, str] | None = None,
    timeout: httpx2.Timeout | None = None,
    auth: httpx2.Auth | None = None,
    **_asked: Any,
) -> httpx2.AsyncClient:
    """A client as ``create_mcp_http_client`` makes it, plus the certificates.

    FastMCP asks a custom factory for ``follow_redirects=True``, which its default client
    does not have: the transport itself follows redirects inside the server's origin.
    """
    return httpx2.AsyncClient(
        headers=headers,
        timeout=timeout or httpx2.Timeout(MCP_DEFAULT_TIMEOUT, read=MCP_DEFAULT_SSE_READ_TIMEOUT),
        auth=auth,
        verify=tls_context(),
    )


__all__ = ["mcp_http_client"]
