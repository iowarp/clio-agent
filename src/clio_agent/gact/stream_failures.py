"""Describe a failed turn for traces and users.

A refused sign-in or a missing Claude Code SDK surfaces as its stable
user-facing message; a provider HTTP error as the provider's own words; every
other failure by its real cause.
"""

from __future__ import annotations

import json
from typing import Any

from clio_agent.providers.claude_code_errors import (
    CLAUDE_CODE_INSTALL_FAILED_MESSAGE,
    CLAUDE_CODE_SIGNED_OUT_MESSAGE,
    contains_claude_code_dependency_error,
    contains_claude_code_signed_out,
)
from clio_agent.providers.codex.errors import (
    CODEX_AUTHENTICATION_ERROR_MESSAGE,
    contains_codex_authentication_error,
)
from clio_agent.providers.copilot.errors import (
    COPILOT_INSTALL_FAILED_MESSAGE,
    COPILOT_NOT_INSTALLED_MESSAGE,
    COPILOT_SIGNED_OUT_MESSAGE,
    CopilotNotInstalledError,
    contains_copilot_auth_required,
    contains_copilot_dependency_error,
)
from clio_agent.providers.terminal_signal import (
    exception_tree,
    find_terminal_signal,
    recover_message,
)
from clio_agent.providers.terminal_signal_catalog import TERMINAL_PROVIDER_SIGNALS

#: ``details.reason`` of a ``provider_error`` whose provider refused the
#: sign-in (#1454): the client offers that provider's sign-in action.
PROVIDER_AUTH_REQUIRED_REASON = "provider_auth_required"

#: ``details.reason`` of a ``provider_error`` caused by a revoked remote
#: capability grant: the user's workstation sign-in is intact, so the client
#: MUST NOT offer a provider sign-in action.
GRANT_REVOKED_REASON = "grant_revoked"

#: ``details.reason`` of a ``provider_error`` whose provider SDK/support package
#: is not installed on the connected agent (V1): the client directs the user to
#: install support from Models rather than guessing a network/install failure.
PROVIDER_NOT_INSTALLED_REASON = "provider_not_installed"

#: ``details.reason`` values a caller can see from
#: :data:`clio_agent.providers.terminal_signal_catalog.TERMINAL_PROVIDER_SIGNALS`
#: (kept here too, as stable public re-exports for callers that only need the
#: string, not the table) -- unconditional on the turn's configured provider,
#: see :func:`turn_failure_message`.
CLAUDE_CODE_PLAN_LIMIT_REASON = "claude_code_plan_limit"
CODEX_PLAN_LIMIT_REASON = "codex_plan_limit"
PROVIDER_SAFETY_REFUSAL_REASON = "provider_safety_refusal"


def _is_copilot_not_installed(exc: BaseException) -> bool:
    """Whether ``exc`` indicates the Copilot SDK package is absent (not an install failure)."""
    for node in exception_tree(exc):
        if isinstance(node, CopilotNotInstalledError):
            return True
        text = str(node)
        if COPILOT_NOT_INSTALLED_MESSAGE in text or "No module named 'copilot'" in text:
            return True
    return False


def cli_provider_stream_failure(exc: BaseException, *, provider_id: str) -> str | None:
    """Return the user-facing message for a known CLI-provider failure.

    Only the CLI provider that is actually configured can own one of these
    messages: the Codex auth detector matches any text naming "401" or
    "unauthorized", so unscoped it reported an OpenRouter 401 as "Codex
    sign-in is required" (rel18). Unambiguous provider dependency errors
    (Copilot, Claude Code) still match when ``provider_id`` was omitted (for
    example on an automation turn).

    Args:
        exc: The exception raised by a streamed provider call.
        provider_id: The configured provider's catalog id.

    Returns:
        The stable message when the configured provider is Codex and ``exc``
        is its authentication failure, or Claude Code / Copilot and ``exc`` is
        its missing dependency; otherwise ``None``.
    """
    from clio_agent.gact.providers.config import _provider_runtime_kind  # noqa: PLC0415

    auth = provider_auth_failure(exc, provider_id=provider_id)
    if auth is not None:
        return auth
    kind = _provider_runtime_kind(provider_id) if provider_id else ""
    if (kind == "claude_code" or not kind) and contains_claude_code_dependency_error(exc):
        return CLAUDE_CODE_INSTALL_FAILED_MESSAGE
    if (kind == "copilot" or not kind) and contains_copilot_dependency_error(exc):
        if _is_copilot_not_installed(exc):
            return COPILOT_NOT_INSTALLED_MESSAGE
        return COPILOT_INSTALL_FAILED_MESSAGE
    return None


