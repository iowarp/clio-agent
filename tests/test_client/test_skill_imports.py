"""``import triage_skill``: what a script may import once it has imported ``clio``."""

from __future__ import annotations

import importlib
import sys
from pathlib import Path

import pytest

import clio  # noqa: F401 - installs the import hook
from clio.skill import Skill


@pytest.fixture()
def on_path(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.syspath_prepend(str(tmp_path))
    known = set(sys.modules)
    yield tmp_path
    for name in set(sys.modules) - known:
        del sys.modules[name]


def write(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_a_skill_folder_imports_and_nothing_else_changes(on_path: Path) -> None:
    text = "---\nname: a-skill\ndescription: Does it.\n---\nBody.\n"
    write(on_path / "hook_a_skill/SKILL.md", text)
    write(on_path / "hook_team/skills/release_notes/SKILL.md", text)
    write(on_path / "hook_plain/inner/mod.py", "VALUE = 3\n")
    write(on_path / "hook_package/__init__.py", "VALUE = 4\n")
    write(on_path / "hook_package/SKILL.md", text)

    skill = importlib.import_module("hook_a_skill")
    assert isinstance(skill, Skill)
    assert skill.read() == ("a-skill", "Does it.")
    nested = importlib.import_module("hook_team.skills")
    assert not isinstance(nested, Skill)
    assert isinstance(importlib.import_module("hook_team.skills.release_notes"), Skill)

    assert importlib.import_module("hook_plain.inner.mod").VALUE == 3
    assert importlib.import_module("hook_package").VALUE == 4
    for missing in ("hook_a_skil", "hook_team.skills.release_note", "hook_a_skill.nothing"):
        with pytest.raises(ImportError, match=missing.rpartition(".")[2]):
            importlib.import_module(missing)
