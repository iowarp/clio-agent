"""Import for effect: what a script here asks a CLIO on this computer carries its access key.

CLIO answers every caller only with its key. ``CLIO_GACT_BEARER_TOKEN`` names it, else it is read
from the record the server on that port publishes for this account. It is added to requests for
``/v1`` on loopback, made with ``urllib``, ``requests`` or
``httpx``, that carry no ``Authorization`` yet.

A script that starts CLIO with a runtime folder of its own says so first (:func:`runs_with`): the
record is in that folder.
"""

from __future__ import annotations

import os
import sys
import urllib.request
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

if (source := Path(__file__).resolve().parents[1] / "src").is_dir():
    sys.path.append(str(source))


def runs_with(env: Mapping[str, str]) -> None:
    """Look for keys where a server started with ``env`` keeps its record."""

    os.environ["CLIO_RUNTIME_STATE_DIR"] = env["CLIO_RUNTIME_STATE_DIR"]


def require(port: int, health: Any) -> None:
    """Raise when ``health`` is what CLIO answers to a caller without its key.

    A server writes its record before it answers, so waiting longer does not help.
    """

    if health == {"status": "answering"}:
        from clio_agent.gact.server_credentials import credential_record_paths  # noqa: PLC0415

        looked = ", ".join(str(path) for path in credential_record_paths(port))
        raise RuntimeError(
            f"CLIO answers on port {port}, but not with its state: no access key of it in {looked}"
        )


def header(url: str) -> dict[str, str]:
    """``Authorization`` for ``url``, or nothing when it is no CLIO of this computer."""

    parts = urlsplit(url)
    if parts.hostname not in ("127.0.0.1", "localhost") or not parts.path.startswith("/v1"):
        return {}
    from clio_agent.local_api import recorded_token  # noqa: PLC0415

    key = os.environ.get("CLIO_GACT_BEARER_TOKEN") or recorded_token(parts.port or 80)
    return {"Authorization": f"Bearer {key}"} if key else {}


class _Signs(urllib.request.BaseHandler):
    handler_order = 100

    def http_request(self, request: urllib.request.Request) -> urllib.request.Request:
        if not request.has_header("Authorization"):
            for name, value in header(request.full_url).items():
                request.add_unredirected_header(name, value)
        return request


urllib.request.install_opener(urllib.request.build_opener(_Signs))

try:
    import requests
except ImportError:
    pass
else:
    _request = requests.Session.request

    def _signed(self: Any, method: str, url: str, **options: Any) -> Any:
        given = dict(options.pop("headers", None) or {})
        if not {name.lower() for name in (*given, *self.headers)} & {"authorization"}:
            given |= header(url)
        return _request(self, method, url, headers=given, **options)

    requests.Session.request = _signed  # type: ignore[method-assign]

try:
    import httpx
except ImportError:
    pass
else:
    _send = httpx.Client.send

    def _sent(self: Any, request: Any, **options: Any) -> Any:
        if "authorization" not in request.headers:
            request.headers.update(header(str(request.url)))
        return _send(self, request, **options)

    httpx.Client.send = _sent  # type: ignore[method-assign]
