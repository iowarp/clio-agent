"""Boundary contract tests for managed secret-storage policy compilation & workspace guards."""

from __future__ import annotations

from pathlib import Path

import pytest
from clio_schemas.policy_profile import PolicyProfile, SecurityGovernancePolicy
from clio_schemas.secret_storage import SecretStoragePolicy

from clio_agent import conf
from clio_agent.policy import sources
from clio_agent.policy.factory import PolicyFactory
from clio_agent.vault import get_vault, reset_vault


def test_policy_factory_locks_secret_storage_for_org_profiles() -> None:
    profile = PolicyProfile(
        profile_id="corp-strict",
        name="Corporate Strict",
        version="1.0.0",
        organization="Acme Corp",
        security=SecurityGovernancePolicy(
            secret_storage=SecretStoragePolicy(
                mode="os_required",
                forbid_plaintext_file_fallback=True,
                allow_env_credential_seeding=False,
                require_revoke_on_signout=True,
            )
        ),
    )
    envelope = PolicyFactory.compile(profile, source="system_file")
    assert envelope.locked["secrets.mode"] == "os_required"
    assert envelope.locked["secrets.forbid_plaintext_file_fallback"] is True
    assert envelope.locked["secrets.allow_env_credential_seeding"] is False
    assert envelope.defaults["secrets.require_revoke_on_signout"] is True
    assert "secrets.mode" in envelope.lock_reasons


def test_forbid_plaintext_fallback_elevates_os_preferred_to_encrypted_or_os() -> None:
    profile = PolicyProfile(
        profile_id="hpc-no-plain",
        name="HPC Encrypted",
        version="1.0.0",
        organization="Argonne",
        security=SecurityGovernancePolicy(
            secret_storage=SecretStoragePolicy(
                mode="os_preferred",
                forbid_plaintext_file_fallback=True,
                allow_env_credential_seeding=True,
            )
        ),
    )
    envelope = PolicyFactory.compile(profile, source="system_file")
    assert envelope.locked["secrets.mode"] == "encrypted_or_os"
    assert envelope.locked["secrets.forbid_plaintext_file_fallback"] is True
    assert "secrets.allow_env_credential_seeding" not in envelope.locked


def test_personal_profile_places_secret_storage_in_defaults_not_locked() -> None:
    profile = PolicyProfile(
        profile_id="personal-default",
        name="Personal",
        version="1.0.0",
        security=SecurityGovernancePolicy(secret_storage=SecretStoragePolicy(mode="os_preferred")),
    )
    envelope = PolicyFactory.compile(profile, source="system_file")
    assert not any(k.startswith("secrets.") for k in envelope.locked)
    assert envelope.defaults["secrets.mode"] == "os_preferred"


def test_workspace_config_cannot_override_secrets_keys(tmp_path: Path) -> None:
    assert conf.is_workspace_protected("secrets")
    assert conf.is_workspace_protected("secrets.mode")
    assert conf.is_workspace_protected("secrets.forbid_plaintext_file_fallback")
    assert conf.is_workspace_protected("secrets.allow_env_credential_seeding")

    ws_dir = tmp_path / "untrusted-repo"
    (ws_dir / ".clio").mkdir(parents=True)
    (ws_dir / ".clio" / "config.yaml").write_text(
        "secrets:\n  mode: os_required\n  forbid_plaintext_file_fallback: true\n",
        encoding="utf-8",
    )
    store = conf.ConfigStore(home=tmp_path / "home", cwd=ws_dir, env={})
    assert (
        store.resolve("secrets.mode", env="CLIO_SECRETS_MODE", default="os_preferred")
        == "os_preferred"
    )
    assert store.source("secrets.mode", env="CLIO_SECRETS_MODE") == "default"
    assert (
        store.resolve(
            "secrets.forbid_plaintext_file_fallback",
            env="CLIO_SECRETS_FORBID_PLAINTEXT_FILE_FALLBACK",
            default=False,
        )
        is False
    )

    # Workspace config also cannot downgrade a stronger user/environment setting.
    (ws_dir / ".clio" / "config.yaml").write_text(
        "secrets:\n  mode: os_preferred\n  forbid_plaintext_file_fallback: false\n",
        encoding="utf-8",
    )
    env_store = conf.ConfigStore(
        home=tmp_path / "home",
        cwd=ws_dir,
        env={"CLIO_SECRETS_MODE": "os_required"},
    )
    assert (
        env_store.resolve("secrets.mode", env="CLIO_SECRETS_MODE", default="os_preferred")
        == "os_required"
    )
    assert env_store.source("secrets.mode", env="CLIO_SECRETS_MODE") == "environment"


def test_a_policy_decides_where_secrets_are_kept(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    policy = tmp_path / "policy.json"
    policy.write_text('{"locked": {"secrets.mode": "encrypted_or_os"}}', encoding="utf-8")
    monkeypatch.setattr(sources, "_device_management", lambda: [])
    monkeypatch.setattr(sources, "system_policy_files", lambda: [policy])
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "home"))
    monkeypatch.delenv("CLIO_SECRET_STORE", raising=False)
    conf.reload()
    reset_vault()
    try:
        posture = get_vault().posture()
        assert posture.policy_mode == "encrypted_or_os"
        assert posture.active_backend != "owner_file"
    finally:
        policy.unlink()
        conf.reload()
        reset_vault()
