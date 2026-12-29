"""Centralized authentication engine shared by every provider in CLIO.

One engine, one state machine, one pending-flow store, one secret store, one swarm-safe
singleflight/lock coordinator, one data-access guard, one plugin-grant sync observer, and
one live SSE event bus. Zero per-provider special cases live here: every provider difference
comes from its registered :class:`AuthProviderAdapter` and declarative :class:`AuthAdapterSpec`.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Callable
from typing import Any

from clio_agent import paths
from clio_agent.auth.adapter import (
    AuthProviderAdapter,
    FlowBeginContext,
    FlowExchangeContext,
    ProbeContext,
    RefreshContext,
    RevokeContext,
)
from clio_agent.auth.concurrency import SubjectCoordinator, credential_revision
from clio_agent.auth.grant_sync import GrantFileSyncObserver
from clio_agent.auth.pending_store import DEFAULT_FLOW_TTL_S, PendingFlowStore, StoredPendingFlow
from clio_agent.auth.state_machine import AuthStateMachine, redact_provider_error
from clio_agent.auth.types import (
    AuthDomain,
    AuthError,
    AuthFlowNotFoundError,
    AuthLifecycleState,
    AuthMutationBlockedError,
    AuthSubjectKey,
    AuthSubjectSnapshot,
    DevicePending,
    ProbeAuthRejected,
    ProbeExpired,
    ProbeFailed,
    ProbeOutcome,
    ProbeReady,
    PublicPendingFlow,
    StoredCredentialBundle,
)
from clio_agent.gact.events import Event
from clio_agent.policy.model_providers import provider_refusal, require_provider
from clio_agent.vault import Vault, get_vault
from clio_agent.vault.store import SecretVaultLockedError

logger = logging.getLogger(__name__)


def _refuse_provider(adapter: AuthProviderAdapter) -> None:
    """Refuse to sign in to a model provider the policy does not allow.

    A sign-in that serves several providers (one Globus account for every ALCF endpoint) is
    refused only when it serves no allowed one. Checking and signing out stay possible.

    Raises:
        ProviderNotAllowed: None of the providers it serves is allowed.
    """
    if adapter.spec.domain != "model":
        return
    served = adapter.spec.dependent_targets or (adapter.spec.provider_id,)
    if all(provider_refusal(target) is not None for target in served):
        require_provider(served[0], at="sign_in")


class AuthEngine:
    """Centralized sign-in, refresh, probe, sign-out, and SSE status orchestrator."""

    def __init__(self, app: Any, *, store: Vault | None = None) -> None:
        self._app = app
        self._store = store
        self._state = AuthStateMachine()
        self._pending = PendingFlowStore(store)
        self._adapters: dict[tuple[AuthDomain, str], AuthProviderAdapter] = {}
        self._device_tasks: dict[str, asyncio.Task[None]] = {}
        self._probe_tasks: dict[str, asyncio.Task[AuthSubjectSnapshot]] = {}
        self._grant_observer = GrantFileSyncObserver(app, self)
        self._extra_observers: list[Callable[[AuthSubjectSnapshot], None]] = []

    @property
    def store(self) -> Vault:
        return self._store if self._store is not None else get_vault()

    @property
    def coordinator(self) -> SubjectCoordinator:
        coord = getattr(self, "_coordinator", None)
        if coord is None:
            coord = SubjectCoordinator(paths.user_state_dir() / "auth-locks")
            self._coordinator = coord
        return coord

    @property
    def grant_observer(self) -> GrantFileSyncObserver:
        return self._grant_observer

    def add_observer(self, callback: Callable[[AuthSubjectSnapshot], None]) -> None:
        self._extra_observers.append(callback)

    # -- Adapter registry -----------------------------------------------------

    def register(self, adapter: AuthProviderAdapter) -> None:
        """Register one thin provider adapter by ``(domain, provider_id)``."""
        spec = adapter.spec
        self._adapters[(spec.domain, spec.provider_id)] = adapter

    def adapter_for(self, key: AuthSubjectKey) -> AuthProviderAdapter:
        adapter = self._adapters.get((key.domain, key.provider_id))
        if adapter is None:
            # Allow dynamic MCP subjects keyed as mcp:oauth:<name> or mcp:secret:<name>.
            adapter = self._adapters.get((key.domain, "*"))
        if adapter is None:
            raise AuthError(
                f"Unknown authentication provider: {key.subject_id}",
                status_code=404,
                error_code="unknown_provider",
                recoverable=False,
            )
        return adapter

    def registered_adapters(self) -> list[AuthProviderAdapter]:
        return list(self._adapters.values())

    def find_subject_by_grant_provider(self, grant_provider_id: str) -> AuthSubjectSnapshot | None:
        for adapter in self._adapters.values():
            if adapter.spec.grant_provider_id == grant_provider_id:
                key = AuthSubjectKey(
                    domain=adapter.spec.domain,
                    provider_id=adapter.spec.provider_id,
                    account_key="default",
                )
                return self.ensure_subject(key)
        return None

    # -- Subject initialization & reads ---------------------------------------

    def _credential_location_wire(self, secret_key: str) -> dict[str, Any] | None:
        if not secret_key:
            return None
        try:
            exists = (
                self.store.store.get_entry_raw(secret_key) is not None
                or self.store.secret(secret_key) is not None
            )
            if not exists and "/" in secret_key:
                provider = secret_key.split("/", 1)[0]
                exists = bool(self.store.list(provider=provider))
            posture = self.store.posture()
        except Exception:  # noqa: BLE001
            return None
        if not exists:
            return None
        return {
            "backend": posture.active_backend,
            "store_label": posture.store_label,
            "scope_key": secret_key,
            "home_scope": posture.home_scope,
            "insecure_fallback": posture.active_backend == "owner_file",
        }

    def ensure_subject(self, key: AuthSubjectKey) -> AuthSubjectSnapshot:
        """Return existing subject snapshot, or hydrate initial state from SecretStore."""
        existing = self._state.get(key.subject_id)
        if existing is not None:
            return existing
        adapter = self.adapter_for(key)
        spec = adapter.spec
        bundle: StoredCredentialBundle | None = None
        try:
            bundle = adapter.load_credential(key, self.store, self._app)
        except Exception as exc:  # noqa: BLE001
            logger.warning("auth_hydrate_failed subject_id=%s error=%s", key.subject_id, exc)

        now = time.time()
        initial_state: AuthLifecycleState = "signed_out"
        expires_at: float | None = None
        account_label: str | None = None
        scopes: tuple[str, ...] | None = None
        rev = ""
        cred_loc: dict[str, Any] | None = None

        if "none" in spec.methods or ("local" in spec.methods and len(spec.methods) == 1):
            initial_state = "ready"
        elif bundle is not None:
            expires_at = bundle.expires_at
            account_label = bundle.account_label
            scopes = bundle.scopes or spec.scopes
            rev = bundle.revision or credential_revision(bundle.payload)
            cred_loc = self._credential_location_wire(bundle.secret_key)
            if expires_at is not None and expires_at <= now and not bundle.refresh_token:
                initial_state = "expired"
            else:
                initial_state = "ready"

        return self._state.ensure_subject(
            key,
            spec,
            initial_state=initial_state,
            account_label=account_label,
            expires_at=expires_at,
            scopes=scopes,
            credential_location=cred_loc,
            credential_revision=rev,
        )

    def get_subject(self, subject_id: str) -> AuthSubjectSnapshot:
        return self.ensure_subject(AuthSubjectKey.parse(subject_id))

    def list_subjects(self, *, domain: AuthDomain | None = None) -> list[AuthSubjectSnapshot]:
        snapshots: dict[str, AuthSubjectSnapshot] = {}
        for adapter in self._adapters.values():
            spec = adapter.spec
            if spec.provider_id == "*":
                continue
            if domain is not None and spec.domain != domain:
                continue
            key = AuthSubjectKey(
                domain=spec.domain, provider_id=spec.provider_id, account_key="default"
            )
            snap = self.ensure_subject(key)
            snapshots[snap.subject_id] = snap
        for snap in self._state.list_all():
            if domain is not None and snap.domain != domain:
                continue
            snapshots[snap.subject_id] = snap
        return sorted(snapshots.values(), key=lambda s: (s.domain, s.provider_id, s.account_key))

    def checking_dependent_targets(self) -> frozenset[str]:
        """All model/preset target IDs whose AuthEngine subject is currently ``checking``."""
        targets: set[str] = set()
        for snap in self._state.list_all():
            if snap.state == "checking":
                targets.update(snap.dependent_targets)
        return frozenset(targets)

    # -- Event publishing & catalog bridge ------------------------------------

    def _publish(
        self,
        snapshot: AuthSubjectSnapshot,
        *,
        adapter: AuthProviderAdapter | None = None,
        bundle: StoredCredentialBundle | None = None,
    ) -> None:
        bus = getattr(getattr(self._app, "state", None), "bus", None)
        if bus is not None:
            try:
                bus.publish(
                    Event(
                        type="auth.status.changed",
                        session_id="",
                        payload=snapshot.to_wire(),
                    )
                )
            except Exception:  # noqa: BLE001
                logger.exception("auth_sse_publish_failed subject_id=%s", snapshot.subject_id)

        if adapter is not None:
            self._sync_dependent_targets(snapshot, adapter)
            self._grant_observer.on_transition(snapshot, adapter.spec.grant_provider_id, bundle)

        for observer in self._extra_observers:
            try:
                observer(snapshot)
            except Exception:  # noqa: BLE001
                logger.exception("auth_observer_failed subject_id=%s", snapshot.subject_id)

    def _sync_dependent_targets(
        self, snapshot: AuthSubjectSnapshot, adapter: AuthProviderAdapter
    ) -> None:
        targets = adapter.spec.dependent_targets
        if not targets:
            return
        from clio_agent.gact.provider_catalog_snapshot import (  # noqa: PLC0415
            clear_checking,
            invalidate_provider,
            mark_checking,
        )

        if snapshot.state == "checking":
            for target_id in targets:
                invalidate_provider(self._app, target_id)
            mark_checking(self._app, targets)
        elif snapshot.state in ("ready", "failed", "expired", "revoked", "signed_out"):
            clear_checking(self._app, targets)
            if snapshot.state in ("signed_out", "expired", "revoked"):
                for target_id in targets:
                    invalidate_provider(self._app, target_id)

    # -- Data-access guard ----------------------------------------------------

    def _enforce_data_access_guard(self, adapter: AuthProviderAdapter) -> None:
        if not adapter.spec.requires_data_access_guard:
            return
        from clio_agent.gact.storage.boundary import (  # noqa: PLC0415
            ActiveTurnsBlockingError,
            source_policy_change,
        )

        agent = getattr(getattr(self._app, "state", None), "agent", None)
        try:
            with source_policy_change(agent, app=self._app):
                return
        except ActiveTurnsBlockingError as exc:
            raise AuthMutationBlockedError(
                str(exc),
                active_sessions=[str(row.get("session_id") or "") for row in exc.blocking_turns],
            ) from exc
        except ValueError as exc:
            raise AuthMutationBlockedError(str(exc)) from exc

    # -- Lifecycle operations -------------------------------------------------

    async def start_sign_in(
        self,
        subject_id: str,
        *,
        method: str | None = None,
        redirect_uri: str | None = None,
        force: bool = False,
        params: dict[str, Any] | None = None,
    ) -> AuthSubjectSnapshot:
        """Start an interactive sign-in flow and push ``signing_in`` over SSE."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        _refuse_provider(adapter)
        self.ensure_subject(key)

        if self.store.posture().locked:
            raise SecretVaultLockedError("Encrypted secret vault is locked.")

        async with self.coordinator.subject_lock(key.subject_id):
            self._cancel_device_task(key.subject_id)
            await asyncio.to_thread(self._pending.delete_for_subject, key.subject_id)
            await asyncio.to_thread(self._pending.sweep_expired)

            ctx = FlowBeginContext(
                key=key,
                store=self.store,
                app=self._app,
                method=method,
                redirect_uri=redirect_uri,
                force=force,
                params=dict(params or {}),
            )
            try:
                begun = await asyncio.to_thread(adapter.begin_flow, ctx)
            except AuthError:
                raise
            except Exception as exc:  # noqa: BLE001
                err_text = redact_provider_error(str(exc), store=self.store)
                failed = self._state.transition(
                    key.subject_id,
                    "failed",
                    error_message=err_text,
                    error_code="sign_in_start_failed",
                )
                if failed is not None:
                    self._publish(failed, adapter=adapter)
                raise AuthError(
                    err_text or f"Could not start sign-in for {adapter.spec.display_name}.",
                    status_code=502,
                    error_code="sign_in_start_failed",
                ) from exc

            now = time.time()
            expires_at = now + max(30.0, float(begun.expires_in_s or DEFAULT_FLOW_TTL_S))
            public_flow = PublicPendingFlow(
                flow_id=begun.flow_id,
                method=begun.method,
                started_at=now,
                expires_at=expires_at,
                authorization_url=begun.authorization_url,
                loopback=begun.loopback,
                user_code=begun.user_code,
                verification_url=begun.verification_url,
                verification_url_complete=begun.verification_url_complete,
                interval_s=float(begun.interval_s or 5.0),
                instructions=begun.instructions,
            )
            record = StoredPendingFlow(
                flow_id=begun.flow_id,
                subject_id=key.subject_id,
                method=begun.method,
                started_at=now,
                expires_at=expires_at,
                secret_state=dict(begun.secret_state),
                public_flow=public_flow.to_wire(),
                next_poll_at=now + float(begun.interval_s or 5.0),
            )
            await asyncio.to_thread(self._pending.save, record)

            snap = self._state.transition(
                key.subject_id,
                "signing_in",
                pending_flow=public_flow,
                extra=begun.extra,
            )
            assert snap is not None
            self._publish(snap, adapter=adapter)

            # Server-owned singleflight device-code / loopback background watcher.
            if begun.method == "device_code" or (
                begun.method == "redirect_oauth" and begun.loopback
            ):
                self._start_device_watcher(
                    key, adapter, record, expected_generation=snap.generation
                )

            return snap

    async def complete_sign_in(
        self,
        subject_id: str,
        *,
        flow_id: str = "",
        input_data: dict[str, Any] | None = None,
        await_probe: bool = False,
    ) -> AuthSubjectSnapshot:
        """Complete sign-in, save credentials, transition atomically to ``checking``, and probe.

        Works uniformly for paste-code, OAuth callback, device-code confirmation, API keys,
        and username/password/MFA credentials. Never flashes stale error text between
        sign-in completion and readiness.
        """
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        _refuse_provider(adapter)
        self.ensure_subject(key)

        if self.store.posture().locked:
            raise SecretVaultLockedError("Encrypted secret vault is locked.")

        payload = dict(input_data or {})
        async with self.coordinator.subject_lock(key.subject_id):
            await asyncio.to_thread(self._enforce_data_access_guard, adapter)

            record: StoredPendingFlow | None = None
            method: str = str(
                payload.get("method")
                or (adapter.spec.methods[0] if adapter.spec.methods else "none")
            )
            secret_state: dict[str, Any] = {}

            if flow_id:
                record = await asyncio.to_thread(self._pending.get, flow_id)
                if record is None:
                    raise AuthFlowNotFoundError()
                method = record.method
                secret_state = dict(record.secret_state)
            elif method not in ("api_key", "credentials", "local", "none"):
                # Allow completing active subject flow when caller omitted flow_id.
                current = self._state.get(key.subject_id)
                active_fid = (
                    current.pending_flow.flow_id if current and current.pending_flow else ""
                )
                if active_fid:
                    record = await asyncio.to_thread(self._pending.get, active_fid)
                    if record is not None:
                        flow_id = active_fid
                        method = record.method
                        secret_state = dict(record.secret_state)

            ctx = FlowExchangeContext(
                key=key,
                store=self.store,
                app=self._app,
                flow_id=flow_id,
                method=method,
                secret_state=secret_state,
                input_data=payload,
            )
            try:
                exchanged = await asyncio.to_thread(adapter.exchange_flow, ctx)
            except AuthError as exc:
                err_text = redact_provider_error(exc.message, store=self.store)
                failed = self._state.transition(
                    key.subject_id,
                    "failed",
                    error_message=err_text,
                    error_code=exc.error_code,
                    keep_pending_flow=bool(record is not None),
                )
                if failed is not None:
                    self._publish(failed, adapter=adapter)
                raise AuthError(
                    err_text,
                    status_code=exc.status_code,
                    error_code=exc.error_code,
                    recoverable=exc.recoverable,
                ) from exc
            except Exception as exc:  # noqa: BLE001
                err_text = redact_provider_error(str(exc), store=self.store)
                failed = self._state.transition(
                    key.subject_id,
                    "failed",
                    error_message=err_text,
                    error_code="sign_in_exchange_failed",
                    keep_pending_flow=bool(record is not None),
                )
                if failed is not None:
                    self._publish(failed, adapter=adapter)
                raise AuthError(
                    err_text or f"Could not complete sign-in for {adapter.spec.display_name}.",
                    status_code=502,
                    error_code="sign_in_exchange_failed",
                ) from exc

            if isinstance(exchanged, DevicePending):
                current = self.ensure_subject(key)
                return current

            # Atomically persist under cross-process FileLock and enter `checking`.
            def _save_locked() -> str:
                with self.coordinator.process_lock(key.subject_id):
                    adapter.save_credential(key, self.store, self._app, exchanged)
                    return exchanged.revision or credential_revision(exchanged.payload)

            new_rev = await asyncio.to_thread(_save_locked)
            if flow_id:
                await asyncio.to_thread(self._pending.delete, flow_id)
            self._cancel_device_task(key.subject_id)

            cred_loc = self._credential_location_wire(exchanged.secret_key)
            checking_snap = self._state.transition(
                key.subject_id,
                "checking",
                pending_flow=None,
                account_label=exchanged.account_label,
                scopes=exchanged.scopes or adapter.spec.scopes,
                expires_at=exchanged.expires_at,
                credential_location=cred_loc,
                credential_revision=new_rev,
            )
            assert checking_snap is not None
            self._publish(checking_snap, adapter=adapter, bundle=exchanged)

        probe_task = self._launch_probe(
            key, adapter, expected_generation=checking_snap.generation, bundle=exchanged
        )
        if await_probe:
            return await probe_task
        return checking_snap

    async def check_subject(
        self,
        subject_id: str,
        *,
        await_probe: bool = True,
        force_refresh: bool = False,
    ) -> AuthSubjectSnapshot:
        """Explicitly verify credentials by transitioning to ``checking`` and running ``probe()``."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        self.ensure_subject(key)

        bundle = await asyncio.to_thread(adapter.load_credential, key, self.store, self._app)
        if (
            bundle is None
            and "none" not in adapter.spec.methods
            and "local" not in adapter.spec.methods
        ):
            signed_out = self._state.transition(key.subject_id, "signed_out")
            assert signed_out is not None
            self._publish(signed_out, adapter=adapter)
            return signed_out

        checking_snap = self._state.transition(
            key.subject_id,
            "checking",
            pending_flow=None,
            credential_revision=(
                (bundle.revision or credential_revision(bundle.payload))
                if bundle is not None
                else ""
            ),
        )
        assert checking_snap is not None
        self._publish(checking_snap, adapter=adapter, bundle=bundle)

        probe_task = self._launch_probe(
            key,
            adapter,
            expected_generation=checking_snap.generation,
            bundle=bundle,
            force_refresh=force_refresh,
        )
        if await_probe:
            return await probe_task
        return checking_snap

    async def cancel_sign_in(self, subject_id: str, *, flow_id: str = "") -> AuthSubjectSnapshot:
        """Cancel an in-progress sign-in flow and restore signed-out or ready state."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        self.ensure_subject(key)

        async with self.coordinator.subject_lock(key.subject_id):
            self._cancel_device_task(key.subject_id)
            if flow_id:
                await asyncio.to_thread(self._pending.delete, flow_id)
            else:
                await asyncio.to_thread(self._pending.delete_for_subject, key.subject_id)
            bundle = await asyncio.to_thread(adapter.load_credential, key, self.store, self._app)
            next_state: AuthLifecycleState = "ready" if bundle is not None else "signed_out"
            snap = self._state.transition(key.subject_id, next_state, pending_flow=None)
            assert snap is not None
            self._publish(snap, adapter=adapter, bundle=bundle)
            return snap

    async def sign_out(self, subject_id: str) -> AuthSubjectSnapshot:
        """Enforce data-access guard, revoke upstream best-effort, wipe secrets + grants, push SSE."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        self.ensure_subject(key)

        async with self.coordinator.subject_lock(key.subject_id):
            await asyncio.to_thread(self._enforce_data_access_guard, adapter)
            self._cancel_device_task(key.subject_id)
            await asyncio.to_thread(self._pending.delete_for_subject, key.subject_id)

            def _revoke_and_delete() -> None:
                with self.coordinator.process_lock(key.subject_id):
                    bundle = adapter.load_credential(key, self.store, self._app)
                    if bundle is not None:
                        try:
                            adapter.revoke_remote(
                                RevokeContext(
                                    key=key, store=self.store, app=self._app, bundle=bundle
                                )
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "remote_revoke_failed subject_id=%s error=%s", key.subject_id, exc
                            )
                    adapter.delete_credential(key, self.store, self._app)

            await asyncio.to_thread(_revoke_and_delete)
            if adapter.spec.domain == "model" and self._app is not None:
                from clio_agent.gact.provider_catalog_snapshot import (  # noqa: PLC0415
                    invalidate_provider,
                )

                for target in adapter.spec.dependent_targets:
                    invalidate_provider(self._app, target)
            snap = self._state.transition(key.subject_id, "signed_out")
            assert snap is not None
            self._publish(snap, adapter=adapter, bundle=None)
            return snap

    async def mark_expired(self, subject_id: str, reason: str) -> AuthSubjectSnapshot:
        """Transition a subject to ``expired``, delete live grant files, and push SSE."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        self.ensure_subject(key)
        err_text = (
            redact_provider_error(reason, store=self.store) or "Session expired. Sign in again."
        )
        snap = self._state.transition(
            key.subject_id,
            "expired",
            error_message=err_text,
            error_code="credential_expired",
        )
        assert snap is not None
        self._publish(snap, adapter=adapter, bundle=None)
        return snap

    async def mark_revoked(
        self, subject_id: str, reason: str, *, observed_revision: str = ""
    ) -> AuthSubjectSnapshot:
        """Transition a subject to ``revoked`` (guarded by revision CAS so stale 401s don't clobber)."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        current = self.ensure_subject(key)
        if observed_revision and self._state.revision(key.subject_id) not in (
            "",
            observed_revision,
        ):
            logger.info(
                "reason=stale_revocation_ignored subject_id=%s observed=%s current=%s",
                key.subject_id,
                observed_revision,
                self._state.revision(key.subject_id),
            )
            return current
        err_text = (
            redact_provider_error(reason, store=self.store) or "Access was revoked. Sign in again."
        )
        snap = self._state.transition(
            key.subject_id,
            "revoked",
            error_message=err_text,
            error_code="credential_revoked",
        )
        assert snap is not None
        self._publish(snap, adapter=adapter, bundle=None)
        return snap

    # -- Swarm-safe singleflight refresh & expiry sweep -----------------------

    def load_or_refresh_blocking(
        self, subject_id: str, *, refresh_within_s: float = 600.0
    ) -> StoredCredentialBundle | None:
        """Cross-process locked CAS load/refresh for sync callers (e.g., grant sync)."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        with self.coordinator.process_lock(key.subject_id):
            bundle = adapter.load_credential(key, self.store, self._app)
            if bundle is None:
                return None
            now = time.time()
            if bundle.expires_at is None or bundle.expires_at > now + refresh_within_s:
                return bundle
            if not bundle.refresh_token:
                return bundle if bundle.expires_at > now else None
            refreshed = adapter.refresh_credential(
                RefreshContext(key=key, store=self.store, app=self._app, bundle=bundle)
            )
            if refreshed is None:
                return bundle if bundle.expires_at > now else None
            adapter.save_credential(key, self.store, self._app, refreshed)
            return refreshed

    async def acquire_fresh_credential(
        self, subject_id: str, *, refresh_within_s: float = 600.0
    ) -> StoredCredentialBundle | None:
        """Swarm-safe singleflight + FileLock CAS credential acquisition."""
        key = AuthSubjectKey.parse(subject_id)
        adapter = self.adapter_for(key)
        self.ensure_subject(key)

        async def _do_refresh() -> StoredCredentialBundle | None:
            try:
                bundle = await asyncio.to_thread(
                    self.load_or_refresh_blocking,
                    key.subject_id,
                    refresh_within_s=refresh_within_s,
                )
            except AuthError as exc:
                if exc.error_code in ("credential_revoked", "invalid_grant"):
                    await self.mark_revoked(key.subject_id, exc.message)
                else:
                    await self.mark_expired(key.subject_id, exc.message)
                return None
            except Exception as exc:  # noqa: BLE001
                err_text = redact_provider_error(str(exc), store=self.store)
                if "invalid_grant" in err_text.lower() or "revoked" in err_text.lower():
                    await self.mark_revoked(key.subject_id, err_text)
                else:
                    await self.mark_expired(key.subject_id, err_text)
                return None

            if bundle is None:
                current = self.ensure_subject(key)
                if current.state == "ready":
                    await self.mark_expired(
                        key.subject_id,
                        f"{adapter.spec.display_name} credentials expired. Sign in again.",
                    )
                return None
            return bundle

        return await self.coordinator.singleflight(key.subject_id, "refresh", _do_refresh)

    async def sweep_expiring_subjects(self, *, refresh_lead_s: float = 600.0) -> None:
        """Proactively refresh expiring subjects or transition expired ones + remove grants."""
        now = time.time()
        for snap in self._state.list_all():
            if snap.state != "ready":
                continue
            if snap.expires_at is None:
                continue
            if snap.expires_at <= now + refresh_lead_s:
                await self.acquire_fresh_credential(
                    snap.subject_id, refresh_within_s=refresh_lead_s
                )

    # -- Singleflight probe & device-code watcher -----------------------------

    def _launch_probe(
        self,
        key: AuthSubjectKey,
        adapter: AuthProviderAdapter,
        *,
        expected_generation: int,
        bundle: StoredCredentialBundle | None,
        force_refresh: bool = False,
    ) -> asyncio.Task[AuthSubjectSnapshot]:
        async def _run() -> AuthSubjectSnapshot:
            return await self.coordinator.singleflight(
                key.subject_id,
                f"probe:{expected_generation}",
                lambda: self._execute_probe(
                    key,
                    adapter,
                    expected_generation=expected_generation,
                    bundle=bundle,
                    force_refresh=force_refresh,
                ),
            )

        task = asyncio.create_task(_run(), name=f"auth-probe:{key.subject_id}")
        self._probe_tasks[key.subject_id] = task
        return task

    async def _execute_probe(
        self,
        key: AuthSubjectKey,
        adapter: AuthProviderAdapter,
        *,
        expected_generation: int,
        bundle: StoredCredentialBundle | None,
        force_refresh: bool = False,
    ) -> AuthSubjectSnapshot:
        try:
            outcome: ProbeOutcome = await adapter.probe(
                ProbeContext(
                    key=key,
                    store=self.store,
                    app=self._app,
                    bundle=bundle,
                    force_refresh=force_refresh,
                )
            )
        except Exception as exc:  # noqa: BLE001
            outcome = ProbeFailed(
                provider_error_text=redact_provider_error(str(exc), store=self.store)
                or f"Could not verify {adapter.spec.display_name}."
            )

        committed: AuthSubjectSnapshot | None = None
        if isinstance(outcome, ProbeReady):
            committed = self._state.transition(
                key.subject_id,
                "ready",
                expected_generation=expected_generation,
                account_label=outcome.account_label,
                scopes=outcome.scopes or None,
                expires_at=outcome.expires_at,
                models_count=outcome.models_count,
                extra=outcome.extra,
            )
        elif isinstance(outcome, ProbeExpired):
            err_text = redact_provider_error(outcome.provider_error_text, store=self.store)
            committed = self._state.transition(
                key.subject_id,
                "expired",
                expected_generation=expected_generation,
                error_message=err_text,
                error_code="credential_expired",
            )
        elif isinstance(outcome, ProbeAuthRejected):
            err_text = redact_provider_error(outcome.provider_error_text, store=self.store)
            next_state: AuthLifecycleState = "revoked" if outcome.revoked else "expired"
            committed = self._state.transition(
                key.subject_id,
                next_state,
                expected_generation=expected_generation,
                error_message=err_text,
                error_code="credential_revoked" if outcome.revoked else "auth_rejected",
            )
        else:
            err_text = redact_provider_error(outcome.provider_error_text, store=self.store)
            committed = self._state.transition(
                key.subject_id,
                "failed",
                expected_generation=expected_generation,
                error_message=err_text,
                error_code="probe_failed",
            )

        if committed is not None:
            self._publish(
                committed, adapter=adapter, bundle=bundle if committed.state == "ready" else None
            )
            return committed
        return self.ensure_subject(key)

    def _cancel_device_task(self, subject_id: str) -> None:
        task = self._device_tasks.pop(subject_id, None)
        if task is not None and not task.done():
            task.cancel()

    def _start_device_watcher(
        self,
        key: AuthSubjectKey,
        adapter: AuthProviderAdapter,
        record: StoredPendingFlow,
        *,
        expected_generation: int,
    ) -> None:
        async def _watch() -> None:
            interval = max(1.0, float(record.public_flow.get("interval") or 5.0))
            while time.time() < record.expires_at:
                await asyncio.sleep(interval)
                current = self._state.get(key.subject_id)
                if current is None or current.generation != expected_generation:
                    return
                try:
                    snap = await self.complete_sign_in(
                        key.subject_id,
                        flow_id=record.flow_id,
                        input_data={"poll": True},
                        await_probe=False,
                    )
                    if snap.state != "signing_in":
                        return
                except AuthFlowNotFoundError:
                    return
                except AuthError:
                    return
                except asyncio.CancelledError:
                    return
                except Exception as exc:  # noqa: BLE001
                    logger.debug(
                        "device_watcher_poll_error subject_id=%s error=%s", key.subject_id, exc
                    )
            # Flow expired while still signing_in.
            await asyncio.to_thread(self._pending.delete, record.flow_id)
            expired_snap = self._state.transition(
                key.subject_id,
                "failed",
                expected_generation=expected_generation,
                error_message="Sign-in timed out. Start sign-in again.",
                error_code="flow_expired",
            )
            if expired_snap is not None:
                self._publish(expired_snap, adapter=adapter)

        self._cancel_device_task(key.subject_id)
        self._device_tasks[key.subject_id] = asyncio.create_task(
            _watch(), name=f"auth-device:{key.subject_id}"
        )


def get_auth_engine(app: Any) -> AuthEngine:
    """Return or initialize the application's singleton :class:`AuthEngine`."""
    engine = getattr(getattr(app, "state", None), "auth_engine", None)
    if isinstance(engine, AuthEngine):
        return engine
    engine = AuthEngine(app)
    from clio_agent.auth.adapters import register_default_adapters  # noqa: PLC0415

    register_default_adapters(engine, app)
    if getattr(app, "state", None) is not None:
        app.state.auth_engine = engine
    return engine
