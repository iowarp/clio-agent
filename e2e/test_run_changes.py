"""Journey: a script reads which files a run's commands changed, and undoes one.

One command creates, edits and deletes files, one of them too large to hash. A second run's
program rewrites and deletes files its command line does not name. The list is the same
after the server restarts, and a deleted file can then still be put back.
"""

from __future__ import annotations

import os
from collections.abc import Callable
from pathlib import Path

import pytest
from conftest import MODEL_ID, Clio, tool_turn

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent

pytestmark = pytest.mark.e2e

FIRST = (
    "printf 'a,b\\n1,2\\n' > made.csv && sed -i 's/old/new/' notes.txt"
    " && rm stale.csv && printf x >> large.nc && cat same.txt > /dev/null"
)
if os.name == "nt":
    FIRST = (
        "$ErrorActionPreference = 'Stop'; "
        "Set-Content made.csv -Value 'a,b','1,2' -Encoding ascii; "
        "(Get-Content notes.txt) -replace 'old','new' | Set-Content notes.txt -Encoding ascii; "
        "Remove-Item stale.csv; Add-Content large.nc -Value x -NoNewline -Encoding ascii; "
        "Get-Content same.txt | Out-Null"
    )
PROGRAM = """
from pathlib import Path

Path("made.csv").write_text("a,b\\n3,4\\n")
Path("notes.txt").unlink()
"""


class Worker(StandardAgent):
    """Runs the commands it is asked to."""


def _listed(result: object) -> dict[str, tuple[str, str]]:
    changes = result.changes  # type: ignore[attr-defined]
    return {Path(change.path).name: (change.kind, change.detected_by) for change in changes}


# Two cold boots of a real server and its clio-core daemon on the same store.
@pytest.mark.timeout(900)
def test_what_commands_changed_is_listed_and_outlives_a_restart(
    own_clio: Callable[..., Clio],
) -> None:
    clio = own_clio()
    clio.start()
    space = Path(clio.workspace)
    (space / "notes.txt").write_text("the old plan\n", encoding="utf-8")
    (space / "stale.csv").write_text("x\n9\n", encoding="utf-8")
    (space / "same.txt").write_text("untouched\n", encoding="utf-8")
    (space / "rewrite.py").write_text(PROGRAM, encoding="utf-8")
    with (space / "large.nc").open("wb") as handle:
        handle.truncate(65 * 1024 * 1024)
    clio.model.play(
        [
            *tool_turn("tidy up", "shell_bash", {"command": FIRST}, say="Tidying.", then="Tidy."),
            *tool_turn(
                "run the program",
                "shell_bash",
                {"command": "python3 rewrite.py"},
                say="Running it.",
                then="Ran it.",
            ),
        ]
    )
    target = Remote(clio.url, token=clio.token)
    with Worker(on=target, model=LMStudio(MODEL_ID), workspace=clio.workspace) as worker:
        with worker.session() as chat:
            first = chat.run("Please tidy up.")
            # The person edits a file of the conversation between two runs.
            (space / "same.txt").write_text("the person's\n", encoding="utf-8")
            second = chat.run("Now run the program.")
        assert (first.status, second.status) == ("completed", "completed"), clio.explain()
        assert _listed(first) == {
            "made.csv": ("created", "content_hash"),
            "notes.txt": ("modified", "content_hash"),
            "stale.csv": ("deleted", "content_hash"),
            "large.nc": ("modified", "metadata_hash"),
        }, clio.explain()
        assert _listed(second) == {
            "made.csv": ("modified", "content_hash"),
            "notes.txt": ("deleted", "content_hash"),
        }, clio.explain()
        edited = next(c for c in first.changes if c.path.endswith("notes.txt"))
        assert "-the old plan" in edited.diff and "+the new plan" in edited.diff
        assert {change.tool for change in first.changes} == {"shell_bash"}
        sid = first.session_id
        before = shared_client(target).sessions.changes(sid)
        # The person's edit is on the server's record, but not among the run's changes.
        unexplained = [row for row in before if row["made_by"] == "unknown"]
        assert [Path(row["path"]).name for row in unexplained] == ["same.txt"], clio.explain()
    shared_client(target).close()

    clio.stop()
    clio.start()
    with clio.client() as client:
        assert client.sessions.changes(sid) == before
        deleted = next(row for row in before if row["path"].endswith("stale.csv"))
        client.sessions.revert_diff(sid, deleted["id"])
        assert (space / "stale.csv").read_text(encoding="utf-8") == "x\n9\n"
        rows = {row["id"]: row for row in client.sessions.changes(sid)}
        assert rows[deleted["id"]]["status"] == "reverted" and len(rows) == len(before)
