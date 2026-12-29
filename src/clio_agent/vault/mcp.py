"""How an MCP connection's sign-in and typed secrets are laid out in the vault.

One connection (a server URL, plus a saved connection name when there is one) owns:

- ``mcp_oauth_meta/<account>``: the SDK's tokens, their absolute expiry, the validated
  authorization context and the registered client, as one JSON named secret;
- ``mcp/<account>``: the sign-in as a vault :class:`Credential`, renewable when a refresh
  token and token endpoint are known;
- ``mcp_secret/<account>/<name>`` and ``mcp_secret_index/<account>``: values the person typed
  for the connection.

The MCP token storage and the one-time migration both use these helpers, so a migrated
connection is read exactly as one signed in after the upgrade.
"""

from __future__ import annotations

import hashlib
from collections.abc import Mapping
from datetime import datetime
from typing import Any

from clio_schemas.vault import Bearer, Credential, Renewal, SignedInOrigin, Upkeep


def mcp_account_key(server_url: str, connection_id: str | None) -> str:
    """The vault account for one MCP connection."""
    conn = (connection_id or "").strip()
    if conn:
        raw = f"{server_url.strip()}\n{conn}"
        digest = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]
        safe = "".join(ch if ch.isalnum() or ch in "._-" else "_" for ch in conn)[:48]
        return f"{safe}_{digest}"
    digest = hashlib.sha256(server_url.strip().encode("utf-8")).hexdigest()[:24]
    return f"url_{digest}"


def mcp_meta_key(account: str) -> str:
    return f"mcp_oauth_meta/{account}"


def mcp_secret_index_key(account: str) -> str:
    return f"mcp_secret_index/{account}"


def mcp_secret_item_key(account: str, name: str) -> str:
    return f"mcp_secret/{account}/{name}"


def mcp_credential_id(account: str) -> str:
    return f"mcp/{account}"


def mcp_credential(
    *,
    server_url: str,
    connection_id: str,
    meta: Mapping[str, Any],
    access_token: str,
    refresh_token: str | None,
    scope: str | None,
    expires_at: datetime | None,
    now: datetime,
) -> Credential:
    """The vault credential for a connection's sign-in, renewable when ``meta`` allows it."""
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
    if refresh_token and token_endpoint:
        renewal = Renewal(
            refresh_token=refresh_token,
            token_endpoint=token_endpoint,
            client_id=client_id,
            client_secret=client_secret,
            single_use=True,
            renewer="oauth_refresh",
        )
    account = mcp_account_key(server_url, connection_id)
    extra: dict[str, str] = {}
    if refresh_token and renewal is None:
        extra["refresh_token"] = refresh_token
    return Credential(
        id=mcp_credential_id(account),
        provider="mcp",
        kind="oauth",
        account=account,
        resource=server_url or None,
        secret=Bearer(token=access_token, extra=extra),
        renewal=renewal,
        upkeep=Upkeep.ITSELF if renewal is not None else Upkeep.NOTHING,
        expires_at=expires_at,
        origin=SignedInOrigin(),
        updated_at=now,
        scopes=[s for s in (scope or "").split() if s],
        metadata={"server_url": server_url, "connection_id": connection_id},
    )
