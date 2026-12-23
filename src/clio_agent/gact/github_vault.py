"""Shared GitHub account access backed strictly by CLIO's token vault.

One GitHub sign-in in CLIO covers private-marketplace publication, private
marketplace installation/updates, and public marketplace pull-request submission.
This module never falls back to the ``gh`` CLI or ambient environment variables.
"""

from __future__ import annotations

from typing import Any

from clio_schemas.vault import Bearer, VaultError
from fastapi import FastAPI

GITHUB = "github"


def _direct_vault_github(storage: Any) -> tuple[bool, str, str]:
    """Read an active, non-external GitHub Bearer credential directly from CLIO's vault."""
    try:
        vault = storage.auth.vault()
    except Exception:  # noqa: BLE001
        return False, "", ""
    try:
        if vault.posture().locked:
            return False, "", ""
    except VaultError:
        return False, "", ""
    for provider in (GITHUB, "copilot"):
        try:
            infos = [
                info
                for info in vault.list(provider=provider, include_external=False)
                if info.rejected_at is None
            ]
        except VaultError:
            continue
        for info in reversed(infos):
            try:
                raw = vault.store.get_entry_raw(info.id)
                if not raw:
                    continue
                from clio_schemas.vault import Credential  # noqa: PLC0415

                cred = Credential.model_validate_json(raw)
            except (VaultError, ValueError):
                continue
            if isinstance(cred.secret, Bearer) and cred.secret.token.strip():
                username = str(cred.secret.extra.get("username") or "").strip()
                return True, username, cred.secret.token.strip()
    return False, "", ""


def github_vault_account(app: FastAPI) -> tuple[bool, str]:
    """Return ``(signed_in, account_name)`` from CLIO's token vault only."""
    storage = getattr(getattr(app, "state", None), "connected_storage", None)
    if storage is None:
        return False, ""
    if storage.auth.account_connected(storage.principal, storage.store.clio_id, GITHUB):
        name = storage.auth.account_name(storage.principal, storage.store.clio_id, GITHUB)
        return True, name
    signed_in, name, _token = _direct_vault_github(storage)
    return signed_in, name


def github_vault_token(app: FastAPI, *, refresh_within: float = 60.0) -> str:
    """Return the GitHub access token from CLIO's token vault, or raise PermissionError."""
    storage = getattr(getattr(app, "state", None), "connected_storage", None)
    if storage is None:
        raise PermissionError("GitHub sign-in is not available on this CLIO.")
    if storage.auth.account_connected(storage.principal, storage.store.clio_id, GITHUB):
        token, _expires = storage.auth.account_token(
            storage.principal,
            storage.store.clio_id,
            GITHUB,
            refresh_within=refresh_within,
        )
        if token.strip():
            return token.strip()
    signed_in, _name, token = _direct_vault_github(storage)
    if signed_in and token:
        return token
    raise PermissionError("Sign in to GitHub in CLIO to continue.")


def optional_github_vault_token(app: FastAPI) -> str | None:
    """Return the vaulted GitHub token when signed in, else ``None``."""
    try:
        return github_vault_token(app)
    except (PermissionError, VaultError):
        return None
