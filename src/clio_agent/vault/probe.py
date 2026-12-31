"""Non-secret liveness probes verifying a vaulted credential works from the current host."""

from __future__ import annotations

from dataclasses import dataclass

import httpx
from clio_schemas.vault import ApiKey, Bearer, Credential, ProbeStatus

from clio_agent.runtime.certificates import tls_context

__all__ = [
    "SIGN_IN_URLS",
    "ProbeResult",
    "probe_credential",
]


@dataclass(frozen=True)
class ProbeResult:
    """Outcome of probing one credential against its upstream provider."""

    status: ProbeStatus
    http_status: int | None = None
    detail: str = ""


#: Where a saved sign-in is tried, by provider. The first is the usual one.
SIGN_IN_URLS: dict[str, tuple[str, ...]] = {
    "openrouter": ("https://openrouter.ai/api/v1/auth/key",),
    "anthropic": ("https://api.anthropic.com/v1/models",),
    "github": ("https://api.github.com/user",),
    "argonne": ("https://inference-api.alcf.anl.gov/resource_server/sophia/models",),
    # Its login service, its transfers and its compute endpoints.
    "globus": (
        "https://auth.globus.org/v2/oauth2/userinfo",
        "https://transfer.api.globus.org/v0.10/task_list?limit=1",
        "https://compute.api.globus.org/v2/endpoints",
    ),
    "gdrive": ("https://www.googleapis.com/drive/v3/about?fields=user",),
    "dropbox": ("https://api.dropboxapi.com/2/users/get_current_account",),
    "box": ("https://api.box.com/2.0/users/me",),
}


def _bearer_or_key(credential: Credential) -> str | None:
    if isinstance(credential.secret, Bearer):
        return credential.secret.token
    if isinstance(credential.secret, ApiKey):
        return credential.secret.key
    return None


def _probe_target(credential: Credential) -> tuple[str, str, dict[str, str]] | None:
    """Return ``(method, url, headers)`` for probing ``credential``, or ``None`` to skip."""
    provider = credential.provider.strip().lower()
    token = _bearer_or_key(credential)
    if not token:
        return None

    if provider in {"openai", "codex"}:
        base = credential.metadata.get("api_base", "https://api.openai.com/v1").rstrip("/")
        return ("GET", f"{base}/models", {"Authorization": f"Bearer {token}"})

    if provider == "openrouter":
        return (
            "GET",
            SIGN_IN_URLS["openrouter"][0],
            {"Authorization": f"Bearer {token}"},
        )

    if provider == "anthropic":
        return (
            "GET",
            SIGN_IN_URLS["anthropic"][0],
            {
                "x-api-key": token,
                "anthropic-version": "2023-06-01",
            },
        )

    if provider in {"copilot", "github"}:
        return (
            "GET",
            SIGN_IN_URLS["github"][0],
            {
                "Authorization": f"Bearer {token}",
                "Accept": "application/vnd.github+json",
            },
        )

    if provider == "argonne":
        url = credential.metadata.get(
            "probe_url",
            SIGN_IN_URLS["argonne"][0],
        )
        return ("GET", url, {"Authorization": f"Bearer {token}"})

    if provider == "globus":
        custom = credential.metadata.get("probe_url", "").strip()
        if custom:
            return ("GET", custom, {"Authorization": f"Bearer {token}"})
        res_and_scopes = " ".join([credential.resource or "", *credential.scopes]).lower()
        if "transfer.api.globus.org" in res_and_scopes:
            url = SIGN_IN_URLS["globus"][1]
        elif "funcx" in res_and_scopes or "facd7ccc-c5f4-42aa-916b-a0e270e2c2a9" in res_and_scopes:
            url = SIGN_IN_URLS["globus"][2]
        else:
            url = SIGN_IN_URLS["globus"][0]
        return ("GET", url, {"Authorization": f"Bearer {token}"})

    if provider == "ndp":
        url = credential.metadata.get("probe_url", "")
        if not url:
            return None
        return ("GET", url, {"Authorization": f"Bearer {token}"})

    if provider in {"gdrive", "google_drive"}:
        return (
            "GET",
            SIGN_IN_URLS["gdrive"][0],
            {"Authorization": f"Bearer {token}"},
        )

    if provider == "dropbox":
        return (
            "POST",
            SIGN_IN_URLS["dropbox"][0],
            {"Authorization": f"Bearer {token}"},
        )

    if provider == "box":
        return (
            "GET",
            SIGN_IN_URLS["box"][0],
            {"Authorization": f"Bearer {token}"},
        )

    custom_probe = credential.metadata.get("probe_url", "").strip()
    if custom_probe:
        return ("GET", custom_probe, {"Authorization": f"Bearer {token}"})

    return None


def probe_credential(
    credential: Credential,
    *,
    timeout_s: float = 10.0,
    transport: httpx.BaseTransport | None = None,
) -> ProbeResult:
    """Probe ``credential`` against its upstream provider without returning secrets."""
    target = _probe_target(credential)
    if target is None:
        return ProbeResult(status="skipped", detail="No HTTP probe configured for this provider.")

    method, url, headers = target
    try:
        with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
            resp = client.request(method, url, headers=headers)
    except (httpx.TransportError, httpx.TimeoutException) as exc:
        return ProbeResult(status="unreachable", detail=f"{type(exc).__name__}: {exc}")

    if 200 <= resp.status_code < 300:
        return ProbeResult(status="ok", http_status=resp.status_code)
    if resp.status_code in {401, 403}:
        return ProbeResult(
            status="rejected",
            http_status=resp.status_code,
            detail=f"Provider rejected credential with HTTP {resp.status_code}.",
        )
    return ProbeResult(
        status="unreachable",
        http_status=resp.status_code,
        detail=f"Unexpected HTTP {resp.status_code} during credential probe.",
    )
