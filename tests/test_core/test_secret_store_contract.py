"""CI boundary contract for the self-contained ``clio_agent.secrets`` package.

Guards the real storage boundaries:
- UTF-16 two-phase chunking (> 10 KB, generation overwrite GC, crash before manifest)
- Deterministic ``home_scope`` isolation across CLIO homes
- Authenticated ``Scrypt + AES-256-GCM`` vault tamper rejection & lock enforcement
- OS permission enforcement (POSIX 0600/0700 or Windows NTFS user-only DACL)
- Byte-verified legacy JSON/YAML migration + atomic plaintext removal + fail-closed policy
- Package self-containment (zero imports from gact, providers, tools, or arc)
"""

from __future__ import annotations

import ast
import base64
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import pytest
from clio_schemas.secret_storage import SecretStoragePolicy

from clio_agent.secrets import (
    BackendProbeResult,
    SecretStore,
    SecretStoreBlockedError,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    SecretVaultTamperedError,
    delete_chunked,
    migrate_legacy_secrets,
    parse_chunked_manifest,
    read_chunked,
    resolve_home_scope,
    utf16_len,
    write_chunked,
)


class _DictKV:
    def __init__(self, *, fail_on_key: str | None = None) -> None:
        self.data: dict[str, str] = {}
        self.fail_on_key = fail_on_key

    def get_raw(self, key: str) -> str | None:
        return self.data.get(key)

    def set_raw(self, key: str, value: str) -> None:
        if self.fail_on_key is not None and key == self.fail_on_key:
            raise RuntimeError("simulated crash before manifest commit")
        self.data[key] = value

    def delete_raw(self, key: str) -> bool:
        return self.data.pop(key, None) is not None


def test_chunking_large_payload_overwrites_and_crash_recovery() -> None:
    kv = _DictKV()
    # > 10 KB payload including surrogate-pair emoji to guard UTF-16 boundary splitting.
    first_payload = ("globus-token-🔑-" + "A" * 120) * 90
    assert utf16_len(first_payload) > 10_000

    chunks_v1 = write_chunked(kv, "storage-oauth/globus/account_1", first_payload)
    assert chunks_v1 > 10
    assert read_chunked(kv, "storage-oauth/globus/account_1") == first_payload
    manifest_v1 = parse_chunked_manifest(kv.data["storage-oauth/globus/account_1"])
    assert manifest_v1 is not None
    gen_v1, count_v1 = manifest_v1
    assert count_v1 == chunks_v1

    # Simulated crash before manifest write must leave v1 completely intact.
    kv.fail_on_key = "storage-oauth/globus/account_1"
    with pytest.raises(RuntimeError, match="simulated crash"):
        write_chunked(kv, "storage-oauth/globus/account_1", "B" * 12_000)
    kv.fail_on_key = None
    assert read_chunked(kv, "storage-oauth/globus/account_1") == first_payload

    # Clean overwrite commits v2 and garbage-collects v1 chunks.
    second_payload = ("globus-v2-" + "Z" * 110) * 100
    chunks_v2 = write_chunked(kv, "storage-oauth/globus/account_1", second_payload)
    assert read_chunked(kv, "storage-oauth/globus/account_1") == second_payload
    assert not any(f"#{gen_v1}#" in key for key in kv.data)
    assert chunks_v2 > 10

    # Delete removes manifest and every chunk key.
    assert delete_chunked(kv, "storage-oauth/globus/account_1") is True
    assert kv.data == {}


def test_home_scope_isolation(tmp_path: Path) -> None:
    home_a = tmp_path / "home-a" / "config"
    home_b = tmp_path / "home-b" / "config"
    scope_a = resolve_home_scope(config_dir=home_a, env={"CLIO_AGENT_HOME": str(home_a.parent)})
    scope_b = resolve_home_scope(config_dir=home_b, env={"CLIO_AGENT_HOME": str(home_b.parent)})
    scope_default = resolve_home_scope(env={})

    assert scope_default.home_scope == "default"
    assert scope_default.service_name == "ai.iowarp.clio"
    assert scope_a.home_scope.startswith("home-")
    assert scope_a.service_name != scope_default.service_name
    assert scope_a.service_name != scope_b.service_name


