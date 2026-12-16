"""LM-provider doctor-probe helpers (owner module, iowarp/clio-agent#899).

The doctor's ``lm_provider`` row is built by
:meth:`clio_agent.runtime.status.RuntimeProbe.probe_lm_provider`. Two pieces of
that logic live here so ``status.py`` stays under its size ratchet and the
transport handling has a single owner:

* :func:`extract_models` / :class:`ModelDiscoverySchemaError` -- parse an
  OpenAI-compatible ``/models`` HTTP response (the HTTP-transport path).
* :func:`probe_cli_transport` -- the **transport-aware** probe for the CLI/SDK
  pseudo-schemes (``codex://sdk``, ``codex://direct``, ``claude-code://sdk``). These providers
  have no HTTP ``/models`` endpoint; an HTTP GET against the pseudo-scheme
  yields ``requests``' ``No connection adapters were found`` and reports the
  provider UNAVAILABLE while turns actually run fine (#899). Claude's SDK
  transport requires both the optional ``claude_agent_sdk`` package and the
  local CLI; the direct Codex provider requires a CLIO-managed signed-in
  credential, while the Codex SDK owns its separate sign-in. No pseudo-scheme
  is HTTP-probed.
"""

from __future__ import annotations

import importlib.util
import os
import shutil
from typing import Any, Callable
from urllib.parse import urlparse

from clio_agent.config import LMProviderConfig
from clio_agent.runtime.status import IntegrationState, IntegrationStatus


class ModelDiscoverySchemaError(ValueError):
    """Raised when an OpenAI-compatible /models response is malformed."""

    def __init__(self, message: str, *, code: str) -> None:
        self.code = code
        super().__init__(message)


def extract_models(response: Any) -> list[str]:
    """Extract model ids from an OpenAI-compatible ``/models`` response.

    Raises:
        ModelDiscoverySchemaError: The body is not JSON, is not an object, lacks a
            ``data[]`` array, or carries rows without a usable ``id``.
    """
    try:
        data = response.json()
    except Exception as exc:  # noqa: BLE001 - re-raised as a typed schema error below
        raise ModelDiscoverySchemaError(
            f"invalid JSON from /models: {exc}",
            code="invalid_json",
        ) from exc
    if not isinstance(data, dict):
        raise ModelDiscoverySchemaError(
            "/models response was not a JSON object.",
            code="malformed_schema",
        )
    raw_models = data.get("data")
    if not isinstance(raw_models, list):
        raise ModelDiscoverySchemaError(
            "/models response missing data[] array.",
            code="malformed_schema",
        )
    models: list[str] = []
    malformed_items = 0
    for item in raw_models:
        if isinstance(item, dict) and isinstance(item.get("id"), str):
            model_id = item["id"].strip()
            if model_id:
                models.append(model_id)
            else:
                malformed_items += 1
        else:
            malformed_items += 1
    if raw_models and not models:
        raise ModelDiscoverySchemaError(
            f"/models response had {malformed_items} model row(s) but no usable id fields.",
            code="malformed_schema",
        )
    return models


# Provider id -> (CLI binary probed on PATH, human label). Both CLI/SDK
# transports ultimately spawn this local binary, so its presence on PATH is the
# meaningful readiness signal (the SDK client cannot run without it).
_CLI_TRANSPORT_BINARIES: dict[str, tuple[str, str]] = {
    "claude_code": ("claude", "Claude Code"),
}