def provider_auth_failure(exc: BaseException, *, provider_id: str) -> str | None:
    """The one-line message when the configured provider refused the sign-in.

    Scoped to the configured provider's kind, like
    :func:`cli_provider_stream_failure`: the Codex detector matches any "401"
    text, so it only applies when Codex is the provider that ran. Unambiguous
    provider-specific auth exceptions (Copilot, Claude Code) still match even
    when ``provider_id`` was omitted (for example on a scheduled turn).

    Args:
        exc: The exception the turn's provider call raised.
        provider_id: The configured provider's catalog id ("" when unknown).

    Returns:
        The provider's sign-in message, or ``None`` when ``exc`` is not a
        refused sign-in of that provider.
    """
    from clio_agent.gact.providers.config import _provider_runtime_kind  # noqa: PLC0415

    kind = _provider_runtime_kind(provider_id) if provider_id else ""
    if kind == "codex" and contains_codex_authentication_error(exc):
        return CODEX_AUTHENTICATION_ERROR_MESSAGE
    if (kind == "claude_code" or not kind) and contains_claude_code_signed_out(exc):
        return CLAUDE_CODE_SIGNED_OUT_MESSAGE
    if (kind == "copilot" or not kind) and contains_copilot_auth_required(exc):
        return COPILOT_SIGNED_OUT_MESSAGE
    return None


def _inferred_auth_provider_id(exc: BaseException, provider_id: str) -> str:
    """Resolve the owning provider id when an unambiguous auth error fired without one."""
    if provider_id:
        return provider_id
    if contains_copilot_auth_required(exc):
        return "copilot"
    if contains_claude_code_signed_out(exc):
        return "claude_code"
    return ""


def _turn_provider_id(state: Any) -> str:
    """The provider the turn ran on, falling back to the app's configured provider."""
    metadata = getattr(getattr(state, "user_msg", None), "metadata", None)
    model = metadata.get("effective_model") if isinstance(metadata, dict) else None
    recorded = str(model.get("provider_id") or "") if isinstance(model, dict) else ""
    if recorded:
        return recorded
    app_state = getattr(getattr(state, "app", None), "state", None)
    lm_config = getattr(app_state, "lm_config", None)
    if isinstance(lm_config, dict):
        configured = str(lm_config.get("provider_id") or "")
        if configured:
            return configured
    return ""


def _vault_error_leaf(exc: BaseException) -> Any | None:
    """Return the first token-vault credential/lock error in ``exc``'s exception tree."""
    from clio_schemas.vault import VaultError  # noqa: PLC0415

    from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError  # noqa: PLC0415

    for node in exception_tree(exc):
        if isinstance(node, (VaultError, SecretVaultLockedError, SecretStoreBlockedError)):
            return node
    return None


def _vault_error_message(leaf: Any, *, provider_id: str) -> tuple[str, str, str]:
    """Resolve ``(message, provider_id, provider_label)`` preserving exact vault messages."""
    from clio_schemas.vault import VaultError  # noqa: PLC0415

    if isinstance(leaf, VaultError):
        pid = str(leaf.provider or provider_id or "").strip()
        label = provider_label(pid) if pid else "the requested provider"
        return leaf.message, pid, label
    pid = str(provider_id or "").strip()
    label = provider_label(pid) if pid else "the requested provider"
    return str(leaf) or "The encrypted credential vault is locked.", pid, label


