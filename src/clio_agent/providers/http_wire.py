"""Resolve catalog providers to raw HTTP model endpoints using CLIO's own credentials.

GitHub Copilot routes through :mod:`clio_agent.providers.copilot.vault_wire`
(CLIO's token vault, never Copilot CLI host login files). Every other preset
uses :class:`~clio_agent.config.LMProviderConfig` and CLIO's credential store.
"""

from __future__ import annotations

import os
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote, urlsplit

from clio_schemas.vault import Bearer

from clio_agent.providers import credentials as _credentials
from clio_agent.providers import host_credentials
from clio_agent.providers.catalog import as_cloud_api_key_env, get_provider
from clio_agent.providers.codex import constants as codex
from clio_agent.providers.copilot import vault_wire as copilot_vault_wire
from clio_agent.providers.custom_transports import CLAUDE_CODE_PROVIDER, COPILOT_PROVIDER
from clio_agent.providers.wire_endpoints import WireProtocol
from clio_agent.vault import get_vault

BodyAdapter = Callable[[dict[str, Any]], dict[str, Any]]

_CODEX_DEFAULT_INSTRUCTIONS = "You are a helpful assistant."
_CODEX_TOKEN_CAPS = frozenset({"max_output_tokens", "max_completion_tokens", "max_tokens"})
_ANTHROPIC_VERSION = "2023-06-01"
BEDROCK_BEARER_ENV = "AWS_BEARER_TOKEN_BEDROCK"
_GOOGLE_SCOPE = "https://www.googleapis.com/auth/cloud-platform"
_CLOUD_HOSTS = {
    "vertex_ai": re.compile(r"(?:[a-z0-9-]+-)?aiplatform\.googleapis\.com"),
    "bedrock": re.compile(
        r"(?:vpce-[a-z0-9-]+\.)?bedrock-runtime(?:-fips)?\.[a-z0-9-]+\.(?:vpce\.)?amazonaws\.com(?:\.cn)?"
    ),
}


class WireRouteError(RuntimeError):
    """A provider cannot be reached over HTTP, with a machine-readable ``reason``."""

    def __init__(self, message: str, *, reason: str, provider_id: str) -> None:
        super().__init__(message)
        self.reason = reason
        self.provider_id = provider_id


@dataclass(frozen=True)
class WireRoute:
    """One request's upstream: base URL, protocol, auth headers, and body adapter."""

    api_base: str
    protocol: WireProtocol
    headers: Mapping[str, str] = field(default_factory=dict)
    adapt_body: BodyAdapter | None = None
    billing: str = "metered"
    model_metadata: Mapping[str, Any] = field(default_factory=dict)

    def direct_model_id(self, model_id: str) -> str | None:
        """Return the wire model when a client can adapt only the model field."""
        if self.adapt_body is None:
            return model_id
        if self.adapt_body is _vertex_body:
            return _vertex_body({"model": model_id})["model"]
        return None


def _codex_body(payload: dict[str, Any]) -> dict[str, Any]:
    shaped = {k: v for k, v in payload.items() if k not in _CODEX_TOKEN_CAPS}
    shaped.setdefault("instructions", _CODEX_DEFAULT_INSTRUCTIONS)
    shaped["store"] = False
    shaped["stream"] = True
    return shaped


def _vertex_body(payload: dict[str, Any]) -> dict[str, Any]:
    model = str(payload.get("model") or "")
    return {**payload, "model": f"google/{model}"} if model and "/" not in model else payload


def _refuse(provider_id: str, reason: str, message: str) -> WireRouteError:
    return WireRouteError(message, reason=reason, provider_id=provider_id)


def wire_protocol(provider_id: str) -> WireProtocol:
    """Default wire protocol for ``provider_id`` (Copilot's varies by model)."""
    if provider_id == codex.PROVIDER_ID:
        return "openai-responses"
    if provider_id == CLAUDE_CODE_PROVIDER:
        raise _refuse(
            provider_id,
            "provider_has_no_http_wire",
            f"provider {provider_id!r} is an agent SDK without an HTTP model API",
        )
    preset = get_provider(provider_id)
    kind = preset.provider_kind if preset is not None else ""
    return "anthropic-messages" if kind == "anthropic" else "openai-chat-completions"