def _probe_codex_direct(
    config: LMProviderConfig,
    source: str,
    auth_mode: str,
) -> IntegrationStatus:
    """Probe the direct Codex provider: a usable sign-in is its only local dependency.

    There is no CLI binary or SDK package to check -- the provider talks
    HTTP/WebSocket directly. The readiness signal is
    :func:`~clio_agent.providers.codex.credentials.direct_signed_in`: CLIO's own
    sign-in, else the Codex CLI login at ``$CODEX_HOME/auth.json`` (default
    ``~/.codex``).
    """
    from clio_agent.providers.codex.credentials import direct_signed_in  # noqa: PLC0415
    from clio_agent.providers.handshake import cache  # noqa: PLC0415
    from clio_agent.providers.handshake.model import AuthState, ConnectivityState  # noqa: PLC0415

    details: dict[str, Any] = {
        "provider": "codex",
        "model": config.model,
        "transport": config.codex_transport,
    }
    if not direct_signed_in():
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary="Codex sign-in is required.",
            config_source=source,
            next_action="Sign in to Codex in Settings.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, "reason": "auth_absent"},
            required=True,
        )
    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.codex.errors import CODEX_REAUTHENTICATION_REQUIRED  # noqa: PLC0415

    # The doctor runs in its own process: the server's last check reaches it through the
    # recorded model list, not the in-memory handshake cache.
    try:
        refused = model_discovery.codex_login_refused()
        overlay = model_discovery.overlay_models_wire(config.provider_id or "codex", "codex")
    except model_discovery.OverlayMalformedError as exc:
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary=f"The Codex model catalog is invalid: {exc}",
            config_source=source,
            next_action="Check Codex in Models to re-read the account's models.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, "reason": "overlay_malformed"},
            required=True,
        )
    if refused:
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary=refused,
            config_source=source,
            next_action="Run `codex login` in a terminal, or sign in to Codex in Settings.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, "reason": CODEX_REAUTHENTICATION_REQUIRED},
            required=True,
        )
    report = cache.get_cached(cache.cache_key("codex", config.api_base))
    checked_at = None
    if overlay and overlay.get("models") and not overlay.get("staleness"):
        checked_at = overlay["generated_at"]
    elif (
        report
        and report.auth == AuthState.OK
        and report.connectivity == ConnectivityState.OK
        and report.models_source == "live"
    ):
        checked_at = report.generated_at
    if checked_at is not None:
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.READY,
            summary="The default Codex provider connection was checked successfully.",
            config_source=source,
            next_action="",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            capabilities=["chat-completions", "websocket-transport", "sse-transport"],
            details={**details, "reason": "auth_verified", "checked_at": checked_at},
            required=True,
        )
    return IntegrationStatus(
        name="lm_provider",
        state=IntegrationState.DEGRADED,
        summary=(
            "The default Codex provider is signed in. Its connection has not been checked recently."
        ),
        config_source=source,
        next_action="Open Provider setup, select Codex and refresh its models to check the connection.",
        endpoint=config.api_base,
        auth_mode=auth_mode,
        capabilities=["chat-completions", "websocket-transport", "sse-transport"],
        details={**details, "reason": "auth_unverified"},
        required=True,
    )


def _probe_codex_sdk(config: LMProviderConfig, source: str, auth_mode: str) -> IntegrationStatus:
    """Report SDK installation without applying direct-provider credential rules."""
    details: dict[str, Any] = {
        "provider": "codex",
        "model": config.model,
        "transport": "sdk",
    }
    if importlib.util.find_spec("openai_codex") is None:
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary="The Codex SDK is not installed.",
            config_source=source,
            next_action="Install Codex SDK support, then check the provider in Settings.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, "reason": "codex_sdk_not_installed"},
            required=True,
        )
    return IntegrationStatus(
        name="lm_provider",
        state=IntegrationState.DEGRADED,
        summary="Codex SDK is installed; provider sign-in has not been checked by this health probe.",
        config_source=source,
        next_action="Use Check provider in Settings to verify SDK sign-in and available models.",
        endpoint=config.api_base,
        auth_mode=auth_mode,
        details={**details, "reason": "auth_check_required"},
        required=True,
    )


def _probe_copilot(config: LMProviderConfig, source: str, auth_mode: str) -> IntegrationStatus:
    """Probe GitHub Copilot: the SDK, a runtime to spawn, and a verified model list.

    Sign-in is CLIO's GitHub account, which lives in the server's vault; this
    probe reads only the model list a signed-in check recorded.
    """
    details: dict[str, Any] = {"provider": "copilot", "model": config.model, "transport": "sdk"}

    def row(state: IntegrationState, summary: str, next_action: str, **extra: Any) -> Any:
        return IntegrationStatus(
            name="lm_provider",
            state=state,
            summary=summary,
            config_source=source,
            next_action=next_action,
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, **extra},
            required=True,
        )

    install = "Install GitHub Copilot support from Models, then check the provider."
    if importlib.util.find_spec("copilot") is None:
        from clio_agent.providers.copilot.errors import (  # noqa: PLC0415
            COPILOT_NOT_INSTALLED_MESSAGE,
        )

        return row(
            IntegrationState.UNAVAILABLE,
            COPILOT_NOT_INSTALLED_MESSAGE,
            install,
            reason="sdk_package_absent",
            sdk_package="copilot",
        )
    from clio_agent.providers import model_discovery  # noqa: PLC0415
    from clio_agent.providers.copilot.errors import (  # noqa: PLC0415
        COPILOT_RUNTIME_MISSING_MESSAGE,
    )
    from clio_agent.providers.copilot.runtime import copilot_client  # noqa: PLC0415

    selection = copilot_client()
    if selection.path is None:
        return row(
            IntegrationState.UNAVAILABLE,
            COPILOT_RUNTIME_MISSING_MESSAGE,
            install,
            reason=selection.reason,
        )
    try:
        overlay = model_discovery.overlay_models_wire(config.provider_id or "copilot", "copilot")
    except model_discovery.OverlayMalformedError as exc:
        return row(
            IntegrationState.UNAVAILABLE,
            f"GitHub Copilot model catalog is invalid: {exc}",
            "Check GitHub Copilot in Models to re-read the account's models.",
            runtime_path=selection.path,
            reason="overlay_malformed",
        )
    if not (overlay and overlay.get("models") and not overlay.get("staleness")):
        return row(
            IntegrationState.DEGRADED,
            "GitHub Copilot is installed but has not been verified.",
            "Run `copilot login` in a terminal and check GitHub Copilot in Models.",
            runtime_path=selection.path,
            reason="auth_check_required",
        )
    return row(
        IntegrationState.READY,
        "GitHub Copilot models verified for this machine's `copilot login`.",
        "No action required.",
        runtime_path=selection.path,
    )


