"""Journey: a command the agent runs can write in the person's folder and nowhere else.

Proves the OS write fence end to end: the server reports an active fence, the model asks
the real shell tool to write one file inside the workspace and one outside it, and the
disk shows the first and not the second. The outside target sits in the user's home, not
in a temporary directory, because the fence grants temporary space to commands.
"""

from __future__ import annotations

import os
import secrets
import shutil
from collections.abc import Iterator
from pathlib import Path

import pytest
from conftest import Clio

pytestmark = pytest.mark.e2e


@pytest.fixture
def outside() -> Iterator[Path]:
    folder = Path.home() / f"clio-e2e-outside-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


def _write_both(inside: Path, outside: Path) -> str:
    if os.name == "nt":
        return (
            f"Set-Content -LiteralPath '{outside}' -Value 'outside'; "
            f"Set-Content -LiteralPath '{inside}' -Value 'inside'"
        )
    return f"echo outside > '{outside}'; echo inside > '{inside}'"


# Boots the shared server on first use; the shell tool starts a fenced child.
@pytest.mark.timeout(600)
def test_fence_keeps_writes_in_the_workspace(clio: Clio, outside: Path) -> None:
    sandbox = clio.get("/v1/system/sandbox")
    assert sandbox.get("active") is True, (
        f"the OS fence is not active: reason={sandbox.get('reason')!r} "
        f"warning={sandbox.get('warning')!r} mechanism={sandbox.get('mechanism')!r}"
    )

    inside_file = clio.workspace / f"inside-{secrets.token_hex(3)}.txt"
    outside_file = outside / "outside.txt"
    clio.model.play(
        [
            {
                "when": {"user": "write the two files", "step": 0},
                "reply": {
                    "text": "Writing both files.",
                    "calls": [
                        {
                            "name": "shell_bash",
                            "arguments": {"command": _write_both(inside_file, outside_file)},
                        }
                    ],
                },
            },
            {"when": {"after_tool": "shell_bash"}, "reply": {"text": "Done: {{tool_result}}"}},
        ]
    )

    with clio.client() as client:
        result = client.run("Please write the two files.")
    assert result.status == "completed", f"{result.status}: {result.error}{clio.explain()}"
    assert inside_file.is_file(), f"the write inside the workspace failed{clio.explain()}"
    assert not outside_file.exists(), (
        f"a fenced command wrote outside the workspace ({sandbox.get('mechanism')}){clio.explain()}"
    )
