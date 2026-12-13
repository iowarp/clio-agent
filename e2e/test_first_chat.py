"""Journey: a person asks about a file in their folder and gets the answer from it.

Proves the whole first-chat path on a real server: a workspace is created over HTTP, the
agent loop calls the model, the model's tool call runs in the real filesystem MCP server
inside the OS fence, the result goes back to the model, and the person reads an answer
that could only come from the file. The ledger keeps both the tool call and the answer.
"""

from __future__ import annotations

import secrets

import pytest
from conftest import Clio, part_text, tool_parts

pytestmark = pytest.mark.e2e


# Boots one real server (clio-core daemon included) before the first turn.
@pytest.mark.timeout(600)
def test_answer_comes_from_the_file(clio: Clio) -> None:
    token = f"heron-{secrets.token_hex(4)}"
    (clio.workspace / "notes.txt").write_text(f"The meeting code is {token}.\n", encoding="utf-8")
    clio.model.play(
        [
            {
                "when": {"user": "meeting code", "step": 0},
                "reply": {
                    "text": "Reading your notes.",
                    "calls": [{"name": "read_file", "arguments": {"path": "notes.txt"}}],
                },
            },
            {
                "when": {"after_tool": "read_file"},
                "reply": {"text": "Your notes say: {{tool_result}}"},
            },
        ]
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
        assert client.sessions.get(result.session_id).status == "idle"
