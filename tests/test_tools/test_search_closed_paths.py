"""A search leaves out what the read rules close, and says so.

ripgrep runs outside the sandbox, so a search over a folder that holds CLIO's settings or its
stored sign-ins would otherwise read them with nobody asked.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from clio_agent import paths
from clio_agent.tools.fs_search_rg import search_files


@pytest.mark.parametrize("glob", ["", "*.yaml"])
def test_a_search_over_clio_folders_leaves_out_what_is_closed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, glob: str
) -> None:
    monkeypatch.setenv("CLIO_AGENT_HOME", str(tmp_path / "clio"))
    config = paths.user_config_dir()
    files = {
        "settings": config / "config.yaml",
        "sign_in": config / "storage-auth" / "entry.yaml",
        "plugin": config / "plugins" / "snapshots" / "mine" / "notes.yaml",
        "data": tmp_path / "runs" / "field.yaml",
    }
    for file in files.values():
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text("needle\n", encoding="utf-8")

    found = search_files(str(tmp_path), "needle", file_glob=glob).structured_content

    assert found is not None
    assert {row["path"] for row in found["files"]} == {str(files["plugin"]), str(files["data"])}
    assert {str(files["settings"]), str(files["sign_in"].parent)} <= set(found["not_searched"])