def test_encrypted_vault_lock_and_tamper_rejection(tmp_path: Path) -> None:
    secret_dir = tmp_path / "storage-auth"
    store = SecretStore(
        secret_dir=secret_dir,
        policy=SecretStoragePolicy(mode="encrypted_or_os"),
        override="encrypted_file",
        os_probe=BackendProbeResult(available=False, reason="headless"),
        scrypt_n=1024,  # Fast contract KDF parameter; production default is 2**17.
    )
    assert store.posture().active_backend == "encrypted_file"
    assert store.posture().locked is True

    with pytest.raises(SecretVaultLockedError):
        store.set_secret("provider-key/openai", "sk-test-secret-123456")

    store.unlock("correct-horse-battery-staple")
    assert store.posture().locked is False
    store.set_secret("provider-key/openai", "sk-test-secret-123456")
    assert store.get_secret("provider-key/openai") == "sk-test-secret-123456"

    vault_path = secret_dir / "vault.v2.enc"
    raw_disk = vault_path.read_text(encoding="utf-8")
    assert "sk-test-secret-123456" not in raw_disk

    # Wrong passphrase fails deterministically.
    store.lock()
    with pytest.raises(SecretVaultInvalidPassphraseError):
        store.unlock("wrong-passphrase")

    # Tampering with ciphertext fails GCM authentication.
    envelope = json.loads(raw_disk)
    ct = bytearray(base64.b64decode(envelope["ciphertext_b64"]))
    ct[0] ^= 0xFF
    envelope["ciphertext_b64"] = base64.b64encode(bytes(ct)).decode("ascii")
    vault_path.write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises((SecretVaultInvalidPassphraseError, SecretVaultTamperedError)):
        store.unlock("correct-horse-battery-staple")