def grant_error_info(
    exc: BaseException, *, provider_id: str, details: dict[str, Any]
) -> Any | None:
    """Shared ``ErrorInfo`` for token-vault credential/lock errors (preserves home-vault messages)."""
    leaf = _vault_error_leaf(exc)
    if leaf is None:
        return None
    from clio_schemas.vault import (  # noqa: PLC0415
        ConsentRequired,
        CredentialExpired,
        CredentialMissing,
        SignInRequired,
        SwarmOff,
        VaultError,
    )

    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415
    from clio_agent.vault import SecretStoreBlockedError, SecretVaultLockedError  # noqa: PLC0415

    message, pid, label = _vault_error_message(leaf, provider_id=provider_id)

    if isinstance(leaf, SecretVaultLockedError):
        return ErrorInfo(
            error="provider_error",
            message=message,
            details={
                **details,
                "reason": "vault_locked",
                "provider_id": pid,
                "provider_label": label,
                "recovery_actions": ["unlock_vault"],
            },
            recoverable=True,
        )

    if isinstance(leaf, SecretStoreBlockedError):
        return ErrorInfo(
            error="provider_error",
            message=message,
            details={
                **details,
                "reason": "secret_store_policy_blocked",
                "provider_id": pid,
                "provider_label": label,
                "recovery_actions": [],
            },
            recoverable=False,
        )

    assert isinstance(leaf, VaultError)
    payload = leaf.to_payload().model_dump(mode="json")
    home_vaults = payload.get("home_vaults") or []
    recovery_actions: list[str] = []
    if isinstance(leaf, (SignInRequired, ConsentRequired)):
        recovery_actions = ["provider_sign_in", "retry"]
    elif isinstance(leaf, (CredentialMissing, CredentialExpired)) and not home_vaults:
        recovery_actions = ["provider_sign_in", "retry"]

    return ErrorInfo(
        error="provider_error",
        message=message,
        details={
            **details,
            "reason": str(leaf.code),
            "provider_id": pid,
            "provider_label": label,
            "vault_error": payload,
            "home_vaults": home_vaults,
            "recovery_actions": recovery_actions,
        },
        recoverable=not isinstance(leaf, SwarmOff),
    )


vault_error_info = grant_error_info
_grant_error_info = grant_error_info


def _auth_error_info(provider_id: str, message: str, details: dict[str, Any]) -> Any:
    """The typed ``provider_error`` for a refused sign-in: one line + the provider."""
    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    return ErrorInfo(
        error="provider_error",
        message=message,
        details={
            **details,
            "reason": PROVIDER_AUTH_REQUIRED_REASON,
            "provider_id": provider_id,
            "provider_label": provider_label(provider_id),
            "recovery_actions": ["provider_sign_in", "retry"],
        },
        recoverable=True,
    )


def _terminal_signal_error_info(exc: BaseException, details: dict[str, Any]) -> Any | None:
    """The typed ``provider_error`` for any registered terminal signal, or ``None``.

    ONE lookup against :data:`~clio_agent.providers.terminal_signal_catalog
    .TERMINAL_PROVIDER_SIGNALS` replaces a per-signal chain of
    ``if <signal>_message(exc): ...`` -- adding a new terminal signal to the
    table (a new provider module's :class:`TerminalProviderSignal`) needs no
    change here.

    Args:
        exc: The exception the turn's provider call raised (searched
            regardless of the turn's configured provider -- see
            :func:`turn_failure_message`).
        details: The caller's base ``ErrorInfo.details`` (extended, not
            replaced).

    Returns:
        The :class:`~clio_agent.gact.types.ErrorInfo`, or ``None`` when ``exc``
        carries no registered terminal signal.
    """
    found = find_terminal_signal(exc, TERMINAL_PROVIDER_SIGNALS)
    if found is None:
        return None
    signal, node = found
    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    return ErrorInfo(
        error="provider_error",
        message=recover_message(node, signal.marker),
        details={
            **details,
            "reason": signal.reason,
            "provider_id": signal.provider_id,
            "provider_label": provider_label(signal.provider_id),
            "recovery_actions": list(signal.recovery_actions),
            **signal.extra_details(node),
        },
        recoverable=True,
    )


def _provider_error_leaf(exc: BaseException) -> Any | None:
    """The first ``dspy.LMProviderError`` carrying an HTTP status in ``exc``'s tree.

    Walks exception groups and explicit causes.
    """
    from dspy.utils.exceptions import LMProviderError  # noqa: PLC0415

    seen: set[int] = set()
    pending: list[BaseException] = [exc]
    while pending:
        current = pending.pop(0)
        if id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, LMProviderError) and getattr(current, "status", None):
            return current
        pending.extend(getattr(current, "exceptions", None) or ())
        if current.__cause__ is not None:
            pending.append(current.__cause__)
    return None