def probe_argonne(
    config: LMProviderConfig, source: str, module_checker: Callable[[str], bool]
) -> IntegrationStatus:
    """Cheap-status report for the ALCF inference gateway.

    We never trigger globus OAuth here — that's an interactive flow the user only wants
    when they explicitly opt in (CLI command or TUI button). Instead we look at:

      - Is ``globus-sdk`` importable? (UNAVAILABLE if not.)
      - Do tokens exist on disk? (MISCONFIGURED if not — needs a
        one-time ``authenticate``.)
      - Otherwise SKIPPED with a "ready, run a query to verify"
        summary, mirroring the OpenAI/Anthropic probe path.
    """
    details = {"provider": "argonne", "model": config.model}
    try:
        from clio_agent.providers import argonne_auth  # noqa: PLC0415
    except Exception as exc:  # pragma: no cover - import bug  # noqa: BLE001 - surfaced in IntegrationStatus (degraded doctor row)
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary=f"argonne provider module failed to import: {exc}",
            config_source=source,
            next_action="Reinstall clio-agent or check the providers package.",
            endpoint=config.api_base,
            auth_mode="globus_token",
            details={**details, "reason": "argonne_module_import_failed"},
            required=True,
        )

    if not module_checker("globus_sdk"):
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary="globus-sdk is not importable; ALCF tokens cannot be minted.",
            config_source=source,
            next_action="Install with: pip install 'clio-agent[argonne]'",
            endpoint=config.api_base,
            auth_mode="globus_token",
            details={**details, "reason": "globus_sdk_absent"},
            required=True,
        )

    if not argonne_auth.tokens_exist():
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.MISCONFIGURED,
            summary="ALCF provider selected but no Globus tokens are stored.",
            config_source=source,
            next_action=("Run once: python -m clio_agent.providers.argonne_auth authenticate"),
            endpoint=config.api_base,
            auth_mode="globus_token",
            details={**details, "reason": "globus_tokens_absent"},
            required=True,
        )

    return IntegrationStatus(
        name="lm_provider",
        state=IntegrationState.SKIPPED,
        summary=(
            "argonne is configured with stored Globus tokens; "
            "live probe skipped to avoid spurious OAuth refreshes."
        ),
        config_source=source,
        next_action="Run a query to verify the token still validates.",
        endpoint=config.api_base,
        auth_mode="globus_token",
        capabilities=["chat-completions"],
        details=details,
        required=True,
    )


def _which_cli(binary: str) -> str | None:
    """Resolve a CLI binary on PATH, honouring the Windows ``.cmd`` launcher shim.

    Mirrors the resolution in the Claude Code LiteLLM provider so the doctor's
    readiness signal matches what the transport will actually spawn.
    """
    if os.name == "nt":
        cmd_path = shutil.which(f"{binary}.cmd")
        if cmd_path:
            return cmd_path
    return shutil.which(binary)


def is_http_transport(api_base: str) -> bool:
    """True when ``api_base`` is a real HTTP(S) endpoint (vs a CLI/SDK pseudo-scheme)."""
    return urlparse(api_base).scheme in ("http", "https")


