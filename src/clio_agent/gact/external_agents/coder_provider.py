"""Host-selected route and request-scoped sign-in for the installed coding engine."""

from __future__ import annotations

from typing import Any
from urllib.parse import urlsplit

from clio_agent.gact.external_agents.types import ExternalAgentDeclaration, ExternalAgentError
from clio_agent.providers.http_wire import WireRouteError, wire_route
from clio_agent.providers.wire_endpoints import (
    advertised_endpoint_for_protocol,
    normalize_provider_and_model,
)
from clio_agent.vault import SecretVaultLockedError


def first_party(decl: ExternalAgentDeclaration) -> bool:
    """A plugin cannot opt in to account access by naming a provider or a capability."""
    if decl.launcher_module != "clio_coder.launcher":
        return False
    from clio.external import is_clio_coder  # noqa: PLC0415

    return (
        decl.trusted
        and (decl.marketplace, decl.plugin_id, decl.protocol) == ("clio", "coding", "acp")
        and not decl.env
        and not decl.model_proxy
        and is_clio_coder(
            id=decl.id,
            profile=decl.profile,
            command=decl.command,
            args=decl.args,
            launcher={"module": decl.launcher_module, "attr": decl.launcher_attr},
            workspace_mode=decl.workspace_mode,
        )
    )


def resolve(
    app: Any, session_id: str, provider_id: str, model_id: str
) -> tuple[dict[str, Any], dict[str, str]]:
    """Read fresh credentials. Only the nonsecret first result goes into a launch plan."""
    from clio_agent.gact import context  # noqa: PLC0415
    from clio_agent.gact.providers.config import _effective_lm_config  # noqa: PLC0415

    bound = _effective_lm_config(app)
    default = str(bound.get("server_id") or bound.get("provider_id") or bound.get("provider") or "")
    provider, model = normalize_provider_and_model(provider_id or default, model_id)
    if provider == default:
        model = model or str(bound.get("model") or "").removeprefix(f"{provider}/")
    else:
        bound = {}
    if not provider or not model:
        raise ExternalAgentError(
            "Select a provider and model first.", reason="model_not_configured"
        )
    # The ACP reader can outlive the turn that started it. Resolve any script-supplied
    # key under the requesting session's tree, never under the reader's ambient context.
    app_token = context.set_app(app)
    session_token = context.set_session_id(session_id)
    try:
        route = wire_route(
            provider,
            model_id=model,
            api_base=str(bound.get("api_base") or ""),
            provider_options=bound.get("provider_options"),
        )
    except WireRouteError as exc:
        raise ExternalAgentError(str(exc), reason=exc.reason) from exc
    except SecretVaultLockedError as exc:
        raise ExternalAgentError("Unlock CLIO's vault first.", reason="vault_locked") from exc
    finally:
        context.reset(session_token)
        context.reset(app_token)
    base = route.api_base.rstrip("/")
    try:
        url = urlsplit(base)
        _ = url.port
    except ValueError as exc:
        raise ExternalAgentError(
            "Invalid coding API base.", reason="coder_endpoint_unsupported"
        ) from exc
    if (
        not url.hostname
        or url.username is not None
        or url.query
        or url.fragment
        or (
            url.scheme != "https"
            and not (url.scheme == "http" and url.hostname in {"127.0.0.1", "::1", "localhost"})
        )
    ):
        raise ExternalAgentError(
            "Coding needs a credential-free HTTPS or loopback API base.",
            reason="coder_endpoint_unsupported",
        )
    endpoint = advertised_endpoint_for_protocol(
        route.model_metadata.get("supported_endpoints"), route.protocol
    )
    if not base.endswith("/v1") and (
        endpoint.startswith("/v1/") or (not endpoint and route.protocol == "anthropic-messages")
    ):
        base += "/v1"
    headers = {name.lower(): value for name, value in route.headers.items()}
    authorization = headers.pop("authorization", "")
    wire_model = route.direct_model_id(model)
    if not wire_model or ((headers or authorization) and not authorization.startswith("Bearer ")):
        raise ExternalAgentError(
            f"The installed coding engine cannot reproduce {provider}'s request body or authentication.",
            reason="coder_provider_unsupported",
        )
    # The native HTTP client owns these two transport headers (SSE and fx/<version>).
    headers.pop("accept", None)
    headers.pop("user-agent", None)
    return {
        "provider_id": provider,
        "model_id": model,
        "wire_model": wire_model,
        "base_url": base,
        "protocol": route.protocol,
        "authenticated": bool(authorization),
        "billing": route.billing,
        "limits": dict(route.model_metadata),
    }, {"authorization": authorization, **headers}
