"""``client.request(method, path, ...)``: any route of the server, for what has no method.

The namespaces cover what scripts use often. Everything else the server does is here,
with the client's sign-in, retries and typed errors.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

import httpx

from clio_agent.client.api._base import plain

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient


def request(
    client: ClioClient,
    method: str,
    path: str,
    *,
    json: Any | None = None,
    params: Mapping[str, Any] | None = None,
    content: bytes | None = None,
    headers: Mapping[str, str] | None = None,
    timeout: float | None = None,
) -> httpx.Response:
    """Send one request and return the server's response.

    Args:
        client: The client to send it with.
        method: ``"GET"``, ``"POST"``, ...
        path: The route on this server, such as ``"/v1/metrics"``.
        json: The body. A :class:`~clio_agent.client.secret.Secret` in it is sent as its
            value.
        params: Query parameters.
        content: A body of raw bytes, instead of ``json``.
        headers: Headers beside the client's own.
        timeout: Seconds, instead of the client's own limit.

    Raises:
        ValueError: ``path`` is not a path on this server: the client's token is sent with
            every request, so it never leaves for another address.
        ClioAPIError: The server refused; the subclass and ``.error`` say why.
        ClioConnectionError: The server could not be reached.
    """

    if not path.startswith("/") or path.startswith("//"):
        raise ValueError(
            f"request() takes a path on this client's server, such as '/v1/metrics', not {path!r}"
        )
    return client._request(
        method.upper(),
        path,
        json=plain(json) if json is not None else None,
        params=dict(params) if params else None,
        content=content,
        headers=dict(headers) if headers else None,
        timeout=timeout,
    )


__all__ = ["request"]
