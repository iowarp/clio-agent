"""Trusted browser-origin resolution for the GACT HTTP service."""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import Any, cast

from clio_agent import conf

_DEFAULT_ORIGINS = [
    "http://localhost:3000",
    "http://127.0.0.1:3000",
    "http://localhost:4173",
    "http://127.0.0.1:4173",
    "http://localhost:5173",
    "http://127.0.0.1:5173",
    "http://localhost:5174",
    "http://127.0.0.1:5174",
]

DESKTOP_WEBVIEW_ORIGINS = frozenset(
    {"tauri://localhost", "http://tauri.localhost", "https://tauri.localhost"}
)
"""The Desktop WebView's own origins (macOS/Linux, Windows, Windows HTTPS scheme).

They are allowed whatever origins are configured: the Desktop app's own requests to a
local server (Settings, Peers) must pass the browser's preflight.
"""

LOOPBACK_ORIGIN_REGEX = r"^http://(localhost|127\.0\.0\.1|\[::1\])(:\d+)?$"
"""Regex matching any local loopback HTTP origin (used when no explicit CORS list is configured)."""

_LOOPBACK_ORIGIN_RE = re.compile(LOOPBACK_ORIGIN_REGEX)


def _explicit_cors_origins() -> list[str] | None:
    """Return explicitly configured CORS origins, or ``None`` when using defaults."""

    try:
        raw_value: Any = conf.resolve(
            "gact.cors.origins",
            env="CLIO_GACT_CORS_ORIGINS",
            default=None,
        )
    except (TypeError, ValueError):
        return None
    if raw_value in (None, "", []):
        return None
    try:
        origins = cast(Callable[[Any], list[str]], conf.as_csv)(raw_value)
    except (TypeError, ValueError):
        return None
    if origins == ["*"]:
        return origins
    cleaned = [origin for origin in origins if origin]
    return cleaned or None


def gact_cors_origins() -> list[str]:
    """Return configured browser origins or the local defaults, with the Desktop app's own."""

    explicit = _explicit_cors_origins()
    if explicit == ["*"]:
        return explicit
    origins = list(_DEFAULT_ORIGINS) if explicit is None else explicit
    return [*origins, *sorted(DESKTOP_WEBVIEW_ORIGINS.difference(origins))]


def gact_cors_policy() -> tuple[list[str], str | None]:
    """Return ``(allow_origins, allow_origin_regex)`` for ``CORSMiddleware``.

    When ``gact.cors.origins`` / ``CLIO_GACT_CORS_ORIGINS`` is explicitly
    configured, only those origins and the Desktop app's own are allowed. Otherwise any local loopback
    HTTP origin (any port on ``localhost``, ``127.0.0.1``, or ``[::1]``) is
    allowed so local dev servers on isolated ports work without guessing,
    while foreign sites remain blocked.
    """

    regex = LOOPBACK_ORIGIN_REGEX if _explicit_cors_origins() is None else None
    return gact_cors_origins(), regex


def is_allowed_cors_origin(origin: str) -> bool:
    """Whether ``origin`` is allowed by the active CORS policy."""

    origins, regex = gact_cors_policy()
    if origins == ["*"] or origin in origins:
        return True
    return regex is not None and _LOOPBACK_ORIGIN_RE.match(origin) is not None


def describe_cors_policy() -> str:
    """Human-readable one-line summary of the active CORS policy for startup logs."""

    explicit = _explicit_cors_origins()
    if explicit is not None:
        return f"explicit ({', '.join(explicit)})"
    return (
        "default loopback (http://localhost:<port>, http://127.0.0.1:<port>, "
        "http://[::1]:<port>; pass --cors-origin or set CLIO_GACT_CORS_ORIGINS "
        "to restrict or allow remote origins)"
    )


LOOPBACK_HOST_NAMES = frozenset({"localhost", "127.0.0.1", "[::1]"})
"""Host names a token-less request may address; see :func:`gact_allowed_hosts`."""


def gact_allowed_hosts() -> frozenset[str]:
    """Return the host names a request without a bearer token may address.

    Always the loopback names, plus ``gact.allowed_hosts`` (comma-separated
    host names, no ports) for a LAN or container deployment that is reached by
    another name. ``*`` allows any host (DNS rebinding is then the operator's
    risk). Returned names are lowercase.
    """

    try:
        raw_value: Any = conf.resolve(
            "gact.allowed_hosts",
            env="CLIO_GACT_ALLOWED_HOSTS",
            default=None,
        )
    except (TypeError, ValueError):
        return LOOPBACK_HOST_NAMES
    if raw_value in (None, "", []):
        return LOOPBACK_HOST_NAMES
    try:
        hosts = cast(Callable[[Any], list[str]], conf.as_csv)(raw_value)
    except (TypeError, ValueError):
        return LOOPBACK_HOST_NAMES
    return LOOPBACK_HOST_NAMES | {host.strip().lower() for host in hosts if host.strip()}
