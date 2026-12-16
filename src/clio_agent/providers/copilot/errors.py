"""Stable, user-facing GitHub Copilot errors and the ``session.error`` classifier.

Every failure the Copilot runtime reports becomes one typed exception with a
stable ``reason``. The provider's own words stay in ``detail``; the line the
user sees is CLIO's constant, so it survives LiteLLM re-wrapping the exception
as text (the same marker mechanism as Codex and Claude Code plan limits).
"""

from __future__ import annotations

import re
from typing import Any

from clio_agent.providers.terminal_signal import (
    TerminalProviderSignal,
    exception_tree,
    find_terminal_signal,
    recover_message,
)

COPILOT_NOT_INSTALLED_MESSAGE = "GitHub Copilot support is not installed on the connected agent."
COPILOT_INSTALL_FAILED_MESSAGE = (
    "CLIO could not install GitHub Copilot support. Check the connected agent's "
    "internet connection and try again."
)
COPILOT_RUNTIME_MISSING_MESSAGE = (
    "The GitHub Copilot runtime is not staged on the connected agent. "
    "Install GitHub Copilot support from Settings > Providers."
)
#: The one line a missing or refused host ``copilot login`` shows the user.
COPILOT_SIGNED_OUT_MESSAGE = (
    "GitHub Copilot uses this machine's Copilot CLI sign-in. "
    "Run `copilot login` in a terminal, then resend."
)
COPILOT_NO_SEAT_MESSAGE = (
    "The signed-in GitHub account has no GitHub Copilot access. "
    "Sign in with an account that has a Copilot plan."
)
COPILOT_POLICY_DISABLED_MESSAGE = (
    "This model is disabled by the GitHub Copilot policy of the signed-in account."
)
COPILOT_MODEL_UNAVAILABLE_MESSAGE = "This GitHub Copilot model is not available to this account."
#: CLIO's own marker for a premium-request limit; see :data:`COPILOT_PLAN_LIMIT_SIGNAL`.
COPILOT_PLAN_LIMIT_MESSAGE_MARKER = "GitHub Copilot premium request limit reached"


class CopilotError(RuntimeError):
    """Base class for every typed GitHub Copilot failure."""

    reason = "copilot_error"

    def __init__(
        self,
        message: str,
        *,
        detail: str = "",
        status_code: int | None = None,
        error_code: str | None = None,
    ) -> None:
        super().__init__(f"{message} ({detail})" if detail else message)
        #: The runtime's own words, verbatim.
        self.detail = detail
        self.status_code = status_code
        self.error_code = error_code


class CopilotRuntimeMissingError(CopilotError):
    """No Copilot runtime is staged or installed; a turn never downloads one."""

    reason = "copilot_runtime_missing"


class CopilotNotInstalledError(CopilotRuntimeMissingError):
    """The ``copilot`` extra (``github-copilot-sdk``) is not installed."""

    reason = "copilot_not_installed"


class CopilotAuthRequiredError(CopilotError):
    """The host has no ``copilot login``, or the Copilot service refused its token."""

    reason = "copilot_auth_required"


class CopilotNoSeatError(CopilotError):
    """The signed-in account has no Copilot entitlement."""

    reason = "copilot_no_seat"


class CopilotPolicyDisabledError(CopilotError):
    """The account's Copilot policy disables the requested model."""

    reason = "copilot_policy_disabled"


class CopilotModelUnavailableError(CopilotError):
    """The requested model is not in the account's live model list."""

    reason = "copilot_model_unavailable"


class CopilotSessionError(CopilotError):
    """A ``session.error`` CLIO has no more specific type for; carries the runtime's words."""

    reason = "copilot_session_error"


class CopilotContextLimitError(CopilotError):
    """The request does not fit the model's prompt budget; compacting can make room.

    The engine re-raises it as ``dspy.lm15.ContextLengthError`` with the runtime's
    words, so the agent loop compacts and sends the step again.
    """

    reason = "copilot_context_limit"
    #: ``(tokens, limit)``: the runtime's own count of the refused prompt and the limit
    #: it enforces, when it said them (:func:`refused_prompt_count`).
    reading: tuple[int, int] | None = None


class CopilotHistoryTruncatedError(CopilotContextLimitError):
    """The runtime cut its own history to fit the model's budget before sending.

    The model would answer over a history CLIO never chose, so the call is refused as
    a context limit (``detail`` carries the runtime's numbers): CLIO compacts its own
    transcript and sends the step again on a fresh session.
    """

    reason = "copilot_history_truncated"


class CopilotPlanLimitError(CopilotError):
    """The account's premium-request allowance is exhausted -- terminal, never retried."""

    reason = "copilot_plan_limit"

    def __init__(
        self,
        detail: str,
        *,
        status_code: int | None = None,
        error_code: str | None = None,
        resets_at: str | None = None,
    ) -> None:
        super().__init__(
            COPILOT_PLAN_LIMIT_MESSAGE_MARKER,
            detail=detail,
            status_code=status_code,
            error_code=error_code,
        )
        #: When the monthly allowance resets (ISO date), when the account quota said.
        self.resets_at = resets_at


