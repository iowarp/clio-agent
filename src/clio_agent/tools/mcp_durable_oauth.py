"""The MCP SDK OAuth provider and Vault-backed token storage.

Imported lazily by :func:`clio_agent.tools.mcp_runtime._oauth_provider_from_config`
(at the client factory boundary), so the MCP SDK loads only when a server needs OAuth.
"""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx2
from clio_schemas.vault import Bearer, Credential, Renewal, SignedInOrigin, Upkeep
from mcp.client.auth.exceptions import OAuthFlowError
from mcp.client.auth.oauth2 import OAuthClientProvider, TokenStorage
from mcp.client.auth.utils import credentials_match_issuer
from mcp.shared.auth import OAuthClientInformationFull, OAuthMetadata, OAuthToken

from clio_agent import paths
from clio_agent.tools.mcp_config import MCPTransportError
from clio_agent.tools.mcp_sign_in import MCPSignInNeeded
from clio_agent.vault import Vault, get_vault


def _entry_key(server_url: str, connection_id: str | None) -> str:
    conn = (connection_id or "").strip()
    if conn:
        raw = f"{server_url.strip()}\n{conn}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in conn)[:48]
        return f"{safe}_{digest}"
    digest = hashlib.sha256(server_url.strip().encode("utf-8")).hexdigest()[:24]
    return f"url_{digest}"


