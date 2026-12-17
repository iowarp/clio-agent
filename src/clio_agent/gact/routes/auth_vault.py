"""HTTP routes for secret-store posture, encrypted-vault setup/lock/unlock/reset, and migration."""

from __future__ import annotations

from typing import Any

from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict, Field, SecretStr

from clio_agent.secrets import (
    SecretStoreBlockedError,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    get_secret_store,
    migrate_legacy_secrets,
)


class _PassphraseVaultRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    passphrase: SecretStr = Field(..., min_length=1, exclude=True, repr=False)


def _refresh_telemetry() -> None:
    try:
        from clio_agent.telemetry.exporter import get_telemetry_service  # noqa: PLC0415

        get_telemetry_service().record_secret_store_health()
    except Exception:  # noqa: BLE001
        pass


def _clear_runtime_sessions_after_reset(app: FastAPI) -> None:
    """Drop in-memory provider/storage sessions and CLIO's ``gh/hosts.yml`` after vault reset."""
    try:
        service = getattr(app.state, "connected_storage", None)
        if service is not None:
            service.github.clear()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.runtime.github_cli_account import remove_account  # noqa: PLC0415

        remove_account()
    except Exception:  # noqa: BLE001
        pass
    try:
        from clio_agent.providers.copilot.sessions import SESSION_POOL  # noqa: PLC0415

        SESSION_POOL.release_all()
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
    """Register ``/v1/auth/*`` secret-store posture and vault lifecycle routes."""

    @app.get("/v1/auth/posture")
    async def auth_posture() -> dict[str, Any]:
        return get_secret_store().posture_dict()

    @app.post("/v1/auth/vault/setup")
    async def setup_vault(body: _PassphraseVaultRequest) -> dict[str, Any]:
        store = get_secret_store()
        try:
            posture = store.setup_encrypted_vault(body.passphrase.get_secret_value())
        except (SecretVaultConflictError, SecretStoreBlockedError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _refresh_telemetry()
        return posture

    @app.post("/v1/auth/vault/unlock")
    async def unlock_vault(body: _PassphraseVaultRequest) -> dict[str, Any]:
        store = get_secret_store()
        try:
            store.unlock(body.passphrase.get_secret_value())
        except SecretVaultInvalidPassphraseError as exc:
            raise HTTPException(status_code=401, detail=str(exc)) from exc
        except SecretStoreBlockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _refresh_telemetry()
        return store.posture_dict()

    @app.post("/v1/auth/vault/lock")
    async def lock_vault() -> dict[str, Any]:
        store = get_secret_store()
        store.lock()
        try:
            from clio_agent.grants import get_local_issuer  # noqa: PLC0415

            get_local_issuer(store).revoke_all(reason="vault_locked")
        except Exception:  # noqa: BLE001
            pass
        _refresh_telemetry()
        return store.posture_dict()

    @app.post("/v1/auth/vault/reset")
    async def reset_vault() -> dict[str, Any]:
        store = get_secret_store()
        try:
            posture = store.reset_encrypted_vault()
        except (SecretVaultConflictError, SecretStoreBlockedError) as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        try:
            from clio_agent.grants import get_local_issuer  # noqa: PLC0415

            get_local_issuer(store).revoke_all(reason="vault_reset")
        except Exception:  # noqa: BLE001
            pass
        _clear_runtime_sessions_after_reset(app)
        _refresh_telemetry()
        return posture

    @app.post("/v1/auth/migrate")
    async def migrate_vault() -> dict[str, Any]:
        store = get_secret_store()
        try:
            report = migrate_legacy_secrets(store)
        except SecretStoreBlockedError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        _refresh_telemetry()
        return {
            "status": report.status,
            "backend": report.backend,
            "home_scope": report.home_scope,
            "migrated_counts": report.migrated_counts,
            "total_migrated": report.total_migrated,
            "removed_files": report.removed_files,
            "rewritten_files": report.rewritten_files,
            "reason": report.reason,
            "posture": store.posture_dict(),
        }
