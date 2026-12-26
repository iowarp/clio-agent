"""Startup cleanup shares short-root bases across otherwise independent homes."""

import hashlib
import os
from collections.abc import Callable
from pathlib import Path

import pytest

from clio_agent.runtime import session_scratch, short_root_sweep


@pytest.mark.parametrize("sweep", [session_scratch.sweep_short_roots, short_root_sweep.sweep])
def test_only_owned_stale_roots_are_removed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, sweep: Callable[[], list[Path] | list[str]]
) -> None:
    home = tmp_path / "home"
    base = tmp_path / "shared"
    monkeypatch.setenv("CLIO_AGENT_HOME", str(home))
    monkeypatch.setenv("CLIO_RUNTIME_STATE_DIR", str(tmp_path / "runtime"))
    monkeypatch.setenv("LOCALAPPDATA", str(base))
    monkeypatch.setattr(session_scratch, "short_root_bases", lambda: [base])

    def stand_in(owner: Path, *, valid: bool = True) -> Path:
        uid = os.getuid() if hasattr(os, "getuid") else "w"
        digest = hashlib.sha256(os.path.normcase(str(owner)).encode()).hexdigest()[:16]
        folder = base / f"clio-{uid}-{digest if valid else '0' * 16}"
        folder.mkdir(parents=True)
        (folder / "owner.txt").write_text(str(owner), encoding="utf-8")
        return folder

    stale = stand_in(home / "state" / "gone" / "uv-cache")
    sibling = stand_in(tmp_path / "home-other" / "state" / "gone" / "uv-cache")
    malformed = stand_in(home / "state" / "gone" / "uv-cache", valid=False)
    live = stand_in(home / "state" / "live" / "uv-cache")
    (home / "state" / "live").mkdir(parents=True)

    sweep()

    assert not stale.exists()
    assert sibling.is_dir() and malformed.is_dir() and live.is_dir()