def _provider_config(
    provider_id: str, model_id: str, api_base: str, options: Mapping[str, str]
) -> Any:
    from clio_agent.config import LMProviderConfig, UnknownLMProviderError  # noqa: PLC0415

    try:
        return LMProviderConfig(
            provider_id=provider_id,
            model=model_id,
            api_base=api_base,
            provider_options=dict(options),
        )
    except UnknownLMProviderError as exc:
        raise _refuse(provider_id, "unknown_provider", str(exc)) from exc
    except ValueError as exc:
        raise _refuse(provider_id, "provider_options_invalid", str(exc)) from exc


def _google_token(provider_id: str) -> str:
    if not host_credentials.present("google_cloud"):
        raise _refuse(
            provider_id,
            host_credentials.HOST_CREDENTIALS_MISSING,
            host_credentials.missing_reason("google_cloud"),
        )
    import google.auth  # noqa: PLC0415
    import google.auth.exceptions  # noqa: PLC0415
    import google.auth.transport.requests  # noqa: PLC0415

    try:
        creds, _ = google.auth.default(scopes=[_GOOGLE_SCOPE])
        creds.refresh(google.auth.transport.requests.Request())
    except google.auth.exceptions.GoogleAuthError as exc:
        raise _refuse(provider_id, "host_credentials_refresh_failed", str(exc)) from exc
    return str(creds.token or "")


def _cloud_base(provider_id: str, base: str, region: str) -> str:
    if region and not re.fullmatch(r"[a-z0-9-]+", region):
        raise _refuse(provider_id, "provider_options_invalid", "Invalid cloud region")
    preset = get_provider(provider_id)
    if preset is not None and base == preset.api_base and region:
        if provider_id == "vertex_ai" and region != "global":
            base = base.replace("https://", f"https://{region}-", 1)
        elif provider_id == "bedrock":
            service, _, domain = base.split(".", 2)
            base = f"{service}.{region}.{domain}"
    try:
        url = urlsplit(base)
    except ValueError as exc:
        raise _refuse(provider_id, "provider_options_invalid", "Invalid cloud API base") from exc
    if (
        url.scheme != "https"
        or not _CLOUD_HOSTS[provider_id].fullmatch(url.netloc.lower().removesuffix(":443"))
        or url.query
        or url.fragment
    ):
        raise _refuse(
            provider_id,
            "provider_endpoint_untrusted",
            f"{provider_id} requires an HTTPS endpoint on the provider's service",
        )
    return base


def _openai_compatible(
    cfg: Any, provider_id: str
) -> tuple[str, dict[str, str], BodyAdapter | None]:
    preset_id = str(cfg.provider_id)
    options: Mapping[str, str] = cfg.provider_options or {}
    base = str(cfg.api_base or "").rstrip("/")
    if preset_id == "azure_openai":
        if "YOUR-RESOURCE" in base:
            raise _refuse(
                provider_id,
                "provider_endpoint_unconfigured",
                "Azure OpenAI needs your resource endpoint; set it in Settings > Providers",
            )
        root = base if base.endswith("/openai/v1") else f"{base}/openai/v1"
        return root, {"api-key": cfg.api_key} if cfg.api_key else {}, None
    if preset_id == "vertex_ai":
        project, location = options.get("vertex_project", ""), options.get("vertex_location", "")
        root = _cloud_base(preset_id, base, location)
        if not root.endswith("/endpoints/openapi"):
            if not project or not location:
                raise _refuse(
                    provider_id,
                    "provider_options_invalid",
                    "Vertex AI needs a project and location",
                )
            root = (
                f"{root.removesuffix('/v1')}/v1/projects/{quote(project, safe='')}"
                f"/locations/{quote(location, safe='')}/endpoints/openapi"
            )
        token = _google_token(provider_id)
        return root, {"authorization": f"Bearer {token}"}, _vertex_body
    if preset_id == "bedrock":
        bearer = os.environ.get(BEDROCK_BEARER_ENV, "").strip()
        if not bearer:
            raise _refuse(
                provider_id,
                "provider_needs_request_signing",
                f"Bedrock over the model proxy needs a Bedrock API key in {BEDROCK_BEARER_ENV}",
            )
        base = _cloud_base(preset_id, base, options.get("aws_region_name", ""))
        root = base if base.endswith("/openai/v1") else f"{base}/openai/v1"
        return root, {"authorization": f"Bearer {bearer}"}, None
    if preset_id == "gemini" and not base.endswith("/openai"):
        base = f"{base}/openai"
    if cfg.provider == "ollama" and not base.endswith("/v1"):
        base = f"{base}/v1"
    return base, {"authorization": f"Bearer {cfg.api_key}"} if cfg.api_key else {}, None


