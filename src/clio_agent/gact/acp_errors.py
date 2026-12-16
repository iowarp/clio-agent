"""ACP failures registered at app construction, before the engine package loads."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


class AcpError(RuntimeError):
    """A coding engine failure with a stable reason and structured details."""

    def __init__(
        self,
        message: str,
        *,
        reason: str = "acp_error",
        details: Mapping[str, Any] | None = None,
        **extra: Any,
    ) -> None:
        super().__init__(message)
        self.reason = reason
        self.details = {**(details or {}), **extra}
