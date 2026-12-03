"""The policy write cannot be redirected by a symlink swapped in after the check.

The file tools write from CLIO's own process, outside the OS fence that confines the
agent's commands. A command running alongside can replace a checked name, or one of
its folders, with a symlink between ``validate_write`` and the write. These tests
make that swap deterministically, inside the check, and expect the write to refuse.
"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from clio_agent.tools import fs_write
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError
from clio_agent.tools.fs_write import write_text_with_policy

pytestmark = pytest.mark.skipif(
    not fs_write._DESCRIPTOR_WRITES, reason="no descriptor-relative no-follow opens"
)


@pytest.fixture
def roots(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[Path, Path]:
    workspace = tmp_path / "ws"
    outside = tmp_path / "outside"
    workspace.mkdir()
    outside.mkdir()
    monkeypatch.delenv("CLIO_ALLOW_SYMLINKS", raising=False)

    # Config outranks the environment, so build the policy from a mapping: the
    # workspace is the only root, and ``outside`` really is outside.
    def only_the_workspace(cls) -> FileAccessPolicy:
        return cls.from_mapping(
            {
                "CLIO_ALLOWED_ROOTS": str(workspace),
                "CLIO_ALLOW_SYMLINKS": os.environ.get("CLIO_ALLOW_SYMLINKS", "false"),
            }
        )

    monkeypatch.setattr(FileAccessPolicy, "from_env", classmethod(only_the_workspace))
    return workspace, outside


def _swap_after_check(monkeypatch: pytest.MonkeyPatch, swap) -> None:
    """Run ``swap`` right after the policy approves the path, as a racing command would."""

    original = FileAccessPolicy.validate_write

    def checked_then_swapped(self, path, **kwargs):
        approved = original(self, path, **kwargs)
        swap()
        return approved

    monkeypatch.setattr(FileAccessPolicy, "validate_write", checked_then_swapped)


def test_a_file_swapped_for_a_symlink_is_not_followed(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, outside = roots
    victim = outside / "bashrc"
    victim.write_text("original\n")
    target = workspace / "t.txt"
    target.write_text("in workspace\n")

    def swap() -> None:
        target.unlink()
        target.symlink_to(victim)

    _swap_after_check(monkeypatch, swap)
    with pytest.raises(FilePolicyError) as caught:
        write_text_with_policy(str(target), "injected\n")

    assert caught.value.code == "symlink_denied"
    assert victim.read_text() == "original\n"


def test_a_folder_swapped_for_a_symlink_is_not_followed(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, outside = roots
    folder = workspace / "sub"
    folder.mkdir()

    def swap() -> None:
        folder.rename(workspace / "sub.old")
        folder.symlink_to(outside, target_is_directory=True)

    _swap_after_check(monkeypatch, swap)
    with pytest.raises(FilePolicyError) as caught:
        write_text_with_policy(str(folder / "new.txt"), "injected\n")

    assert caught.value.code == "symlink_denied"
    assert list(outside.iterdir()) == []


@pytest.mark.skipif(not hasattr(os, "mkfifo"), reason="no FIFOs")
def test_a_name_that_is_not_a_regular_file_is_refused(roots: tuple[Path, Path]) -> None:
    workspace, _ = roots
    fifo = workspace / "pipe"
    os.mkfifo(fifo)

    with pytest.raises(FilePolicyError) as caught:
        write_text_with_policy(str(fifo), "x")

    assert caught.value.code == "symlink_denied"


def test_allowed_symlinks_are_checked_where_they_point(
    roots: tuple[Path, Path], monkeypatch: pytest.MonkeyPatch
) -> None:
    workspace, outside = roots
    monkeypatch.setenv("CLIO_ALLOW_SYMLINKS", "true")
    victim = outside / "bashrc"
    victim.write_text("original\n")
    (workspace / "out").symlink_to(victim)
    inside = workspace / "real.txt"
    inside.write_text("old\n")
    (workspace / "in").symlink_to(inside)

    with pytest.raises(FilePolicyError):
        write_text_with_policy(str(workspace / "out"), "injected\n")
    result = write_text_with_policy(str(workspace / "in"), "new\n")

    assert victim.read_text() == "original\n"
    assert inside.read_text() == "new\n"
    assert result["path"] == str(inside.resolve())


def test_an_ordinary_write_creates_replaces_and_reports_the_bytes(
    roots: tuple[Path, Path],
) -> None:
    workspace, _ = roots
    target = workspace / "a.txt"

    created = write_text_with_policy(str(target), "a much longer first body\n")
    replaced = write_text_with_policy(str(target), "short\r\n")

    assert created["ok"] is True
    assert target.read_bytes() == b"short\r\n"
    assert replaced["size_bytes"] == len(b"short\r\n")
    if sys.platform != "win32":
        assert target.stat().st_mode & 0o777 == 0o666 & ~_umask()


def _umask() -> int:
    current = os.umask(0)
    os.umask(current)
    return current
