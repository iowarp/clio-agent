"""OAuth and provider credential renewal drivers."""

from __future__ import annotations

import json
import logging
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
from clio_schemas.vault import (
    Bearer,
    ConsentRequired,
    Credential,
    Renewal,
    RenewalFailed,
    SignInRequired,
)

from clio_agent.runtime.certificates import tls_context

logger = logging.getLogger(__name__)

__all__ = [
    "CODEX_OAUTH_RESOURCE",
    "CODEX_OAUTH_TOKEN_URL",
    "CodexOAuthRenewer",
    "GitHubAppOAuthRenewer",
    "GlobusOAuthRenewer",
    "OAuthRefresh",
    "Renewer",
    "get_renewer",
    "register_renewer",
]

CODEX_OAUTH_TOKEN_URL = "https://auth.openai.com/api/accounts/oauth/token"
CODEX_OAUTH_RESOURCE = "https://api.openai.com/v1"

_SIGN_IN_ERROR_CODES = frozenset(
    {
        "invalid_grant",
        "bad_refresh_token",
        "expired_token",
        "refresh_token_reused",
        "refresh_token_invalidated",
        "refresh_token_expired",
        "interaction_required",
        "login_required",
        "access_denied",
    }
)
_CONSENT_ERROR_CODES = frozenset({"consent_required"})


def _extract_error_code(payload: Any) -> tuple[str, str]:
    if not isinstance(payload, dict):
        return "", ""
    err = payload.get("error")
    desc = payload.get("error_description") or payload.get("message") or ""
    if isinstance(err, dict):
        code = str(err.get("code") or err.get("type") or "").strip().lower()
        msg = str(err.get("message") or desc or "").strip()
        return code, msg
    return str(err or "").strip().lower(), str(desc or "").strip()