def _provider_own_words(message: str) -> str:
    """The provider's own error text inside LiteLLM's wrapped message.

    LiteLLM formats a provider HTTP error as ``litellm.<Class>: <Class>:
    <Provider>Exception - <body>``. When ``<body>`` is the OpenAI-style JSON
    error envelope (``{"error": {"message": ...}}``) its ``message`` is the
    provider's own words; otherwise the text after LiteLLM's wrapper prefix
    is. Formatting only -- the text itself is never reinterpreted.
    """
    start = message.find("{")
    if start != -1:
        try:
            body, _end = json.JSONDecoder().raw_decode(message[start:])
        except ValueError:
            body = None
        error = body.get("error") if isinstance(body, dict) else None
        text = error.get("message") if isinstance(error, dict) else None
        if isinstance(text, str) and text.strip():
            return " ".join(text.split())
    _wrapper, sep, tail = message.partition("Exception - ")
    return " ".join((tail if sep else message).split())


def provider_label(provider_id: str) -> str:
    """The catalog display name for ``provider_id`` (the id itself when uncatalogued)."""
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    preset = get_provider(provider_id)
    if preset is not None:
        return preset.label
    norm = provider_id.strip().lower()
    if norm == "argonne":
        sophia = get_provider("argonne_sophia")
        return sophia.label if sophia is not None else "ALCF Sophia"
    return provider_id


def provider_failure_message(exc: BaseException, *, provider_label: str) -> str | None:
    """One plain user-facing line for a provider's HTTP error response.

    A provider that answered with an HTTP error (404 no endpoint, 429 rate
    limit, 402 billing, ...) is the real, final answer for this request: the
    user needs the provider's own words, not a wrapper around them.

    Args:
        exc: The exception raised by a streamed provider call.
        provider_label: The configured provider's display name.

    Returns:
        ``"<provider>: <provider's message> (HTTP <status>)"``, or ``None``
        when no provider HTTP error is in ``exc``'s tree.
    """
    leaf = _provider_error_leaf(exc)
    if leaf is None:
        return None
    text = _provider_own_words(str(getattr(leaf, "message", "") or leaf))
    message = f"{provider_label}: {text} (HTTP {leaf.status})"
    admission = getattr(leaf, "clio_request_admission", None)
    if isinstance(admission, dict):
        message += (
            f" At refusal, this CLIO process had {admission['active']} admitted model calls"
            f" (including this call) and {admission['queued']} queued for this endpoint and credential."
            " The provider reports account-wide capacity, which may include other clients"
            " or requests it has not yet released."
        )
    return message


def turn_failure_message(exc: BaseException, provider_id: str, otherwise: str) -> str:
    """The user-facing message for a failed turn, streamed or not.

    The one formatter both failure paths share: any registered terminal
    provider signal (:data:`~clio_agent.providers.terminal_signal_catalog
    .TERMINAL_PROVIDER_SIGNALS` -- a Claude Code or Codex plan/usage-limit
    hit, a Claude Code safety-filter refusal, ...) is CLIO's own clean
    sentence recovered from the exception tree regardless of ``provider_id``
    (#1529 -- one of these can surface a turn after the session's configured
    provider has already moved on, and the user still needs to know what
    actually happened); otherwise a provider HTTP error is the provider's own
    words on one line (:func:`provider_failure_message`), labelled with the
    configured provider, or with the provider the error names when none is
    configured; any other failure keeps ``otherwise``.

    Args:
        exc: The exception the turn's provider call raised.
        provider_id: The configured provider's catalog id ("" when unknown).
        otherwise: The caller's message for a failure that is not a provider
            HTTP error.

    Returns:
        The message the failed turn's error carries.
    """
    vault_leaf = _vault_error_leaf(exc)
    if vault_leaf is not None:
        msg, _pid, _label = _vault_error_message(vault_leaf, provider_id=provider_id)
        return msg
    found = find_terminal_signal(exc, TERMINAL_PROVIDER_SIGNALS)
    if found is not None:
        signal, node = found
        return recover_message(node, signal.marker)
    leaf = _provider_error_leaf(exc)
    named = provider_id or str(getattr(leaf, "provider", "") or "")
    message = provider_failure_message(exc, provider_label=provider_label(named))
    if message is None:
        return otherwise
    if getattr(leaf, "status", None) == 401 and _managed_service_kind(named):
        message += f" {MANAGED_SERVER_KEY_HINT}"
    return message