def _plan_limit_extra_details(node: object) -> dict[str, object]:
    if isinstance(node, CopilotPlanLimitError):
        return {
            "error_code": node.error_code,
            "status_code": node.status_code,
            "resets_at": node.resets_at,
        }
    return {}


#: This signal's entry in :mod:`clio_agent.providers.terminal_signal_catalog`.
COPILOT_PLAN_LIMIT_SIGNAL = TerminalProviderSignal(
    reason="copilot_plan_limit",
    marker=COPILOT_PLAN_LIMIT_MESSAGE_MARKER,
    provider_id="copilot",
    exception_type=CopilotPlanLimitError,
    recovery_actions=("switch_model", "retry"),
    extra_details=_plan_limit_extra_details,
)


def copilot_plan_limit_message(value: object) -> str | None:
    """The clean one-line message for a Copilot plan-limit failure, or ``None``."""
    found = find_terminal_signal(value, (COPILOT_PLAN_LIMIT_SIGNAL,))
    if found is None:
        return None
    return recover_message(found[1], COPILOT_PLAN_LIMIT_MESSAGE_MARKER)


def contains_copilot_auth_required(value: Any) -> bool:
    """Whether an exception (or group, or message) carries a Copilot sign-in refusal.

    Matches CLIO's own :data:`COPILOT_SIGNED_OUT_MESSAGE`, never provider prose,
    walking exception groups and explicit causes (each node once, so a cause
    cycle cannot recurse forever).
    """
    return any(
        isinstance(node, CopilotAuthRequiredError) or COPILOT_SIGNED_OUT_MESSAGE in str(node)
        for node in exception_tree(value)
    )


def contains_copilot_dependency_error(value: Any) -> bool:
    """Whether an exception or message names missing Copilot support or runtime."""
    if isinstance(value, CopilotRuntimeMissingError):
        return True
    text = str(value)
    markers = (
        COPILOT_NOT_INSTALLED_MESSAGE,
        COPILOT_RUNTIME_MISSING_MESSAGE,
        "No module named 'copilot'",
    )
    if any(marker in text for marker in markers):
        return True
    return any(
        contains_copilot_dependency_error(child)
        for child in (getattr(value, "exceptions", None) or ())
    )


def _remediation(data: Any) -> str:
    value = getattr(data, "remediation", None)
    return str(getattr(value, "value", value) or "")


#: Typed codes the runtime and its provider give a request larger than the model's budget.
_CONTEXT_LIMIT_CODES = frozenset({"context_limit", "context_length_exceeded"})
#: The runtime's own fixed messages for its pre-send prompt-budget check
#: (``validate_request_context_budget``), which reaches the session as
#: ``error_type="query"`` with no typed code (seen live, runtime 1.0.112):
#: "Request exceeds the model's prompt budget after reserving output (N tokens;
#: limit M). ..." and "The request still exceeds the model's context limit after
#: automatic recovery (...)". The same constant-marker mechanism as Claude Code's
#: "prompt is too long"; never model prose.
_CONTEXT_LIMIT_MARKERS = (
    "prompt budget after reserving output",
    "exceeds the model's context limit",
)
#: The count and limit in the runtime's fixed prompt-budget message ("(N tokens; limit
#: M)"); the limit the runtime enforces, which its model list does not report
#: (``max_prompt_tokens`` 1,050,000 listed, 272,000 enforced for gpt-6.2-sol).
_PROMPT_COUNT = re.compile(r"\((\d+) tokens; limit (\d+)\)")


def refused_prompt_count(message: str) -> tuple[int, int] | None:
    """``(tokens, limit)`` from one of the runtime's fixed prompt-budget messages."""
    lowered = message.lower()
    if not any(marker in lowered for marker in _CONTEXT_LIMIT_MARKERS):
        return None
    match = _PROMPT_COUNT.search(message)
    return (int(match.group(1)), int(match.group(2))) if match else None


def _is_context_limit(data: Any, kind: str, code_text: str) -> bool:
    provider_kind = str(getattr(data, "provider_error_type", "") or "").lower()
    if _CONTEXT_LIMIT_CODES & {kind, code_text, provider_kind}:
        return True
    message = str(getattr(data, "message", "") or "").lower()
    return any(marker in message for marker in _CONTEXT_LIMIT_MARKERS)


