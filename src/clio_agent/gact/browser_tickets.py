"""One-use browser tickets that let a page load sign in to this server on loopback.

A browser on CLIO's own computer reaches the server over loopback, and the server admits
its own user there without a bearer (:mod:`clio_agent.gact.peer_user`). Some browsers
connect from a socket the server cannot attribute to that user: a Windows browser
reaching a server in WSL through mirrored networking holds a Windows socket that no Linux
account owns. A page load cannot carry a bearer either, so ``clio web`` (and
``clio-agent web``) asks the server for a ticket instead:

1. ``POST /v1/browser-tickets`` mints a ticket. Only a caller that could reach the API
   anyway may do so: this server's own user on loopback, or a valid bearer.
2. The command opens ``http://127.0.0.1:PORT/?clio_ticket=...``. The server consumes the
   ticket (one use, :data:`TICKET_LIFETIME_SECONDS`), sets an HttpOnly, SameSite=Strict
   cookie that carries a secret made when this server started, and redirects to the same
   URL without the ticket.
3. Afterwards the cookie admits that browser's requests, SSE streams and WebSockets on
   loopback. It ends when the server restarts; ``clio web`` then signs in again.

Two risks remain by design. Browsers send a 127.0.0.1 cookie to every port on that
host, so a page served on another local port that the user visits receives this cookie
too; the origin checks on state-changing requests still stop such a page from using it
for a write. And the ticket URL is briefly visible in the command line of the process
that opens the browser; a ticket works once and only for 60 s, which bounds that.
"""

from __future__ import annotations

import hmac
import secrets
import threading
import time
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode

from fastapi import Request
from starlette.datastructures import Headers, QueryParams
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from starlette.types import Scope

if TYPE_CHECKING:
    from fastapi import FastAPI

TICKET_PARAM = "clio_ticket"
TICKET_ROUTE = "/v1/browser-tickets"
TICKET_LIFETIME_SECONDS = 60.0
_COOKIE_PREFIX = "clio_browser"
_MAX_PENDING = 32
_SIGNED_OUT_RELOAD_SECONDS = 10
_SIGNED_OUT_PAGE = f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta http-equiv="refresh" content="{_SIGNED_OUT_RELOAD_SECONDS}">
<title>Signed out of CLIO</title>
<style>
:root {{ color-scheme: dark light; font-family: system-ui, sans-serif; }}
body {{ margin: 0; min-height: 100vh; display: grid; place-items: center; text-align: center;
  padding: 1.5rem; box-sizing: border-box; }}