class VaultTokenStorage(TokenStorage):
    """MCP SDK ``TokenStorage`` + connector/server secret store backed by :class:`Vault`."""

    def __init__(
        self,
        server_url: str,
        *,
        connection_id: str | None = None,
        path: Path | None = None,
        vault: Vault | None = None,
    ) -> None:
        self.server_url = server_url.strip()
        self.connection_id = (connection_id or "").strip()
        self._path = path
        self._vault_override = vault
        self._account = _entry_key(self.server_url, self.connection_id)

    def _vault(self) -> Vault:
        if self._vault_override is not None:
            return self._vault_override
        if self._path is not None:
            try:
                default_dir = paths.secret_store_dir().resolve()
            except Exception:  # noqa: BLE001
                default_dir = None
            target_dir = self._path.parent.resolve()
            if default_dir is None or target_dir != default_dir:
                return Vault.open(target_dir, role="home")
        return get_vault()

    def _meta_secret_key(self) -> str:
        return f"mcp_oauth_meta/{self._account}"

    def _secrets_index_key(self) -> str:
        return f"mcp_secret_index/{self._account}"

    def _secret_item_key(self, name: str) -> str:
        return f"mcp_secret/{self._account}/{name}"

    def _cred_id(self) -> str:
        return f"mcp/{self._account}"

    def _load_meta(self) -> dict[str, Any]:
        raw = self._vault().secret(self._meta_secret_key())
        if not raw:
            return {}
        try:
            parsed = json.loads(raw)
        except ValueError:
            return {}
        return parsed if isinstance(parsed, dict) else {}

    def _save_meta(self, record: dict[str, Any]) -> None:
        if not record:
            self._vault().delete_secret(self._meta_secret_key())
            return
        self._vault().set_secret(self._meta_secret_key(), json.dumps(record, separators=(",", ":")))

    async def get_tokens(self) -> OAuthToken | None:
        meta = self._load_meta()
        raw_tokens = meta.get("tokens")
        if isinstance(raw_tokens, dict) and raw_tokens.get("access_token"):
            try:
                return OAuthToken.model_validate(raw_tokens)
            except Exception:  # noqa: BLE001
                pass
        # Fallback for credentials migrated directly as Vault Credential("mcp/<account>").
        vault = self._vault()
        for account in (self._account, self.connection_id, self.server_url):
            if not account:
                continue
            raw_entry = vault.store.get_entry_raw(f"mcp/{account}")
            if not raw_entry:
                continue
            try:
                cred = Credential.model_validate_json(raw_entry)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(cred.secret, Bearer) and cred.secret.token:
                expires_in: int | None = None
                if cred.expires_at is not None:
                    delta = int((cred.expires_at - datetime.now(UTC)).total_seconds())
                    expires_in = max(0, delta)
                return OAuthToken(
                    access_token=cred.secret.token,
                    token_type="Bearer",
                    expires_in=expires_in,
                    scope=" ".join(cred.scopes) if cred.scopes else None,
                    refresh_token=cred.renewal.refresh_token if cred.renewal else None,
                )
        return None

    async def set_tokens(self, tokens: OAuthToken) -> None:
        meta = self._load_meta()
        dumped = tokens.model_dump(mode="json", exclude_none=True)
        meta["tokens"] = dumped
        expires_at_dt: datetime | None = None
        if tokens.expires_in is not None:
            expiry_ts = time.time() + float(tokens.expires_in)
            meta["token_expiry"] = expiry_ts
            expires_at_dt = datetime.fromtimestamp(expiry_ts, tz=UTC)
        else:
            meta.pop("token_expiry", None)
        self._save_meta(meta)

        token_endpoint = ""
        auth_ctx = meta.get("authorization_context")
        if isinstance(auth_ctx, dict):
            md = auth_ctx.get("metadata")
            if isinstance(md, dict) and isinstance(md.get("token_endpoint"), str):
                token_endpoint = md["token_endpoint"].strip()
        client_id = "mcp"
        client_secret: str | None = None
        client_info = meta.get("client_info")
        if isinstance(client_info, dict):
            if isinstance(client_info.get("client_id"), str) and client_info["client_id"].strip():
                client_id = client_info["client_id"].strip()
            if isinstance(client_info.get("client_secret"), str) and client_info["client_secret"]:
                client_secret = client_info["client_secret"]

        renewal: Renewal | None = None
        if tokens.refresh_token and token_endpoint:
            renewal = Renewal(
                refresh_token=tokens.refresh_token,
                token_endpoint=token_endpoint,
                client_id=client_id,
                client_secret=client_secret,
                single_use=True,
                renewer="oauth_refresh",
            )
        scopes = [s for s in (tokens.scope or "").split() if s]
        cred = Credential(
            id=self._cred_id(),
            provider="mcp",
            kind="oauth",
            account=self._account,
            resource=self.server_url or None,
            secret=Bearer(token=tokens.access_token),
            renewal=renewal,
            upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
            expires_at=expires_at_dt,
            origin=SignedInOrigin(),
            updated_at=datetime.now(UTC),
            scopes=scopes,
            metadata={
                "server_url": self.server_url,
                "connection_id": self.connection_id,
            },
        )
        self._vault().put(cred)

    def has_tokens(self) -> bool:
        meta = self._load_meta()
        raw_tokens = meta.get("tokens")
        if isinstance(raw_tokens, dict) and bool(str(raw_tokens.get("access_token") or "").strip()):
            return True
        vault = self._vault()
        for account in (self._account, self.connection_id, self.server_url):
            if not account:
                continue
            raw_entry = vault.store.get_entry_raw(f"mcp/{account}")
            if not raw_entry:
                continue
            try:
                cred = Credential.model_validate_json(raw_entry)
            except Exception:  # noqa: BLE001
                continue
            if isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                return True
        return False

    def clear(self) -> None:
        vault = self._vault()
        vault.delete_secret(self._meta_secret_key())
        vault.store.delete_entry_raw(self._cred_id())

    def authorization_context(self) -> dict[str, Any] | None:
        ctx = self._load_meta().get("authorization_context")
        return ctx if isinstance(ctx, dict) else None

    def save_authorization_context(self, metadata: Mapping[str, Any], issuer: str | None) -> None:
        meta = self._load_meta()
        meta["authorization_context"] = {
            "metadata": dict(metadata),
            "issuer": str(issuer or ""),
        }
        self._save_meta(meta)

    def token_expiry(self) -> float | None:
        val = self._load_meta().get("token_expiry")
        if isinstance(val, (int, float)):
            return float(val)
        return None

    async def get_client_info(self) -> OAuthClientInformationFull | None:
        raw_client = self._load_meta().get("client_info")
        if not isinstance(raw_client, dict):
            return None
        try:
            return OAuthClientInformationFull.model_validate(raw_client)
        except Exception:  # noqa: BLE001
            return None

    async def set_client_info(self, client_info: OAuthClientInformationFull) -> None:
        meta = self._load_meta()
        meta["client_info"] = client_info.model_dump(mode="json", exclude_none=True)
        self._save_meta(meta)

    def _secret_names(self) -> list[str]:
        raw = self._vault().secret(self._secrets_index_key())
        if not raw:
            return []
        try:
            parsed = json.loads(raw)
        except ValueError:
            return []
        return (
            [str(item) for item in parsed if isinstance(item, str)]
            if isinstance(parsed, list)
            else []
        )

    def secret_values(self) -> dict[str, str]:
        vault = self._vault()
        result: dict[str, str] = {}
        for key in self._secret_names():
            val = vault.secret(self._secret_item_key(key))
            if val is not None and val != "":
                result[key] = val
        return result

    def set_secret_values(self, changes: Mapping[str, str | None]) -> None:
        vault = self._vault()
        keys = set(self._secret_names())
        for raw_key, value in changes.items():
            key = str(raw_key).strip()
            if not key:
                continue
            if value is None or not str(value).strip():
                vault.delete_secret(self._secret_item_key(key))
                keys.discard(key)
            else:
                vault.set_secret(self._secret_item_key(key), str(value))
                keys.add(key)
        if keys:
            vault.set_secret(self._secrets_index_key(), json.dumps(sorted(keys)))
        else:
            vault.delete_secret(self._secrets_index_key())

    def credential_location(self) -> dict[str, Any]:
        posture = self._vault().posture()
        return {
            "backend": posture.active_backend,
            "store_label": posture.store_label,
            "scope_key": f"mcp/{self._account}",
            "home_scope": posture.home_scope,
            "insecure_fallback": posture.active_backend == "owner_file",
            "storage_mode": posture.policy_mode,
        }