def test_owner_file_permissions_enforced(tmp_path: Path) -> None:
    secret_dir = tmp_path / "storage-auth"
    store = SecretStore(
        secret_dir=secret_dir,
        override="file",
        os_probe=BackendProbeResult(available=False, reason="headless"),
    )
    store.set_secret("provider-key/demo", "demo-token-abcdef")
    vault_path = secret_dir / "vault.v2.json"
    assert vault_path.is_file()

    if sys.platform == "win32":
        proc = subprocess.run(
            ["icacls", str(vault_path)],
            capture_output=True,
            text=True,
            check=True,
        )
        out = proc.stdout
        assert "NT AUTHORITY\\SYSTEM:(F)" in out
        assert "BUILTIN\\Users" not in out
        assert "Authenticated Users" not in out
    else:
        assert stat.S_IMODE(os.stat(secret_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(vault_path).st_mode) == 0o600


def test_legacy_migration_and_fail_closed_policy(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    secret_dir = config_dir / "storage-auth"
    secret_dir.mkdir(parents=True)

    (secret_dir / "credentials.json").write_text(
        json.dumps(
            {
                "schema": "clio-agent.storage-credentials.v1",
                "entries": {
                    "account_abc123": {
                        "provider": "github",
                        "access_token": "gho_legacy_token_999999",
                        "scopes": ["repo"],
                    },
                    "s3-keys:src_1": {
                        "access_key_id": "AKIA_TEST_1234",
                        "secret_access_key": "s3_secret_key_abcdef",
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    (secret_dir / "provider_api_keys.json").write_text(
        json.dumps(
            {
                "schema": "clio-agent.provider-api-keys.v1",
                "entries": {"openai": {"api_key": "sk-legacy-openai-999"}},
            }
        ),
        encoding="utf-8",
    )
    (config_dir / "mcp.yaml").write_text(
        "servers:\n"
        "  gateway:\n"
        "    url: https://mcp.example.com\n"
        "    headers:\n"
        "      Accept: application/json\n"
        "      X-Gateway-Key: gw-secret-value-123\n",
        encoding="utf-8",
    )

    # Policy os_required on a host without an OS keyring must fail closed and leave legacy files untouched.
    blocked_store = SecretStore(
        secret_dir=secret_dir,
        config_dir=config_dir,
        policy=SecretStoragePolicy(mode="os_required"),
        policy_locked=True,
        os_probe=BackendProbeResult(available=False, reason="linux_dbus_unavailable"),
    )
    blocked_report = migrate_legacy_secrets(blocked_store, config_dir=config_dir)
    assert blocked_report.status == "policy_blocked"
    with pytest.raises(SecretStoreBlockedError):
        blocked_store.get_secret("provider-key/openai")
    assert (secret_dir / "credentials.json").is_file()

    # Migrating into an active store writes, byte-verifies, writes receipt, and deletes plaintext JSONs.
    file_store = SecretStore(
        secret_dir=secret_dir,
        config_dir=config_dir,
        override="file",
        os_probe=BackendProbeResult(available=False, reason="headless"),
    )
    report = migrate_legacy_secrets(file_store, config_dir=config_dir)
    assert report.status == "migrated"
    assert not (secret_dir / "credentials.json").exists()
    assert not (secret_dir / "provider_api_keys.json").exists()
    assert (secret_dir / "migration_receipt.json").is_file()
    assert (
        file_store.get_secret(
            "provider-key/openai",
            min_ttl_s=60,
            resource_server="api.openai.com",
        )
        == "sk-legacy-openai-999"
    )
    assert (
        file_store.get_secret("mcp-secret/mcp.gateway.header.x-gateway-key")
        == "gw-secret-value-123"
    )
    meta_key = file_store.get_metadata("provider-key/openai")
    meta_oauth = file_store.get_metadata("storage-oauth/github/account_abc123")
    meta_s3 = file_store.get_metadata("storage-s3/src_1")
    assert meta_key is not None and meta_key.export_class == "static_secret"
    assert meta_oauth is not None and meta_oauth.export_class == "access_token_only"
    assert meta_s3 is not None and meta_s3.export_class == "static_secret"
    assert "gw-secret-value-123" not in (config_dir / "mcp.yaml").read_text(encoding="utf-8")
    assert "sk-legacy-openai-999" in file_store.known_secret_values()
    assert "gho_legacy_token_999999" in file_store.known_secret_values()


def test_encrypted_vault_setup_restart_and_reset_contract(tmp_path: Path) -> None:
    secret_dir = tmp_path / "home" / "config" / "storage-auth"
    no_os = BackendProbeResult(available=False, reason="test_os_refused")

    # 1. Start on owner_file fallback -> can_set_up_encrypted_vault is True.
    store = SecretStore(
        secret_dir=secret_dir,
        config_dir=secret_dir.parent,
        env={},
        os_probe=no_os,
        scrypt_n=2**14,
    )
    assert store.posture().active_backend == "owner_file"
    assert store.can_set_up_encrypted_vault() is True
    store.set_secret("provider-key/openai", "sk-owner-secret-12345")
    owner_path = secret_dir / "vault.v2.json"
    enc_path = secret_dir / "vault.v2.enc"
    assert owner_path.is_file()

    # 2. Setup copies and verifies every owner-file entry, writes home preference, deletes owner file.
    posture = store.setup_encrypted_vault("vault-passphrase-1")
    assert posture["active_backend"] == "encrypted_file"
    assert posture["locked"] is False
    assert posture["can_set_up_encrypted_vault"] is False
    assert not owner_path.exists()
    assert enc_path.is_file()
    assert "sk-owner-secret-12345" not in enc_path.read_text(encoding="utf-8")
    assert store.get_secret("provider-key/openai") == "sk-owner-secret-12345"

    # Second setup must conflict (already encrypted_file).
    with pytest.raises(SecretVaultConflictError):
        store.setup_encrypted_vault("vault-passphrase-2")

    # 3. Restart with no env var loads encrypted_file in locked state; explicit CLIO_SECRET_STORE wins.
    restarted = SecretStore(
        secret_dir=secret_dir,
        config_dir=secret_dir.parent,
        env={},
        os_probe=no_os,
        scrypt_n=2**14,
    )
    assert restarted.posture().active_backend == "encrypted_file"
    assert restarted.posture().locked is True
    assert restarted.can_set_up_encrypted_vault() is False
    with pytest.raises(SecretVaultLockedError):
        restarted.get_secret("provider-key/openai")
    restarted.unlock("vault-passphrase-1")
    assert restarted.get_secret("provider-key/openai") == "sk-owner-secret-12345"

    explicit_file = SecretStore(
        secret_dir=secret_dir,
        config_dir=secret_dir.parent,
        env={"CLIO_SECRET_STORE": "file"},
        os_probe=no_os,
        scrypt_n=2**14,
    )
    assert explicit_file.posture().active_backend == "owner_file"
    assert explicit_file.can_set_up_encrypted_vault() is False

    # 4. Reset deletes vault and sign-ins and stays fail-closed (encrypted_file, locked) across restarts.
    reset_posture = restarted.reset_encrypted_vault()
    assert reset_posture["active_backend"] == "encrypted_file"
    assert reset_posture["locked"] is True
    assert not enc_path.exists()
    assert not owner_path.exists()
    assert restarted.list_metadata() == {}

    after_reset = SecretStore(
        secret_dir=secret_dir,
        config_dir=secret_dir.parent,
        env={},
        os_probe=no_os,
        scrypt_n=2**14,
    )
    assert after_reset.posture().active_backend == "encrypted_file"
    assert after_reset.posture().locked is True
    with pytest.raises(SecretVaultLockedError):
        after_reset.set_secret("provider-key/openai", "sk-should-fail-locked")
    after_reset.unlock("fresh-passphrase-2")
    after_reset.set_secret("provider-key/openai", "sk-after-reset-67890")
    assert after_reset.get_secret("provider-key/openai") == "sk-after-reset-67890"

    # 5. Policy os_required / locked policy forbids setup.
    blocked_dir = tmp_path / "blocked" / "config" / "storage-auth"
    locked_policy_store = SecretStore(
        secret_dir=blocked_dir,
        config_dir=blocked_dir.parent,
        policy=SecretStoragePolicy(mode="os_preferred"),
        policy_locked=True,
        env={},
        os_probe=no_os,
        scrypt_n=2**14,
    )
    assert locked_policy_store.can_set_up_encrypted_vault() is False
    with pytest.raises(SecretVaultConflictError):
        locked_policy_store.setup_encrypted_vault("nope")


def test_secrets_package_is_self_contained() -> None:
    secrets_dir = Path(__file__).resolve().parents[2] / "src" / "clio_agent" / "secrets"
    forbidden = ("clio_agent.gact", "clio_agent.providers", "clio_agent.tools", "clio_agent.arc")
    for py_file in sorted(secrets_dir.glob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{py_file}: imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{py_file}: imports {node.module}"
