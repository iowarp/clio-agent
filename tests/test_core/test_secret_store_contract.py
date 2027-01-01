"""CI boundary contract for the self-contained ``clio_agent.vault`` package.

Guards the real storage and delegation boundaries:
- UTF-16 two-phase chunking (> 10 KB, generation overwrite GC, crash before manifest)
- Deterministic ``home_scope`` isolation across CLIO homes
- ``Vault`` put/get/sign_out/list, ``posture``, and owner file permissions
- Authenticated ``Scrypt + AES-256-GCM`` encrypted store setup/lock/unlock/tamper/reset
- Single-use claim contention on ``Keeper``
- ``Keeper`` source renewal and ``CredentialExpired`` naming the home vault
- ``validate_codex_payload`` wire contract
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
from datetime import UTC, datetime, timedelta
from pathlib import Path

import httpx
import pytest
from clio_schemas.secret_storage import SecretStoragePolicy
from clio_schemas.vault import (
    ApiKey,
    Bearer,
    Credential,
    CredentialExpired,
    CredentialMissing,
    Renewal,
    SignedInOrigin,
    Upkeep,
)
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact.routes.auth_delegations import register_auth_delegations_routes
from clio_agent.gact.vault_settings import persist_vault_ask_mode
from clio_agent.providers.codex.wire_validation import validate_codex_payload
from clio_agent.vault import (
    EncryptedFileStore,
    EntryFileStore,
    Keeper,
    LocalDirCarrier,
    SecretVaultConflictError,
    SecretVaultInvalidPassphraseError,
    SecretVaultLockedError,
    SecretVaultTamperedError,
    Vault,
    VaultSettings,
    get_vault,
    migrate_to_vault,
    reset_vault,
)
from clio_agent.vault.plain_file import PLAIN_FILE_RECEIPT, bring_in, left_behind
from clio_agent.vault.store.chunking import (
    delete_chunked,
    parse_chunked_manifest,
    read_chunked,
    utf16_len,
    write_chunked,
)
from clio_agent.vault.store.os_keyring import BackendProbeResult
from clio_agent.vault.store.scoping import resolve_home_scope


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


def _disk_full(*_args: object, **_kwargs: object) -> None:
    raise OSError("No space left on device")


def _api_key_cred(provider: str, key: str, *, account: str = "default") -> Credential:
    return Credential(
        id=f"{provider}/{account}",
        provider=provider,
        kind="api_key",
        account=account,
        secret=ApiKey(key=key),
        upkeep=Upkeep.NOTHING,
        origin=SignedInOrigin(),
        updated_at=datetime.now(UTC),
    )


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


def test_vault_put_get_list_sign_out_and_owner_permissions(tmp_path: Path) -> None:
    vault_dir = tmp_path / "vault"
    vault = Vault.open(vault_dir, role="home", env={"CLIO_SECRET_STORE": "file"})

    cred = _api_key_cred("openai", "sk-vault-contract-123456")
    vault.put(cred)
    loaded = vault.get("openai")
    assert isinstance(loaded.secret, ApiKey)
    assert loaded.secret.key == "sk-vault-contract-123456"

    listed = vault.list(provider="openai")
    assert [item.id for item in listed] == ["openai/default"]
    assert "sk-vault-contract-123456" in vault.secret_strings()

    entry_files = list((vault_dir / "entries").glob("*.json"))
    assert entry_files
    if sys.platform == "win32":
        proc = subprocess.run(
            ["icacls", str(entry_files[0])],
            capture_output=True,
            text=True,
            check=True,
        )
        out = proc.stdout
        assert "NT AUTHORITY\\SYSTEM:(F)" in out
        assert "BUILTIN\\Users" not in out
        assert "Authenticated Users" not in out
    else:
        assert stat.S_IMODE(os.stat(vault_dir).st_mode) == 0o700
        assert stat.S_IMODE(os.stat(entry_files[0]).st_mode) == 0o600

    vault.sign_out("openai/default")
    assert vault.list(provider="openai") == []
    with pytest.raises(CredentialMissing):
        vault.get("openai")

    assert vault.can_set_up_encrypted_vault() is False
    posture_payload = vault.posture_dict()
    assert posture_payload["can_set_up_encrypted_vault"] is False
    assert posture_payload["host_platform"] == sys.platform
    with pytest.raises(SecretVaultConflictError):
        vault.enable_encrypted_store("override-blocked-passphrase")


def test_encrypted_vault_setup_lock_unlock_tamper_and_reset(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fallback_dir = tmp_path / "fallback-home" / "config" / "vault"
    fallback_vault = Vault.open(
        fallback_dir,
        role="home",
        store_override=EntryFileStore(fallback_dir, host_reason="os_keyring_unavailable"),
        env={},
    )
    fallback_vault.put(_api_key_cred("openai", "sk-plaintext-upgrade-123456"))
    fallback_vault.set_secret("provider-key/extra", "named-plaintext-secret")
    assert list((fallback_dir / "entries").glob("*.json"))
    assert list((fallback_dir / "named").glob("*.json"))
    assert fallback_vault.can_set_up_encrypted_vault() is True
    fallback_posture = fallback_vault.posture_dict()
    assert fallback_posture["can_set_up_encrypted_vault"] is True
    assert fallback_posture["host_platform"] == sys.platform

    upgraded_posture = fallback_vault.enable_encrypted_store("upgrade-passphrase-123")
    assert upgraded_posture.active_backend == "encrypted_file"
    assert fallback_vault.can_set_up_encrypted_vault() is False
    assert fallback_vault.posture_dict()["can_set_up_encrypted_vault"] is False
    assert not list((fallback_dir / "entries").glob("*.json"))
    assert not list((fallback_dir / "named").glob("*.json"))
    upgraded_cred = fallback_vault.get("openai")
    assert isinstance(upgraded_cred.secret, ApiKey)
    assert upgraded_cred.secret.key == "sk-plaintext-upgrade-123456"
    assert fallback_vault.secret("provider-key/extra") == "named-plaintext-secret"

    # Turned off again, it goes back to the store this computer has, with all it held.
    fallback_vault.lock()
    with pytest.raises(SecretVaultLockedError):
        fallback_vault.disable_encrypted_store()
    fallback_vault.unlock("upgrade-passphrase-123")
    no_keyring = BackendProbeResult(
        available=False, backend=None, label="", reason="os_keyring_unavailable"
    )
    monkeypatch.setattr("clio_agent.vault.vault.probe_os_keyring", lambda **_kwargs: no_keyring)
    with monkeypatch.context() as full:
        full.setattr(EntryFileStore, "put_named", _disk_full)
        with pytest.raises(OSError, match="No space"):
            fallback_vault.disable_encrypted_store()
    assert fallback_vault.posture_dict()["can_turn_off_encrypted_vault"] is True
    assert not list((fallback_dir / "entries").glob("*.json"))
    assert [info.id for info in fallback_vault.list(provider="openai")] == ["openai/default"]

    assert fallback_vault.disable_encrypted_store().active_backend == "owner_file"
    assert not (fallback_dir / "vault.v2.enc").exists()
    assert fallback_vault.posture_dict()["can_turn_off_encrypted_vault"] is False
    kept = Vault.open(fallback_dir, store_override=EntryFileStore(fallback_dir), env={})
    assert [info.id for info in kept.list(provider="openai")] == ["openai/default"]
    assert kept.secret("provider-key/extra") == "named-plaintext-secret"

    vault_dir = tmp_path / "home" / "config" / "vault"
    enc_store = EncryptedFileStore(vault_dir, scrypt_n=1024)
    vault = Vault.open(
        vault_dir,
        role="home",
        settings=VaultSettings(policy=SecretStoragePolicy(mode="encrypted_or_os")),
        store_override=enc_store,
        env={},
    )
    assert vault.posture().active_backend == "encrypted_file"
    assert vault.posture().locked is True

    with pytest.raises(SecretVaultLockedError):
        vault.set_secret("provider-key/openai", "sk-test-secret-123456")

    vault.unlock("correct-horse-battery-staple")
    assert vault.posture().locked is False
    vault.put(_api_key_cred("openai", "sk-test-secret-123456"))
    loaded = vault.get("openai")
    assert isinstance(loaded.secret, ApiKey)
    assert loaded.secret.key == "sk-test-secret-123456"

    enc_path = vault_dir / "vault.v2.enc"
    raw_disk = enc_path.read_text(encoding="utf-8")
    assert "sk-test-secret-123456" not in raw_disk

    # Wrong passphrase fails deterministically.
    vault.lock()
    assert vault.posture().locked is True
    with pytest.raises(SecretVaultInvalidPassphraseError):
        vault.unlock("wrong-passphrase")

    # Tampering with ciphertext fails GCM authentication.
    envelope = json.loads(raw_disk)
    ct = bytearray(base64.b64decode(envelope["ciphertext_b64"]))
    ct[0] ^= 0xFF
    envelope["ciphertext_b64"] = base64.b64encode(bytes(ct)).decode("ascii")
    enc_path.write_text(json.dumps(envelope), encoding="utf-8")

    with pytest.raises((SecretVaultInvalidPassphraseError, SecretVaultTamperedError)):
        vault.unlock("correct-horse-battery-staple")

    # Reset wipes encrypted vault cleanly and re-locks.
    enc_store.reset()
    assert not enc_path.exists()
    assert vault.posture().locked is True
    vault.unlock("fresh-passphrase-2")
    vault.set_secret("provider-key/openai", "sk-after-reset-67890")
    assert vault.secret("provider-key/openai") == "sk-after-reset-67890"


def test_a_site_told_not_to_ask_asks_again_once_the_person_takes_that_back(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_SECRET_STORE", "memory")
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "person"))
    reset_vault()
    try:
        vault = get_vault()
        vault.put(_api_key_cred("openai", "sk-site-approval-123456"))
        sites = LocalDirCarrier({"ares/login": tmp_path / "ares"})

        def asks() -> bool:
            return vault.plan(["openai"], ["ares/login"], None, carrier=sites).requires_approval

        assert asks()
        vault.record_site_approval("ares/login", ["openai"])
        persist_vault_ask_mode("never", site_id="ares/login", vault=vault)
        assert not asks()

        app = FastAPI()
        register_auth_delegations_routes(app)
        client = TestClient(app)
        assert "ares/login" in client.get("/v1/auth/credentials").json()["approved_sites"]
        assert client.delete("/v1/auth/approved-sites/ares/login").status_code == 200
        assert asks()
        after = client.get("/v1/auth/credentials").json()
        assert after["approved_sites"] == {} and after["site_ask_modes"] == {}
        assert client.delete("/v1/auth/approved-sites/ares/login").status_code == 404
    finally:
        reset_vault()


def test_plain_files_move_into_the_store_the_policy_allows(tmp_path: Path) -> None:
    home = tmp_path / "vault"
    before = Vault.open(home, store_override=EntryFileStore(home))
    before.put(_api_key_cred("openai", "sk-earlier"))
    before.set_secret("plugin/token", "named-earlier")
    plain = EntryFileStore(home)
    kept = {path: path.read_bytes() for path in plain.files()}
    assert len(kept) == 2

    rules = VaultSettings(policy=SecretStoragePolicy(mode="encrypted_or_os"), policy_locked=True)
    vault = Vault.open(home, settings=rules, store_override=EncryptedFileStore(home))
    bring_in(vault)
    assert left_behind(vault) == "earlier_sign_ins_need_unlock"
    assert {path: path.read_bytes() for path in plain.files()} == kept

    vault.unlock("correct horse")
    assert left_behind(vault) is None and plain.files() == []
    assert vault.secret("plugin/token") == "named-earlier"
    moved = vault.store.get_entry_raw(_api_key_cred("openai", "x").id)
    assert moved is not None and "sk-earlier" in moved
    receipt = (home / PLAIN_FILE_RECEIPT).read_text(encoding="utf-8")
    assert "earlier" not in receipt.replace("plain_file_receipt", "")

    (home / PLAIN_FILE_RECEIPT).unlink()
    bring_in(vault)
    assert not (home / PLAIN_FILE_RECEIPT).exists(), "there was nothing to move"


def test_keeper_claim_contention_source_renewal_and_expired_names_home(tmp_path: Path) -> None:
    refresh_calls = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_calls
        refresh_calls += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"ghu_renewed_token_{refresh_calls}",
                "refresh_token": f"ghr_renewed_refresh_{refresh_calls}",
                "expires_in": 7200,
            },
        )

    transport = httpx.MockTransport(handler)
    probe_ok = httpx.MockTransport(lambda _request: httpx.Response(200))
    home_dir = tmp_path / "home-vault"
    site_dir = tmp_path / "site-vault"
    home = Vault.open(
        home_dir,
        role="home",
        label="Laptop Home",
        env={"CLIO_SECRET_STORE": "file"},
        renew_transport=transport,
    )
    site = Vault.open(
        site_dir,
        role="site",
        label="Cluster Site",
        env={"CLIO_SECRET_STORE": "file"},
    )
    now = datetime.now(UTC)
    home.put(
        Credential(
            id="github/default",
            provider="github",
            kind="oauth",
            account="default",
            secret=Bearer(token="ghu_initial_token"),
            renewal=Renewal(
                refresh_token="ghr_initial_refresh",
                token_endpoint="https://github.com/login/oauth/access_token",
                client_id="Iv1.testclient",
                single_use=True,
                renewer="github_app_oauth",
            ),
            upkeep=Upkeep.ITSELF,
            expires_at=now + timedelta(minutes=2),
            origin=SignedInOrigin(),
            updated_at=now,
        )
    )

    carrier = LocalDirCarrier(
        {"cluster": site_dir},
        site_labels={"cluster": "Cluster Site"},
        probe_transport=probe_ok,
    )
    plan = home.plan(
        ["github"],
        ["cluster"],
        lease_until=now + timedelta(hours=2),
        carrier=carrier,
    )
    delegations = home.delegate(plan, carrier)
    assert len(delegations) == 1

    # Single-use claim contention: an active _keeper.claim skips overlapping passes.
    keeper = Keeper(home, carrier, interval_s=60.0)
    held_claim = keeper._acquire_claim()
    assert held_claim is not None
    try:
        contended = keeper.run_once()
        assert contended["skipped"] is True
        assert contended["reason"] == "keeper_claim_held"
    finally:
        keeper._release_claim(held_claim)

    # Keeper renews source-upkeep credential and pushes it to the site vault.
    result = keeper.run_once()
    assert result["skipped"] is False
    assert refresh_calls >= 1
    delegated_cred = site.get("github")
    assert isinstance(delegated_cred.secret, Bearer)
    assert delegated_cred.secret.token.startswith("ghu_renewed_token_")

    # When a site entry is expired and source-maintained, CredentialExpired names the home vault.
    expired_entry = delegated_cred.model_copy(
        update={"expires_at": now - timedelta(minutes=5), "upkeep": Upkeep.SOURCE}
    )
    site.store.put_entry_raw(expired_entry.id, expired_entry.model_dump_json())
    with pytest.raises(CredentialExpired) as exc_info:
        site.get("github")
    assert [v.label for v in exc_info.value.home_vaults] == ["Laptop Home"]


def test_rotating_secret_renewal_pushes_and_surfaces_unreachable_site(tmp_path: Path) -> None:
    home_dir = tmp_path / "home_vault"
    online_dir = tmp_path / "online_site"
    offline_dir = tmp_path / "offline_site"

    refresh_calls = 0

    def _mock_handler(request: httpx.Request) -> httpx.Response:
        nonlocal refresh_calls
        refresh_calls += 1
        return httpx.Response(
            200,
            json={
                "access_token": f"ghu_rotated_token_{refresh_calls}",
                "refresh_token": f"ghr_rotated_refresh_{refresh_calls}",
                "expires_in": 28800,
                "refresh_token_expires_in": 15897600,
            },
        )

    transport = httpx.MockTransport(_mock_handler)
    probe_ok = httpx.MockTransport(lambda _request: httpx.Response(200))
    home = Vault.open(
        home_dir,
        role="home",
        label="Laptop Home",
        env={"CLIO_SECRET_STORE": "file"},
        renew_transport=transport,
    )
    online_site = Vault.open(
        online_dir,
        role="site",
        label="Ares Cluster",
        env={"CLIO_SECRET_STORE": "file"},
    )
    offline_site = Vault.open(
        offline_dir,
        role="site",
        label="Cloud Host",
        env={"CLIO_SECRET_STORE": "file"},
    )
    now = datetime.now(UTC)
    home.put(
        Credential(
            id="github/default",
            provider="github",
            kind="github_app",
            account="default",
            secret=Bearer(token="ghu_initial_token"),
            renewal=Renewal(
                refresh_token="ghr_initial_refresh",
                token_endpoint="https://github.com/login/oauth/access_token",
                client_id="Iv1.testclient",
                single_use=True,
                refresh_ends_old_secret=True,
                renewer="github_app_oauth",
            ),
            upkeep=Upkeep.SOURCE,
            expires_at=now + timedelta(hours=6),
            origin=SignedInOrigin(),
            updated_at=now,
        )
    )

    both_carrier = LocalDirCarrier(
        {"ares": online_dir, "cloud": offline_dir},
        site_labels={"ares": "Ares Cluster", "cloud": "Cloud Host"},
        probe_transport=probe_ok,
    )
    home.set_carrier(both_carrier)
    plan = home.plan(
        ["github"],
        ["ares", "cloud"],
        lease_until=now + timedelta(hours=4),
        carrier=both_carrier,
    )
    assert not plan.excluded
    created = home.delegate(plan, both_carrier)
    assert len(created) == 2
    initial_ares = online_site.get("github")
    assert isinstance(initial_ares.secret, Bearer)
    assert initial_ares.secret.token == "ghu_initial_token"

    # Simulate Cloud Host becoming unreachable when home forces a rotating renewal.
    partial_carrier = LocalDirCarrier(
        {"ares": online_dir},
        site_labels={"ares": "Ares Cluster", "cloud": "Cloud Host"},
        probe_transport=probe_ok,
    )
    home.set_carrier(partial_carrier)
    refreshed = home.renew("github")
    assert isinstance(refreshed.secret, Bearer)
    assert refreshed.secret.token == "ghu_rotated_token_1"

    # Reachable cluster receives the rotated secret immediately even though TTL was 6h.
    ares_cred = online_site.get("github")
    assert isinstance(ares_cred.secret, Bearer)
    assert ares_cred.secret.token == "ghu_rotated_token_1"

    by_site = {d.site_id: d for d in home.delegations()}
    assert by_site["ares"].state == "working"
    assert by_site["cloud"].state == "needs_home"
    assert by_site["cloud"].needs_home_by is None
    assert by_site["cloud"].last_error_code == "renewal_push_unreachable"
    assert "Cloud Host" in by_site["cloud"].last_error

    # Once Cloud Host is reachable again, Keeper catches up from delivered_digests and heals it.
    home.set_carrier(both_carrier)
    keeper = Keeper(home, both_carrier, interval_s=60.0)
    summary = keeper.run_once()
    assert summary["refreshed_delegations"] == 1
    cloud_cred = offline_site.get("github")
    assert isinstance(cloud_cred.secret, Bearer)
    assert cloud_cred.secret.token == "ghu_rotated_token_1"
    assert {d.site_id: d.state for d in home.delegations()} == {
        "ares": "working",
        "cloud": "working",
    }


def test_legacy_migration_writes_vault_and_removes_plaintext(tmp_path: Path) -> None:
    config_dir = tmp_path / "config"
    secret_dir = config_dir / "storage-auth"
    secret_dir.mkdir(parents=True)

    (secret_dir / "provider_api_keys.json").write_text(
        json.dumps(
            {
                "schema": "clio-agent.provider-api-keys.v1",
                "entries": {"openai": {"api_key": "sk-legacy-openai-999"}},
            }
        ),
        encoding="utf-8",
    )

    vault = Vault.open(config_dir / "vault", role="home", env={"CLIO_SECRET_STORE": "file"})
    report = migrate_to_vault(vault, config_dir=config_dir)
    assert not report.already_migrated and not report.errors
    assert not (secret_dir / "provider_api_keys.json").exists()
    loaded = vault.get("openai")
    assert isinstance(loaded.secret, ApiKey)
    assert loaded.secret.key == "sk-legacy-openai-999"
    assert "sk-legacy-openai-999" in vault.secret_strings()


def test_validate_codex_payload_contract() -> None:
    valid = {
        "model": "gpt-5",
        "instructions": "Be concise.",
        "input": [{"role": "user", "content": "Hello"}],
        "store": False,
        "stream": True,
        "tools": [{"type": "function", "name": "ping", "parameters": {}}],
    }
    validate_codex_payload(valid)

    with pytest.raises(ValueError, match="store=False"):
        validate_codex_payload({**valid, "store": True})
    with pytest.raises(ValueError, match="stream=True"):
        validate_codex_payload({**valid, "stream": False})
    with pytest.raises(ValueError, match="role='system'"):
        validate_codex_payload({**valid, "input": [{"role": "system", "content": "no"}]})
    with pytest.raises(ValueError, match="forbids top-level parameter"):
        validate_codex_payload({**valid, "temperature": 0.2})


def test_vault_package_is_self_contained() -> None:
    vault_dir = Path(__file__).resolve().parents[2] / "src" / "clio_agent" / "vault"
    forbidden = ("clio_agent.gact", "clio_agent.providers", "clio_agent.tools", "clio_agent.arc")
    for py_file in sorted(vault_dir.rglob("*.py")):
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    assert not alias.name.startswith(forbidden), f"{py_file}: imports {alias.name}"
            elif isinstance(node, ast.ImportFrom) and node.module:
                assert not node.module.startswith(forbidden), f"{py_file}: imports {node.module}"
