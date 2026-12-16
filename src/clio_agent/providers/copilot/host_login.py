"""The host's GitHub Copilot CLI login, which CLIO reads but never writes.

``copilot login`` stores a GitHub OAuth token in ``$COPILOT_HOME/config.json``
(``~/.copilot`` by default) under ``authTokens``, keyed by the last signed-in
host and login. The Copilot API accepts that token as is when the request names
the Copilot CLI integration, so no token exchange or refresh happens here: a
token GitHub revokes is refused upstream and the person signs in again with
``copilot login``.

The plan's API host (individual, business or enterprise) comes from
``copilot_internal/user`` and each model's wire from ``/models``
(``supported_endpoints``); both are cached per token.
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

INTEGRATION_ID = "copilot-developer-cli"
# The SDK preset is not an HTTP origin. Only GitHub may discover the plan endpoint.
_GITHUB_API = "https://api.github.com"
_USER_TTL_S = 3600.0
_MODELS_TTL_S = 600.0
_TIMEOUT_S = 20.0

LOGIN_MISSING = "copilot_host_login_missing"
LOGIN_UNREADABLE = "copilot_host_login_unreadable"
LOGIN_REFUSED = "copilot_host_login_refused"
API_UNREACHABLE = "copilot_api_unreachable"
MODEL_UNAVAILABLE = "copilot_model_unavailable"

Protocol = Literal["openai-chat-completions", "openai-responses", "anthropic-messages"]
# Preferred first: a model that speaks Messages or Responses keeps its native features.
_ENDPOINT_PROTOCOLS: tuple[tuple[str, Protocol, str], ...] = (
    ("/v1/messages", "anthropic-messages", "/v1"),
    ("/responses", "openai-responses", ""),
    ("/chat/completions", "openai-chat-completions", ""),
)


class HostLoginError(RuntimeError):
    """The host login is missing, refused or cannot serve a model, with a typed ``reason``."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class ModelWire:
    """Where one Copilot model is served and in which protocol."""

    api_base: str
    protocol: Protocol
    headers: dict[str, str]


_LOCK = threading.Lock()
_CACHE: dict[tuple[str, str], tuple[float, Any]] = {}


def config_path(env: dict[str, str] | None = None) -> Path:
    """The Copilot CLI's ``config.json``, honouring ``COPILOT_HOME`` as the CLI does."""
    environ = os.environ if env is None else env
    home = environ.get("COPILOT_HOME", "").strip()
    return (Path(home).expanduser() if home else Path.home() / ".copilot") / "config.json"