class Renewer:
    """Base interface for renewing a vaulted :class:`Credential`."""

    name: str = "base"

    def renew(
        self,
        credential: Credential,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        raise NotImplementedError


class OAuthRefresh(Renewer):
    """Standard OAuth 2.0 ``grant_type=refresh_token`` renewer."""

    name: str = "oauth_refresh"
    _use_basic_auth: bool = True

    def _build_form(self, credential: Credential, renewal: Renewal) -> dict[str, str]:
        _ = credential
        form: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": renewal.refresh_token,
            "client_id": renewal.client_id,
        }
        if renewal.scopes:
            form["scope"] = " ".join(renewal.scopes)
        for k, v in renewal.extra_params.items():
            form[str(k)] = str(v)
        return form

    def _token_endpoint(self, renewal: Renewal) -> str:
        return renewal.token_endpoint

    def _is_sign_in_error(self, err_code: str, renewal: Renewal) -> bool:
        _ = renewal
        return err_code in _SIGN_IN_ERROR_CODES

    def _parse_token_payload(
        self,
        credential: Credential,
        renewal: Renewal,
        payload: dict[str, Any],
        now: datetime,
    ) -> Credential:
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise RenewalFailed(
                credential.provider,
                f"Token refresh for {credential.provider} did not return an access token.",
                account=credential.account,
                resource=credential.resource,
            )

        extra: dict[str, str] = {}
        if isinstance(credential.secret, Bearer):
            extra.update(credential.secret.extra)
        id_token = payload.get("id_token")
        if isinstance(id_token, str) and id_token.strip():
            extra["id_token"] = id_token.strip()

        new_refresh = payload.get("refresh_token")
        refresh_token = (
            new_refresh.strip()
            if isinstance(new_refresh, str) and new_refresh.strip()
            else renewal.refresh_token
        )

        expires_at = credential.expires_at
        expires_in = payload.get("expires_in")
        if isinstance(expires_in, (int, float)) and expires_in > 0:
            expires_at = now + timedelta(seconds=float(expires_in))
        elif isinstance(expires_in, str) and expires_in.strip().isdigit():
            expires_at = now + timedelta(seconds=float(int(expires_in.strip())))

        scopes = list(credential.scopes)
        raw_scope = payload.get("scope")
        if isinstance(raw_scope, str) and raw_scope.strip():
            scopes = raw_scope.strip().split()

        if "storage_entry_json" in extra:
            try:
                entry_obj = json.loads(extra["storage_entry_json"])
                if isinstance(entry_obj, dict):
                    tokens_obj = entry_obj.get("tokens")
                    tokens_dict = dict(tokens_obj) if isinstance(tokens_obj, dict) else {}
                    for redundant in (
                        "access_token",
                        "refresh_token",
                        "expires_at",
                        "non_expiring",
                    ):
                        tokens_dict.pop(redundant, None)
                    if extra.get("id_token"):
                        tokens_dict.pop("id_token", None)
                    rt_exp = payload.get("refresh_token_expires_in")
                    if isinstance(rt_exp, (int, float)) and rt_exp > 0:
                        tokens_dict["refresh_expires_at"] = (
                            now + timedelta(seconds=float(rt_exp))
                        ).timestamp()
                    if tokens_dict:
                        entry_obj["tokens"] = tokens_dict
                    else:
                        entry_obj.pop("tokens", None)
                    for meta_field in ("principal", "clio_id", "host_id", "root", "mode"):
                        if meta_field in credential.metadata:
                            entry_obj.pop(meta_field, None)
                    if "invalid" in credential.metadata:
                        entry_obj.pop("invalid", None)
                    if scopes:
                        entry_obj.pop("declared_scopes", None)
                    entry_obj.pop("provider", None)
                    if credential.account.startswith("account_"):
                        entry_obj.pop("kind", None)
                    if entry_obj:
                        extra["storage_entry_json"] = json.dumps(
                            entry_obj, separators=(",", ":"), sort_keys=True
                        )
                    else:
                        extra.pop("storage_entry_json", None)
            except ValueError:
                pass

        updated_renewal = renewal.model_copy(update={"refresh_token": refresh_token})
        return credential.model_copy(
            update={
                "secret": Bearer(token=access_token, extra=extra),
                "renewal": updated_renewal,
                "expires_at": expires_at,
                "rejected_at": None,
                "updated_at": now,
                "scopes": scopes,
            }
        )

    def renew(
        self,
        credential: Credential,
        *,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        renewal = credential.renewal
        if renewal is None:
            raise SignInRequired(
                credential.provider,
                f"Credential for {credential.provider} has no refresh token; sign in again.",
                account=credential.account,
                resource=credential.resource,
            )

        form = self._build_form(credential, renewal)
        endpoint = self._token_endpoint(renewal)
        headers = {"Accept": "application/json"}
        now = datetime.now(UTC)

        try:
            with httpx.Client(
                timeout=timeout_s, transport=transport, verify=tls_context()
            ) as client:
                if renewal.client_secret and self._use_basic_auth:
                    resp = client.post(
                        endpoint,
                        data=form,
                        headers=headers,
                        auth=(renewal.client_id, renewal.client_secret),
                    )
                else:
                    resp = client.post(
                        endpoint,
                        data=form,
                        headers=headers,
                    )
        except httpx.HTTPError as exc:
            raise RenewalFailed(
                credential.provider,
                f"Could not reach {credential.provider} token endpoint: {exc}",
                account=credential.account,
                resource=credential.resource,
            ) from exc

        payload: Any = None
        try:
            payload = resp.json()
        except ValueError:
            payload = None

        if resp.status_code >= 400:
            err_code, err_desc = _extract_error_code(payload)
            if err_code in _CONSENT_ERROR_CODES:
                raise ConsentRequired(
                    credential.provider,
                    err_desc or f"Additional consent is required for {credential.provider}.",
                    account=credential.account,
                    resource=credential.resource,
                )
            if self._is_sign_in_error(err_code, renewal):
                raise SignInRequired(
                    credential.provider,
                    err_desc
                    or f"Sign-in expired for {credential.provider} ({err_code}). Sign in again.",
                    account=credential.account,
                    resource=credential.resource,
                )
            detail = err_desc or err_code or f"HTTP {resp.status_code}"
            raise RenewalFailed(
                credential.provider,
                f"Token refresh failed for {credential.provider}: {detail}",
                account=credential.account,
                resource=credential.resource,
            )

        if not isinstance(payload, dict):
            raise RenewalFailed(
                credential.provider,
                f"Unexpected non-JSON token refresh response from {credential.provider}.",
                account=credential.account,
                resource=credential.resource,
            )

        err_code, err_desc = _extract_error_code(payload)
        if err_code:
            if err_code in _CONSENT_ERROR_CODES:
                raise ConsentRequired(
                    credential.provider,
                    err_desc or f"Additional consent is required for {credential.provider}.",
                    account=credential.account,
                    resource=credential.resource,
                )
            if self._is_sign_in_error(err_code, renewal):
                raise SignInRequired(
                    credential.provider,
                    err_desc or f"Sign-in expired for {credential.provider} ({err_code}).",
                    account=credential.account,
                    resource=credential.resource,
                )
            raise RenewalFailed(
                credential.provider,
                err_desc or f"Token refresh returned error {err_code!r}.",
                account=credential.account,
                resource=credential.resource,
            )

        return self._parse_token_payload(credential, renewal, payload, now)


class CodexOAuthRenewer(OAuthRefresh):
    """OpenAI ChatGPT plan OAuth renewer (``https://auth.openai.com/api/accounts/oauth/token``)."""

    name: str = "codex_oauth"

    def _token_endpoint(self, renewal: Renewal) -> str:
        return renewal.token_endpoint or CODEX_OAUTH_TOKEN_URL

    def _build_form(self, credential: Credential, renewal: Renewal) -> dict[str, str]:
        form = super()._build_form(credential, renewal)
        form.setdefault("resource", CODEX_OAUTH_RESOURCE)
        return form


class GlobusOAuthRenewer(OAuthRefresh):
    """Globus / Argonne OAuth renewer supporting nested ``other_tokens`` payloads."""

    name: str = "globus_oauth"

    def _parse_token_payload(
        self,
        credential: Credential,
        renewal: Renewal,
        payload: dict[str, Any],
        now: datetime,
    ) -> Credential:
        target = payload
        if credential.resource:
            other_tokens = payload.get("other_tokens")
            if isinstance(other_tokens, list):
                for item in other_tokens:
                    if (
                        isinstance(item, dict)
                        and str(item.get("resource_server") or "") == credential.resource
                    ):
                        target = item
                        break
        return super()._parse_token_payload(credential, renewal, target, now)


class GitHubAppOAuthRenewer(OAuthRefresh):
    """GitHub App user-to-server OAuth token renewer."""

    name: str = "github_app_oauth"
    _use_basic_auth: bool = False

    def _is_sign_in_error(self, err_code: str, renewal: Renewal) -> bool:
        if super()._is_sign_in_error(err_code, renewal):
            return True
        return err_code == "incorrect_client_credentials" and not renewal.client_secret

    def _build_form(self, credential: Credential, renewal: Renewal) -> dict[str, str]:
        form = super()._build_form(credential, renewal)
        if renewal.client_secret:
            form["client_secret"] = renewal.client_secret
        return form


_RENEWERS: dict[str, Renewer] = {}


def register_renewer(renewer: Renewer) -> None:
    """Register a renewer driver by name."""
    _RENEWERS[renewer.name] = renewer


def get_renewer(name: str | None) -> Renewer:
    """Look up a registered renewer by name, defaulting to ``oauth_refresh``."""
    key = (name or "oauth_refresh").strip().lower()
    found = _RENEWERS.get(key)
    if found is None:
        raise ValueError(f"Unknown vault renewer: {name!r}")
    return found


register_renewer(OAuthRefresh())
register_renewer(CodexOAuthRenewer())
register_renewer(GlobusOAuthRenewer())
register_renewer(GitHubAppOAuthRenewer())
