"""HTTP routes for token-vault posture, entries, encrypted-vault lifecycle, and migration."""

from __future__ import annotations

import asyncio
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from clio_agent.gact.relay_carrier import get_relay_carrier
from clio_agent.vault import (
    EncryptedFileStore,
    SecretStoreBlockedError,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    get_vault,
    migrate_to_vault,
    reset_vault,
)
from clio_agent.vault.store import delete_store_preference


class _PassphraseVaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passphrase: SecretStr = Field(..., min_length=1, exclude=True, repr=False)


def _refresh_telemetry() -> None:
    try:
        from clio_agent.telemetry.exporter import get_telemetry_service  # noqa: PLC0415

        get_telemetry_service().record_secret_store_health()
    except Exception:  # noqa: BLE001
        pass


def _recall_all_active_delegations(app: FastAPI) -> None:
    """Best-effort recall of active site delegations before locking or resetting the vault."""
    try:
        vault = get_vault()
        carrier = get_relay_carrier(app)
        for delegation in vault.delegations():
            if delegation.state == "ended":
                continue
            try:
                vault.recall(delegation.id, carrier)
            except Exception:  # noqa: BLE001
                continue
    except Exception:  # noqa: BLE001
        pass


def _clear_runtime_sessions_after_reset(app: FastAPI) -> None:
    """Drop in-memory provider/storage sessions and the agent's GitHub account after vault reset."""
    try:
        service = getattr(app.state, "connected_storage", None)
        if service is not None:
            service.github.clear()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.runtime.github_cli_account import drop_account  # noqa: PLC0415

        drop_account()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

        SESSION_POOL.release_all()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.gact.external_agents.proxy_session import (  # noqa: PLC0415
            invalidate_all_proxy_grants,
        )

        invalidate_all_proxy_grants()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.gact.provider_catalog_snapshot import invalidate_provider  # noqa: PLC0415
        from clio_agent.providers.catalog import as_lm_presets  # noqa: PLC0415

        for preset in as_lm_presets():
            invalidate_provider(app, preset.id)
    except Exception:  # noqa: BLE001
        pass


def register_auth_vault_routes(app: FastAPI) -> None:
    """Register ``/v1/auth/*`` token-vault posture, entry listing, and lifecycle routes."""

    @app.get("/v1/auth/posture")
    async def auth_posture() -> dict[str, Any]:
        return get_vault().posture_dict()

    @app.get("/v1/auth/vault/entries")
    async def list_vault_entries(
        provider: str | None = Query(default=None),
        include_external: bool = Query(default=False),
    ) -> dict[str, Any]:
        vault = get_vault()
        try:
            entries = vault.list(provider=provider, include_external=include_external)
        except SecretVaultLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except SecretStoreBlockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        return {"entries": [entry.model_dump(mode="json") for entry in entries]}

    @app.post("/v1/auth/vault/setup")
    async def setup_vault(body: _PassphraseVaultRequest) -> dict[str, Any]:
        vault = get_vault()
        try:
            vault.enable_encrypted_store(body.passphrase.get_secret_value())
        except (SecretVaultConflictError, SecretStoreBlockedError, RuntimeError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _refresh_telemetry()
        return vault.posture_dict()

    @app.post("/v1/auth/vault/turn-off")
    async def turn_off_vault() -> dict[str, Any]:
        """Move what the encrypted vault holds to the default store and delete the vault."""
        vault = get_vault()
        try:
            await asyncio.to_thread(vault.disable_encrypted_store)
        except SecretVaultLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        except (SecretVaultConflictError, SecretStoreBlockedError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _refresh_telemetry()
        return vault.posture_dict()

    @app.post("/v1/auth/vault/unlock")
    async def unlock_vault(body: _PassphraseVaultRequest) -> dict[str, Any]:
        vault = get_vault()
        try:
            vault.unlock(body.passphrase.get_secret_value())
        except SecretVaultInvalidPassphraseError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except SecretStoreBlockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _refresh_telemetry()
        return vault.posture_dict()

    @app.post("/v1/auth/vault/lock")
    async def lock_vault() -> dict[str, Any]:
        vault = get_vault()
        await asyncio.to_thread(_recall_all_active_delegations, app)
        vault.lock()
        try:
            from clio_agent.gact.external_agents.proxy_session import (  # noqa: PLC0415
                invalidate_all_proxy_grants,
            )

            invalidate_all_proxy_grants()
        except Exception:  # noqa: BLE001
            pass
        _refresh_telemetry()
        return vault.posture_dict()

    @app.post("/v1/auth/vault/reset")
    async def reset_vault_route() -> dict[str, Any]:
        vault = get_vault()
        if not isinstance(vault.store, EncryptedFileStore):
            raise HTTPException(
                status_code=409,
                detail="Active backend is not an encrypted file vault.",
            )
        await asyncio.to_thread(_recall_all_active_delegations, app)
        try:
            vault.store.reset()
            delete_store_preference(vault.directory)
            reset_vault()
            posture = get_vault().posture_dict()
        except (SecretVaultConflictError, SecretStoreBlockedError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _clear_runtime_sessions_after_reset(app)
        _refresh_telemetry()
        return posture

    @app.post("/v1/auth/migrate")
    async def migrate_vault() -> dict[str, Any]:
        vault = get_vault()
        try:
            report = await asyncio.to_thread(migrate_to_vault, vault)
        except SecretStoreBlockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except SecretVaultLockedError as exc:
            raise HTTPException(status_code=423, detail=str(exc)) from exc
        _refresh_telemetry()
        data = report.to_dict()
        total = len(report.migrated_credentials) + len(report.migrated_named_secrets)
        return {
            **data,
            "status": "nothing_to_migrate" if report.already_migrated else "migrated",
            "total_migrated": total,
            "posture": vault.posture_dict(),
        }
