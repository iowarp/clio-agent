"""Journey: the agent writes a Word file, and its pages open beside the conversation.

A real server with the scripted model and the built documents helper. The agent makes the file
with a script and registers it; CLIO converts it while the tool runs. The person opens the
artifact and sees the text, and the same file from the file tree opens without a second
conversion. An old file opens as pages too and is changed through a modern copy beside it, which
the person's button and the agent make alike; CLIO writes no old format itself.
"""

from __future__ import annotations

import io
import os
import shutil
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any
from urllib.parse import quote

import httpx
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
letter.save("wrong.doc")
"""
_OLD = Path(__file__).parents[1] / "tools" / "document-helper" / "test" / "files" / "everything.doc"


def _call(tool_count: int, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
    return {
        "when": {"tool_count": tool_count},
        "reply": {"calls": [{"name": name, "arguments": arguments}]},
    }


def _an_old_file_has_a_modern_copy(clio: Clio, session_id: str, workspace_id: str) -> None:
    """The agent's copy, then the person's; the old file is as it was, and its pages open."""
    with clio.client() as client:
        messages = client.messages.list(session_id)
        answers = {
            name: [part_text(part) for part in tool_parts(messages, name)]
            for name in ("shell_bash", "create_artifact", "fs_write_file", "prepare_document")
        }
    asked = str(clio.model.requests())
    # What a script wrote in an old format stays, is named, and is not presented.
    assert (clio.workspace / "wrong.doc").is_file()
    assert "old_format_files" in asked, clio.explain()
    assert "CLIO reads .doc files and writes .docx" in asked
    listed = clio.get(f"/v1/sessions/{session_id}/artifacts")["artifacts"]
    assert "wrong.doc" not in {row["name"] for row in listed}, answers
    assert not (clio.workspace / "wrong.xls").exists()
    assert "CLIO reads .xls files and writes .xlsx" in asked
    agents = clio.workspace / "everything.docx"
    assert agents.is_file(), clio.explain()
    assert "2 tracked changes were accepted" in asked

    old = clio.workspace / "everything.doc"
    preview = clio.post(
        f"/v1/workspaces/{workspace_id}/file-previews", {"path": "everything.doc"}, timeout=120
    )
    assert (preview["profile"], preview["copy_source"]) == ("old-word", "everything.doc")
    assert [row["kind"] for row in preview["omitted"]] == ["tracked_changes"]
    copies = f"/v1/workspaces/{workspace_id}/modern-copies"
    copy = clio.post(copies, {"path": "everything.doc", "session_id": session_id}, timeout=120)
    assert copy["path"] == "everything (2).docx"
    assert [row["kind"] for row in copy["not_carried_over"]] == [
        "tracked_changes",
        "comment_ranges",
        "form_fields",
    ]
    assert old.read_bytes() == _OLD.read_bytes()
    for name in ("everything.docx", copy["name"]):
        where = f"/v1/workspaces/{workspace_id}/comment-targets?path={quote(name)}"
        found = clio.get(where)["artifact"]
        history = clio.get(f"/v1/artifacts/{found['artifact_id']}/lineage")
        assert "everything.doc" in str(history), name
        manifest = clio.get(f"/v1/artifacts/{found['artifact_id']}/document")
        assert manifest["made_from"] == "everything.doc", name
        assert manifest["not_carried_over"] == copy["not_carried_over"], name


@pytest.mark.skipif(
    not _HELPER.is_file() or _NODE is None,
    reason="The documents helper was not built: see tools/document-helper/ci.md.",
)
@pytest.mark.timeout(600)  # boots a server of its own
@pytest.mark.parametrize("plain_vault", [False, True], ids=["as-it-is", "second-fence-plain-vault"])
def test_a_word_file_the_agent_made_opens_as_pages(
    plain_vault: bool, own_clio: Callable[..., Clio]
) -> None:
    """Also on a computer whose vault is plain files and whose one fence cannot close a folder
    inside another: the workspace is an ordinary folder, and what CLIO starts for it is no
    program of the folder CLIO itself was started in, where that vault is."""
    if plain_vault and not sys.platform.startswith("linux"):
        pytest.skip("Linux alone has that fence")
    plain = {
        "CODEX_HOME": "/dev/null/codex",
        "CLIO_SECRET_STORE": "file",
        "CLIO_ALLOW_SYSTEM_TEMP": "false",  # these folders are in it
    }
    clio = own_clio(
        extra_env={
            "CLIO_DOCUMENT_HELPER": str(_HELPER),
            "CLIO_DOCUMENT_HELPER_NODE": str(_NODE),
            **(plain if plain_vault else {}),
        }
    )
    clio.started_in = clio.root  # which holds the folder of CLIO's settings
    clio.start()
    (clio.workspace / "make.py").write_text(_SCRIPT, encoding="utf-8")
    shutil.copyfile(_OLD, clio.workspace / "everything.doc")
    python = '& "$env:CLIO_PYTHON"' if os.name == "nt" else '"$CLIO_PYTHON"'
    clio.model.play(
        [
            _call(
                0,
                "search_tools",
                {"query": "select:shell_bash,create_artifact,prepare_document,fs_write_file"},
            ),
            _call(1, "shell_bash", {"command": f"{python} make.py"}),
            _call(2, "create_artifact", {"path": "report.docx", "kind": "report"}),
            _call(3, "create_artifact", {"path": "wrong.doc", "kind": "report"}),
            _call(4, "fs_write_file", {"path": "wrong.xls", "content": "text"}),
            _call(5, "prepare_document", {"path": "everything.doc", "action": "modernize"}),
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
        _an_old_file_has_a_modern_copy(clio, session.id, session.workspace_id)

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

        # Two places of the page are marked and sent: the agent gets a picture of each.
        marks = [
            {
                "label": f"S{number}",
                "anchor": {
                    "profile": "region",
                    "page_index": 0,
                    "rect": [0.1, 0.1 * number, 0.3, 0.05],
                    "natural_width": 612,
                    "natural_height": 792,
                },
                "comment": f"Remark {number}",
            }
            for number in (1, 2)
        ]
        before = len(client.messages.list(session.id))
        try:
            sent = clio.post(
                f"/v1/sessions/{session.id}/comment-sessions",
                {
                    "artifact_id": report["artifact_id"],
                    "expected_version": report["version"],
                    "expected_sha256": report["sha256"],
                    "marks": marks,
                    "idempotency_key": "two-remarks",
                },
                timeout=120,
            )
        except httpx.HTTPStatusError as exc:
            pytest.fail(f"{exc.response.text}{clio.explain()}")
        assert [row["status"] for row in sent["threads"]] == ["dispatched", "dispatched"], sent
        wait_for(
            lambda: (
                len(client.messages.list(session.id)) >= before + 2
                and client.sessions.get(session.id).status == "idle"
            ),
            120,
            "the turn of the comments",
        )
        asked = str(clio.model.requests())
        assert "Image 1 is page 1 with S1 and S2 drawn on it" in asked, clio.explain()
