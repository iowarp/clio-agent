"""Redact credentials from browser URLs before they enter the transcript."""

from __future__ import annotations

import re

__all__ = ["REDACTED", "redact_url"]

REDACTED = "[redacted]"

_URL_USERINFO = re.compile(r"(?i)\b([a-z][a-z0-9+.-]*://)([^/\s@:\"'<>]+(?::[^/\s@\"'<>]*)?)@")
_URL_PARAM = re.compile(
    r"(?i)([?&#;](?:code|state|access[_-]?token|refresh[_-]?token|id[_-]?token|"
    r"auth[_-]?token|bearer[_-]?token|session[_-]?token|token|api[_-]?key|apikey|key|"
    r"sig|signature|client[_-]?secret|password|passwd|secret|credential|credentials)=)"
    r"([^&#\s\"'<>]+)"
)


def redact_url(url: str) -> str:
    """Return ``url`` with userinfo and secret query or fragment parameters replaced."""
    if not url:
        return ""
    cleaned = _URL_USERINFO.sub(rf"\1{REDACTED}@", url)
    return _URL_PARAM.sub(rf"\1{REDACTED}", cleaned)
