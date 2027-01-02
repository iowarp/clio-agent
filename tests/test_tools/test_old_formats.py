"""The write policy and the old formats: CLIO reads them and writes the modern one.

Every CLIO writer passes :meth:`FileAccessPolicy.validate_write`, so the rule is checked there, and
once through the agent's own file tool for what the agent reads of it.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clio_agent.runtime.old_formats import MODERN_SUFFIXES, OLD_SUFFIXES
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError
from clio_agent.tools.fs_edit import write_file
from clio_agent.tools.fs_write import write_bytes_with_policy


def test_an_old_format_is_refused_with_the_modern_file_to_write(tmp_path: Path) -> None:
    """All seven, in any case of letters; every other passes, and so does what Undo restores."""
    policy = FileAccessPolicy(allowed_roots=(tmp_path,))
    assert OLD_SUFFIXES == {".doc", ".dot", ".xls", ".xlt", ".ppt", ".pot", ".pps"}
    for suffix in MODERN_SUFFIXES.keys() - OLD_SUFFIXES:  # living formats, which CLIO writes
        assert policy.validate_write(str(tmp_path / f"Report{suffix}"))
    for old in OLD_SUFFIXES:
        modern = MODERN_SUFFIXES[old]
        for suffix in (old, old.upper()):
            with pytest.raises(FilePolicyError) as raised:
                policy.validate_write(str(tmp_path / f"Report{suffix}"))
            assert raised.value.code == "old_format"
            beside = str(tmp_path / f"Report{modern}")
            said = f"CLIO reads {old} files and writes {modern}. Write {beside}."
            assert raised.value.message == said
            assert raised.value.details == {"modern_path": beside}
        assert policy.validate_write(str(tmp_path / f"Report{old}"), restores=True)
        assert policy.validate_write(str(tmp_path / f"Report{modern}"))


def test_the_agents_file_tool_writes_none_and_undo_restores_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Nothing is on disk after the refusal; the bytes a file had go back as they were."""
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path))
    old = tmp_path / "Report.doc"
    with pytest.raises(FilePolicyError, match=r"CLIO reads \.doc files and writes \.docx"):
        write_file(str(old), "text")
    assert not old.exists()
    write_bytes_with_policy(str(old), b"\xd0\xcf\x11\xe0", restores=True)
    assert old.read_bytes() == b"\xd0\xcf\x11\xe0"
