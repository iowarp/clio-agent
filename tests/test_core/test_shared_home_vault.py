"""``CLIO_HOME_VAULT_DIR``: a CLIO with a home of its own uses the person's vault."""

from __future__ import annotations

from pathlib import Path

import pytest

from clio_agent import paths
from clio_agent.vault import get_vault, reset_vault
from clio_agent.vault.store import resolve_home_scope


def test_another_home_reads_the_persons_vault_as_a_home_vault(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("CLIO_USER_DIR", "CLIO_AGENT_CONFIG_DIR", "CLIO_VAULT_DIR", "CLIO_HOME_VAULT_DIR"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("CLIO_SECRET_STORE", "file")
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "person"))
    reset_vault()
    try:
        person = get_vault()
        person.set_secret("probe", "saved-by-the-person")
        # The OS credential store files secrets under the home's service name.
        service = resolve_home_scope(config_dir=person.directory.parent).service_name

        monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "own"))
        reset_vault()
        assert get_vault().secret("probe") is None

        # A key an older release left in the server's own home stays there.
        legacy = paths.user_config_dir() / "provider-api-keys.json"
        legacy.write_text('{"openai": "sk-own-home-000000"}', encoding="utf-8")
        monkeypatch.setenv("CLIO_HOME_VAULT_DIR", str(person.directory))
        reset_vault()
        shared = get_vault()
        assert shared.directory == person.directory == paths.secret_store_dir()
        assert shared.identity == person.identity and shared.identity.role == "home"
        assert shared.secret("probe") == "saved-by-the-person"
        assert resolve_home_scope(config_dir=shared.directory.parent).service_name == service
        assert legacy.is_file()

        # The person's own server without a relocated home saves under the default service.
        default = tmp_path / "home" / ".config" / "clio-agent"
        env = {"XDG_CONFIG_HOME": str(default.parent)}
        guest = {
            **env,
            "CLIO_AGENT_HOME": str(tmp_path / "own"),
            "CLIO_HOME_VAULT_DIR": str(default / "storage-auth"),
        }
        assert (
            resolve_home_scope(config_dir=default, env=guest, platform="linux").service_name
            == resolve_home_scope(config_dir=default, env=env, platform="linux").service_name
            == "ai.iowarp.clio"
        )
    finally:
        reset_vault()