def classify_session_error(data: Any, *, resets_at: str | None = None) -> CopilotError:
    """Map one ``session.error`` payload to its typed CLIO error.

    Classification reads the runtime's typed fields (``remediation``,
    ``status_code``, ``error_type``, ``error_code``, ``provider_error_type``). The one
    exception is the runtime's own fixed prompt-budget messages
    (:data:`_CONTEXT_LIMIT_MARKERS`), which carry no typed code. The free-text message
    is carried verbatim as ``detail``.
    """
    detail = str(getattr(data, "message", "") or "")
    status = getattr(data, "status_code", None)
    code = getattr(data, "error_code", None)
    kind = str(getattr(data, "error_type", "") or "").lower()
    code_text = str(code or "").lower()
    remediation = _remediation(data)
    if remediation == "sign_in" or status == 401 or kind in {"authentication", "auth"}:
        return CopilotAuthRequiredError(
            COPILOT_SIGNED_OUT_MESSAGE, detail=detail, status_code=status, error_code=code
        )
    if remediation == "switch_account" or code_text in {"no_copilot_access", "copilot_no_seat"}:
        return CopilotNoSeatError(
            COPILOT_NO_SEAT_MESSAGE, detail=detail, status_code=status, error_code=code
        )
    if kind == "quota" or status == 402 or "quota" in code_text:
        return CopilotPlanLimitError(
            detail, status_code=status, error_code=code, resets_at=resets_at
        )
    if "policy" in code_text or "policy" in kind:
        return CopilotPolicyDisabledError(
            COPILOT_POLICY_DISABLED_MESSAGE, detail=detail, status_code=status, error_code=code
        )
    if "model_not" in code_text or kind == "model_not_available":
        return CopilotModelUnavailableError(
            COPILOT_MODEL_UNAVAILABLE_MESSAGE, detail=detail, status_code=status, error_code=code
        )
    if _is_context_limit(data, kind, code_text):
        refused = CopilotContextLimitError(
            f"GitHub Copilot failed: {kind or 'context_limit'}",
            detail=detail,
            status_code=status,
            error_code=code,
        )
        refused.reading = refused_prompt_count(detail)
        return refused
    return CopilotSessionError(
        f"GitHub Copilot failed: {kind or 'error'}",
        detail=detail,
        status_code=status,
        error_code=code,
    )


class CopilotRuntimeUnresponsive(TimeoutError):
    """The stream went silent and the runtime itself stopped answering: a dead transport.

    A silent stream alone is never this; the model may be thinking. Only a runtime that
    no longer answers ``ping`` is (:meth:`.sessions.CopilotEntry._relay`).
    """

    def __init__(self, silent_s: float, reason: str) -> None:
        self.silent_s = silent_s
        self.reason = reason
        super().__init__(
            f"copilot runtime stopped answering: the stream was silent for {silent_s:.0f}s "
            f"and the runtime did not answer a liveness ping ({reason})"
        )


class CopilotStreamSilent(TimeoutError):
    """The model sent no output for the silence limit, though its runtime still answered.

    A runtime's ``ping`` reply does not prove its model request is alive (OpenSEMBA
    take ``sess_aeed13e8c50b``: 15 min of silence while every ping was answered).
    Raised by :meth:`.sessions.CopilotEntry._relay` after
    :func:`clio_agent.providers.stream_stall.stream_silence_limit_s`; the engine
    maps it to a retryable provider timeout and burns the entry.
    """

    def __init__(self, silent_s: float, limit_s: float) -> None:
        self.silent_s = silent_s
        self.limit_s = limit_s
        super().__init__(
            f"copilot model stream silent: no model output for {silent_s:.0f}s "
            f"(limit {limit_s:.0f}s, limits.lm_stream_silence_s) although the runtime "
            "still answered its liveness ping"
        )


def sdk_transport_errors() -> tuple[type[BaseException], ...]:
    """The SDK's JSON-RPC, process-exit and stop errors (empty without the extra)."""
    try:
        from copilot._jsonrpc import JsonRpcError, ProcessExitedError  # noqa: PLC0415
        from copilot.client import StopError  # noqa: PLC0415
    except ImportError:
        return ()
    return (JsonRpcError, ProcessExitedError, StopError)


def teardown_errors() -> tuple[type[BaseException], ...]:
    """What talking to a runtime can raise outside a turn: logged or recorded, never raised."""
    return (OSError, EOFError, RuntimeError, TimeoutError, *sdk_transport_errors())


__all__ = [
    "COPILOT_INSTALL_FAILED_MESSAGE",
    "COPILOT_MODEL_UNAVAILABLE_MESSAGE",
    "COPILOT_NOT_INSTALLED_MESSAGE",
    "COPILOT_NO_SEAT_MESSAGE",
    "COPILOT_PLAN_LIMIT_MESSAGE_MARKER",
    "COPILOT_PLAN_LIMIT_SIGNAL",
    "COPILOT_POLICY_DISABLED_MESSAGE",
    "COPILOT_RUNTIME_MISSING_MESSAGE",
    "COPILOT_SIGNED_OUT_MESSAGE",
    "CopilotAuthRequiredError",
    "CopilotContextLimitError",
    "CopilotError",
    "CopilotModelUnavailableError",
    "CopilotNoSeatError",
    "CopilotNotInstalledError",
    "CopilotPlanLimitError",
    "CopilotPolicyDisabledError",
    "CopilotRuntimeMissingError",
    "CopilotRuntimeUnresponsive",
    "CopilotSessionError",
    "CopilotStreamSilent",
    "classify_session_error",
    "contains_copilot_auth_required",
    "contains_copilot_dependency_error",
    "copilot_plan_limit_message",
    "sdk_transport_errors",
    "teardown_errors",
]