#: Appended to an HTTP 401 from a provider kind CLIO can deploy (vLLM,
#: llama.cpp, Ollama): a CLIO-managed deployment is keyed per launch, and only
#: "Use in Models" hands that key to the binding -- the provider's own
#: "check your API key" never names it.
MANAGED_SERVER_KEY_HINT = (
    "If this is a CLIO-managed deployment, choose “Use in Models” on it in "
    "Infrastructure so CLIO uses its key; otherwise save the server's key in Models."
)


def _managed_service_kind(provider_id: str) -> bool:
    """Whether ``provider_id``'s catalog preset is a service CLIO can deploy."""
    from clio_agent.providers.catalog import get_provider  # noqa: PLC0415

    preset = get_provider(provider_id) if provider_id else None
    return bool(getattr(preset, "managed_service_id", None))


def _stall_cause_summary(exc: BaseException, *, timed_out: bool) -> tuple[str, dict[str, Any]]:
    """Extract a phase-specific human message + Technical details from a stall cause."""
    from clio_agent.providers.copilot.errors import (  # noqa: PLC0415
        CopilotRuntimeUnresponsive,
        CopilotStreamSilent,
    )
    from clio_agent.providers.phase_bounds import ProviderPhaseTimeout  # noqa: PLC0415
    from clio_agent.providers.stream_stall import duration  # noqa: PLC0415

    for node in exception_tree(exc):
        if isinstance(node, ProviderPhaseTimeout):
            phase_words = node.phase.replace("_", " ")
            extra: dict[str, Any] = {
                "phase": node.phase,
                "silent_s": round(node.silent_s, 1),
                "limit_s": node.limit_s,
                "ping_failed": node.ping_failed,
            }
            return (
                f"The model request timed out after {duration(node.silent_s)} with no response "
                f"during {phase_words}.",
                extra,
            )
        if isinstance(node, CopilotStreamSilent):
            return (
                f"The model request timed out after {duration(node.silent_s)} with no output.",
                {
                    "phase": "stream",
                    "silent_s": round(node.silent_s, 1),
                    "limit_s": node.limit_s,
                },
            )
        if isinstance(node, CopilotRuntimeUnresponsive):
            return (
                f"The provider runtime stopped responding after {duration(node.silent_s)} "
                "and was restarted.",
                {"phase": "stream", "silent_s": round(node.silent_s, 1)},
            )
    default_msg = (
        "The model request timed out."
        if timed_out
        else "The model connection closed before the response finished."
    )
    return default_msg, {}


def _with_model_exhausted(state: Any, info: Any) -> Any:
    """Add ``details.model_exhausted`` to a plan-limit error (``gact/fleet/exhaustion.py``)."""

    from clio_agent.gact.fleet.exhaustion import (  # noqa: PLC0415
        exhausted_message,
        model_exhausted,
    )

    app, sid = getattr(state, "app", None), str(getattr(state, "sid", "") or "")
    record = model_exhausted(app, sid, dict(info.details or {})) if app is not None else None
    if record is None:
        return info
    details = {**info.details, "model_exhausted": record}
    if record["chooser"] == "person":
        actions = list(info.details.get("recovery_actions") or [])
        details["recovery_actions"] = (
            actions if "switch_model" in actions else ["switch_model", *actions]
        )
        return info.model_copy(update={"details": details})
    return info.model_copy(
        update={"details": details, "message": exhausted_message(record, info.message)}
    )


