"""Typed errors for the CLIO capability-grant and Issuer layer."""

from __future__ import annotations

from collections.abc import Mapping

from clio_schemas.grants import GrantErrorCode, IssuerError

__all__ = ["GrantError"]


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
