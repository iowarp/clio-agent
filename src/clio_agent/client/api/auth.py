"""``client.auth``: sign-ins, and the vault that keeps them.

Everything a person can sign in to is a *subject*: a model provider, a storage account, an
MCP server. One that takes a key needs one call::

    client.auth.complete("model:anthropic:default", api_key=Secret.env("ANTHROPIC_API_KEY"))

One that opens a browser takes two: ``start`` returns the address to open, and ``complete``
what came back. A key given here is kept in the server's vault, for every later run.
"""

from __future__ import annotations

import builtins
from typing import Any, Literal

from pydantic import Field

from clio_agent.client.api._base import LONG_REQUEST_S, Namespace, Row, given, segment
from clio_agent.client.secret import Secret


class PendingSignIn(Row):
    """A sign-in that waits for a person."""

    flow_id: str = ""
    method: str = ""
    #: The page to open.
    authorization_url: str = ""
    #: The code to type at ``verification_url``, for a sign-in on another device.
    user_code: str = ""
    verification_url: str = ""
    instructions: str = ""
    expires_at: str = ""


class SignIn(Row):
    """Something a person can sign in to, and whether they are."""

    subject_id: str
    #: ``model``, ``storage`` or ``mcp``.
    domain: str = ""
    provider_id: str = ""
    display_name: str = ""
    #: ``signed_out``, ``signing_in``, ``checking``, ``ready``, ``failed``, ...
    state: str = ""
    is_authenticated: bool = False
    account_label: str = ""
    #: The ways to sign in.
    methods: list[str] = Field(default_factory=list)
    #: The names :meth:`Auth.complete` takes for the way that asks for values.
    fields: list[dict[str, Any]] = Field(default_factory=list)
    pending_flow: PendingSignIn | None = None
    error_message: str = ""


class VaultState(Row):
    """Where the server keeps secrets, and whether it can read them now."""

    active_backend: str = ""
    store_label: str = ""
    locked: bool = False
    #: Why it is not the machine's own keyring, else empty.
    host_reason: str = ""


class Auth(Namespace):
    """The sign-ins of the server."""

    def list(self, domain: Literal["model", "storage", "mcp"] | None = None) -> list[SignIn]:
        """Everything that can be signed in to."""

        body = self._get("/v1/auth/subjects", domain=domain)
        return [SignIn.model_validate(row) for row in body.get("subjects") or []]

    def get(self, subject_id: str) -> SignIn:
        """One of them, with the sign-in under way, if any."""

        return SignIn.model_validate(self._get(f"/v1/auth/subjects/{segment(subject_id)}"))

    def start(
        self, subject_id: str, *, method: str | None = None, redirect_uri: str | None = None
    ) -> SignIn:
        """Begin a sign-in a person finishes in a browser: ``.pending_flow`` says where."""

        return self._do(subject_id, "start", given(method=method, redirect_uri=redirect_uri))

    def complete(
        self, subject_id: str, *, flow_id: str | None = None, **values: str | Secret
    ) -> SignIn:
        """Finish a sign-in, and check that it works.

        ``values`` are what it asks for, by the names in ``.fields``: ``api_key=``, or a
        user name and password; or what the browser returned, such as ``code=``. The
        answer never repeats them.
        """

        body = {**values, **given(flow_id=flow_id), "await_probe": True}
        return self._do(subject_id, "complete", body)

    def check(self, subject_id: str) -> SignIn:
        """Try the sign-in now, and return how it is."""

        return self._do(subject_id, "check", {"await_probe": True})

    def cancel(self, subject_id: str) -> SignIn:
        """Give up the sign-in under way."""

        return self._do(subject_id, "cancel", {})

    def sign_out(self, subject_id: str) -> SignIn:
        """Forget the credential."""

        body = self._send("POST", f"/v1/auth/subjects/{segment(subject_id)}/sign-out")
        return SignIn.model_validate(body["subject"])

    def _do(self, subject_id: str, step: str, body: dict[str, Any]) -> SignIn:
        path = f"/v1/auth/subjects/{segment(subject_id)}/{step}"
        return SignIn.model_validate(self._send("POST", path, body, timeout=LONG_REQUEST_S))

    # -- the vault ------------------------------------------------------- #

    def vault(self) -> VaultState:
        """Where secrets are kept, and whether they can be read."""

        return VaultState.model_validate(self._get("/v1/auth/posture"))

    def vault_entries(self, provider: str | None = None) -> builtins.list[dict[str, Any]]:
        """What the vault holds: whose it is and when it ends, never the secret."""

        return builtins.list(self._get("/v1/auth/vault/entries", provider=provider)["entries"])

    def unlock_vault(self, passphrase: str | Secret) -> VaultState:
        """Open an encrypted vault, until the server stops or :meth:`lock_vault`."""

        body = {"passphrase": passphrase}
        return VaultState.model_validate(self._send("POST", "/v1/auth/vault/unlock", body))

    def lock_vault(self) -> VaultState:
        """Close it again."""

        return VaultState.model_validate(self._send("POST", "/v1/auth/vault/lock"))


__all__ = ["Auth", "PendingSignIn", "SignIn", "VaultState"]
