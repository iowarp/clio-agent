"""An ALCF session in the Globus SDK's tokens.json is imported into the default home's Vault."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from clio_schemas.vault import Bearer, Credential, SignedInOrigin, Upkeep

from clio_agent.providers import argonne_auth
from clio_agent.vault import get_vault, reset_vault

GATEWAY = argonne_auth.GATEWAY_CLIENT_ID
TOKEN = {
    "resource_server": GATEWAY,
    "identity_id": "00000000-0000-0000-0000-000000000000",
    "scope": argonne_auth.GATEWAY_SCOPE,
    "access_token": "at-legacy-globus",
    "refresh_token": "rt-legacy-globus",
    "expires_at_seconds": 4102444800,
    "token_type": "Bearer",
}


@pytest.fixture
def legacy(tmp_path: Path, monkeypatch) -> Path:
    """A Globus SDK token file holding an ALCF gateway session, in a fresh home."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    for var in argonne_auth._ENV_TOKEN_VARS:
        monkeypatch.delenv(var, raising=False)
    path = tmp_path / "globus" / "tokens.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "data": {"DEFAULT": {GATEWAY: TOKEN}},
                "format_version": "1.0",
                "globus-sdk.version": "3.50.0",
            }
        ),
        encoding="utf-8",
    )
    monkeypatch.setattr(argonne_auth, "token_paths", lambda: (str(path),))
    reset_vault()
    yield path
    reset_vault()


@pytest.fixture
def default_home(monkeypatch) -> None:
    """Each test runs in its own (non-default) home; treat its Vault as the default one."""
    monkeypatch.setattr(argonne_auth, "_imports_legacy_token_file", lambda vault: True)


def test_session_is_imported_and_used(legacy: Path, default_home) -> None:
    assert argonne_auth.tokens_exist()
    assert argonne_auth.get_access_token(allow_interactive=False) == "at-legacy-globus"

    cred = get_vault().get("argonne")
    assert cred.resource == GATEWAY
    assert cred.renewal is not None
    assert cred.renewal.refresh_token == "rt-legacy-globus"
    assert cred.renewal.renewer == "globus_oauth"
    # Left in place for the other Globus SDK tools that share it.
    assert legacy.is_file()


def test_a_stored_sign_in_is_never_replaced(legacy: Path, default_home) -> None:
    get_vault().put(
        Credential(
            id="argonne/default",
            provider="argonne",
            kind="globus_oauth",
            account="default",
            secret=Bearer(token="at-newer-sign-in"),
            upkeep=Upkeep.NOTHING,
            expires_at=datetime(2100, 1, 1, tzinfo=UTC),
            origin=SignedInOrigin(),
            updated_at=datetime.now(UTC),
        )
    )

    assert not argonne_auth.import_legacy_token_file()
    assert argonne_auth.get_access_token(allow_interactive=False) == "at-newer-sign-in"


def test_another_home_does_not_import(legacy: Path) -> None:
    # CLIO_AGENT_HOME is set, so this Vault belongs to a non-default home.
    assert not argonne_auth._imports_legacy_token_file(get_vault())
    assert not argonne_auth.import_legacy_token_file()
    assert not get_vault().list(provider="argonne")


def test_a_file_without_a_gateway_token_is_ignored(legacy: Path, default_home) -> None:
    legacy.write_text(
        json.dumps({"data": {"DEFAULT": {"auth.globus.org": {"access_token": "at-auth"}}}}),
        encoding="utf-8",
    )

    assert not argonne_auth.import_legacy_token_file()
    assert not argonne_auth.tokens_exist()
