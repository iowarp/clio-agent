"""HTTP plumbing shared by every search source: the client, typed failures, MCP calls.

Sources are hosted HTTP APIs or hosted MCP servers (streamable HTTP). Failures are
classified from the HTTP status and structured fields only -- never from a
source's prose -- into a :class:`SourceError` whose ``kind`` drives rotation.
"""

from __future__ import annotations

import asyncio
import email.utils
import json
import re
import threading
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any

import httpx

from clio_agent.runtime.certificates import tls_context

#: Identifies CLIO honestly to every source (some require an app name).
USER_AGENT = "clio-agent (+https://github.com/iowarp/clio-agent)"
APP_TITLE = "CLIO"

#: Failure kinds: what a source's answer means for the next search.
RATE_LIMITED = "rate_limited"  # too many requests now; retry after a short wait
ALLOWANCE_USED = "allowance_used"  # free allowance used up until it resets
KEY_REJECTED = "key_rejected"  # the person's key was refused
FAILED = "failed"  # network, server error or an answer CLIO cannot read
REFUSED = "refused"  # the source refused this one request as invalid; it is not down
NOT_ALLOWED = "not_allowed"  # the calling run may not reach the source's host

#: Statuses that refuse one request, not the source: the next source may take it.
REQUEST_REFUSED_STATUSES = frozenset({400, 413, 414, 422})

#: Cooldown when a source gives no Retry-After.
DEFAULT_COOLDOWN_S = {
    RATE_LIMITED: 15.0,
    ALLOWANCE_USED: 3600.0,
    KEY_REJECTED: 0.0,
    FAILED: 30.0,
    REFUSED: 0.0,
    NOT_ALLOWED: 0.0,
}
#: A Retry-After longer than this means the allowance is used up, not a burst limit.
ALLOWANCE_THRESHOLD_S = 900.0


@dataclass
class SourceError(Exception):
    """A source could not answer; ``kind`` is one of the failure kinds above."""

    source: str
    kind: str
    detail: str = ""
    retry_after_s: float | None = None

    def __str__(self) -> str:
        return f"{self.source}: {self.kind} {self.detail}".strip()

    def cooldown_s(self) -> float:
        """How long the source should rest before CLIO tries it again."""

        if self.retry_after_s is not None and self.retry_after_s > 0:
            return self.retry_after_s
        return DEFAULT_COOLDOWN_S[self.kind]


class HostNotAllowed(Exception):
    """The conversation that asked may not reach this host; the text says why."""


_SOURCE_LIMIT: ContextVar[asyncio.Timeout | None] = ContextVar("search_source_limit", default=None)


@asynccontextmanager
async def source_timeout(source: str, seconds: float) -> AsyncIterator[None]:
    """Bound one source attempt, including redirects, MCP setup and all response chunks."""

    # HTTPX timeouts alone restart on each read, so a trickling body can run indefinitely.
    limit = asyncio.timeout(seconds)
    try:
        async with limit:
            token = _SOURCE_LIMIT.set(limit)
            try:
                yield
            finally:
                _SOURCE_LIMIT.reset(token)
    except TimeoutError as exc:
        if not limit.expired():
            raise
        raise SourceError(source, FAILED, f"search request timed out after {seconds:g}s") from exc


async def _allowed_host(request: httpx.Request) -> None:
    """Ask the network rules about a request before it is sent, and about each redirect.

    Raises:
        HostNotAllowed: The rules refuse its host to the calling conversation.
    """

    from clio_agent.gact.run_network import current_refusal  # noqa: PLC0415 - search is a leaf

    port = request.url.port or (80 if request.url.scheme == "http" else 443)
    # A person's decision is not provider time. Resume with the remaining budget,
    # not a fresh one, when this request (or redirect) is approved.
    limit = _SOURCE_LIMIT.get()
    deadline = limit.when() if limit is not None else None
    loop = asyncio.get_running_loop()
    paused = loop.time()
    if limit is not None and deadline is not None:
        limit.reschedule(None)
    try:
        refused = await asyncio.to_thread(current_refusal, request.url.host, port)
    finally:
        if limit is not None and deadline is not None:
            limit.reschedule(deadline + (loop.time() - paused))
    if refused:
        raise HostNotAllowed(refused)


def retry_after_seconds(value: str | None) -> float | None:
    """Parse a ``Retry-After`` header (seconds or an HTTP date) into seconds."""

    if not value:
        return None
    text = value.strip()
    try:
        return max(0.0, float(text))
    except ValueError:
        pass
    try:
        when = email.utils.parsedate_to_datetime(text)
    except (TypeError, ValueError):
        return None
    return max(0.0, when.timestamp() - time.time())


