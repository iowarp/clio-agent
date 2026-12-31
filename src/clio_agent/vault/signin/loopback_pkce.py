"""OAuth 2.0 Authorization Code + PKCE (S256) sign-in flow and OpenAI ChatGPT plan flow."""

from __future__ import annotations

import base64
import hashlib
import html
import json
import secrets
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlencode, urlparse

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

from ..renew import CODEX_OAUTH_RESOURCE, CODEX_OAUTH_TOKEN_URL
from . import SignInFlow, SignInStep

__all__ = [
    "CHATGPT_AUTHORIZE_URL",
    "CHATGPT_DYNAMIC_CLIENT_ID",
    "CHATGPT_OAUTH_SCOPE",
    "ChatGPTPlanSignInFlow",
    "LoopbackPkceSignInFlow",
    "decode_jwt_claims",
    "generate_pkce_pair",
]

CHATGPT_AUTHORIZE_URL = "https://auth.openai.com/api/accounts/authorize"
CHATGPT_OAUTH_SCOPE = (
    "openid profile email offline_access resource.invoke chatgpt.tokens.use.direct"
)
CHATGPT_DYNAMIC_CLIENT_ID = "dynamic_agent_client"


def generate_pkce_pair() -> tuple[str, str]:
    """Generate a RFC 7636 ``(code_verifier, code_challenge)`` pair using ``S256``."""
    verifier = secrets.token_urlsafe(48)
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


def decode_jwt_claims(token: str) -> dict[str, Any]:
    """Decode non-secret JWT payload claims without signature verification."""
    parts = token.split(".")
    if len(parts) < 2:
        return {}
    payload_b64 = parts[1]
    padding = "=" * ((4 - len(payload_b64) % 4) % 4)
    try:
        raw = base64.urlsafe_b64decode(payload_b64 + padding)
        data = json.loads(raw.decode("utf-8"))
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


