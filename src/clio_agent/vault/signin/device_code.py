"""RFC 8628 OAuth 2.0 Device Authorization Grant sign-in flow."""

from __future__ import annotations

import time
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from clio_schemas.vault import (
    Bearer,
    Credential,
    Renewal,
    SignedInOrigin,
    SignInRequired,
    Upkeep,
)

from clio_agent.runtime.certificates import tls_context

from . import SignInFlow, SignInStep

__all__ = ["DeviceCodeSignInFlow"]


class DeviceCodeSignInFlow(SignInFlow):
    """RFC 8628 device authorization grant flow (Globus, NDP Keycloak, GitHub)."""

    def __init__(
        self,
        *,
        provider: str,
        kind: str = "oauth",
        device_authorization_endpoint: str,
        token_endpoint: str,
        client_id: str,
        client_secret: str | None = None,
        scopes: tuple[str, ...] = (),
        account: str = "default",
        resource: str | None = None,
        renewer: str = "oauth_refresh",
        single_use: bool = False,
        refresh_ends_old_secret: bool = False,
        renew_margin_s: int = 300,
        extra_authorize_params: dict[str, str] | None = None,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        super().__init__(provider=provider, kind=kind, on_complete=on_complete)
        self.device_authorization_endpoint = device_authorization_endpoint
        self.token_endpoint = token_endpoint
        self.client_id = client_id
        self.client_secret = client_secret
        self.scopes = scopes
        self.account = account
        self.resource = resource
        self.renewer = renewer
        self.single_use = single_use
        self.refresh_ends_old_secret = refresh_ends_old_secret
        self.renew_margin_s = renew_margin_s
        self.extra_authorize_params = dict(extra_authorize_params or {})
        self.timeout_s = timeout_s
        self.transport = transport

        self._device_code: str = ""
        self._interval_s: float = 5.0
        self._expires_at: float = 0.0

    def start(self) -> SignInStep:
        form: dict[str, str] = {"client_id": self.client_id}
        if self.scopes:
            form["scope"] = " ".join(self.scopes)
        form.update(self.extra_authorize_params)

        with httpx.Client(
            timeout=self.timeout_s, transport=self.transport, verify=tls_context()
        ) as client:
            resp = client.post(
                self.device_authorization_endpoint,
                data=form,
                headers={"Accept": "application/json"},
            )
            resp.raise_for_status()
            payload = resp.json()

        self._device_code = str(payload.get("device_code") or "").strip()
        if not self._device_code:
            raise ValueError("Device authorization response did not contain device_code.")
        user_code = str(payload.get("user_code") or "").strip()
        verification_url = str(
            payload.get("verification_uri_complete")
            or payload.get("verification_uri")
            or payload.get("verification_url")
            or ""
        ).strip()
        self._interval_s = float(payload.get("interval") or 5.0)
        expires_in = int(payload.get("expires_in") or 900)
        self._expires_at = time.monotonic() + expires_in

        return SignInStep(
            kind="device_code",
            url=verification_url,
            user_code=user_code,
            verification_url=verification_url,
            interval_s=self._interval_s,
            expires_in_s=expires_in,
            instructions=(
                f"Open {verification_url} and enter code {user_code} to sign in to {self.provider}."
            ),
        )

    def poll_once(self) -> Credential | None:
        """Poll the token endpoint once; returns ``None`` while authorization is pending."""
        if not self._device_code:
            raise RuntimeError("start() must be called before poll_once().")

        form: dict[str, str] = {
            "grant_type": "urn:ietf:params:oauth:grant-type:device_code",
            "device_code": self._device_code,
            "client_id": self.client_id,
        }
        now = datetime.now(UTC)
        with httpx.Client(
            timeout=self.timeout_s, transport=self.transport, verify=tls_context()
        ) as client:
            if self.client_secret is not None:
                resp = client.post(
                    self.token_endpoint,
                    data=form,
                    headers={"Accept": "application/json"},
                    auth=(self.client_id, self.client_secret),
                )
            else:
                resp = client.post(
                    self.token_endpoint,
                    data=form,
                    headers={"Accept": "application/json"},
                )
            payload: Any = resp.json()

        if not isinstance(payload, dict):
            raise SignInRequired(self.provider, "Unexpected non-JSON device token response.")

        error = str(payload.get("error") or "").strip().lower()
        if error == "authorization_pending":
            return None
        if error == "slow_down":
            self._interval_s += 5.0
            return None
        if error:
            desc = str(payload.get("error_description") or error)
            raise SignInRequired(
                self.provider, f"Device sign-in failed for {self.provider}: {desc}"
            )

        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise SignInRequired(
                self.provider,
                f"Device sign-in for {self.provider} did not return an access token.",
            )

        extra: dict[str, str] = {}
        id_token = payload.get("id_token")
        if isinstance(id_token, str) and id_token.strip():
            extra["id_token"] = id_token.strip()

        expires_at: datetime | None = None
        expires_in = payload.get("expires_in")
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            expires_at = now + timedelta(seconds=float(expires_in))

        refresh_token = str(payload.get("refresh_token") or "").strip()
        renewal: Renewal | None = None
        upkeep = Upkeep.NOTHING
        if refresh_token:
            renewal = Renewal(
                refresh_token=refresh_token,
                token_endpoint=self.token_endpoint,
                client_id=self.client_id,
                client_secret=self.client_secret,
                single_use=self.single_use,
                refresh_ends_old_secret=self.refresh_ends_old_secret,
                renew_margin_s=self.renew_margin_s,
                scopes=list(self.scopes),
                renewer=self.renewer,
            )
            upkeep = Upkeep.ITSELF

        raw_scope = payload.get("scope")
        granted_scopes = (
            raw_scope.strip().split()
            if isinstance(raw_scope, str) and raw_scope.strip()
            else list(self.scopes)
        )
        cred_id = (
            f"{self.provider}/{self.account}/{self.resource}"
            if self.resource
            else f"{self.provider}/{self.account}"
        )
        cred = Credential(
            id=cred_id,
            provider=self.provider,
            kind=self.kind,
            account=self.account,
            resource=self.resource,
            secret=Bearer(token=access_token, extra=extra),
            renewal=renewal,
            upkeep=upkeep,
            expires_at=expires_at,
            origin=SignedInOrigin(),
            updated_at=now,
            scopes=granted_scopes,
        )
        return self._finish(cred)

    def wait(self, *, timeout_s: float | None = None) -> Credential:
        """Poll until authorization completes or expires."""
        deadline = (
            min(self._expires_at, time.monotonic() + timeout_s)
            if timeout_s is not None and self._expires_at > 0
            else (
                self._expires_at if self._expires_at > 0 else time.monotonic() + (timeout_s or 900)
            )
        )
        while time.monotonic() < deadline:
            cred = self.poll_once()
            if cred is not None:
                return cred
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                break
            time.sleep(min(self._interval_s, remaining))
        raise SignInRequired(
            self.provider,
            f"Device sign-in timed out for {self.provider}.",
        )