def classify(source: str, response: httpx.Response, *, keyed: bool) -> SourceError | None:
    """The typed failure an HTTP answer means, or ``None`` when it succeeded."""

    status = response.status_code
    if 200 <= status < 300:
        return None
    wait = retry_after_seconds(response.headers.get("retry-after"))
    detail = f"HTTP {status}"
    if status == 429:
        kind = ALLOWANCE_USED if wait is not None and wait > ALLOWANCE_THRESHOLD_S else RATE_LIMITED
        return SourceError(source, kind, detail, wait)
    if status == 402:
        return SourceError(source, ALLOWANCE_USED, detail, wait)
    if status in (401, 403) and keyed:
        return SourceError(source, KEY_REJECTED, detail)
    if status in REQUEST_REFUSED_STATUSES:
        return SourceError(source, REFUSED, f"{detail}: {_reason(response)}".rstrip(": "))
    return SourceError(source, FAILED, detail, wait)


def _reason(response: httpx.Response) -> str:
    """The provider's own words for a refusal, short (never its whole body)."""

    try:
        body = response.json()
    except ValueError:
        return " ".join(response.text.split())[:200]
    if isinstance(body, dict):
        for key in ("detail", "message", "error"):
            value = body.get(key)
            if value:
                return " ".join(str(value).split())[:200]
    return " ".join(str(body).split())[:200]


#: One client per event loop: an httpx connection pool belongs to the loop that made it.
_CLIENTS: dict[int, httpx.AsyncClient] = {}
_CLIENT_LOCK = threading.Lock()


def client() -> httpx.AsyncClient:
    """The async HTTP client for the running event loop (one pool for every source)."""

    loop_id = id(asyncio.get_running_loop())
    with _CLIENT_LOCK:
        current = _CLIENTS.get(loop_id)
        if current is None or current.is_closed:
            current = httpx.AsyncClient(
                headers={"User-Agent": USER_AGENT},
                follow_redirects=True,
                timeout=httpx.Timeout(20.0, connect=10.0),
                event_hooks={"request": [_allowed_host]},
                verify=tls_context(),
            )
            _CLIENTS[loop_id] = current
        return current


async def request(
    source: str,
    method: str,
    url: str,
    *,
    keyed: bool = False,
    timeout: float = 20.0,
    **kwargs: Any,
) -> httpx.Response:
    """One HTTP request; any failure becomes a :class:`SourceError`."""

    try:
        response = await client().request(method, url, timeout=timeout, **kwargs)
    except HostNotAllowed as exc:
        raise SourceError(source, NOT_ALLOWED, str(exc)) from exc
    except httpx.HTTPError as exc:
        raise SourceError(source, FAILED, f"{type(exc).__name__}: {exc}"[:300]) from exc
    _learn(source, response)
    failure = classify(source, response, keyed=keyed)
    if failure is not None:
        raise failure
    return response


def _learn(source: str, response: httpx.Response) -> None:
    """Let the request queue read the provider's rate-limit headers."""

    from clio_agent.search.scheduler import SCHEDULER  # noqa: PLC0415 - scheduler imports http

    SCHEDULER.learn(source, response.headers)


_REFUSED_TEXT = re.compile(r"-32602|input validation|\((400|413|414|422)\)", re.IGNORECASE)


def tool_error(source: str, result: dict[str, Any]) -> SourceError:
    """An MCP tool's error answer, with its own words; invalid arguments are a refusal."""

    text = " ".join(mcp_text(result).split())[:240] or "tool reported an error"
    kind = REFUSED if _REFUSED_TEXT.search(text) else FAILED
    return SourceError(source, kind, text)


def json_body(source: str, response: httpx.Response) -> Any:
    """The JSON body, or a typed failure when it is not JSON."""

    try:
        return response.json()
    except ValueError as exc:
        raise SourceError(source, FAILED, "answer is not JSON") from exc


# --------------------------------------------------------------------- MCP calls

_MCP_ACCEPT = "application/json, text/event-stream"
_MCP_PROTOCOL = "2025-06-18"
_SESSIONS: dict[str, str] = {}
_SESSIONS_LOCK = threading.Lock()


def _rpc_payload(source: str, response: httpx.Response) -> dict[str, Any]:
    text = response.text
    if "text/event-stream" in response.headers.get("content-type", ""):
        data = [line[6:] for line in text.splitlines() if line.startswith("data: ")]
        if not data:
            raise SourceError(source, FAILED, "empty event stream")
        text = data[-1]
    try:
        payload = json.loads(text)
    except ValueError as exc:
        raise SourceError(source, FAILED, "MCP answer is not JSON") from exc
    if not isinstance(payload, dict):
        raise SourceError(source, FAILED, "MCP answer is not an object")
    return payload


