"""Plugin account grant file synchronization driven by the unified AuthEngine.

For every provider a registered plugin declares in ``accounts``, writes an access-token-only
JSON grant file (user-only ACL on Windows and POSIX, never containing refresh tokens) via
:mod:`clio_agent.plugins.account_grants`. Removes grant files immediately on ``signed_out``,
``expired``, or ``revoked``. Also refreshes tokens ahead of expiry (``REFRESH_LEAD_S``) and
keeps the agent's ``gh`` account synchronized when GitHub credentials change.
"""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any

from clio_agent.auth.types import AuthSubjectSnapshot, StoredCredentialBundle
from clio_agent.plugins.account_grants import (
    grant_document,
    read_grant,
    remove_grant,
    remove_grants_for_provider,
    write_grant,
)

if TYPE_CHECKING:
    from clio_agent.auth.engine import AuthEngine

logger = logging.getLogger(__name__)

REFRESH_LEAD_S = 600.0
SYNC_INTERVAL_S = 60.0


def _comparable(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return list(grant_document("", rows)["tokens"])


def _bundle_grant_rows(bundle: StoredCredentialBundle) -> list[dict[str, Any]]:
    if bundle.grant_tokens:
        return [dict(row) for row in bundle.grant_tokens if row.get("access_token")]
    if bundle.access_token:
        return [
            {
                "resource_server": str(bundle.payload.get("resource_server") or ""),
                "access_token": bundle.access_token,
                "token_type": str(bundle.payload.get("token_type") or "Bearer"),
                "expires_at": (
                    str(bundle.payload.get("expires_at_iso") or "")
                    if bundle.payload.get("expires_at_iso")
                    else (str(bundle.expires_at) if bundle.expires_at is not None else "")
                ),
                "scopes": list(bundle.scopes),
            }
        ]
    return []


class GrantFileSyncObserver:
    """Observes ``AuthEngine`` transitions and keeps plugin grant files + ``gh`` current."""

    def __init__(self, app: Any, engine: AuthEngine) -> None:
        self._app = app
        self._engine = engine
        self._wake: asyncio.Event | None = None
        self._loop: asyncio.AbstractEventLoop | None = None
        self._task: asyncio.Task[None] | None = None

    def on_transition(
        self,
        snapshot: AuthSubjectSnapshot,
        grant_provider_id: str | None,
        bundle: StoredCredentialBundle | None,
    ) -> None:
        """React immediately to a state transition (called by ``AuthEngine``)."""
        if not grant_provider_id:
            return
        if snapshot.state in ("signed_out", "expired", "revoked"):
            try:
                remove_grants_for_provider(grant_provider_id)
            except OSError:
                logger.exception("grant_remove_failed provider=%s", grant_provider_id)
            self._signal_wake()
            return
        if snapshot.state == "ready":
            if bundle is not None:
                self._write_for_provider(grant_provider_id, _bundle_grant_rows(bundle))
            self._signal_wake()

    def _signal_wake(self) -> None:
        if self._wake is not None and self._loop is not None and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(self._wake.set)

    def _write_for_provider(self, provider: str, rows: list[dict[str, Any]]) -> None:
        from clio_agent.plugins.host_semantics import declared_accounts  # noqa: PLC0415

        declared = declared_accounts()
        plugins: list[str] = list(declared.get(provider) or [])
        if not plugins:
            return
        for plugin in plugins:
            try:
                if not rows:
                    remove_grant(plugin, provider)
                    continue
                current = read_grant(plugin, provider) or {}
                if current.get("tokens") == _comparable(rows):
                    continue
                write_grant(plugin, provider, rows)
            except OSError:
                logger.exception(
                    "account_grant_write_failed plugin=%s provider=%s", plugin, provider
                )

    def sync_once_blocking(self) -> None:
        """Write, refresh, or remove all declared plugin account grant files once."""
        from clio_agent.grants.errors import GrantError  # noqa: PLC0415
        from clio_agent.plugins.host_semantics import declared_accounts  # noqa: PLC0415

        declared = declared_accounts()
        service = getattr(self._app.state, "connected_storage", None)
        for provider, plugins in declared.items():
            rows: list[dict[str, Any]] = []
            # Prefer unified AuthEngine adapters when registered for this grant provider.
            subject = self._engine.find_subject_by_grant_provider(provider)
            if subject is not None:
                bundle = self._engine.load_or_refresh_blocking(
                    subject.subject_id, refresh_within_s=REFRESH_LEAD_S
                )
                if bundle is not None:
                    rows = _bundle_grant_rows(bundle)
            if not rows and service is not None:
                try:
                    rows = service.auth.grant_tokens(
                        service.principal,
                        service.store.clio_id,
                        provider,
                        refresh_within=REFRESH_LEAD_S,
                    )
                except (PermissionError, ValueError, GrantError):
                    rows = []
                except Exception:  # noqa: BLE001
                    logger.exception("account_grant_read_failed provider=%s", provider)
                    continue
            for plugin in plugins:
                try:
                    if not rows:
                        remove_grant(plugin, provider)
                        continue
                    current = read_grant(plugin, provider) or {}
                    if current.get("tokens") == _comparable(rows):
                        continue
                    write_grant(plugin, provider, rows)
                except OSError:
                    logger.exception(
                        "account_grant_write_failed plugin=%s provider=%s", plugin, provider
                    )

        # Keep the agent's `gh` CLI account equal to the user's GitHub link.
        try:
            from clio_agent.gact.storage.github_link import GitHubLink, sync_agent_gh  # noqa: PLC0415
            from clio_agent.runtime import github_cli_account  # noqa: PLC0415

            if service is None:
                if github_cli_account.remove_account():
                    logger.info("agent_gh_account_removed reason=storage_unavailable")
            else:
                sync_agent_gh(GitHubLink.of(service), refresh_within=REFRESH_LEAD_S)
        except Exception:  # noqa: BLE001
            logger.exception("agent_gh_account_sync_failed")

    async def _run_loop(self) -> None:
        from clio_agent.gact.off_loop import run_off_loop  # noqa: PLC0415

        assert self._wake is not None
        while True:
            try:
                await run_off_loop(self.sync_once_blocking)
            except Exception:  # noqa: BLE001
                logger.exception("grant_sync_pass_failed")
            try:
                await self._engine.sweep_expiring_subjects(refresh_lead_s=REFRESH_LEAD_S)
            except Exception:  # noqa: BLE001
                logger.exception("auth_expiry_sweep_failed")
            try:
                await asyncio.wait_for(self._wake.wait(), timeout=SYNC_INTERVAL_S)
            except TimeoutError:
                pass
            self._wake.clear()

    def start(self) -> asyncio.Task[None]:
        """Start the background grant-sync & expiry sweep loop on the running event loop."""
        if self._task is not None and not self._task.done():
            return self._task
        self._loop = asyncio.get_running_loop()
        self._wake = asyncio.Event()
        from clio_agent.grants.remote_broker import get_active_remote_grant_session  # noqa: PLC0415

        remote = get_active_remote_grant_session()
        if remote is not None:
            remote.on_revoked(lambda _push: self._signal_wake())
        self._task = asyncio.create_task(self._run_loop(), name="clio-unified-auth-grants")
        self._app.state.account_grants_task = self._task
        return self._task
