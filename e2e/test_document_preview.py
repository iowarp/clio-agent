"""Journey: the agent writes a Word file, and its pages open beside the conversation.

A real server with the scripted model and the built documents helper. The agent makes the file
with a script and registers it; CLIO converts it while the tool runs. The person opens the
artifact and sees the text, and the same file from the file tree opens without a second
conversion.
"""

from __future__ import annotations

import io
import os
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import Clio, part_text, tool_parts, wait_for
from pypdf import PdfReader

pytestmark = pytest.mark.e2e

_BUILT = Path(__file__).parents[1] / "tools" / "document-helper" / "dist" / "document-helper.mjs"
_HELPER = Path(os.environ.get("CLIO_DOCUMENT_HELPER") or _BUILT)
_NODE = os.environ.get("CLIO_DOCUMENT_HELPER_NODE") or shutil.which("node")

_SCRIPT = """
import docx
letter = docx.Document()
letter.add_heading("Field report", level=1)
table = letter.add_table(rows=1, cols=2)
table.cell(0, 0).text, table.cell(0, 1).text = "Snow depth", "142 cm"
letter.save("report.docx")
"""


def _call(tool_count: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "when": {"tool_count": tool_count},
        "reply": {"calls": [{"name": name, "arguments": arguments}]},
    }


@pytest.mark.skipif(
    not _HELPER.is_file() or _NODE is None,
    reason="The documents helper was not built: see tools/document-helper/ci.md.",
)
@pytest.mark.timeout(600)  # boots a server of its own
def test_a_word_file_the_agent_made_opens_as_pages(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio(
        extra_env={"CLIO_DOCUMENT_HELPER": str(_HELPER), "CLIO_DOCUMENT_HELPER_NODE": str(_NODE)}
    )
    clio.start()
    (clio.workspace / "make.py").write_text(_SCRIPT, encoding="utf-8")
    python = '& "$env:CLIO_PYTHON"' if os.name == "nt" else '"$CLIO_PYTHON"'
    clio.model.play(
        [
            _call(0, "search_tools", {"query": "select:shell_bash,create_artifact"}),
            _call(1, "shell_bash", {"command": f"{python} make.py"}),
            _call(2, "create_artifact", {"path": "report.docx", "kind": "report"}),
        ],
        default={"text": "The report is ready."},
    )
    with clio.client() as client:
        session = client.sessions.create(title="Report", approval_mode="bypass")
        client.messages.post(session.id, "Write me a short field report as a Word file.")

        def answered() -> bool:
            return client.sessions.get(session.id).status == "idle" and any(
                "The report is ready." in part_text(part)
                for message in client.messages.list(session.id)
                for part in message.parts
            )

        try:
            wait_for(answered, 240, "the agent's answer")
        except pytest.fail.Exception as exc:
            pytest.fail(f"{exc}{clio.explain()}")
        made = tool_parts(client.messages.list(session.id), "create_artifact")
        assert made, clio.explain()

        listed = clio.get(f"/v1/sessions/{session.id}/artifacts")["artifacts"]
        [row] = [row for row in listed if row["name"] == "report.docx"]
        report = row["versions"][-1]
        manifest = clio.get(f"/v1/artifacts/{report['artifact_id']}/document")
        assert manifest["pdf_rendition_artifact_id"], clio.explain()
        assert manifest["rendition_formats"] == ["pdf"]
        pdf = client.documents.content(manifest["pdf_rendition_artifact_id"])
        text = PdfReader(io.BytesIO(pdf)).pages[0].extract_text()
        assert "Field report" in text and "142 cm" in text

        preview = clio.post(
            f"/v1/workspaces/{session.workspace_id}/file-previews",
            {"path": "report.docx"},
            timeout=120,
        )
        assert preview["converter"].startswith("document-helper ")
        assert (preview["omitted"], preview["missing_characters"]) == ([], [])
