"""The boundary between an administrator's policy and the one whoever starts CLIO names."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from clio_agent.policy import sources
from clio_agent.policy.administrators_hooks import administrators_hooks
from clio_agent.policy.loader import load_managed_policy, reload_managed_policy
from clio_agent.policy.sources import PolicyNoticeReason


def _policy(path: Path, name: str) -> Path:
    path.write_text(
        json.dumps({"profile_id": name, "name": name, "version": "1"}), encoding="utf-8"
    )
    return path


@pytest.fixture
def system_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Where this computer's only system policy would be; the test decides whether it is."""
    path = tmp_path / "system" / "policy.json"
    path.parent.mkdir()
    monkeypatch.setattr(sources, "system_policy_files", lambda: [path])
    monkeypatch.setattr(sources, "_device_management", lambda: [])
    monkeypatch.delenv(sources.VARIABLE, raising=False)
    return path


def test_without_a_policy_there_is_nothing_to_say(system_file: Path) -> None:
    loaded = load_managed_policy()
    assert (loaded.envelope, loaded.source_path, loaded.notices) == (None, "", ())


def test_the_variable_names_a_policy_where_the_system_has_none(
    system_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    mine = _policy(tmp_path / "mine.json", "mine")
    monkeypatch.setenv(sources.VARIABLE, str(mine))
    loaded = load_managed_policy()
    assert loaded.envelope is not None and loaded.envelope.profile.name == "mine"
    assert (loaded.source_path, loaded.notices) == (str(mine), ())


@pytest.mark.parametrize("readable", [True, False])
def test_the_variable_never_replaces_the_systems_policy(
    system_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, readable: bool
) -> None:
    _policy(system_file, "organization")
    if not readable:
        system_file.write_text("{", encoding="utf-8")
    monkeypatch.setenv(sources.VARIABLE, str(_policy(tmp_path / "mine.json", "mine")))
    loaded = load_managed_policy()
    name = loaded.envelope.profile.name if loaded.envelope else None
    assert name == ("organization" if readable else None)
    assert bool(loaded.unusable) is not readable, "CLIO starts without the organization's policy"
    reasons = {notice.reason for notice in loaded.notices}
    assert PolicyNoticeReason.variable_ignored in reasons
    assert (PolicyNoticeReason.policy_not_loaded in reasons) is not readable


def test_only_the_systems_policy_names_the_administrators_hooks(
    system_file: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    theirs, mine = tmp_path / "theirs.json", tmp_path / "mine.json"
    monkeypatch.setenv("CLIO_HOOKS_MANAGED_CONFIG", str(mine))
    reload_managed_policy()
    assert administrators_hooks() == (mine, ())

    locked = {"hooks.allow_managed_only": True, "hooks.managed_config": str(theirs)}
    system_file.write_text(json.dumps({"locked": locked}), encoding="utf-8")
    reload_managed_policy()
    try:
        named, notices = administrators_hooks()
        assert named == theirs
        assert PolicyNoticeReason.setting_ignored in {notice.reason for notice in notices}
    finally:
        system_file.unlink()
        reload_managed_policy()