def probe_cli_transport(
    config: LMProviderConfig,
    source: str,
    auth_mode: str,
    *,
    codex_variant: str = "",
    which: Callable[[str], str | None] = _which_cli,
) -> IntegrationStatus:
    """Transport-aware doctor probe for CLI/SDK pseudo-scheme providers (#899).

    The ``api_base`` (e.g. ``claude-code://sdk``, ``codex://direct``) has no
    HTTP ``/models`` endpoint. This validates the local dependencies that the
    selected transport actually imports or starts rather than issuing an HTTP
    GET that would always report the provider unreachable.

    Args:
        config: The resolved provider config (provider, api_base, model).
        source: The doctor ``config_source`` label for the row.
        auth_mode: The auth-mode label for the row.
        which: Injectable CLI resolver ``(binary) -> path | None`` for testing.

    Returns:
        A READY row when the CLI is on PATH, else a typed UNAVAILABLE row naming
        the missing binary (``reason=cli_binary_absent``).
    """
    if config.provider == "codex":
        if codex_variant == "sdk":
            return _probe_codex_sdk(config, source, auth_mode)
        return _probe_codex_direct(config, source, auth_mode)
    if config.provider == "copilot":
        return _probe_copilot(config, source, auth_mode)

    parsed = urlparse(config.api_base)
    transport = parsed.netloc or parsed.path.lstrip("/") or "cli"
    binary, label = _CLI_TRANSPORT_BINARIES.get(config.provider, (config.provider, config.provider))
    details: dict[str, Any] = {
        "provider": config.provider,
        "model": config.model,
        "transport": transport,
        "cli_binary": binary,
    }

    if config.provider == "claude_code" and importlib.util.find_spec("claude_agent_sdk") is None:
        from clio_agent.providers.claude_code_errors import (  # noqa: PLC0415
            CLAUDE_CODE_NOT_INSTALLED_MESSAGE,
        )

        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.UNAVAILABLE,
            summary=CLAUDE_CODE_NOT_INSTALLED_MESSAGE,
            config_source=source,
            next_action="Install Claude Code support from Models, then check the provider.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            details={**details, "reason": "sdk_package_absent", "sdk_package": "claude_agent_sdk"},
            required=True,
        )

    if config.provider == "claude_code":
        from clio_agent.providers.model_discovery.claude_code import (  # noqa: PLC0415
            ClaudeCodeCLIUnavailableError,
            _resolve_claude_binary,
        )

        try:
            resolved = _resolve_claude_binary()
        except ClaudeCodeCLIUnavailableError:
            resolved = None
    else:
        resolved = which(binary)
    if resolved:
        if config.provider == "claude_code":
            from clio_agent.providers import model_discovery  # noqa: PLC0415

            try:
                overlay = model_discovery.overlay_models_wire(
                    config.provider_id or config.provider,
                    config.provider,
                )
                signed_out = model_discovery.claude_code_signed_out()
            except model_discovery.OverlayMalformedError:
                overlay, signed_out = None, ""
            if not (overlay and overlay.get("models") and not overlay.get("staleness")):
                return IntegrationStatus(
                    name="lm_provider",
                    state=IntegrationState.DEGRADED,
                    summary=signed_out or "Claude Code is installed but has not been verified.",
                    config_source=source,
                    next_action=(
                        "Run `claude` in a terminal, then `/login`, and check Claude Code in Models."
                        if signed_out
                        else "Open Models and check Claude Code to verify sign-in."
                    ),
                    endpoint=config.api_base,
                    auth_mode=auth_mode,
                    details={
                        **details,
                        "cli_path": resolved,
                        "reason": "auth_required" if signed_out else "auth_check_required",
                    },
                    required=True,
                )
        return IntegrationStatus(
            name="lm_provider",
            state=IntegrationState.READY,
            summary=(
                f"{label} {transport} transport is ready: `{binary}` CLI found on PATH "
                "(no HTTP /models endpoint — probed the CLI the transport spawns)."
            ),
            config_source=source,
            next_action="No action required.",
            endpoint=config.api_base,
            auth_mode=auth_mode,
            capabilities=["chat-completions", f"{transport}-transport"],
            details={**details, "cli_path": resolved},
            required=True,
        )
    return IntegrationStatus(
        name="lm_provider",
        state=IntegrationState.UNAVAILABLE,
        summary=(
            f"{label} {transport} transport selected but the `{binary}` CLI is not on "
            "PATH; the provider cannot spawn its transport."
        ),
        config_source=source,
        next_action=(
            f"Install {label} and run `{binary} login` once per machine, or set "
            "CLIO_LM_PROVIDER/CLIO_LM_API_BASE to a reachable HTTP provider."
        ),
        endpoint=config.api_base,
        auth_mode=auth_mode,
        details={**details, "reason": "cli_binary_absent"},
        required=True,
    )
