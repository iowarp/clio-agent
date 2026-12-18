"""A reviewer is given a written plugin's files, not a description of them."""

from __future__ import annotations

from pathlib import Path

from clio_agent.gact.builder import presentation
from clio_agent.gact.builder.plugin_files import FILE_CHARS, read_plugin


def test_every_text_file_is_returned_and_what_is_cut_or_left_out_is_named(tmp_path: Path) -> None:
    (tmp_path / "skills" / "s" / "scripts").mkdir(parents=True)
    (tmp_path / "plugin.json").write_text('{"name": "p"}', encoding="utf-8")
    (tmp_path / "skills" / "s" / "SKILL.md").write_text("# steps", encoding="utf-8")
    (tmp_path / "skills" / "s" / "scripts" / "detect.py").write_text(
        "x" * (FILE_CHARS + 5), encoding="utf-8"
    )
    (tmp_path / "skills" / "s" / "figure.png").write_bytes(b"\x89PNG")
    (tmp_path / "skills" / "s" / "blob.dat").write_bytes(b"\xff\xfe\x00\x80")

    found = read_plugin(tmp_path)

    assert sorted(found["files"]) == [
        "plugin.json",
        "skills/s/SKILL.md",
        "skills/s/scripts/detect.py",
    ]
    assert len(found["files"]["skills/s/scripts/detect.py"]) == FILE_CHARS
    assert found["cut_at_chars"] == {"skills/s/scripts/detect.py": FILE_CHARS}
    assert found["not_text"] == ["skills/s/blob.dat", "skills/s/figure.png"]


def test_the_result_reads_as_files_and_a_refusal_as_a_refusal() -> None:
    shown = presentation.plugin_files(
        {"plugin": "p"},
        None,
        {
            "read": True,
            "plugin": "p",
            "files": {"a.md": "12345"},
            "cut_at_chars": {},
            "not_text": ["x.png"],
        },
    )
    assert shown["summary"] == "1 file"
    assert (
        "a.md (5 characters)" in shown["blocks"][1]["text"]
        and "x.png" in shown["blocks"][1]["text"]
    )
    refused = presentation.plugin_files(
        {"plugin": "q"}, None, {"read": False, "reason": "plugin_not_found", "error": "none"}
    )
    assert refused["summary"] == "Plugin not found"
