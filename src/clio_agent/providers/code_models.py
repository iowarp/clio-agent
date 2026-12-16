"""The providers and models a Code thread can run on, in the provider catalog's shape.

The shared catalog answers for the Agent, whose Copilot and Claude Code transports need
their Python SDKs. Code needs neither: Copilot models go through the host's
``copilot login`` over HTTP (:mod:`.http_wire`), and Claude models run the host's own
``claude`` CLI as the engine. This view answers those two rows from the Code path, with
a typed failure that names what to run, and keeps every other provider only when it
is ready, so the Code picker lists what a Code turn can reach.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from clio_agent.providers.codex import credentials as codex_credentials
from clio_agent.providers.codex.errors import CODEX_AUTHENTICATION_ERROR_MESSAGE
from clio_agent.providers.copilot import host_login
from clio_agent.providers.custom_transports import CLAUDE_CODE_PROVIDER as CLAUDE_CODE
from clio_agent.providers.custom_transports import COPILOT_PROVIDER as COPILOT

CODEX = "codex"

# What to run for each typed Copilot login state.
_COPILOT_FIXES = {
    host_login.LOGIN_MISSING: "Sign in to GitHub Copilot: run `copilot login` in a terminal.",
    host_login.LOGIN_REFUSED: (
        "GitHub refused the Copilot login (expired or revoked): run `copilot login` again."
    ),
    host_login.LOGIN_UNREADABLE: "CLIO cannot read the Copilot login: run `copilot login` again.",
}
# The catalog's ``auth`` for each login problem; any other failure leaves it unknown.
_COPILOT_AUTH = {
    host_login.LOGIN_MISSING: "missing",
    host_login.LOGIN_REFUSED: "rejected",
    host_login.LOGIN_UNREADABLE: "rejected",
}
CLAUDE_SIGN_IN = "Sign in to Claude: run `claude` in a terminal, then `/login`."
_AUTH_TTL_S = 60.0
_auth_seen: dict[str, tuple[float, bool, str]] = {}


def _now() -> str:
    return datetime.now(UTC).isoformat()


def _model(row: Mapping[str, Any], model_id: str, source: str, **facts: Any) -> dict[str, Any]:
    """A catalog model row for ``model_id``, served by provider ``row``."""
    return {
        "provider_id": row["id"],
        "provider_kind": row.get("kind", ""),
        "endpoint": row.get("endpoint", ""),
        "deployment": "",
        "model_id": model_id,
        "revision": "",
        "aliases": [],
        "modalities": facts.pop("modalities", None) or ["text"],
        "chat_selectable": True,
        "reasoning": {"supported": False, "parameter": "", "levels": []},
        "native_tool_calling": True,
        "availability": "available",
        "evidence": {"source": source, "generated_at": _now(), "live": True, "context_source": ""},
        "failure": "",
        **facts,
    }


def _answered(
    row: Mapping[str, Any],
    models: list[dict[str, Any]],
    failure: str,
    source: str,
    auth: str = "deferred",
) -> dict[str, Any]:
    """``row`` re-answered from the Code path: ready with ``models``, or ``failure``.

    ``auth`` is the login state a failure found (``missing``, ``rejected``, or
    ``deferred`` when the failure is not about the login).
    """
    ready = not failure
    return {
        **{key: value for key, value in row.items() if key != "client"},
        "connectivity": "ok" if ready else "unreachable",
        "auth": "ok" if ready else auth,
        "health": "ready" if ready else "unavailable",
        "freshness": {"generated_at": _now(), "source": source if ready else "unavailable"},
        "failure": failure,
        "models": models if ready else [],
        "checking": False,
    }


def _copilot_row(row: Mapping[str, Any]) -> dict[str, Any]:
    try:
        listed = host_login.picker_models()
    except host_login.HostLoginError as exc:
        failure = _COPILOT_FIXES.get(exc.reason, str(exc))
        auth = _COPILOT_AUTH.get(exc.reason, "deferred")
        return _answered(row, [], failure, "copilot_host_login", auth)
    models = []
    for item in listed:
        limits = (item.get("capabilities") or {}).get("limits") or {}
        supports = (item.get("capabilities") or {}).get("supports") or {}
        named = {"display_name": name} if (name := item.get("name")) else {}
        models.append(
            _model(
                row,
                item["id"],
                "copilot_host_login",
                modalities=["image", "text"] if supports.get("vision") else ["text"],
                context_window=limits.get("max_context_window_tokens"),
                output_limit=limits.get("max_output_tokens"),
                **named,
            )
        )
    return _answered(row, models, "", "copilot_host_login")


def _claude_signed_in(binary: str) -> tuple[bool, str]:
    """``claude auth status`` for ``binary``, remembered briefly (it is a subprocess)."""
    from clio_agent.providers.model_discovery import claude_code  # noqa: PLC0415

    seen = _auth_seen.get(binary)
    if seen is not None and time.monotonic() - seen[0] < _AUTH_TTL_S:
        return seen[1], seen[2]
    signed_in, reason = claude_code._auth_status(
        binary, timeout=claude_code.CLAUDE_CODE_AUTH_STATUS_TIMEOUT_S
    )
    _auth_seen[binary] = (time.monotonic(), signed_in, reason)
    return signed_in, reason


def _claude_row(row: Mapping[str, Any], engine: Any) -> dict[str, Any]:
    if not engine.available:
        failure = " ".join(part for part in (engine.unavailable_reason, engine.fix) if part)
        return _answered(row, [], f"Claude cannot run in Code: {failure}.", "claude_engine")
    from clio_agent.providers.components.client_binary import claude_client  # noqa: PLC0415
    from clio_agent.providers.model_discovery import claude_code_catalog  # noqa: PLC0415
    from clio_agent.providers.model_discovery.claude_code import (  # noqa: PLC0415
        AUTH_CHECK_UNRESPONSIVE,
    )
    from clio_agent.providers.model_discovery.claude_code_compatibility import (  # noqa: PLC0415
        models_for_client,
    )

    selected = claude_client()
    signed_in, reason = _claude_signed_in(str(selected.path))
    if not signed_in:
        unresponsive = reason.startswith(AUTH_CHECK_UNRESPONSIVE)
        if unresponsive:
            return _answered(row, [], reason, "claude_engine")
        return _answered(row, [], CLAUDE_SIGN_IN, "claude_engine", "missing")
    # Signed in: the last handshake's list stands; a sign-out since then is caught above.
    if row.get("health") == "ready" and row.get("models"):
        return dict(row)
    try:
        catalog = claude_code_catalog.load_claude_code_catalog()
    except claude_code_catalog.ClaudeCodeCatalogError as exc:
        return _answered(row, [], f"The Claude model list is not available: {exc}", "")
    version = selected.client.version if selected.client else ""
    supported, _waiting = models_for_client(catalog.models, version)
    models = [
        _model(row, item["id"], "claude_code_catalog", modalities=sorted(item["capabilities"]))
        for item in supported
    ]
    return _answered(row, models, "", "claude_code_catalog")


def _codex_row(row: Mapping[str, Any]) -> dict[str, Any]:
    # The snapshot remembers the last handshake; a sign-out since then removes the login
    # file, which is cheap to look for, so the list does not offer models a turn can't use.
    if row.get("health") == "ready" and not codex_credentials.direct_signed_in():
        return _answered(row, [], CODEX_AUTHENTICATION_ERROR_MESSAGE, "codex_login", "missing")
    return dict(row)


async def recheck_codex(provider_id: str) -> None:
    """Ask the Codex backend again before a refreshed read of ``provider_id`` ("" for all).

    The Codex handshake only reads the last recorded check, so without this a login revoked,
    or signed in again, since then keeps its old state until the next model refresh.
    """
    if provider_id not in ("", CODEX) or not codex_credentials.direct_signed_in():
        return
    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    preset = get_provider(CODEX)
    if preset is not None:
        await model_discovery.refresh_all(presets=[preset])


def code_catalog(
    catalog: Mapping[str, Any], *, claude_engine: Any, refresh: bool = False
) -> dict[str, Any]:
    """``catalog`` as Code reaches it.

    Copilot and Claude Code are answered from the Code path; Codex stays so its sign-in
    state shows, and reads signed out as soon as its login is gone; any other provider
    stays only when it is ready. ``refresh`` re-checks sign-ins instead of using the ones
    remembered.
    """
    if refresh:
        _auth_seen.clear()
        host_login.clear_cache()
    rows: list[dict[str, Any]] = []
    for row in catalog.get("providers") or ():
        provider_id = row.get("id")
        if provider_id == COPILOT:
            rows.append(_copilot_row(row))
        elif provider_id == CLAUDE_CODE:
            rows.append(_claude_row(row, claude_engine))
        elif provider_id == CODEX:
            rows.append(_codex_row(row))
        elif row.get("health") == "ready" and row.get("models"):
            rows.append(dict(row))
    return {**catalog, "providers": rows}


__all__ = ["CLAUDE_SIGN_IN", "code_catalog", "recheck_codex"]
