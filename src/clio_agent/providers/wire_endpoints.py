"""Canonical HTTP wire-protocol and endpoint-alias normalization.

Shared by provider route selection (``vault_wire``, ``http_wire``) and the
loopback model proxy (``model_proxy``) so endpoint aliases like ``/responses``
vs ``/v1/responses``, ``/messages`` vs ``/v1/messages``, and
``/chat/completions`` vs ``/v1/chat/completions`` are normalized once and never
disagree across catalog selection, ``/v1/models`` filtering, and request
forwarding.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

WireProtocol = Literal["openai-chat-completions", "openai-responses", "anthropic-messages"]

PROTOCOL_ENDPOINT_ALIASES: dict[WireProtocol, tuple[str, ...]] = {
    "openai-chat-completions": ("/chat/completions", "/v1/chat/completions"),
    "openai-responses": ("/responses", "/v1/responses"),
    "anthropic-messages": ("/v1/messages", "/messages"),
}

_ALIAS_TO_PROTOCOL: dict[str, WireProtocol] = {
    alias: protocol for protocol, aliases in PROTOCOL_ENDPOINT_ALIASES.items() for alias in aliases
}


def normalize_provider_and_model(provider_id: str, model_id: str) -> tuple[str, str]:
    """Remove only the selected provider's prefix, not an upstream model namespace."""
    prov, mod = provider_id.strip(), model_id.strip()
    if "/" in mod and not prov:
        prov, mod = mod.split("/", 1)
    elif prov:
        mod = mod.removeprefix(f"{prov}/")
    return prov, mod


def canonicalize_endpoint(endpoint: str) -> str:
    """Normalize whitespace, leading/trailing slashes, and case on an endpoint path."""
    cleaned = endpoint.strip()
    if not cleaned:
        return ""
    if not cleaned.startswith("/"):
        cleaned = f"/{cleaned}"
    return cleaned.rstrip("/").lower()


def endpoint_to_protocol(endpoint: str) -> WireProtocol | None:
    """Map an advertised endpoint path (or alias) to its canonical ``WireProtocol``."""
    return _ALIAS_TO_PROTOCOL.get(canonicalize_endpoint(endpoint))


def supported_protocols_from_endpoints(raw_endpoints: Any) -> tuple[frozenset[WireProtocol], bool]:
    """Return ``(protocols, has_explicit_endpoints)`` for a model row's ``supported_endpoints``.

    ``has_explicit_endpoints`` is ``True`` whenever ``raw_endpoints`` contains at
    least one non-empty endpoint string — even when none of them match a known
    ``WireProtocol``. Callers must never fall back to chat completions when
    explicit endpoints exclude chat.
    """
    if not isinstance(raw_endpoints, Sequence) or isinstance(raw_endpoints, (str, bytes)):
        return frozenset(), False
    cleaned = [
        canonicalize_endpoint(item)
        for item in raw_endpoints
        if isinstance(item, str) and item.strip()
    ]
    if not cleaned:
        return frozenset(), False
    protocols: set[WireProtocol] = set()
    for ep in cleaned:
        proto = _ALIAS_TO_PROTOCOL.get(ep)
        if proto is not None:
            protocols.add(proto)
    return frozenset(protocols), True


def advertised_endpoint_for_protocol(raw_endpoints: Any, protocol: WireProtocol) -> str:
    """Return the provider's advertised endpoint matching ``protocol``, or ``""``."""
    if not isinstance(raw_endpoints, Sequence) or isinstance(raw_endpoints, (str, bytes)):
        return ""
    by_canon: dict[str, str] = {}
    for item in raw_endpoints:
        if isinstance(item, str) and item.strip():
            canon = canonicalize_endpoint(item)
            if canon and canon not in by_canon:
                raw_path = item.strip()
                by_canon[canon] = raw_path if raw_path.startswith("/") else f"/{raw_path}"
    for alias in PROTOCOL_ENDPOINT_ALIASES.get(protocol, ()):
        if alias in by_canon:
            return by_canon[alias]
    return ""
