"""Boundary contracts for Deliverable 4: Vault migration, redaction, MCP headers, and sign-out revocation."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from unittest.mock import patch

import httpx

from clio_agent.gact.storage.auth import StorageAuth
from clio_agent.providers.model_discovery.overlay import stored_vault_api_key
from clio_agent.runtime.report_redaction import redactor_for_this_computer, stored_secrets
from clio_agent.tools import mcp_secrets
from clio_agent.tools.mcp_durable_oauth import VaultTokenStorage
from clio_agent.vault import VAULT_MIGRATION_RECEIPT, get_vault, migrate_to_vault, reset_vault


def test_legacy_migration_and_report_redaction_without_json_files(
    tmp_path: Path, monkeypatch
) -> None:
    """Legacy JSON files migrate into Vault, disappear from disk, and stay redacted."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    reset_vault()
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

        mcp_url = "https://mcp.example.test/v1"
        mcp_access = "mcp-d4-access-token-9876543210"
        gateway_key = "gw-d4-typed-secret-9876543210"
        (sdir / "mcp_oauth_tokens.json").write_text(
            json.dumps(
                {
                    "schema": "clio-agent.mcp-oauth-tokens.v1",
                    "entries": {
                        mcp_url: {
                            "tokens": {
                                "access_token": mcp_access,
                                "token_type": "Bearer",
                                "refresh_token": "mcp-d4-refresh-token-9876543210",
                                "expires_in": 3600,
                            },
                            "token_expires_at": 1999999999.0,
                            "authorization_context": {
                                "metadata": {"token_endpoint": "https://mcp.example.test/token"},
                                "issuer": "https://mcp.example.test",
                            },
                            "client_info": {
                                "client_id": "mcp-d4-client",
                                "redirect_uris": ["http://127.0.0.1:1/callback"],
                            },
                        },
                        '["clio-server-secrets","gateway"]': {
                            "secrets": {"headers.X-Gateway-Key": gateway_key}
                        },
                    },
                }
            ),
            encoding="utf-8",
        )

        # Opening the vault runs the one-time migration; an explicit rerun is a no-op.
        vault = get_vault()
        report = migrate_to_vault(vault, config_dir=cfg)
        assert report.already_migrated and not report.errors
        assert not storage_creds.exists()
        assert not (sdir / "provider_api_keys.json").exists()
        assert not (sdir / "codex_credential.json").exists()
        assert not (sdir / "mcp_oauth_tokens.json").exists()
        # Codex CLI-client sign-ins are retired: the dynamic-client flow needs a new sign-in.
        receipt = json.loads((vault.directory / VAULT_MIGRATION_RECEIPT).read_text("utf-8"))
        assert receipt["retired_codex_keys"] == ["provider-oauth/codex/default"]

        # Rewired consumers read the migrated Vault entries seamlessly.
        assert stored_vault_api_key("openai") == api_key
        assert StorageAuth(storage_creds).account_connected("os-owner:alice", "clio_1", "github")
        # MCP servers stay signed in, and a typed server secret still fills its reference.
        mcp_store = VaultTokenStorage(mcp_url)
        assert mcp_store.has_tokens()
        mcp_tokens = asyncio.run(mcp_store.get_tokens())
        assert mcp_tokens is not None and mcp_tokens.access_token == mcp_access
        assert mcp_store.token_expiry() == 1999999999.0
        client = asyncio.run(mcp_store.get_client_info())
        assert client is not None and client.client_id == "mcp-d4-client"
        mcp_raw = vault.store.get_entry_raw(f"mcp/{mcp_store._account}")
        assert mcp_raw is not None
        assert json.loads(mcp_raw)["renewal"]["token_endpoint"] == "https://mcp.example.test/token"
        filled = mcp_secrets.fill("gateway", {"X-Gateway-Key": "${secret.headers.X-Gateway-Key}"})
        assert filled == {"X-Gateway-Key": gateway_key}

        # Problem-report redaction catches every token via get_vault().secret_strings().
        vault_secrets = get_vault().secret_strings()
        assert gh_token in vault_secrets
        assert api_key in vault_secrets

        secrets_found = stored_secrets(cfg)
        assert gh_token in secrets_found
        assert api_key in secrets_found
        redacted = redactor_for_this_computer(config_dir=cfg).apply(f"leak: {gh_token} / {api_key}")
        assert gh_token not in redacted
        assert api_key not in redacted
    finally:
        reset_vault()


def test_mcp_move_out_extracts_all_non_exempt_headers(tmp_path: Path, monkeypatch) -> None:
    """Custom HTTP auth headers move to ${secret.*}; Accept/Content-Type/User-Agent stay inline."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    reset_vault()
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
        reset_vault()


def test_sign_out_revokes_upstream_and_clears_local_artifacts(tmp_path: Path, monkeypatch) -> None:
    """Signing out invokes RFC 7009 revocation and removes Vault entry + hosts.yml + grants."""
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    reset_vault()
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

        calls: list[tuple[str, object]] = []

        def fake_post(url: str, **kwargs: object) -> httpx.Response:
            calls.append((url, kwargs.get("data")))
            return httpx.Response(200, request=httpx.Request("POST", url))

        with patch.object(httpx.Client, "post", side_effect=fake_post):
            outcomes = auth.sign_out("os-owner:alice", "clio_1", "google_drive")

        assert calls[0] == (
            "https://oauth2.googleapis.com/revoke",
            {"token": "1//test_refresh_token_value"},
        )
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
        reset_vault()
