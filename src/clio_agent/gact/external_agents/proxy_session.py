"""Per-session loopback model proxy leases + central auth-invalidation registry."""

from __future__ import annotations

import asyncio
import threading
import weakref
from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.gact.external_agents.model_proxy import ExternalModelProxy
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.providers.copilot import vault_wire as copilot_vault_wire
from clio_agent.providers.http_wire import WireRouteError, wire_route

_PROXIES_LOCK = threading.Lock()
_ACTIVE_PROXIES: weakref.WeakSet[ExternalModelProxy] = weakref.WeakSet()


@dataclass(frozen=True)
class ProxyLease:
    """Short-lived revocable access to CLIO's loopback model proxy."""

    session_id: str
    url: str
    token: str
    provider_id: str
    model_id: str
    protocol: str
    model_metadata: Mapping[str, Any]
    _proxy: ExternalModelProxy

    @property
    def port(self) -> int:
        return self._proxy.port

    def is_valid(self, *, provider_id: str | None = None, model_id: str | None = None) -> bool:
        """Whether this lease's token is still active on the running proxy."""
        return self._proxy.running and self._proxy.has_valid_grant(
            self.session_id,
            self.token,
            provider_id=provider_id,
            model_id=model_id,
        )

    async def revoke(self) -> None:
        self._proxy.revoke_session(self.session_id)


def invalidate_all_proxy_grants() -> None:
    """Revoke every issued proxy token and drop cached Copilot vault wire state.

    Called whenever CLIO's GitHub grant changes, the token vault locks, or the
    token vault resets.
    """
    copilot_vault_wire.invalidate_cache()
    with _PROXIES_LOCK:
        for proxy in list(_ACTIVE_PROXIES):
            proxy.revoke_all()


async def _ensure_app_proxy(app: Any) -> ExternalModelProxy:
    proxy: ExternalModelProxy | None = getattr(app.state, "external_model_proxy", None)
    if proxy is None:
        proxy = ExternalModelProxy()
        app.state.external_model_proxy = proxy
        with _PROXIES_LOCK:
            _ACTIVE_PROXIES.add(proxy)
    await proxy.start()
    return proxy


def normalize_provider_and_model(provider_id: str, model_id: str) -> tuple[str, str]:
    prov = provider_id.strip()
    mod = model_id.strip()
    if "/" in mod and not prov:
        prov, mod = mod.split("/", 1)
    elif prov and mod.startswith(f"{prov}/"):
        mod = mod.removeprefix(f"{prov}/")
    return prov, mod


async def ensure_proxy_lease(
    app: Any,
    *,
    session_id: str,
    provider_id: str,
    model_id: str,
    existing_lease: ProxyLease | None = None,
) -> tuple[ProxyLease, bool]:
    """Start the app's loopback model proxy and return ``(lease, rotated)``.

    Reuses ``existing_lease`` without issuing a new token whenever its grant is
    still valid on the running proxy for the same ``(provider_id, model_id)``.
    Raises :class:`ExternalAgentError` when no provider/model is selected.
    """
    prov, mod = normalize_provider_and_model(provider_id, model_id)
    if not prov or not mod:
        raise ExternalAgentError(
            "No model is configured for this session; select a provider and model first.",
            reason="model_not_configured",
            provider_id=prov,
            model_id=mod,
        )
    if existing_lease is not None and existing_lease.is_valid(provider_id=prov, model_id=mod):
        return existing_lease, False
    try:
        route = await asyncio.to_thread(wire_route, prov, model_id=mod)
    except WireRouteError as exc:
        raise ExternalAgentError(
            str(exc),
            reason=exc.reason,
            provider_id=prov,
            model_id=mod,
        ) from exc
    proxy = await _ensure_app_proxy(app)
    token = proxy.issue_token(
        session_id,
        provider_id=prov,
        model_id=mod,
        wire_protocol=route.protocol,
    )
    return (
        ProxyLease(
            session_id=session_id,
            url=proxy.base_url,
            token=token,
            provider_id=prov,
            model_id=mod,
            protocol=route.protocol,
            model_metadata=dict(route.model_metadata),
            _proxy=proxy,
        ),
        True,
    )