DurableFileTokenStorage = VaultTokenStorage


class DurableOAuthProvider(OAuthClientProvider):
    """Restore SDK discovery/expiry and recheck consent across client lifetimes."""

    def __init__(
        self, *, storage: VaultTokenStorage, sign_in_required: bool, **kwargs: Any
    ) -> None:
        """``sign_in_required``: refuse to start a browser flow when no tokens are saved."""
        super().__init__(storage=storage, **kwargs)
        self._durable = storage
        self._sign_in_required = sign_in_required
        self._client_metadata_url = kwargs.get("client_metadata_url")
        self._recorded_token = ""

    async def _initialize(self) -> None:
        await super()._initialize()
        saved = self._durable.authorization_context()
        if saved:
            metadata = OAuthMetadata.model_validate(saved.get("metadata"))
            issuer = str(saved.get("issuer") or metadata.issuer)
            if self.context.client_info and not credentials_match_issuer(
                self.context.client_info, issuer, self._client_metadata_url
            ):
                raise MCPTransportError(
                    "Saved OAuth client does not match the authorization server. Sign in again in CLIO"
                )
            self.context.oauth_metadata = metadata
            self.context.auth_server_url = issuer
            self.context.token_expiry_time = self._durable.token_expiry()
            if self.context.current_tokens:
                self._recorded_token = self.context.current_tokens.access_token

    def _record_authorization(self) -> None:
        tokens, metadata = self.context.current_tokens, self.context.oauth_metadata
        if (
            tokens
            and metadata
            and tokens.access_token != self._recorded_token
            and self._durable.has_tokens()
        ):
            self._durable.save_authorization_context(
                metadata.model_dump(mode="json", exclude_none=True),
                self.context.auth_server_url,
            )
            self._recorded_token = tokens.access_token

    async def async_auth_flow(
        self, request: httpx2.Request
    ) -> AsyncGenerator[httpx2.Request, httpx2.Response]:
        if self._sign_in_required and not self._durable.has_tokens():
            raise MCPSignInNeeded(self._durable.connection_id or self._durable.server_url)
        flow = super().async_auth_flow(request)
        try:
            outgoing = await anext(flow)
            while True:
                self._record_authorization()
                response = yield outgoing
                outgoing = await flow.asend(response)
        except StopAsyncIteration:
            return
        except OAuthFlowError as exc:
            if not self._sign_in_required:
                raise
            # The server no longer accepts what CLIO holds (revoked on its side, a refresh
            # refused) and only the person can sign in again: forget it, so the
            # connection reads as needing a sign-in and a connector's call waits (CN5).
            self._durable.clear()
            raise MCPSignInNeeded(self._durable.connection_id or self._durable.server_url) from exc
        finally:
            await flow.aclose()


__all__ = ["DurableFileTokenStorage", "DurableOAuthProvider", "VaultTokenStorage"]
