"""Boundary contracts for Deliverable 4: migration, redaction, MCP headers, and sign-out revocation."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import patch

import httpx

from clio_agent.gact.storage.auth import StorageAuth
from clio_agent.providers.api_key_store import ProviderApiKeyStore
from clio_agent.providers.codex.credentials import CodexCredentialStore
from clio_agent.runtime.report_redaction import redactor_for_this_computer, stored_secrets
from clio_agent.secrets import SecretStore, migrate_legacy_secrets, reset_secret_store
from clio_agent.tools import mcp_secrets


def test_legacy_migration_and_report_redaction_without_json_files(
    tmp_path: Path, monkeypatch
) -> None:
    """Legacy JSON vaults migrate into SecretStore, disappear from disk, and stay redacted."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "owner_file")
    reset_secret_store()
    try:
        from clio_agent import paths

        cfg = paths.user_config_dir()
        sdir = paths.secret_store_dir()
        sdir.mkdir(parents=True, exist_ok=True)

        gh_token = "ghu_d4_migrated_secret_token_9876543210"
        api_key = "sk-d4-migrated-api-key-9876543210"
        codex_tok = "codex-d4-access-token-9876543210"

        storage_creds = sdir / "credentials.json"
        storage_creds.write_text(
            json.dumps(
                {
                    "schema": "clio-agent.storage-credentials.v1",
                    "entries": {
                        "account_d4test01": {
                            "kind": "account",
                            "provider": "github",
                            "principal": "os-owner:alice",
                            "clio_id": "clio_1",
                            "host_id": "local",
                            "tokens": {
                                "access_token": gh_token,
                                "username": "alice",
                                "expires_at": 1999999999.0,
                            },
                        }
                    },
                }
            ),
            encoding="utf-8",
        )
        (sdir / "provider_api_keys.json").write_text(
            json.dumps(
                {
                    "schema": "clio-agent.provider-api-keys.v1",
                    "entries": {"openai": {"api_key": api_key}},
                }
            ),
            encoding="utf-8",
        )
        (sdir / "codex_credential.json").write_text(
            json.dumps(
                {
                    "schema": "clio-agent.codex-credential.v1",
                    "entries": {
                        "default": {
                            "type": "oauth",
                            "provider": "codex",
                            "account_id": "acct_d4_test",
                            "access": codex_tok,
                            "refresh": "codex-d4-refresh-token-9876543210",
                            "expires_at_ms": 1999999999000,
                        }
                    },
                }
            ),
            encoding="utf-8",
        )

        store = SecretStore(secret_dir=sdir, override="owner_file")
        report = migrate_legacy_secrets(store, config_dir=cfg)
        assert report.status == "migrated"
        assert not storage_creds.exists()
        assert not (sdir / "provider_api_keys.json").exists()
        assert not (sdir / "codex_credential.json").exists()

        # Rewired stores read the migrated values seamlessly.
        assert ProviderApiKeyStore().load("openai") == api_key
        loaded_codex = CodexCredentialStore().load()
        assert loaded_codex is not None
        assert loaded_codex.access_token == codex_tok
        assert StorageAuth(storage_creds).account_connected("os-owner:alice", "clio_1", "github")

        # Problem-report redaction catches every token even with zero legacy JSONs left on disk.
        secrets_found = stored_secrets(cfg)
        assert gh_token in secrets_found
        assert api_key in secrets_found
        assert codex_tok in secrets_found
        redacted = redactor_for_this_computer(config_dir=cfg).apply(f"leak: {gh_token} / {api_key}")
        assert gh_token not in redacted
        assert api_key not in redacted
    finally:
        reset_secret_store()


