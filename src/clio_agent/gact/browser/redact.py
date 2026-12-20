"""Redact credentials from browser URLs according to boundary scope.

Inside the person's own CLIO session, loopback HTTP(S) URLs (``localhost``,
``*.localhost``, ``127.0.0.0/8``, ``[::1]``) keep their query and fragment app
tokens so local apps open in one click; URL userinfo (``user:pass@``) and
non-loopback capability parameters remain redacted. Portable exports that leave
the live session pass ``include_loopback=True`` (via :func:`redact_export_urls`)
so local app tokens are not written into shared HTML or ZIP bundles.
"""

from __future__ import annotations

import ipaddress
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import urlsplit

__all__ = [
    "REDACTED",
    "is_loopback_url",
    "redact_export_urls",
    "redact_text_urls",
    "redact_url",
]

REDACTED = "[redacted]"

_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s@:\"'<>]+(?::[^/\s@\"'<>]*)?)@")
_URL_PARAM = re.compile(
    r"(?i)([?&#;](?:code|state|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"auth[_-]?token|bearer[_-]?token|session[_-]?token|token|api[_-]?key|apikey|key|"
    r"sig|signature|client[_-]?secret|password|passwd|secret|credential|credentials)=)"
    r"([^&#\s\"'<>]+)"
)
_INLINE_HTTP_URL = re.compile(r"(?i)\bhttps?://[^\s\"'<>)\]]+")
_TRAILING_URL_PUNCT = ".,;:!?"


def is_loopback_url(url: str) -> bool:
    """Return True when ``url`` is an ``http`` or ``https`` loopback address."""
    if not url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    if parts.scheme.lower() not in ("http", "https"):
        return False
    host = (parts.hostname or "").strip().lower()
    if not host:
        return False
    if host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        return ipaddress.ip_address(host.split("%", 1)[0]).is_loopback
    except ValueError:
        return False


def redact_url(url: str, *, include_loopback: bool = False) -> str:
    """Return ``url`` with userinfo and secret query or fragment parameters replaced.

    Loopback query/fragment tokens stay intact unless ``include_loopback`` is True.
    """
    if not url:
        return ""
    cleaned = _URL_USERINFO.sub(rf"\1{REDACTED}@", url)
    if not include_loopback and is_loopback_url(cleaned):
        return cleaned
    return _URL_PARAM.sub(rf"\1{REDACTED}", cleaned)


def redact_text_urls(text: str, *, include_loopback: bool = True) -> str:
    """Redact credentials in every inline HTTP(S) URL inside ``text``."""
    if not text or "://" not in text:
        return text

    def _replace(match: re.Match[str]) -> str:
        raw = match.group(0)
        trimmed = raw.rstrip(_TRAILING_URL_PUNCT)
        suffix = raw[len(trimmed) :]
        return redact_url(trimmed, include_loopback=include_loopback) + suffix

    return _INLINE_HTTP_URL.sub(_replace, text)


def redact_export_urls(value: Any) -> Any:
    """Recursively scrub URL tokens (including loopback tokens) for portable exports."""
    if isinstance(value, str):
        return redact_text_urls(value, include_loopback=True)
    if isinstance(value, Mapping):
        return {k: redact_export_urls(v) for k, v in value.items()}
    if isinstance(value, list):
        return [redact_export_urls(item) for item in value]
    if isinstance(value, tuple):
        return tuple(redact_export_urls(item) for item in value)
    return value