h1 {{ font-size: 1rem; margin: 0 0 .5rem; }}
p {{ margin: .25rem 0; opacity: .75; font-size: .9rem; }}
code {{ opacity: 1; }}
</style></head>
<body><main><h1>Signed out of CLIO</h1>
<p>Run <code>clio web</code> again to open it in this browser.</p>
<p><small>This page comes back by itself once you do.</small></p></main></body></html>
"""


def _cookie_name(scope: Scope) -> str:
    # Cookies are shared across ports on one host, so each server keeps its own name.
    server = scope.get("server")
    port = server[1] if isinstance(server, (tuple, list)) and len(server) > 1 else None
    return f"{_COOKIE_PREFIX}_{port}" if port else _COOKIE_PREFIX


class BrowserTickets:
    """Mint and redeem one-use tickets, and recognize the cookie they set."""

    def __init__(self, *, lifetime_seconds: float = TICKET_LIFETIME_SECONDS) -> None:
        self._lifetime = lifetime_seconds
        self._secret = secrets.token_urlsafe(32)
        self._tickets: dict[str, float] = {}
        self._lock = threading.Lock()

    def mint(self) -> str:
        """A new ticket, valid once within the lifetime."""
        now = time.monotonic()
        ticket = secrets.token_urlsafe(32)
        with self._lock:
            self._tickets = {t: exp for t, exp in self._tickets.items() if exp > now}
            while len(self._tickets) >= _MAX_PENDING:
                self._tickets.pop(next(iter(self._tickets)))
            self._tickets[ticket] = now + self._lifetime
        return ticket

    def redeem(self, ticket: str) -> bool:
        """Consume ``ticket``; ``True`` only the first time and before it expires."""
        with self._lock:
            expires = self._tickets.pop(ticket, None)
        return expires is not None and expires > time.monotonic()

    def admits_cookie(self, scope: Scope) -> bool:
        """Whether the request carries this server's browser cookie."""
        name = _cookie_name(scope)
        for part in Headers(scope=scope).get("cookie", "").split(";"):
            key, sep, value = part.strip().partition("=")
            if sep and key == name and hmac.compare_digest(value, self._secret):
                return True
        return False

    def redemption(self, scope: Scope, *, same_user: bool) -> Response | None:
        """The response to a page load that carries a ticket, or ``None`` without one.

        A valid ticket sets the cookie and redirects to the URL without the ticket. A used
        or expired one is refused, except for this server's own user, who needs no ticket
        and is only sent on to the clean URL.
        """
        if scope.get("type") != "http" or scope.get("method") not in ("GET", "HEAD"):
            return None
        params = QueryParams(scope.get("query_string", b""))
        ticket = params.get(TICKET_PARAM)
        if ticket is None:
            return None
        rest = urlencode([(k, v) for k, v in params.multi_items() if k != TICKET_PARAM])
        clean = str(scope.get("path") or "/") + (f"?{rest}" if rest else "")
        if self.redeem(ticket):
            response = RedirectResponse(clean, status_code=303)
            response.set_cookie(
                _cookie_name(scope), self._secret, path="/", httponly=True, samesite="strict"
            )
            return response
        if same_user:
            return RedirectResponse(clean, status_code=303)
        from clio_agent.gact.auth import _authentication_refusal  # noqa: PLC0415

        return _authentication_refusal(
            "This sign-in link has expired or was already used. Run 'clio web' again to "
            "open CLIO in this browser."
        )


def signed_out_page(scope: Scope) -> Response | None:
    """The refusal a browser opening a page gets: how to sign in again, not the API's JSON.

    A server restart ends the cookie a ticket set, so reloading the tab lands here. The
    page reloads itself every few seconds, and a fresh ``clio web`` in this browser
    brings the app back. API calls and assets still get the typed JSON refusal.
    """
    if scope.get("method") != "GET" or str(scope.get("path") or "").startswith("/v1/"):
        return None
    headers = Headers(scope=scope)
    destination = headers.get("sec-fetch-dest")
    if destination is not None and destination != "document":
        return None
    if destination is None and "text/html" not in headers.get("accept", ""):
        return None
    return HTMLResponse(
        _SIGNED_OUT_PAGE,
        status_code=401,
        headers={"Cache-Control": "no-store", "WWW-Authenticate": "Bearer"},
    )


def register_browser_ticket_route(app: FastAPI) -> None:
    """``POST /v1/browser-tickets``: mint a ticket for this server's user or a bearer holder."""
    from clio_agent.gact.auth import caller_may_mint_browser_ticket  # noqa: PLC0415

    @app.post(TICKET_ROUTE, response_model=None)
    async def mint_browser_ticket(request: Request) -> Any:
        if not caller_may_mint_browser_ticket(request.scope, app.state):
            from clio_agent.gact.auth import _authentication_refusal  # noqa: PLC0415

            return _authentication_refusal(
                "Only this server's own user, or a caller with its bearer token, may open "
                "it in a browser."
            )
        ticket = app.state.browser_tickets.mint()
        return JSONResponse(
            {
                "path": f"/?{TICKET_PARAM}={ticket}",
                "expires_in": int(TICKET_LIFETIME_SECONDS),
            },
            headers={"Cache-Control": "no-store"},
        )
