"""Journey: a person asks about a file in their folder and gets the answer from it.

Proves the whole first-chat path on a real server: a workspace is created over HTTP, the
agent loop calls the model, the model's tool call runs in the real filesystem MCP server
inside the OS fence, the result goes back to the model, and the person reads an answer
that could only come from the file. The ledger keeps both the tool call and the answer.
"""

from __future__ import annotations

import secrets

import pytest
from conftest import Clio, part_text, tool_parts, tool_turn, wait_for

pytestmark = pytest.mark.e2e


# Boots one real server (clio-core daemon included) before the first turn.
@pytest.mark.timeout(600)
def test_answer_comes_from_the_file(clio: Clio) -> None:
    token = f"heron-{secrets.token_hex(4)}"
    (clio.workspace / "notes.txt").write_text(f"The meeting code is {token}.\n", encoding="utf-8")
    clio.model.play(
        tool_turn(
            "meeting code",
            "read_file",
            {"path": "notes.txt"},
            say="Reading your notes.",
            then="Your notes say: {{tool_result}}",
        )
    )

    with clio.client() as client:
        result = client.run("What is the meeting code in notes.txt?")
        assert result.status == "completed", f"{result.status}: {result.error}{clio.explain()}"
        assert token in result.text, f"answer without the file's content{clio.explain()}"

        messages = client.messages.list(result.session_id)
        reads = tool_parts(messages, "read_file")
        assert reads, f"no read_file tool call in the ledger{clio.explain()}"
        assert any(token in part_text(part) for part in reads), (
            f"the ledger's read_file parts do not carry the file's text{clio.explain()}"
        )
        # The turn's message completes before its runner releases the conversation;
        # the person then sees it settle and the composer free again.
        wait_for(
            lambda: client.sessions.get(result.session_id).status == "idle",
            30,
            "the conversation to settle to idle after its answer",
        )