class LoopbackPkceSignInFlow(SignInFlow):
    """OAuth 2.0 Authorization Code + PKCE flow with 127.0.0.1 callback and manual redirect paste."""

    def __init__(
        self,
        *,
        provider: str,
        kind: str = "oauth",
        authorize_url: str,
        token_url: str,
        client_id: str,
        client_secret: str | None = None,
        scopes: tuple[str, ...] = (),
        redirect_path: str = "/auth/callback",
        redirect_port: int = 0,
        account: str = "default",
        resource: str | None = None,
        renewer: str = "oauth_refresh",
        single_use: bool = False,
        refresh_ends_old_secret: bool = False,
        renew_margin_s: int = 300,
        extra_authorize_params: dict[str, str] | None = None,
        extra_token_params: dict[str, str] | None = None,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        start_listener: bool = False,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        super().__init__(provider=provider, kind=kind, on_complete=on_complete)
        self.authorize_url = authorize_url
        self.token_url = token_url
        self.client_id = client_id
        self.client_secret = client_secret
        self.scopes = scopes
        self.redirect_path = redirect_path if redirect_path.startswith("/") else f"/{redirect_path}"
        self.redirect_port = redirect_port
        self.account = account
        self.resource = resource
        self.renewer = renewer
        self.single_use = single_use
        self.refresh_ends_old_secret = refresh_ends_old_secret
        self.renew_margin_s = renew_margin_s
        self.extra_authorize_params = dict(extra_authorize_params or {})
        self.extra_token_params = dict(extra_token_params or {})
        self.timeout_s = timeout_s
        self.transport = transport
        self.start_listener = start_listener

        self._verifier, self._challenge = generate_pkce_pair()
        self._state = secrets.token_urlsafe(24)
        self._redirect_uri: str = ""
        self._server: ThreadingHTTPServer | None = None
        self._server_thread: threading.Thread | None = None
        self._callback_event = threading.Event()
        self._callback_query: dict[str, list[str]] = {}

    @property
    def state(self) -> str:
        return self._state

    @property
    def redirect_uri(self) -> str:
        return self._redirect_uri

    def _start_loopback_server(self) -> int:
        flow = self

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802
                parsed = urlparse(self.path)
                if parsed.path != flow.redirect_path:
                    self.send_response(404)
                    self.end_headers()
                    return
                flow._callback_query = parse_qs(parsed.query, keep_blank_values=False)
                flow._callback_event.set()
                body = (
                    "<!doctype html><html><body>"
                    f"<h2>CLIO sign-in received for {html.escape(flow.provider)}.</h2>"
                    "<p>You may close this browser tab.</p>"
                    "</body></html>"
                ).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def log_message(self, format: str, *args: object) -> None:  # noqa: A002
                return

        server = ThreadingHTTPServer(("127.0.0.1", self.redirect_port), _CallbackHandler)
        port = int(server.server_address[1])
        thread = threading.Thread(
            target=server.serve_forever,
            kwargs={"poll_interval": 0.1},
            daemon=True,
        )
        thread.start()
        self._server = server
        self._server_thread = thread
        return port

    def close(self) -> None:
        """Stop the local loopback HTTP server if running."""
        if self._server is not None:
            try:
                self._server.shutdown()
                self._server.server_close()
            finally:
                self._server = None
                self._server_thread = None

    def _authorize_params(self) -> dict[str, str]:
        params: dict[str, str] = {
            "response_type": "code",
            "client_id": self.client_id,
            "redirect_uri": self._redirect_uri,
            "code_challenge": self._challenge,
            "code_challenge_method": "S256",
            "state": self._state,
        }
        if self.scopes:
            params["scope"] = " ".join(self.scopes)
        params.update(self.extra_authorize_params)
        return params

    def start(self) -> SignInStep:
        if self.start_listener:
            port = self._start_loopback_server()
        else:
            port = self.redirect_port or 1455
        self._redirect_uri = f"http://127.0.0.1:{port}{self.redirect_path}"
        url = f"{self.authorize_url}?{urlencode(self._authorize_params())}"
        return SignInStep(
            kind="browser_url",
            url=url,
            instructions=(
                f"Open this URL in your browser to sign in to {self.provider}, "
                "or paste the final redirect URL if signing in from another machine."
            ),
            metadata={"redirect_uri": self._redirect_uri, "state": self._state},
        )

    def wait_for_callback(self, *, timeout_s: float = 300.0) -> Credential:
        """Wait for the local 127.0.0.1 callback server to receive the redirect and exchange it."""
        try:
            if not self._callback_event.wait(timeout=timeout_s):
                raise SignInRequired(
                    self.provider,
                    f"Timed out waiting for {self.provider} browser sign-in callback.",
                )
            return self._exchange_query(self._callback_query)
        finally:
            self.close()

    def exchange_redirect_url(self, pasted_url: str) -> Credential:
        """Complete sign-in by pasting the full redirect URL from a remote browser."""
        try:
            parsed = urlparse(pasted_url.strip())
            query = parse_qs(parsed.query, keep_blank_values=False)
            return self._exchange_query(query)
        finally:
            self.close()

    def _effective_client_id(self, query: dict[str, list[str]]) -> str:
        _ = query
        return self.client_id

    def _build_token_form(
        self,
        *,
        code: str,
        client_id: str,
    ) -> dict[str, str]:
        form: dict[str, str] = {
            "grant_type": "authorization_code",
            "code": code,
            "redirect_uri": self._redirect_uri,
            "client_id": client_id,
            "code_verifier": self._verifier,
        }
        form.update(self.extra_token_params)
        return form

    def _build_credential(
        self,
        payload: dict[str, Any],
        *,
        client_id: str,
        now: datetime,
    ) -> Credential:
        access_token = str(payload.get("access_token") or "").strip()
        if not access_token:
            raise SignInRequired(
                self.provider,
                f"Token exchange for {self.provider} did not return an access token.",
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
                token_endpoint=self.token_url,
                client_id=client_id,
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
        return Credential(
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

    def _exchange_query(self, query: dict[str, list[str]]) -> Credential:
        err = (query.get("error") or [""])[0].strip()
        if err:
            desc = (query.get("error_description") or [err])[0].strip()
            raise SignInRequired(
                self.provider,
                f"Browser sign-in failed for {self.provider}: {desc}",
            )

        returned_state = (query.get("state") or [""])[0].strip()
        if returned_state != self._state:
            raise SignInRequired(
                self.provider,
                f"OAuth state mismatch during {self.provider} sign-in.",
            )

        code = (query.get("code") or [""])[0].strip()
        if not code:
            raise SignInRequired(
                self.provider,
                f"Callback for {self.provider} did not include an authorization code.",
            )

        client_id = self._effective_client_id(query)
        form = self._build_token_form(code=code, client_id=client_id)
        now = datetime.now(UTC)

        with httpx.Client(
            timeout=self.timeout_s, transport=self.transport, verify=tls_context()
        ) as client:
            if self.client_secret is not None:
                resp = client.post(
                    self.token_url,
                    data=form,
                    headers={"Accept": "application/json"},
                    auth=(client_id, self.client_secret),
                )
            else:
                resp = client.post(
                    self.token_url,
                    data=form,
                    headers={"Accept": "application/json"},
                )
            resp.raise_for_status()
            payload: Any = resp.json()

        if not isinstance(payload, dict):
            raise SignInRequired(
                self.provider,
                f"Unexpected non-JSON token exchange response from {self.provider}.",
            )

        cred = self._build_credential(payload, client_id=client_id, now=now)
        return self._finish(cred)


class ChatGPTPlanSignInFlow(LoopbackPkceSignInFlow):
    """OpenAI ChatGPT plan OAuth flow (``dynamic_agent_client`` + ``issued_client_id``)."""

    def __init__(
        self,
        *,
        host_id: str,
        issued_client_id: str | None = None,
        id_token_hint: str | None = None,
        agent_name_hint: str = "CLIO",
        redirect_port: int = 0,
        start_listener: bool = False,
        timeout_s: float = 30.0,
        transport: httpx.BaseTransport | None = None,
        on_complete: Callable[[Credential], None] | None = None,
    ) -> None:
        self._host_id = host_id
        self._issued_client_id = (issued_client_id or "").strip() or None
        self._id_token_hint = (id_token_hint or "").strip() or None
        self._agent_name_hint = agent_name_hint

        extra_auth: dict[str, str] = {
            "resource": CODEX_OAUTH_RESOURCE,
            "ext_agent_host_id": host_id,
        }
        if self._issued_client_id is None:
            extra_auth["agent_name_hint"] = agent_name_hint
        if self._id_token_hint is not None:
            extra_auth["id_token_hint"] = self._id_token_hint

        super().__init__(
            provider="codex",
            kind="chatgpt_plan",
            authorize_url=CHATGPT_AUTHORIZE_URL,
            token_url=CODEX_OAUTH_TOKEN_URL,
            client_id=self._issued_client_id or CHATGPT_DYNAMIC_CLIENT_ID,
            scopes=tuple(CHATGPT_OAUTH_SCOPE.split()),
            redirect_path="/auth/callback",
            redirect_port=redirect_port,
            renewer="codex_oauth",
            single_use=True,
            refresh_ends_old_secret=False,
            renew_margin_s=600,
            extra_authorize_params=extra_auth,
            extra_token_params={"resource": CODEX_OAUTH_RESOURCE},
            timeout_s=timeout_s,
            transport=transport,
            start_listener=start_listener,
            on_complete=on_complete,
        )

    def _effective_client_id(self, query: dict[str, list[str]]) -> str:
        callback_cid = (query.get("client_id") or [""])[0].strip()
        if callback_cid:
            return callback_cid
        if self._issued_client_id:
            return self._issued_client_id
        return self.client_id

    def _build_credential(
        self,
        payload: dict[str, Any],
        *,
        client_id: str,
        now: datetime,
    ) -> Credential:
        issued = str(payload.get("client_id") or "").strip() or client_id
        cred = super()._build_credential(payload, client_id=issued, now=now)

        metadata = dict(cred.metadata)
        metadata["issued_client_id"] = issued
        metadata["ext_agent_host_id"] = self._host_id

        account = cred.account
        id_token = cred.secret.extra.get("id_token", "") if isinstance(cred.secret, Bearer) else ""
        if id_token:
            claims = decode_jwt_claims(id_token)
            email = str(claims.get("email") or "").strip()
            if email:
                metadata["email"] = email
                account = email
            auth_claim = claims.get("https://api.openai.com/auth")
            if isinstance(auth_claim, dict):
                acct_id = str(auth_claim.get("chatgpt_account_id") or "").strip()
                plan_type = str(auth_claim.get("chatgpt_plan_type") or "").strip()
                if acct_id:
                    metadata["chatgpt_account_id"] = acct_id
                    if account == "default":
                        account = acct_id
                if plan_type:
                    metadata["plan_type"] = plan_type

        updated_renewal = (
            cred.renewal.model_copy(
                update={
                    "client_id": issued,
                    "extra_params": {"resource": CODEX_OAUTH_RESOURCE},
                }
            )
            if cred.renewal is not None
            else None
        )
        return cred.model_copy(
            update={
                "id": f"codex/{account}",
                "account": account,
                "renewal": updated_renewal,
                "metadata": metadata,
            }
        )
