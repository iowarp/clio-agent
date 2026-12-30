"""The golden files of a plugin's card and of a behavior's question, against the app's copies.

gact-tui decodes both folders (``packages/core/src/v3/plugin-card.test.ts``), so a field one side
renames fails there. After a change here, copy the folder there in the same change; this fails
when a pinned gact-tui has others.
"""

from __future__ import annotations

from pathlib import Path

import pytest

ROOT = Path(__file__).parents[2]
GOLDEN = ROOT / "tests/fixtures"
APP_COPIES = ROOT / "external/gact-tui/packages/core/src/v3/fixtures"


@pytest.mark.parametrize(
    ("ours", "theirs"), [("plugin_card", "plugin-card"), ("hook_question", "hook-question")]
)
def test_the_app_reads_the_same_golden_files(ours: str, theirs: str) -> None:
    if not (APP_COPIES / "hook-question").is_dir():
        pytest.skip("the pinned gact-tui is not checked out, or is older than these copies")
    golden = {path.name: path.read_bytes() for path in (GOLDEN / ours).glob("*.json")}
    copied = {path.name: path.read_bytes() for path in (APP_COPIES / theirs).glob("*.json")}
    assert golden and copied == golden