def list_provider_models(provider_id: str, *, default_model_id: str = "") -> list[dict[str, Any]]:
    """List OpenAI-shaped ``/v1/models`` rows from CLIO's vault/provider catalog."""
    if provider_id == COPILOT_PROVIDER:
        try:
            rows = copilot_vault_wire.list_models()
        except copilot_vault_wire.VaultWireError as exc:
            raise _refuse(provider_id, exc.reason, str(exc)) from exc
        out: list[dict[str, Any]] = []
        for row in rows:
            mid = str(row.get("id") or "").strip()
            if not mid:
                continue
            try:
                proto: str = copilot_vault_wire._choose_protocol(mid, row)
            except copilot_vault_wire.VaultWireError as exc:
                if exc.reason == "model_protocol_unsupported":
                    proto = ""
                else:
                    raise _refuse(provider_id, exc.reason, str(exc)) from exc
            out.append(
                {
                    "id": mid,
                    "object": "model",
                    "owned_by": COPILOT_PROVIDER,
                    "wire_protocol": proto,
                    "supported_endpoints": list(row.get("supported_endpoints") or []),
                }
            )
        return out
    if default_model_id:
        clean = default_model_id.removeprefix(f"{provider_id}/")
        return [
            {
                "id": clean,
                "object": "model",
                "owned_by": provider_id,
                "wire_protocol": wire_protocol(provider_id),
            }
        ]
    return []


def wire_route(
    provider_id: str,
    *,
    model_id: str = "",
    api_base: str = "",
    provider_options: Mapping[str, str] | None = None,
    credential_ref: str = "",
) -> WireRoute:
    """Resolve fresh upstream URL, wire protocol, and headers for one model request."""
    if provider_id == COPILOT_PROVIDER:
        try:
            wire = copilot_vault_wire.model_wire(model_id)
        except copilot_vault_wire.VaultWireError as exc:
            raise _refuse(provider_id, exc.reason, str(exc)) from exc
        return WireRoute(
            wire.api_base,
            wire.protocol,
            wire.headers,
            billing="subscription",
            model_metadata=wire.model_metadata,
        )
    protocol = wire_protocol(provider_id)
    if provider_id == codex.PROVIDER_ID:
        try:
            cred = get_vault().get(codex.PROVIDER_ID)
        except Exception as exc:  # noqa: BLE001
            raise _refuse(
                provider_id,
                "codex_login_required",
                f"Sign in to Codex in Settings > Providers first: {exc}",
            ) from exc
        token = (
            cred.secret.token
            if isinstance(cred.secret, Bearer)
            else str(getattr(cred.secret, "token", "") or "")
        )
        if not token:
            raise _refuse(
                provider_id,
                "codex_login_required",
                "Stored Codex credential has no bearer token; sign in again in Settings > Providers",
            )
        headers = {"Authorization": f"Bearer {token}"}
        return WireRoute(codex.OPENAI_API_BASE, protocol, headers, _codex_body, "subscription")
    cfg = _provider_config(provider_id, model_id, api_base, provider_options or {})
    if credential_ref:
        cfg.api_key = _credentials.resolve(cfg.server_id or cfg.provider_id, credential_ref)
    preset = get_provider(str(cfg.provider_id))
    billing = preset.billing if preset is not None else "metered"
    if not str(cfg.api_base or "").startswith(("http://", "https://")):
        raise _refuse(provider_id, "provider_missing_base", f"{provider_id!r} has no HTTP base")
    if cfg.provider == "argonne" and not cfg.api_key:
        raise _refuse(
            provider_id,
            "argonne_login_required",
            f"no ALCF Globus token for {provider_id!r}; sign in to ALCF in Settings > Providers",
        )
    env_var = as_cloud_api_key_env().get(str(cfg.provider_id))
    if env_var and not cfg.api_key:
        raise _refuse(
            provider_id,
            "credential_missing",
            f"no credential for {provider_id!r}; set {env_var} or save a key in Settings",
        )
    if cfg.provider == "anthropic":
        headers = {"x-api-key": cfg.api_key, "anthropic-version": _ANTHROPIC_VERSION}
        return WireRoute(str(cfg.api_base).rstrip("/"), protocol, headers, billing=billing)
    base, headers, adapter = _openai_compatible(cfg, provider_id)
    return WireRoute(base, protocol, headers, adapter, billing)


__all__ = [
    "BEDROCK_BEARER_ENV",
    "WireProtocol",
    "WireRoute",
    "WireRouteError",
    "list_provider_models",
    "wire_protocol",
    "wire_route",
]