def forward_error_info(state: Any, exc: BaseException, partial_answer: str) -> Any:
    """The typed error for a turn whose forward raised.

    Args:
        state: The turn's ``TurnState``; its accepted user message records the
            provider the turn ran on (``effective_model``).
        exc: The exception the forward raised.
        partial_answer: Answer text the turn already showed ("" when none).

    Returns:
        ``cancelled`` with ``reason=server_shutdown`` when the server is stopping;
        ``provider_not_allowed`` when the policy refuses the model's provider; a
        ``provider_error`` for a refused sign-in, a known CLI-provider failure or
        a provider HTTP error (in the provider's own words); ``agent_error`` for
        anything else.
    """
    from clio_agent.gact.runtime.turn_cancellation_info import (  # noqa: PLC0415
        shutdown_error_info,
    )
    from clio_agent.gact.types import ErrorInfo  # noqa: PLC0415

    stopped = shutdown_error_info(str(getattr(state, "sid", "") or ""), exc)
    if stopped is not None:  # the server stopping ended the call (CC-F3)
        return stopped
    provider_id = _turn_provider_id(state)
    details: dict[str, Any] = {
        "original_error": type(exc).__name__,
        "partial_output": bool(partial_answer),
    }
    from clio_agent.gact.model_policy import refusal_in, refusal_info  # noqa: PLC0415

    if (refusal := refusal_in(exc)) is not None:
        return refusal_info(refusal, **details)
    grant_err = _grant_error_info(exc, provider_id=provider_id, details=details)
    if grant_err is not None:
        return grant_err
    terminal = _terminal_signal_error_info(exc, {"original_error": type(exc).__name__})
    if terminal is not None:
        return _with_model_exhausted(state, terminal)
    auth = provider_auth_failure(exc, provider_id=provider_id)
    if auth is not None:
        return _auth_error_info(_inferred_auth_provider_id(exc, provider_id), auth, details)
    known = cli_provider_stream_failure(exc, provider_id=provider_id)
    if known is not None:
        known_details = dict(details)
        if known == COPILOT_NOT_INSTALLED_MESSAGE:
            inferred = provider_id or "copilot"
            known_details.update(
                {
                    "reason": PROVIDER_NOT_INSTALLED_REASON,
                    "provider_id": inferred,
                    "provider_label": provider_label(inferred),
                    "diagnostic": str(exc),
                    "recovery_actions": ["install_provider_support"],
                }
            )
        return ErrorInfo(
            error="provider_error", message=known, details=known_details, recoverable=True
        )
    from clio_agent.gact.agents.clio_react_recovery import transport_failure  # noqa: PLC0415

    transport = transport_failure(exc)
    if transport is not None:
        from dspy.utils.exceptions import LMTimeoutError  # noqa: PLC0415

        timed_out = isinstance(transport, LMTimeoutError)
        reason = "model_request_timeout" if timed_out else "model_stream_interrupted"
        label = provider_label(provider_id) or "Model provider"
        message, stall_details = _stall_cause_summary(exc, timed_out=timed_out)
        return ErrorInfo(
            error="provider_error",
            message=f"{label}: {message} Completed tool results are saved.",
            details={
                **details,
                **stall_details,
                "reason": reason,
                "provider_id": provider_id,
                "provider_label": label,
                "diagnostic": str(transport),
                "recovery_actions": ["retry"],
            },
            recoverable=True,
        )
    provider_message = turn_failure_message(exc, provider_id=provider_id, otherwise="")
    if provider_message:
        leaf = _provider_error_leaf(exc)
        if isinstance(admission := getattr(leaf, "clio_request_admission", None), dict):
            details["model_request_admission"] = admission
        return ErrorInfo(
            error="provider_error", message=provider_message, details=details, recoverable=True
        )
    return ErrorInfo(
        error="agent_error",
        message=str(exc) or type(exc).__name__,
        details={**details, "diagnostic": f"agent.forward raised: {exc}"},
        recoverable=True,
    )


__all__ = [
    "CLAUDE_CODE_PLAN_LIMIT_REASON",
    "CODEX_PLAN_LIMIT_REASON",
    "GRANT_REVOKED_REASON",
    "PROVIDER_SAFETY_REFUSAL_REASON",
    "PROVIDER_AUTH_REQUIRED_REASON",
    "provider_auth_failure",
    "cli_provider_stream_failure",
    "forward_error_info",
    "provider_failure_message",
    "provider_label",
    "turn_failure_message",
]
