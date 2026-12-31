"""Child credential minters for swarm sites (OpenRouter, OpenAI, AWS STS, ChatGPT sessions)."""

from __future__ import annotations

import hashlib
import hmac
import json
import xml.etree.ElementTree as ET
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import quote, urlencode

import httpx
from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    KeyPair,
    MintedOrigin,
    RenewalFailed,
    Upkeep,
)

from clio_agent.runtime.certificates import tls_context

from .signin.loopback_pkce import ChatGPTPlanSignInFlow

__all__ = [
    "AwsFederationMinter",
    "ChatGPTSessionsMinter",
    "Minter",
    "OpenAIServiceAccountsMinter",
    "OpenRouterKeysMinter",
    "get_minter",
    "register_minter",
]


class Minter:
    """Base interface for minting and deleting per-site child credentials."""

    name: str = "base"

    def mint(
        self,
        parent: Credential,
        *,
        site_id: str,
        label: str,
        expires_at: datetime | None,
        limits: dict[str, Any] | None = None,
        host_id: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        raise NotImplementedError

    def delete(
        self,
        parent: Credential,
        child_or_ref: Credential | str,
        *,
        timeout_s: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> bool:
        raise NotImplementedError


def _parent_secret_text(parent: Credential) -> str:
    if isinstance(parent.secret, ApiKey):
        return parent.secret.key
    if isinstance(parent.secret, Bearer):
        return parent.secret.token
    raise RenewalFailed(
        parent.provider,
        f"Parent credential {parent.id!r} does not hold an API key or bearer token.",
    )


def _provider_ref_from(child_or_ref: Credential | str) -> str:
    if isinstance(child_or_ref, str):
        return child_or_ref.strip()
    if isinstance(child_or_ref.origin, MintedOrigin):
        return child_or_ref.origin.provider_ref.strip()
    return child_or_ref.metadata.get("provider_ref", "").strip()


class OpenRouterKeysMinter(Minter):
    """Mint and delete bounded OpenRouter API keys via ``/api/v1/keys``."""

    name: str = "openrouter_keys"
    BASE_URL = "https://openrouter.ai/api/v1/keys"

    def mint(
        self,
        parent: Credential,
        *,
        site_id: str,
        label: str,
        expires_at: datetime | None,
        limits: dict[str, Any] | None = None,
        host_id: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        _ = host_id
        mgmt_key = _parent_secret_text(parent)
        body: dict[str, Any] = {"name": label or f"clio-{site_id}"}
        if limits and "limit" in limits:
            body["limit"] = limits["limit"]
        if limits and "limit_reset" in limits:
            body["limit_reset"] = limits["limit_reset"]
        if expires_at is not None:
            body["expires_at"] = expires_at.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

        now = datetime.now(UTC)
        with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
            resp = client.post(
                self.BASE_URL,
                json=body,
                headers={"Authorization": f"Bearer {mgmt_key}"},
            )
            resp.raise_for_status()
            payload = resp.json()

        data = payload.get("data") if isinstance(payload, dict) else None
        key_val = str(
            payload.get("key") or (data.get("key") if isinstance(data, dict) else "") or ""
        ).strip()
        key_hash = str(
            (data.get("hash") if isinstance(data, dict) else "") or payload.get("hash") or ""
        ).strip()
        if not key_val:
            raise RenewalFailed("openrouter", "OpenRouter key mint response omitted the key.")

        return Credential(
            id=f"openrouter/{parent.account}",
            provider="openrouter",
            kind="api_key",
            account=parent.account,
            secret=ApiKey(key=key_val),
            upkeep=Upkeep.NOTHING,
            expires_at=expires_at,
            origin=MintedOrigin(parent_id=parent.id, provider_ref=key_hash),
            updated_at=now,
            metadata={"site_id": site_id, "provider_ref": key_hash},
        )

    def delete(
        self,
        parent: Credential,
        child_or_ref: Credential | str,
        *,
        timeout_s: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> bool:
        ref = _provider_ref_from(child_or_ref)
        if not ref:
            return False
        mgmt_key = _parent_secret_text(parent)
        try:
            with httpx.Client(
                timeout=timeout_s, transport=transport, verify=tls_context()
            ) as client:
                resp = client.delete(
                    f"{self.BASE_URL}/{quote(ref, safe='')}",
                    headers={"Authorization": f"Bearer {mgmt_key}"},
                )
            return resp.status_code in {200, 202, 204, 404}
        except httpx.HTTPError:
            return False


class OpenAIServiceAccountsMinter(Minter):
    """Mint and delete per-site OpenAI project service accounts."""

    name: str = "openai_service_accounts"
    BASE_URL = "https://api.openai.com/v1/organization/projects"

    def mint(
        self,
        parent: Credential,
        *,
        site_id: str,
        label: str,
        expires_at: datetime | None,
        limits: dict[str, Any] | None = None,
        host_id: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        _ = host_id
        admin_key = _parent_secret_text(parent)
        project_id = str(
            (limits or {}).get("project_id") or parent.metadata.get("project_id") or ""
        ).strip()
        if not project_id:
            raise RenewalFailed(
                "openai",
                "OpenAI service account minting requires project_id in metadata or limits.",
            )

        now = datetime.now(UTC)
        url = f"{self.BASE_URL}/{quote(project_id, safe='')}/service_accounts"
        with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
            resp = client.post(
                url,
                json={"name": label or f"clio-{site_id}"},
                headers={"Authorization": f"Bearer {admin_key}"},
            )
            resp.raise_for_status()
            payload = resp.json()

        sa_id = str(payload.get("id") or "").strip()
        api_key_obj = payload.get("api_key") or {}
        key_val = str(
            (api_key_obj.get("value") if isinstance(api_key_obj, dict) else "") or ""
        ).strip()
        if not key_val or not sa_id:
            raise RenewalFailed(
                "openai", "OpenAI service account mint response omitted api_key.value or id."
            )

        return Credential(
            id=f"openai/{parent.account}",
            provider="openai",
            kind="api_key",
            account=parent.account,
            secret=ApiKey(key=key_val),
            upkeep=Upkeep.NOTHING,
            expires_at=expires_at,
            origin=MintedOrigin(parent_id=parent.id, provider_ref=f"{project_id}/{sa_id}"),
            updated_at=now,
            metadata={
                "site_id": site_id,
                "project_id": project_id,
                "provider_ref": f"{project_id}/{sa_id}",
            },
        )

    def delete(
        self,
        parent: Credential,
        child_or_ref: Credential | str,
        *,
        timeout_s: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> bool:
        ref = _provider_ref_from(child_or_ref)
        if "/" not in ref:
            return False
        project_id, sa_id = ref.split("/", 1)
        admin_key = _parent_secret_text(parent)
        url = (
            f"{self.BASE_URL}/{quote(project_id, safe='')}/service_accounts/{quote(sa_id, safe='')}"
        )
        try:
            with httpx.Client(
                timeout=timeout_s, transport=transport, verify=tls_context()
            ) as client:
                resp = client.delete(url, headers={"Authorization": f"Bearer {admin_key}"})
            return resp.status_code in {200, 202, 204, 404}
        except httpx.HTTPError:
            return False


def _hmac_sha256(key: bytes, msg: str) -> bytes:
    return hmac.new(key, msg.encode("utf-8"), hashlib.sha256).digest()


def _sigv4_headers(
    *,
    method: str,
    host: str,
    region: str,
    service: str,
    body: str,
    access_key: str,
    secret_key: str,
    session_token: str | None,
    now: datetime,
) -> dict[str, str]:
    amz_date = now.strftime("%Y%m%dT%H%M%SZ")
    date_stamp = now.strftime("%Y%m%d")
    payload_hash = hashlib.sha256(body.encode("utf-8")).hexdigest()

    headers: dict[str, str] = {
        "content-type": "application/x-www-form-urlencoded; charset=utf-8",
        "host": host,
        "x-amz-date": amz_date,
    }
    if session_token:
        headers["x-amz-security-token"] = session_token

    signed_keys = sorted(headers)
    canonical_headers = "".join(f"{k}:{headers[k]}\n" for k in signed_keys)
    signed_headers = ";".join(signed_keys)
    canonical_request = "\n".join(
        [method, "/", "", canonical_headers, signed_headers, payload_hash]
    )
    scope = f"{date_stamp}/{region}/{service}/aws4_request"
    string_to_sign = "\n".join(
        [
            "AWS4-HMAC-SHA256",
            amz_date,
            scope,
            hashlib.sha256(canonical_request.encode("utf-8")).hexdigest(),
        ]
    )

    k_date = _hmac_sha256(f"AWS4{secret_key}".encode("utf-8"), date_stamp)
    k_region = _hmac_sha256(k_date, region)
    k_service = _hmac_sha256(k_region, service)
    k_signing = _hmac_sha256(k_service, "aws4_request")
    signature = hmac.new(k_signing, string_to_sign.encode("utf-8"), hashlib.sha256).hexdigest()

    out = {
        "Content-Type": headers["content-type"],
        "X-Amz-Date": amz_date,
        "Authorization": (
            f"AWS4-HMAC-SHA256 Credential={access_key}/{scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
    }
    if session_token:
        out["X-Amz-Security-Token"] = session_token
    return out


class AwsFederationMinter(Minter):
    """Mint temporary S3 credentials via AWS STS ``GetFederationToken`` (pure SigV4, no boto3)."""

    name: str = "aws_federation"

    def mint(
        self,
        parent: Credential,
        *,
        site_id: str,
        label: str,
        expires_at: datetime | None,
        limits: dict[str, Any] | None = None,
        host_id: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        _ = host_id
        if not isinstance(parent.secret, KeyPair):
            raise RenewalFailed(
                "s3", "AWS federation minting requires a KeyPair parent credential."
            )

        now = datetime.now(UTC)
        max_seconds = 36 * 3600
        min_seconds = 900
        duration = max_seconds
        if expires_at is not None:
            requested = int((expires_at.astimezone(UTC) - now).total_seconds())
            duration = max(min_seconds, min(max_seconds, requested))

        region = parent.secret.region or "us-east-1"
        host = f"sts.{region}.amazonaws.com"
        safe_name = "".join(
            ch if ch.isalnum() or ch in "+=,.@_-" else "-" for ch in (label or site_id)
        )
        fed_name = (safe_name or "clio-site")[:32]
        if len(fed_name) < 2:
            fed_name = "clio"

        policy = (limits or {}).get(
            "policy",
            {
                "Version": "2012-10-17",
                "Statement": [{"Effect": "Allow", "Action": "s3:*", "Resource": "*"}],
            },
        )
        policy_str = policy if isinstance(policy, str) else json.dumps(policy)
        params = {
            "Action": "GetFederationToken",
            "Version": "2011-06-15",
            "Name": fed_name,
            "DurationSeconds": str(duration),
            "Policy": policy_str,
        }
        body = urlencode(params)
        headers = _sigv4_headers(
            method="POST",
            host=host,
            region=region,
            service="sts",
            body=body,
            access_key=parent.secret.access_key_id,
            secret_key=parent.secret.secret_access_key,
            session_token=parent.secret.session_token,
            now=now,
        )

        with httpx.Client(timeout=timeout_s, transport=transport, verify=tls_context()) as client:
            resp = client.post(f"https://{host}/", content=body, headers=headers)
            resp.raise_for_status()
            xml_text = resp.text

        root = ET.fromstring(xml_text)

        def _find_text(tag: str) -> str:
            for elem in root.iter():
                if elem.tag.endswith(tag) and elem.text:
                    return elem.text.strip()
            return ""

        ak = _find_text("AccessKeyId")
        sk = _find_text("SecretAccessKey")
        st = _find_text("SessionToken")
        exp_raw = _find_text("Expiration")
        fed_id = _find_text("FederatedUserId")
        if not ak or not sk or not st:
            raise RenewalFailed("s3", "AWS STS GetFederationToken response omitted credentials.")

        actual_exp = now + timedelta(seconds=duration)
        if exp_raw:
            try:
                actual_exp = datetime.fromisoformat(exp_raw.replace("Z", "+00:00")).astimezone(UTC)
            except ValueError:
                pass

        return Credential(
            id=f"s3/{parent.account}",
            provider="s3",
            kind="key_pair",
            account=parent.account,
            secret=KeyPair(
                access_key_id=ak,
                secret_access_key=sk,
                session_token=st,
                region=parent.secret.region,
                endpoint_url=parent.secret.endpoint_url,
            ),
            upkeep=Upkeep.NOTHING,
            expires_at=actual_exp,
            origin=MintedOrigin(parent_id=parent.id, provider_ref=fed_id),
            updated_at=now,
            metadata={"site_id": site_id, "provider_ref": fed_id},
        )

    def delete(
        self,
        parent: Credential,
        child_or_ref: Credential | str,
        *,
        timeout_s: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> bool:
        _ = (parent, child_or_ref, timeout_s, transport)
        # AWS STS federated credentials expire automatically and cannot be individually deleted.
        return False


class ChatGPTSessionsMinter(Minter):
    """Mint an independent ChatGPT plan OAuth session for a remote site using ``id_token_hint``."""

    name: str = "chatgpt_sessions"

    def __init__(
        self,
        *,
        authorize_redirect: Callable[[str], str] | None = None,
    ) -> None:
        self._authorize_redirect = authorize_redirect

    def mint(
        self,
        parent: Credential,
        *,
        site_id: str,
        label: str,
        expires_at: datetime | None,
        limits: dict[str, Any] | None = None,
        host_id: str = "",
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
    ) -> Credential:
        _ = (label, expires_at)
        issued_client_id = parent.metadata.get("issued_client_id") or (
            parent.renewal.client_id if parent.renewal is not None else None
        )
        id_token_hint = (
            parent.secret.extra.get("id_token") if isinstance(parent.secret, Bearer) else None
        )
        handler = (limits or {}).get("authorize_redirect") or self._authorize_redirect

        flow = ChatGPTPlanSignInFlow(
            host_id=host_id or f"site-{site_id}",
            issued_client_id=issued_client_id,
            id_token_hint=id_token_hint,
            start_listener=handler is None,
            timeout_s=timeout_s,
            transport=transport,
        )
        step = flow.start()
        if callable(handler):
            redirect_url = str(handler(step.url))
            child = flow.exchange_redirect_url(redirect_url)
        else:
            child = flow.wait_for_callback(timeout_s=float((limits or {}).get("timeout_s", 180.0)))

        meta = dict(child.metadata)
        meta["site_id"] = site_id
        return child.model_copy(
            update={
                "upkeep": Upkeep.ITSELF,
                "origin": MintedOrigin(
                    parent_id=parent.id,
                    provider_ref=meta.get("ext_agent_host_id", site_id),
                ),
                "metadata": meta,
            }
        )

    def delete(
        self,
        parent: Credential,
        child_or_ref: Credential | str,
        *,
        timeout_s: float = 15.0,
        transport: httpx.BaseTransport | None = None,
    ) -> bool:
        _ = (parent, child_or_ref, timeout_s, transport)
        # Site revokes its own Codex session via revoke_credential during release().
        return True


_MINTERS: dict[str, Minter] = {}


def register_minter(minter: Minter) -> None:
    """Register a child credential minter by name."""
    _MINTERS[minter.name] = minter


def get_minter(name: str) -> Minter:
    """Look up a registered minter by name."""
    found = _MINTERS.get(name.strip().lower())
    if found is None:
        raise ValueError(f"Unknown vault minter: {name!r}")
    return found


register_minter(OpenRouterKeysMinter())
register_minter(OpenAIServiceAccountsMinter())
register_minter(AwsFederationMinter())
register_minter(ChatGPTSessionsMinter())
