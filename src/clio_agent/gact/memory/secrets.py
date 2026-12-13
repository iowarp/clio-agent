"""Structural credential checks for plain-text memory writes.

Memory documents live on disk as readable Markdown and are injected into prompts.
Unambiguous secrets (private keys, API keys, access tokens, credentialed URLs)
belong in connectors or environment variables, never in memory. Checks match only
structured token formats, never prose words like "token" or "password".
"""

from __future__ import annotations

import re

_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("private_key", re.compile(r"-----BEGIN (?:[A-Z0-9]+ )?PRIVATE KEY-----")),
    (
        "github_token",
        re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9_]{30,}|github_pat_[A-Za-z0-9_]{22,})\b"),
    ),
    ("aws_access_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bsk-(?:proj-|ant-|live-|test-)?[A-Za-z0-9_-]{20,}\b")),
    ("slack_token", re.compile(r"\bxox[baprs]-[0-9A-Za-z-]{20,}\b")),
    ("google_api_key", re.compile(r"\bAIza[0-9A-Za-z_-]{35}\b")),
    ("hf_token", re.compile(r"\bhf_[A-Za-z0-9]{30,}\b")),
    (
        "credentialed_url",
        re.compile(r"\b[a-z][a-z0-9+.-]*://[^/\s:@<]+:[^/\s@<]{4,}@"),
    ),
)


def secret_kind(text: str) -> str | None:
    """Return the matched credential kind in ``text``, or ``None``."""
    for kind, pattern in _PATTERNS:
        if pattern.search(text):
            return kind
    return None


__all__ = ["secret_kind"]
