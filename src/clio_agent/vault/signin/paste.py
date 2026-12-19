"""Paste-based sign-in flow for API keys, PATs, setup tokens, S3 key pairs, and passwords."""

from __future__ import annotations

from collections.abc import Callable
from datetime import UTC, datetime

from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    KeyPair,
    Password,
    Secret,
    SignedInOrigin,
    Upkeep,
)

from . import SignInFlow, SignInStep

__all__ = ["PasteSignInFlow"]


def _fields_for_kind(kind: str) -> tuple[str, ...]:
    if kind == "key_pair":
        return ("access_key_id", "secret_access_key", "session_token", "region", "endpoint_url")
    if kind == "password":
        return ("username", "password", "host", "port")
    if kind in {"pat", "setup_token", "bearer"}:
        return ("token",)
    return ("key",)


def _instructions_for_kind(provider: str, kind: str) -> str:
    if kind == "key_pair":
        return f"Paste your {provider} access key ID and secret access key."
    if kind == "password":
        return f"Enter your {provider} username and password."
    if kind == "setup_token":
        return f"Paste your {provider} setup token."
    if kind == "pat":
        return f"Paste your {provider} personal access token."
    return f"Paste your {provider} API key."


class PasteSignInFlow(SignInFlow):
    """Sign-in flow that accepts a pasted secret and stores it in the vault."""

    def __init__(
        self,
        *,
        provider: str,
        kind: str = "api_key",
        account: str = "default",
        resource: str | None = None,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        super().__init__(provider=provider, kind=kind, on_complete=on_complete)
        self.account = account
        self.resource = resource

    def start(self) -> SignInStep:
        return SignInStep(
            kind="paste",
            instructions=_instructions_for_kind(self.provider, self.kind),
            fields=_fields_for_kind(self.kind),
        )

    def submit(
        self,
        value: str | None = None,
        *,
        account: str | None = None,
        resource: str | None = None,
        expires_at: datetime | None = None,
        metadata: dict[str, str] | None = None,
        access_key_id: str | None = None,
        secret_access_key: str | None = None,
        session_token: str | None = None,
        region: str | None = None,
        endpoint_url: str | None = None,
        username: str | None = None,
        password: str | None = None,
        host: str | None = None,
        port: int | None = None,
    ) -> Credential:
        """Build, store, and return the pasted :class:`Credential`."""
        acct = (account or self.account or "default").strip() or "default"
        res = resource if resource is not None else self.resource

        secret: Secret
        if self.kind == "key_pair":
            ak = (access_key_id or "").strip()
            sk = (secret_access_key or "").strip()
            if not ak or not sk:
                raise ValueError("access_key_id and secret_access_key are required for key_pair.")
            secret = KeyPair(
                access_key_id=ak,
                secret_access_key=sk,
                session_token=(session_token.strip() if session_token else None),
                region=(region.strip() if region else None),
                endpoint_url=(endpoint_url.strip() if endpoint_url else None),
            )
        elif self.kind == "password":
            user = (username or "").strip()
            pw = (password if password is not None else (value or "")).strip()
            if not user or not pw:
                raise ValueError("username and password are required for password credentials.")
            secret = Password(
                username=user,
                password=pw,
                host=(host.strip() if host else None),
                port=port,
            )
        elif self.kind in {"pat", "setup_token", "bearer"}:
            tok = (value or "").strip()
            if not tok:
                raise ValueError(f"A non-empty token is required for {self.provider}/{self.kind}.")
            secret = Bearer(token=tok)
        else:
            key = (value or "").strip()
            if not key:
                raise ValueError(
                    f"A non-empty API key is required for {self.provider}/{self.kind}."
                )
            secret = ApiKey(key=key)

        cred_id = f"{self.provider}/{acct}" if not res else f"{self.provider}/{acct}/{res}"
        cred = Credential(
            id=cred_id,
            provider=self.provider,
            kind=self.kind,
            account=acct,
            resource=res,
            secret=secret,
            upkeep=Upkeep.NOTHING,
            expires_at=expires_at,
            origin=SignedInOrigin(),
            updated_at=datetime.now(UTC),
            metadata=dict(metadata or {}),
        )
        return self._finish(cred)
