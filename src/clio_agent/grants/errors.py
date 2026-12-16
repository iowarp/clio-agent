"""Typed errors for the CLIO capability-grant and Issuer layer."""

from __future__ import annotations

from collections.abc import Mapping

from clio_schemas.grants import GrantErrorCode, IssuerError

__all__ = ["GrantError", "format_grant_error_message"]


def format_grant_error_message(
    code: GrantErrorCode | str,
    *,
    provider_label: str | None = None,
    target_site: str | None = None,
    fallback: str = "",
) -> str:
    """Format one consistent human-facing message for a grant error across all providers."""
    provider = (provider_label or "").strip() or "the requested provider"
    site = (target_site or "").strip()
    location = f" on {site}" if site else ""
    if code == "grant_revoked":
        return f"Access to {provider}{location} was revoked."
    if code == "grant_expired":
        return f"Access to {provider}{location} has expired."
    if code == "transport_unavailable":
        return f"The remote credential link for {provider}{location} is unavailable."
    if code == "provider_disallowed":
        return f"Access to {provider}{location} was not included in the active grant."
    return fallback or f"Access to {provider}{location} failed ({code})."


class GrantError(RuntimeError):
    """Typed, fail-closed error raised by Grant verification, planning, and Issuer RPCs."""

    def __init__(
        self,
        code: GrantErrorCode,
        message: str,
        *,
        retryable: bool = False,
        detail: Mapping[str, str] | None = None,
    ) -> None:
        super().__init__(f"[{code}] {message}")
        self.code: GrantErrorCode = code
        self.message: str = message
        self.retryable: bool = retryable
        self.detail: dict[str, str] = dict(detail or {})

    def format_user_message(
        self,
        *,
        provider_label: str | None = None,
        target_site: str | None = None,
    ) -> str:
        """Format a clear human message naming the provider and site, never a sign-out."""
        effective_provider = provider_label or self.detail.get("provider_id") or ""
        effective_site = (
            target_site if target_site is not None else self.detail.get("target_site") or ""
        )
        return format_grant_error_message(
            self.code,
            provider_label=effective_provider,
            target_site=effective_site,
            fallback=self.message,
        )

    def to_issuer_error(self) -> IssuerError:
        """Convert to the canonical wire ``IssuerError`` payload."""
        return IssuerError(
            code=self.code,
            message=self.message,
            retryable=self.retryable,
            detail=dict(self.detail),
        )

    @classmethod
    def from_issuer_error(cls, err: IssuerError) -> GrantError:
        """Reconstruct a :class:`GrantError` from a wire ``IssuerError``."""
        return cls(
            code=err.code,
            message=err.message,
            retryable=err.retryable,
            detail=err.detail,
        )
