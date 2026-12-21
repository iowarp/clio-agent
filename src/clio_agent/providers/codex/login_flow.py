"""Stateful Codex sign-in orchestrator backed by ``clio_agent.vault``.

Delegates the ChatGPT plan usage OAuth flow (PKCE, ``dynamic_agent_client`` on
first sign-in, saved ``issued_client_id`` + ``id_token_hint`` on re-sign-in,
loopback on ``127.0.0.1`` and pasted-redirect fallback) to
:class:`~clio_agent.vault.signin.loopback_pkce.ChatGPTPlanSignInFlow`.
"""

from __future__ import annotations

import logging
import secrets
import threading
import time
from dataclasses import dataclass, field
from typing import Any, Literal
from urllib.parse import urlencode

from clio_schemas.vault import Credential, VaultError

from clio_agent.providers.codex import constants as c
from clio_agent.providers.codex.oauth import OAuthError, parse_paste_redirect
from clio_agent.vault import get_vault
from clio_agent.vault.signin.loopback_pkce import ChatGPTPlanSignInFlow

logger = logging.getLogger(__name__)

__all__ = [
    "CodexLoginFlow",
    "FlowState",
    "LoginMethods",
    "drop_login_flow",
    "get_login_flow",
    "start_login",
]

#: How long :class:`CodexLoginFlow` waits on the loopback callback before
#: giving up (a paste can still complete the flow after this).
_BROWSER_WAIT_TIMEOUT_S = 15 * 60.0

FlowState = Literal["pending", "complete", "failed"]


@dataclass
class LoginMethods:
    """What :meth:`CodexLoginFlow.start_browser` returns to the caller."""

    flow_id: str
    browser: dict[str, Any] | None = None
    instructions: str = ""


@dataclass
class _FlowResult:
    status: FlowState = "pending"
    reason: str = ""
    lock: threading.Lock = field(default_factory=threading.Lock)
    claimed: bool = False
    settled: threading.Event = field(default_factory=threading.Event)


class CodexLoginFlow:
    """One in-progress Codex sign-in attempt backed by ``ChatGPTPlanSignInFlow``.

    Races the ``127.0.0.1`` loopback listener against a pasted redirect
    (:meth:`submit_paste`). Whichever resolves first claims the flow and
    persists the resulting :class:`~clio_schemas.vault.Credential` into the
    token vault (with ``metadata["issued_client_id"]`` and
    ``renewal.client_id``).
    """

    def __init__(self, flow_id: str) -> None:
        self.flow_id = flow_id
        self._result = _FlowResult()
        self._credential: Credential | None = None
        self._signin_flow: ChatGPTPlanSignInFlow | None = None
        self._redirect_uri = c.REDIRECT_URI
        self._state = ""
        self._methods: LoginMethods | None = None

    def cached_methods(self) -> LoginMethods | None:
        return self._methods

    def set_cached_methods(self, methods: LoginMethods) -> None:
        self._methods = methods

    def _claim(self) -> bool:
        with self._result.lock:
            if self._result.claimed:
                return False
            self._result.claimed = True
            return True

    def start_browser(self) -> LoginMethods:
        """Start the ``127.0.0.1`` loopback listener (or paste-only fallback) and return the URL."""
        vault = get_vault()
        loopback_started = False
        loopback_reason = ""
        flow: ChatGPTPlanSignInFlow

        candidate = vault.sign_in(
            c.PROVIDER_ID,
            method="chatgpt_plan",
            redirect_port=c.LOOPBACK_PORT,
            start_listener=True,
        )
        assert isinstance(candidate, ChatGPTPlanSignInFlow)  # noqa: S101
        try:
            step = candidate.start()
        except OSError as exc:
            logger.info(
                "codex oauth reason=%s falling back to paste-only: %s",
                c.REASON_LOOPBACK_BIND_FAILED,
                exc,
            )
            candidate.close()
            fallback = vault.sign_in(
                c.PROVIDER_ID,
                method="chatgpt_plan",
                redirect_port=c.LOOPBACK_PORT,
                start_listener=False,
            )
            assert isinstance(fallback, ChatGPTPlanSignInFlow)  # noqa: S101
            step = fallback.start()
            flow = fallback
            loopback_reason = "port_in_use"
        else:
            flow = candidate
            loopback_started = True

        self._signin_flow = flow
        self._redirect_uri = str(step.metadata.get("redirect_uri") or c.REDIRECT_URI)
        self._state = str(step.metadata.get("state") or "")

        browser: dict[str, Any] = {
            "authorization_url": step.url or "",
            "loopback": loopback_started,
        }
        if loopback_reason:
            browser["loopback_unavailable_reason"] = loopback_reason
        if loopback_started:
            threading.Thread(
                target=self._await_loopback, daemon=True, name="codex-oauth-wait"
            ).start()

        return LoginMethods(
            flow_id=self.flow_id,
            browser=browser,
            instructions=(
                "Open the link to sign in with your Codex account, or paste the "
                "redirect URL here once you land on the 127.0.0.1 callback page."
            ),
        )

    def submit_paste(self, raw: str) -> None:
        """Feed a pasted redirect URL or authorization code into the race."""
        flow = self._signin_flow
        if flow is None:
            if self._claim():
                self._finish_failed("sign-in flow has not been started")
            return
        try:
            code, state, pasted_client_id = parse_paste_redirect(
                raw, expected_state=self._state or None
            )
        except OAuthError as exc:
            if self._claim():
                self._finish_failed(str(exc))
            return
        if not self._claim():
            return

        query: dict[str, str] = {"code": code, "state": state or self._state}
        if pasted_client_id:
            query["client_id"] = pasted_client_id
        redirect_url = f"{self._redirect_uri}?{urlencode(query)}"
        try:
            cred = flow.exchange_redirect_url(redirect_url)
        except (VaultError, OAuthError, RuntimeError, ValueError) as exc:
            self._finish_failed(str(exc))
            return
        self._credential = cred
        self._settle("complete", "")
        self._close_flow()

    def cancel(self) -> None:
        """Abandon the flow: close the loopback listener and mark it failed."""
        if self._claim():
            self._settle("failed", "cancelled")
        self._close_flow()

    def status(self) -> tuple[FlowState, str]:
        with self._result.lock:
            return self._result.status, self._result.reason

    def wait_settled(self, timeout: float) -> tuple[FlowState, str]:
        """Block until the flow leaves ``"pending"`` (or ``timeout`` elapses)."""
        self._result.settled.wait(timeout=timeout)
        return self.status()

    def credential(self) -> Credential | None:
        return self._credential

    def _await_loopback(self) -> None:
        flow = self._signin_flow
        if flow is None:
            return
        try:
            cred = flow.wait_for_callback(timeout_s=_BROWSER_WAIT_TIMEOUT_S)
        except (VaultError, OAuthError, RuntimeError, ValueError) as exc:
            if self._claim():
                self._finish_failed(str(exc))
            return
        if not self._claim():
            return
        self._credential = cred
        self._settle("complete", "")
        self._close_flow()

    def _finish_failed(self, message: str) -> None:
        self._settle("failed", message)
        self._close_flow()

    def _settle(self, status: FlowState, reason: str) -> None:
        with self._result.lock:
            self._result.status, self._result.reason = status, reason
        self._result.settled.set()

    def _close_flow(self) -> None:
        if self._signin_flow is not None:
            self._signin_flow.close()


