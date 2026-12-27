"""The launch overlay: what whoever starts a server may set, and what it cannot."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from clio_agent import conf
from clio_agent.launch_settings import LAUNCH_SETTINGS_ENV, LaunchSettingsUnreadable
from clio_agent.policy import loader


def _store(tmp_path: Path, launch: Any, **env: str) -> conf.ConfigStore:
    """A store with a person's config.yaml, a workspace's, and a launch file."""

    user, work = tmp_path / "home", tmp_path / "work"
    (work / ".clio-agent" / "shared").mkdir(parents=True)
    user.mkdir()
    (user / "config.yaml").write_text(
        "sandbox: {enabled: true}\nlimits: {lm_call_s: 60, turn_timeout_s: 70}\n", encoding="utf-8"
    )
    (work / ".clio-agent" / "shared" / "config.yaml").write_text(
        "limits: {lm_call_s: 61}\n", encoding="utf-8"
    )
    path = tmp_path / "launch.json"
    path.write_text(launch if isinstance(launch, str) else json.dumps(launch), encoding="utf-8")
    return conf.ConfigStore(
        cwd=work,
        env={"CLIO_AGENT_CONFIG_DIR": str(user), LAUNCH_SETTINGS_ENV: str(path), **env},
    )


def _read(store: conf.ConfigStore, key: str) -> tuple[Any, str]:
    value = store.resolve(key, env="CLIO_TEST_VALUE", default=None)
    return value, store.source(key, env="CLIO_TEST_VALUE")


def test_a_launch_setting_wins_over_every_config_file_and_the_environment(tmp_path: Path) -> None:
    given = {"limits.lm_call_s": 3600, "sandbox.enabled": False}
    store = _store(tmp_path, given, CLIO_TEST_VALUE="5")
    assert _read(store, "limits.lm_call_s") == (3600, "launch")
    assert _read(store, "sandbox.enabled") == (False, "launch")  # protected from a workspace
    assert _read(store, "limits.turn_timeout_s") == (70, "user")  # its neighbour is untouched
    assert "3600" not in (tmp_path / "home" / "config.yaml").read_text(encoding="utf-8")


def test_a_managed_lock_wins_over_a_launch_setting(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(loader, "locked_keys", lambda: {"sandbox.enabled": True})
    store = _store(tmp_path, {"sandbox.enabled": False, "limits.lm_call_s": 3600})
    assert _read(store, "sandbox.enabled") == (True, "managed")
    assert _read(store, "limits.lm_call_s") == (3600, "launch")
    assert store.launch_settings_locked() == ["sandbox.enabled"]


@pytest.mark.parametrize("held", ["not json", "[1]", '{"a": 1, "a.b": 2}'])
def test_launch_settings_that_cannot_be_used_are_an_error(tmp_path: Path, held: str) -> None:
    store = _store(tmp_path, held)
    with pytest.raises(LaunchSettingsUnreadable, match="launch_settings_unreadable"):
        store.resolve("limits.lm_call_s", env="CLIO_TEST_VALUE", default=1)
