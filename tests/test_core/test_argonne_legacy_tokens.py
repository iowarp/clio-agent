"""ALCF tokens: globus-sdk 4 storage and the one-time import of a Globus tokens.json."""

import json

import pytest

pytest.importorskip("globus_sdk")

from clio_agent.providers import argonne_auth  # noqa: E402

TOKEN = {
    "resource_server": argonne_auth.GATEWAY_CLIENT_ID,
    "identity_id": "00000000-0000-0000-0000-000000000000",
    "scope": "openid",
    "access_token": "at-test",
    "refresh_token": "rt-test",
    "expires_at_seconds": 4102444800,
    "token_type": "Bearer",
}


def _write_legacy(path):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(
            {
                "data": {"DEFAULT": {argonne_auth.GATEWAY_CLIENT_ID: TOKEN}},
                "format_version": "1.0",
                "globus-sdk.version": "3.50.0",
            }
        )
    )


def _as_default_home(monkeypatch):
    """Each test runs in its own (non-default) home; present its store as the default one."""
    import dataclasses

    real = argonne_auth.get_secret_store()

    class _Default:
        home_scope = dataclasses.replace(real.home_scope, is_default=True)

        def __getattr__(self, name):
            return getattr(real, name)

    monkeypatch.setattr(argonne_auth, "get_secret_store", lambda: _Default())


def test_token_storage_builds_on_installed_globus_sdk():
    import globus_sdk

    storage = argonne_auth._build_token_storage(globus_sdk)
    assert storage.get_token_data_by_resource_server() == {}


def test_legacy_token_file_is_imported_once(tmp_path, monkeypatch):
    import globus_sdk

    legacy = tmp_path / "globus" / "tokens.json"
    _write_legacy(legacy)
    monkeypatch.setattr(argonne_auth, "token_paths", lambda: (str(legacy),))
    _as_default_home(monkeypatch)

    storage = argonne_auth._build_token_storage(globus_sdk)
    data = storage.get_token_data_by_resource_server()
    assert data[argonne_auth.GATEWAY_CLIENT_ID].access_token == "at-test"
    # Now held by the SecretStore: found again without the file.
    legacy.unlink()
    assert argonne_auth.GATEWAY_CLIENT_ID in argonne_auth._load_stored_argonne_map()


def test_legacy_file_without_gateway_token_is_ignored(tmp_path, monkeypatch):
    legacy = tmp_path / "globus" / "tokens.json"
    legacy.parent.mkdir(parents=True)
    legacy.write_text(json.dumps({"data": {"DEFAULT": {"auth.globus.org": {"x": 1}}}}))
    monkeypatch.setattr(argonne_auth, "token_paths", lambda: (str(legacy),))
    assert argonne_auth._import_legacy_token_file() == {}


def test_legacy_file_is_not_imported_into_another_home(tmp_path, monkeypatch):
    from types import SimpleNamespace

    legacy = tmp_path / "globus" / "tokens.json"
    _write_legacy(legacy)
    monkeypatch.setattr(argonne_auth, "token_paths", lambda: (str(legacy),))
    store = SimpleNamespace(home_scope=SimpleNamespace(is_default=False))
    monkeypatch.setattr(argonne_auth, "get_secret_store", lambda: store)
    assert argonne_auth._import_legacy_token_file() == {}
