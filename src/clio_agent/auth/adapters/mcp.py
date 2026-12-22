"""Thin wildcard adapter for MCP server authentication (OAuth redirect or bearer/API secret)."""

from __future__ import annotations

import asyncio
from typing import Any

from clio_agent.auth.adapter import (
    AuthProviderAdapter,
    FlowBeginContext,
    FlowExchangeContext,
    ProbeContext,
)
from clio_agent.auth.types import (
    AuthAdapterSpec,
    AuthError,
    AuthSubjectKey,
    BegunFlow,
    CredentialFieldSpec,
    ProbeAuthRejected,
    ProbeOutcome,
    ProbeReady,
    StoredCredentialBundle,
)
from clio_agent.vault import Vault


class McpAuthAdapter(AuthProviderAdapter):
    """Wildcard adapter covering every remote MCP server (`mcp:<mode>:<server_name>`)."""

    def __init__(self) -> None:
        self._spec = AuthAdapterSpec(
            domain="mcp",
            provider_id="*",
            display_name="MCP Server",
            methods=("redirect_oauth", "api_key"),
            secret_key_prefix="mcp/",
            export_class="never",
            requires_data_access_guard=False,
            supports_sign_out=True,
            fields=(
                CredentialFieldSpec(
                    name="api_key",
                    label="Bearer token / API key",
                    field_type="password",
                    required=True,
                ),
            ),
        )

    @property
    def spec(self) -> AuthAdapterSpec:
        return self._spec

    def _secret_key(self, key: AuthSubjectKey) -> str:
        if key.provider_id == "secret":
            return f"mcp_secret/{key.account_key}"
        return f"mcp/{key.account_key}"

    def load_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any
    ) -> StoredCredentialBundle | None:
        del app
        sk = self._secret_key(key)
        if key.provider_id == "secret":
            val = store.secret(sk)
            if val is not None:
                return StoredCredentialBundle(
                    secret_key=sk,
                    payload={"server": key.account_key},
                    access_token=val,
                    account_label=key.account_key,
                )
            for name in store.list_secret_names():
                if name.startswith(f"{sk}/"):
                    return StoredCredentialBundle(
                        secret_key=name,
                        payload={"server": key.account_key},
                        account_label=key.account_key,
                    )
            return None
        if store.store.get_entry_raw(sk) is not None or store.secret(sk) is not None:
            return StoredCredentialBundle(
                secret_key=sk,
                payload={"server": key.account_key},
                account_label=key.account_key,
            )
        return None

    def save_credential(
        self, key: AuthSubjectKey, store: Vault, app: Any, bundle: StoredCredentialBundle
    ) -> None:
        del app
        if key.provider_id == "secret" and bundle.access_token:
            store.set_secret(self._secret_key(key), bundle.access_token)

    def delete_credential(self, key: AuthSubjectKey, store: Vault, app: Any) -> None:
        del app
        sk = self._secret_key(key)
        if key.provider_id == "secret":
            store.delete_secret(sk)
            for name in list(store.list_secret_names()):
                if name.startswith(f"{sk}/"):
                    store.delete_secret(name)
        else:
            store.sign_out(sk)
            for name in list(store.list_secret_names()):
                if name.startswith(f"mcp_meta/{key.account_key}") or name.startswith(
                    f"mcp_secret/{key.account_key}/"
                ):
                    store.delete_secret(name)

    def begin_flow(self, ctx: FlowBeginContext) -> BegunFlow:
        if ctx.key.provider_id == "secret" or ctx.method == "api_key":
            return BegunFlow(
                flow_id=f"mcp-secret:{ctx.key.account_key}",
                method="api_key",
                instructions=f"Enter the access token for MCP server {ctx.key.account_key}.",
            )
        sign_ins = getattr(getattr(ctx.app, "state", None), "mcp_sign_ins", None)
        if sign_ins is None:
            raise AuthError(
                "MCP OAuth sign-in is not initialized on this server.",
                status_code=503,
                error_code="mcp_unavailable",
            )
        redirect_uri = str(
            ctx.redirect_uri or ctx.params.get("redirect_uri") or "http://localhost/clio-mcp-return"
        )
        # Run coroutine cleanly from worker thread against main loop when needed.
        loop = getattr(getattr(ctx.app, "state", None), "_loop", None)
        coro = sign_ins.start(
            ctx.key.account_key,
            redirect_uri,
            client_id=str(ctx.params.get("client_id") or ""),
            client_secret=str(ctx.params.get("client_secret") or ""),
            client_metadata_url=ctx.params.get("client_metadata_url"),
        )
        if loop is not None and loop.is_running():
            pub = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=25)
        else:
            pub = asyncio.run(coro)
        return BegunFlow(
            flow_id=str(pub.get("flow_id") or ""),
            method="redirect_oauth",
            authorization_url=str(pub.get("authorization_url") or ""),
            loopback=False,
            expires_in_s=300.0,
            instructions=f"Continue in your browser to authorize MCP server {ctx.key.account_key}.",
            secret_state={"mcp_flow_id": str(pub.get("flow_id") or "")},
        )

    def exchange_flow(self, ctx: FlowExchangeContext) -> StoredCredentialBundle:
        if ctx.key.provider_id == "secret" or ctx.method == "api_key":
            token = str(
                ctx.input_data.get("api_key")
                or ctx.input_data.get("token")
                or ctx.input_data.get("value")
                or ""
            ).strip()
            if not token:
                raise AuthError(
                    "An access token or API key is required.",
                    status_code=400,
                    error_code="invalid_request",
                )
            return StoredCredentialBundle(
                secret_key=self._secret_key(ctx.key),
                payload={"server": ctx.key.account_key},
                access_token=token,
                account_label=ctx.key.account_key,
            )

        sign_ins = getattr(getattr(ctx.app, "state", None), "mcp_sign_ins", None)
        if sign_ins is None:
            raise AuthError(
                "MCP OAuth sign-in is not initialized on this server.",
                status_code=503,
                error_code="mcp_unavailable",
            )
        mcp_flow_id = str(ctx.secret_state.get("mcp_flow_id") or ctx.flow_id)
        code = str(ctx.input_data.get("code") or ctx.input_data.get("authorization_code") or "")
        state = str(ctx.input_data.get("state") or "")
        error = str(ctx.input_data.get("error") or "")
        error_description = str(ctx.input_data.get("error_description") or "")

        loop = getattr(getattr(ctx.app, "state", None), "_loop", None)
        coro = sign_ins.complete(
            mcp_flow_id,
            code=code,
            state=state,
            error=error,
            error_description=error_description,
        )
        if loop is not None and loop.is_running():
            pub = asyncio.run_coroutine_threadsafe(coro, loop).result(timeout=30)
        else:
            pub = asyncio.run(coro)
        if pub.get("state") == "failed":
            raise AuthError(
                str(pub.get("error") or "MCP sign-in failed."),
                status_code=401,
                error_code="mcp_auth_failed",
            )
        return StoredCredentialBundle(
            secret_key=self._secret_key(ctx.key),
            payload={"server": ctx.key.account_key, "tools": pub.get("tools", [])},
            account_label=ctx.key.account_key,
        )

    async def probe(self, ctx: ProbeContext) -> ProbeOutcome:
        if ctx.bundle is None:
            return ProbeAuthRejected(f"MCP server {ctx.key.account_key} is signed out.")
        tools = ctx.bundle.payload.get("tools")
        if isinstance(tools, list):
            return ProbeReady(
                account_label=ctx.key.account_key,
                extra={"tools_count": len(tools)},
            )
        return ProbeReady(account_label=ctx.key.account_key)
