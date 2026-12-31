"""Typed errors + retry/terminal classification for the Codex transport (A.7).

No silent fallback: every failure this provider can raise is one of the typed
exceptions below, carrying a machine-readable ``reason`` alongside the human
message, so the gact streaming layer can record it the same way it records
every other ``stream_fallback`` reason (``gact/streaming.py``).
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_schemas.vault import SignInRequired

from clio_agent.providers.codex.constants import (
    USAGE_LIMIT_CODES,
)
from clio_agent.providers.terminal_signal import (
    TerminalProviderSignal,
)

#: OAuth token-endpoint error codes that require the user to sign in again.
SIGN_IN_REQUIRED_OAUTH_CODES = frozenset(
    {
        "invalid_grant",
        "refresh_token_reused",
        "refresh_token_invalidated",
        "refresh_token_expired",
    }
)


def oauth_error_to_sign_in_required(
    code: str,
    message: str = "",
    *,
    account: str = "",
) -> SignInRequired | None:
    """Return a ``SignInRequired`` error when ``code`` names a terminal OAuth failure."""
    normalized = code.strip().lower()
    if normalized not in SIGN_IN_REQUIRED_OAUTH_CODES:
        return None
    detail = message.strip() or f"Codex sign-in expired ({normalized}). Sign in again."
    return SignInRequired(
        "codex",
        detail,
        account=account,
    )


class CodexError(RuntimeError):
    """Base class for every typed Codex-provider failure."""

    reason: str = "codex_error"


class CodexAuthError(CodexError):
    """The OAuth login/refresh flow failed (A.3/A.4)."""

    reason = "codex_auth_failed"


class CodexResponseError(CodexError):
    """The Codex backend rejected or failed a turn (SSE ``error``/``response.failed``).

    ``code`` is the backend's own error code (``response.error.code``) when
    one was present; ``status_code`` is the transport HTTP status when applicable.
    """

    reason = "codex_response_failed"

    def __init__(
        self, message: str, *, code: str | None = None, status_code: int | None = None
    ) -> None:
        super().__init__(message)
        self.code = code
        self.status_code = status_code


#: CLIO's own stable marker text, prepended to every ``CodexPlanLimitError``
#: message (mirroring ``CLAUDE_CODE_SIGNED_OUT_MESSAGE``, whose docstring notes
#: the SAME reason: LiteLLM re-wraps a mid-stream failure it does not
#: recognize as ``litellm.MidStreamFallbackError: litellm.APIConnectionError:
#: <original>\nTraceback (most recent call last): ...`` -- see
#: ``clio_agent.providers.claude_code_plan_limit``'s module docstring for the
#: full mechanism, BerriAI/litellm#4201). The backend's OWN words are not
#: stable (they vary by account/plan), so without this marker a plan-limit hit
#: could not be told apart from any other wrapped failure once re-wrapped --
#: :func:`contains_codex_plan_limit` / :func:`codex_plan_limit_message`
#: recover it by locating this marker, never by re-interpreting the backend's
#: prose.
CODEX_PLAN_LIMIT_MESSAGE_MARKER = "Codex account usage limit reached"


class CodexPlanLimitError(CodexResponseError):
    """The backend's code names the Codex plan window or quota -- terminal, never retried."""

    reason = "codex_plan_limit"

    def __init__(
        self,
        message: str,
        *,
        code: str | None = None,
        status_code: int | None = None,
        resets_at: int | None = None,
    ) -> None:
        #: The Codex backend's own words (kept verbatim, unprefixed).
        self.detail = message
        #: When the exhausted window resets (Unix seconds), when the backend said.
        self.resets_at = resets_at
        super().__init__(
            f"{CODEX_PLAN_LIMIT_MESSAGE_MARKER}: {message}", code=code, status_code=status_code
        )


#: Shown wherever a refresh/handshake failure turns out to be an auth
#: rejection rather than a generic transport failure. No "on the connected
#: agent" -- that phrasing named the deleted local-CLI transport; the direct
#: subscription provider authenticates against openai.com, not anything
#: running on the backend host.
CODEX_AUTHENTICATION_ERROR_MESSAGE = "Codex sign-in is required"

#: The plain-language refusal for a Codex selection that still names a model
#: variant (a bind request's or a model reference's ``variant``): Codex has one
#: way to connect, so any variant is a stale client selection.
CODEX_VARIANT_REMOVED_MESSAGE = (
    "Model variants are no longer used for Codex (it always connects directly); "
    "choose the model again from the model picker."
)

_AUTH_FAILURE_MARKERS: tuple[str, ...] = (
    "401",
    "unauthorized",
    "access token rejected",
    "sign-in is required",
    "sign in again",
    "credential",
    "refresh failed",
)


def contains_codex_authentication_error(error: BaseException | str) -> bool:
    """Whether an error/failure string names an auth rejection.

    Distinguishes "the account needs to sign in again" from a generic
    network/transport failure, so a refresh probe can report ``auth:
    rejected`` instead of ``auth: deferred``.
    """

    lowered = str(error).casefold()
    return any(marker in lowered for marker in _AUTH_FAILURE_MARKERS)


def _error_object(payload: Mapping[str, Any]) -> Mapping[str, Any]:
    error = payload.get("error")
    if not isinstance(error, Mapping):
        response = payload.get("response")
        error = response.get("error") if isinstance(response, Mapping) else None
    return error if isinstance(error, Mapping) else {}


def is_usage_limit_error(payload: Mapping[str, Any]) -> bool:
    """Whether a Codex error payload names the account's plan window or quota (A.7).

    Read from the backend's own ``error.code`` / ``error.type`` fields
    (``usage_limit_reached`` and its kin), never from the message wording.
    """

    error = _error_object(payload)
    kinds = {str(error.get("code") or ""), str(error.get("type") or "")}
    return bool(kinds & USAGE_LIMIT_CODES)


def _codex_plan_limit_extra_details(node: object) -> dict[str, object]:
    if isinstance(node, CodexPlanLimitError):
        return {"code": node.code, "status_code": node.status_code, "resets_at": node.resets_at}
    return {}


#: This signal's registry entry (see
#: :mod:`clio_agent.providers.terminal_signal_catalog`) -- the SAME table
#: entry :func:`contains_codex_plan_limit` / :func:`codex_plan_limit_message`
#: below use, kept as this module's own thin wrappers around the shared
#: mechanism for backward-compatible names.
CODEX_PLAN_LIMIT_SIGNAL = TerminalProviderSignal(
    reason="codex_plan_limit",
    marker=CODEX_PLAN_LIMIT_MESSAGE_MARKER,
    provider_id="codex",
    exception_type=CodexPlanLimitError,
    recovery_actions=("switch_model", "retry"),
    extra_details=_codex_plan_limit_extra_details,
)


__all__ = [
    "is_usage_limit_error",
    "oauth_error_to_sign_in_required",
    "CODEX_VARIANT_REMOVED_MESSAGE",
    "CODEX_AUTHENTICATION_ERROR_MESSAGE",
    "CODEX_PLAN_LIMIT_MESSAGE_MARKER",
    "CODEX_PLAN_LIMIT_SIGNAL",
    "SIGN_IN_REQUIRED_OAUTH_CODES",
    "SignInRequired",
    "CodexAuthError",
    "CodexError",
    "CodexPlanLimitError",
    "CodexResponseError",
    "contains_codex_authentication_error",
]