def test_mcp_move_out_extracts_all_non_exempt_headers(tmp_path: Path, monkeypatch) -> None:
    """Custom HTTP auth headers move to ${secret.*}; Accept/Content-Type/User-Agent stay inline."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "owner_file")
    reset_secret_store()
    try:
        spec = {
            "transport": "http",
            "url": "https://mcp.example.test/v1",
            "headers": {
                "Accept": "application/json",
                "Content-Type": "application/json",
                "User-Agent": "clio/test",
                "X-API-Key": "custom-secret-key-value-12345",
                "X-Tenant-Auth": "tenant-secret-token-67890",
            },
        }
        redacted_doc, moved = mcp_secrets.move_out({"mcp_servers": {"demo": spec}})
        redacted_spec = redacted_doc["mcp_servers"]["demo"]
        assert redacted_spec["headers"]["Accept"] == "application/json"
        assert redacted_spec["headers"]["Content-Type"] == "application/json"
        assert redacted_spec["headers"]["User-Agent"] == "clio/test"
        assert redacted_spec["headers"]["X-API-Key"] == "${secret.headers.X-API-Key}"
        assert redacted_spec["headers"]["X-Tenant-Auth"] == "${secret.headers.X-Tenant-Auth}"
        assert "demo.headers.X-API-Key" in moved
        assert "demo.headers.X-Tenant-Auth" in moved
        filled = mcp_secrets.fill("demo", redacted_spec["headers"])
        assert filled["X-API-Key"] == "custom-secret-key-value-12345"
        assert filled["X-Tenant-Auth"] == "tenant-secret-token-67890"
    finally:
        reset_secret_store()


def test_sign_out_revokes_upstream_and_clears_local_artifacts(tmp_path: Path, monkeypatch) -> None:
    """Signing out invokes RFC 7009 revocation and removes SecretStore entry + hosts.yml + grants."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "owner_file")
    reset_secret_store()
    try:
        from clio_agent import paths
        from clio_agent.plugins import account_grants
        from clio_agent.runtime import github_cli_account

        cred_path = paths.user_config_dir() / "storage-auth" / "credentials.json"
        auth = StorageAuth(cred_path)
        auth.seed_access_token(
            "os-owner:alice",
            "clio_1",
            "google_drive",
            "ya29.test_access_token_value",
            refresh_token="1//test_refresh_token_value",
        )
        # Seed a plugin grant file for google_drive to verify cleanup.
        account_grants.write_grant(
            "sample-plugin",
            "google_drive",
            [{"access_token": "ya29.test_access_token_value"}],
        )
        assert (account_grants.grants_root() / "sample-plugin" / "google_drive.json").exists()

        calls: list[str] = []

        def fake_post(url: str, **kwargs: object) -> httpx.Response:
            calls.append(url)
            return httpx.Response(200, request=httpx.Request("POST", url))

        with patch("httpx.post", side_effect=fake_post):
            outcomes = auth.sign_out("os-owner:alice", "clio_1", "google_drive")

        assert len(calls) == 2
        assert all(o.status == "revoked" for o in outcomes)
        assert not auth.account_connected("os-owner:alice", "clio_1", "google_drive")
        assert not (account_grants.grants_root() / "sample-plugin" / "google_drive.json").exists()

        # Verify GitHub sign-out also removes hosts.yml.
        auth.seed_access_token(
            "os-owner:alice", "clio_1", "github", "ghu_test_signout_token", username="alice"
        )
        github_cli_account.write_account("ghu_test_signout_token", "alice")
        assert (github_cli_account.account_config_dir() / "hosts.yml").exists()
        auth.sign_out("os-owner:alice", "clio_1", "github")
        assert not (github_cli_account.account_config_dir() / "hosts.yml").exists()
        assert not auth.account_connected("os-owner:alice", "clio_1", "github")
    finally:
        reset_secret_store()


def test_credential_location_reports_environment_and_honours_policy_lock(
    tmp_path: Path, monkeypatch
) -> None:
    """credential_location reflects active env provenance, store precedence, and policy lock."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "owner_file")
    monkeypatch.setenv("OPENAI_API_KEY", "sk-env-openai-test-value")
    monkeypatch.setenv("GH_TOKEN", "ghu_env_github_test_value")
    monkeypatch.setenv("CLIO_ARGONNE_TOKEN", "alcf-env-bearer-test-value")
    monkeypatch.delenv("CLIO_SECRETS_ALLOW_ENV_CREDENTIAL_SEEDING", raising=False)
    reset_secret_store()
    try:
        from clio_agent import paths
        from clio_agent.providers import argonne_auth
        from clio_agent.providers.api_key_store import ProviderApiKeyStore
        from clio_agent.providers.model_discovery.overlay import resolve_cloud_api_key

        api_store = ProviderApiKeyStore()
        auth = StorageAuth(paths.user_config_dir() / "storage-auth" / "credentials.json")

        # Env vars supply active credentials when nothing overrides them.
        openai_loc = api_store.location("openai")
        assert openai_loc.backend == "environment"
        assert openai_loc.scope == "OPENAI_API_KEY"
        assert resolve_cloud_api_key("openai") == "sk-env-openai-test-value"

        gh_loc = auth.account_location("github")
        assert gh_loc.backend == "environment"
        assert gh_loc.scope == "GH_TOKEN"

        alcf_loc = argonne_auth.credential_location()
        assert alcf_loc.backend == "environment"
        assert alcf_loc.scope == "CLIO_ARGONNE_TOKEN"

        # Policy lock blocking environment credentials suppresses env resolution and location.
        monkeypatch.setenv("CLIO_SECRETS_ALLOW_ENV_CREDENTIAL_SEEDING", "false")
        reset_secret_store()

        assert resolve_cloud_api_key("openai") == ""
        blocked_openai = api_store.location("openai")
        assert blocked_openai.backend == "owner_file"
        assert "OPENAI_API_KEY" in blocked_openai.detail

        blocked_gh = auth.account_location("github")
        assert blocked_gh.backend == "owner_file"
        assert "GH_TOKEN" in blocked_gh.detail

        blocked_alcf = argonne_auth.credential_location()
        assert blocked_alcf.backend == "owner_file"
        assert "CLIO_ARGONNE_TOKEN" in blocked_alcf.detail

        # Re-enable env credentials and verify saved store entries win for API keys & GitHub.
        monkeypatch.delenv("CLIO_SECRETS_ALLOW_ENV_CREDENTIAL_SEEDING", raising=False)
        reset_secret_store()

        api_store.save("openai", "sk-saved-openai-value")
        assert resolve_cloud_api_key("openai") == "sk-saved-openai-value"
        assert api_store.location("openai").backend == "owner_file"

        auth.seed_access_token("os-owner:alice", "clio_1", "github", "ghu_saved_github_value")
        assert auth.account_location("github").backend == "owner_file"
    finally:
        reset_secret_store()
