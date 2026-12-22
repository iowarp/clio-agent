"""Interactive and automated credential sign-in flows."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from clio_schemas.vault import Credential

__all__ = [
    "SignInFlow",
    "SignInStep",
    "StepKind",
]

StepKind = Literal["browser_url", "device_code", "paste", "done"]


@dataclass(frozen=True)
class SignInStep:
    """One user-facing step produced by a :class:`SignInFlow`."""

    kind: StepKind
    url: str = ""
    user_code: str = ""
    verification_url: str = ""
    interval_s: float = 5.0
    expires_in_s: int = 900
    instructions: str = ""
    fields: tuple[str, ...] = ()
    credential: Credential | None = None
    metadata: dict[str, str] = field(default_factory=dict)


class SignInFlow:
    """Base interface for vault credential sign-in flows."""

    def __init__(
        self,
        *,
        provider: str,
        kind: str,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        self.provider = provider
        self.kind = kind
        self._on_complete = on_complete

    def _finish(self, credential: Credential) -> Credential:
        if self._on_complete is not None:
            self._on_complete(credential)
        return credential

    def start(self) -> SignInStep:
        """Start the sign-in flow and return the initial user step."""
        raise NotImplementedError