async def _mcp_post(
    source: str, url: str, body: dict[str, Any], headers: dict[str, str], *, keyed: bool
) -> httpx.Response:
    # Do not cap slower networks at the HTTP default or restart the clock on
    # each MCP handshake, tool call or session refresh.
    limit = _SOURCE_LIMIT.get()
    deadline = limit.when() if limit is not None else None
    remaining = max(0.0, deadline - asyncio.get_running_loop().time()) if deadline else 20.0
    return await request(
        source,
        "POST",
        url,
        keyed=keyed,
        timeout=remaining,
        json=body,
        headers={"accept": _MCP_ACCEPT, "content-type": "application/json", **headers},
    )


async def _mcp_session(source: str, url: str, headers: dict[str, str], *, keyed: bool) -> str:
    with _SESSIONS_LOCK:
        known = _SESSIONS.get(url)
    if known is not None:
        return known
    init = {
        "jsonrpc": "2.0",
        "id": 0,
        "method": "initialize",
        "params": {
            "protocolVersion": _MCP_PROTOCOL,
            "capabilities": {},
            "clientInfo": {"name": "clio-agent", "version": "1"},
        },
    }
    response = await _mcp_post(source, url, init, headers, keyed=keyed)
    session = response.headers.get("mcp-session-id", "")
    extra = {"mcp-session-id": session} if session else {}
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    await _mcp_post(source, url, note, {**headers, **extra}, keyed=keyed)
    with _SESSIONS_LOCK:
        _SESSIONS[url] = session
    return session


async def mcp_tool(
    source: str,
    url: str,
    tool: str,
    arguments: dict[str, Any],
    *,
    headers: dict[str, str] | None = None,
    keyed: bool = False,
) -> dict[str, Any]:
    """Call ``tool`` on a hosted MCP server and return its ``result`` object.

    The session is opened once per server URL and reopened once if the server
    forgot it. A JSON-RPC error or ``isError`` result is a typed failure.
    """

    base = dict(headers or {})
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call"}
    body["params"] = {"name": tool, "arguments": arguments}
    for attempt in (1, 2):
        session = await _mcp_session(source, url, base, keyed=keyed)
        extra = {"mcp-session-id": session} if session else {}
        try:
            response = await _mcp_post(source, url, body, {**base, **extra}, keyed=keyed)
        except SourceError as exc:
            if attempt == 1 and exc.kind == FAILED and exc.detail in ("HTTP 400", "HTTP 404"):
                with _SESSIONS_LOCK:
                    _SESSIONS.pop(url, None)
                continue
            raise
        payload = _rpc_payload(source, response)
        if "error" in payload:
            error = payload["error"] if isinstance(payload["error"], dict) else {}
            code = error.get("code")
            # Hosted free tiers answer a used-up allowance as JSON-RPC -32000
            # (Parallel even with HTTP 200, no Retry-After): rest the source.
            kind = ALLOWANCE_USED if code == -32000 else FAILED
            raise SourceError(source, kind, f"MCP error {code}")
        result = payload.get("result")
        if not isinstance(result, dict):
            raise SourceError(source, FAILED, "MCP result missing")
        if result.get("isError"):
            raise tool_error(source, result)
        return result
    raise SourceError(source, FAILED, "MCP session could not be reopened")


def mcp_text(result: dict[str, Any]) -> str:
    """The concatenated text content of an MCP tool result."""

    content = result.get("content")
    if not isinstance(content, list):
        return ""
    return "\n".join(
        str(row.get("text", ""))
        for row in content
        if isinstance(row, dict) and row.get("type") == "text"
    )


def reset_for_tests() -> None:
    """Forget MCP sessions and the shared client (tests only)."""

    with _SESSIONS_LOCK:
        _SESSIONS.clear()
    with _CLIENT_LOCK:
        _CLIENTS.clear()


__all__ = [
    "ALLOWANCE_USED",
    "APP_TITLE",
    "FAILED",
    "KEY_REJECTED",
    "NOT_ALLOWED",
    "RATE_LIMITED",
    "REFUSED",
    "REQUEST_REFUSED_STATUSES",
    "HostNotAllowed",
    "SourceError",
    "classify",
    "client",
    "json_body",
    "mcp_text",
    "mcp_tool",
    "request",
    "reset_for_tests",
    "retry_after_seconds",
    "source_timeout",
]