_FLOW_TTL_S = 15 * 60.0
_current: CodexLoginFlow | None = None
_current_created_at: float = 0.0
_flows_lock = threading.Lock()


def _expired(created_at: float) -> bool:
    return time.monotonic() - created_at > _FLOW_TTL_S


def start_login(*, method: str = "browser", force: bool = False) -> LoginMethods:
    """Start (or idempotently resume) the active Codex browser/paste sign-in flow.

    Device-code login is not supported for ChatGPT plan usage.
    """
    global _current, _current_created_at  # noqa: PLW0603
    if method not in ("browser", "redirect_oauth", "paste_code", "chatgpt_plan"):
        raise OAuthError(
            f"Unsupported Codex sign-in method {method!r}; use browser sign-in or paste redirect."
        )
    with _flows_lock:
        stale = _current
        can_reuse = False
        if stale is not None and not force:
            state, _reason = stale.status()
            can_reuse = (
                state == "pending"
                and not _expired(_current_created_at)
                and stale.cached_methods() is not None
            )
        if can_reuse:
            cached = stale.cached_methods() if stale is not None else None
            if cached is not None:
                return cached
        if stale is not None:
            logger.info(
                "codex oauth: replacing the pending flow before starting a new one reason=%s",
                "forced" if force else "resolved_or_expired",
            )
            stale.cancel()
        flow_id = secrets.token_urlsafe(32)
        flow = CodexLoginFlow(flow_id)
        _current = flow
        _current_created_at = time.monotonic()
    methods = flow.start_browser()
    flow.set_cached_methods(methods)
    return methods


def _set_current_flow_for_tests(flow: CodexLoginFlow) -> None:
    """Register a manually-constructed flow as the current one (tests only)."""
    global _current, _current_created_at  # noqa: PLW0603
    with _flows_lock:
        _current = flow
        _current_created_at = time.monotonic()


def get_login_flow(flow_id: str) -> CodexLoginFlow | None:
    with _flows_lock:
        if _current is not None and _current.flow_id == flow_id.strip():
            return _current
        return None


def drop_login_flow(flow_id: str) -> None:
    global _current  # noqa: PLW0603
    with _flows_lock:
        if _current is not None and _current.flow_id == flow_id.strip():
            _current = None


def _reset_login_flows_for_tests() -> None:
    global _current, _current_created_at  # noqa: PLW0603
    with _flows_lock:
        _current = None
        _current_created_at = 0.0