def _read_config(path: Path) -> dict[str, Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError as exc:
        raise HostLoginError(
            "GitHub Copilot is not signed in on this machine; run `copilot login`",
            reason=LOGIN_MISSING,
        ) from exc
    except OSError as exc:
        raise HostLoginError(f"cannot read {path}: {exc}", reason=LOGIN_UNREADABLE) from exc
    # The CLI writes JSON with leading ``//`` comment lines.
    body = "\n".join(line for line in text.splitlines() if not line.lstrip().startswith("//"))
    try:
        data = json.loads(body)
    except json.JSONDecodeError as exc:
        raise HostLoginError(f"{path} is not valid JSON: {exc}", reason=LOGIN_UNREADABLE) from exc
    return data if isinstance(data, dict) else {}


def host_token(env: dict[str, str] | None = None) -> str:
    """The signed-in user's GitHub token from the Copilot CLI's stored login.

    Raises:
        HostLoginError: ``copilot_host_login_missing`` when no user is signed in or the
            CLI keeps the token in the system keychain, ``copilot_host_login_unreadable``.
    """
    path = config_path(env)
    data = _read_config(path)
    user = data.get("lastLoggedInUser")
    tokens = data.get("authTokens")
    if isinstance(user, dict) and isinstance(tokens, dict):
        entry = tokens.get(f"{user.get('host', '')}:{user.get('login', '')}")
        token = entry.get("token") if isinstance(entry, dict) else None
        if isinstance(token, str) and token.strip():
            return token.strip()
    raise HostLoginError(
        f"no GitHub Copilot token in {path} (CLIO cannot read a login kept in the "
        "system keychain); run `copilot login`",
        reason=LOGIN_MISSING,
    )


def host_user(env: dict[str, str] | None = None) -> str:
    """The signed-in GitHub login name, or ``""`` when none is recorded."""
    try:
        user = _read_config(config_path(env)).get("lastLoggedInUser")
    except HostLoginError:
        return ""
    return str(user.get("login") or "") if isinstance(user, dict) else ""


def _cached(kind: str, token: str, ttl: float, fetch: Any) -> Any:
    key = (kind, hashlib.sha256(token.encode()).hexdigest())
    now = time.monotonic()
    with _LOCK:
        hit = _CACHE.get(key)
    if hit is not None and now - hit[0] < ttl:
        return hit[1]
    value = fetch()
    with _LOCK:
        _CACHE[key] = (now, value)
    return value


def _get_json(url: str, headers: dict[str, str], transport: Any) -> Any:
    try:
        with httpx.Client(transport=transport, timeout=_TIMEOUT_S) as client:
            response = client.get(url, headers={"accept": "application/json", **headers})
    except httpx.HTTPError as exc:
        raise HostLoginError(
            f"GitHub Copilot is unreachable: {exc}", reason=API_UNREACHABLE
        ) from exc
    if response.status_code in (401, 403):
        raise HostLoginError(
            f"GitHub refused the Copilot CLI login (HTTP {response.status_code}); "
            "run `copilot login` again",
            reason=LOGIN_REFUSED,
        )
    if response.status_code >= 400:
        raise HostLoginError(
            f"GitHub Copilot answered HTTP {response.status_code} for {url}",
            reason=API_UNREACHABLE,
        )
    try:
        return response.json()
    except ValueError as exc:
        raise HostLoginError(
            f"GitHub Copilot answered {url} with a body that is not JSON", reason=API_UNREACHABLE
        ) from exc


def auth_headers(token: str) -> dict[str, str]:
    """The headers every Copilot API request carries."""
    return {"authorization": f"Bearer {token}", "copilot-integration-id": INTEGRATION_ID}


def api_base(token: str, *, transport: Any = None) -> str:
    """The plan's Copilot API host for ``token`` (``endpoints.api`` of the user record)."""

    def fetch() -> str:
        user = _get_json(
            f"{_GITHUB_API}/copilot_internal/user", {"authorization": f"token {token}"}, transport
        )
        api = (user.get("endpoints") or {}).get("api") if isinstance(user, dict) else None
        if not isinstance(api, str) or not api.startswith("https://"):
            raise HostLoginError(
                "the GitHub account reports no Copilot API endpoint; check its Copilot plan",
                reason=LOGIN_REFUSED,
            )
        return api.rstrip("/")

    return _cached("user", token, _USER_TTL_S, fetch)


def _listing(token: str, base: str, transport: Any) -> list[dict[str, Any]]:
    def fetch() -> list[dict[str, Any]]:
        listing = _get_json(f"{base}/models", auth_headers(token), transport)
        rows = listing.get("data") if isinstance(listing, dict) else None
        return [
            row
            for row in (rows if isinstance(rows, list) else ())
            if isinstance(row, dict) and isinstance(row.get("id"), str)
        ]

    return _cached(f"models:{base}", token, _MODELS_TTL_S, fetch)


def _wire(row: dict[str, Any]) -> tuple[str, Protocol, str] | None:
    offered = [str(e) for e in row.get("supported_endpoints") or ()]
    return next((wire for wire in _ENDPOINT_PROTOCOLS if wire[0] in offered), None)


def _row(token: str, base: str, model_id: str, transport: Any) -> dict[str, Any] | None:
    return next((r for r in _listing(token, base, transport) if r["id"] == model_id), None)


def model_row(
    model_id: str, *, env: dict[str, str] | None = None, transport: Any = None
) -> dict[str, Any] | None:
    """The Copilot ``/models`` row for ``model_id`` (its limits and ``supports``), if offered.

    Raises:
        HostLoginError: no login, a refused login or an unreachable API.
    """
    token = host_token(env)
    return _row(token, api_base(token, transport=transport), model_id, transport)


def model_wire(
    model_id: str, *, env: dict[str, str] | None = None, transport: Any = None
) -> ModelWire:
    """The upstream and protocol for ``model_id`` under the host's Copilot login.

    Raises:
        HostLoginError: no login, a refused login, an unreachable API, or a model the
            account does not offer over an HTTP wire an engine speaks.
    """
    token = host_token(env)
    base = api_base(token, transport=transport)
    row = _row(token, base, model_id, transport)
    if row is not None and (wire := _wire(row)) is not None:
        _endpoint, protocol, prefix = wire
        return ModelWire(f"{base}{prefix}", protocol, auth_headers(token))
    raise HostLoginError(
        f"GitHub Copilot does not offer {model_id!r} to this account; choose another of its models",
        reason=MODEL_UNAVAILABLE,
    )


def picker_models(
    *, env: dict[str, str] | None = None, transport: Any = None
) -> list[dict[str, Any]]:
    """The chat models the account's Copilot model picker offers over a wire an engine speaks.

    Rows of the Copilot ``/models`` listing, as the API returns them.

    Raises:
        HostLoginError: no login, a refused login or an unreachable API.
    """
    token = host_token(env)
    base = api_base(token, transport=transport)
    return [
        row
        for row in _listing(token, base, transport)
        if row.get("model_picker_enabled") is True
        and (row.get("capabilities") or {}).get("type") == "chat"
        and (row.get("policy") or {}).get("state") in (None, "enabled")
        and _wire(row) is not None
    ]


def clear_cache() -> None:
    """Forget cached API hosts and model lists (a new login, or tests)."""
    with _LOCK:
        _CACHE.clear()


__all__ = [
    "API_UNREACHABLE",
    "INTEGRATION_ID",
    "LOGIN_MISSING",
    "LOGIN_REFUSED",
    "LOGIN_UNREADABLE",
    "MODEL_UNAVAILABLE",
    "HostLoginError",
    "ModelWire",
    "api_base",
    "auth_headers",
    "clear_cache",
    "config_path",
    "host_token",
    "host_user",
    "model_row",
    "model_wire",
    "picker_models",
]
