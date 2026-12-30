"""Characters no font has: from the documents helper to the answers a document view reads.

The helper draws a question mark for each. The view can only say which characters they are if the
answer that names the PDF has them, also when the PDF was made before and is used again.
"""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from clio_agent.gact.artifacts.cas import ingest_identity
from clio_agent.gact.artifacts.minting import mint_artifact_outcome
from clio_agent.gact.artifacts.records import ArtifactKind, Mechanism
from clio_agent.gact.documents import renditions
from clio_agent.gact.routes.documents import register_document_routes
from clio_agent.gact.routes.file_previews import register_file_preview_routes
from clio_agent.gact.sessions import SessionStore
from clio_agent.runtime.document_helper_contract import read_answer

MISSING = ["\u1200", "\U0001f9ea"]


def helper_answer(output: Path) -> str:
    """One line of the helper, as `src/main.mjs` writes it."""
    return json.dumps(
        {
            "ok": True,
            "output": str(output),
            "helper_version": "1.0.0",
            "library_version": "3.8.1",
            "pages": 1,
            "sheets": [],
            "replaced_fonts": [],
            "omitted": [],
            "missing_characters": MISSING,
            "notes": [],
        }
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """The routes of documents over one workspace, with the helper's answer in its place."""
    app = FastAPI()
    app.state.sessions = SessionStore(path=tmp_path / "sessions.json")
    app.state.session = app.state.sessions.create(workspace_id="ws1", title="t")
    app.state.arc = SimpleNamespace(record_semantic_event=lambda event: event)
    root = tmp_path / "work"
    root.mkdir()
    workspace = SimpleNamespace(root_path=str(root))
    app.state.workspaces = SimpleNamespace(get=lambda wid: workspace if wid == "ws1" else None)
    app.state.semantic_event_sink = object()
    app.state.semantic_trace_detail_level = "semantic"
    app.state.semantic_trace_backend = None
    app.state.artifact_registry = None
    runs: list[Path] = []

    def convert(source: Path, output_dir: Path, **_: Any) -> renditions.ConvertedPdf:
        runs.append(source)
        pdf = output_dir / f"{source.stem}.pdf"
        pdf.write_bytes(b"%PDF-1.7 a page with two question marks")
        return renditions.ConvertedPdf.by_helper(read_answer(helper_answer(pdf), 0))

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    app.state.runs, app.state.root = runs, root
    register_document_routes(app, SimpleNamespace())  # type: ignore[arg-type]
    register_file_preview_routes(app, SimpleNamespace())  # type: ignore[arg-type]
    return TestClient(app)


def body(response: Any) -> dict[str, Any]:
    """The JSON of a request that worked."""
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def test_a_rendition_names_the_characters_no_font_has(client: TestClient) -> None:
    """The PDF's own manifest has them: when it is made, when it is used again, when it is read."""
    state = client.app.state  # type: ignore[attr-defined]
    source = state.root / "letter.docx"
    source.write_bytes(b"PK a document")
    ingested = ingest_identity(source, workspace_root=state.root)
    outcome = mint_artifact_outcome(
        client.app,
        state.session.id,
        name=source.name,
        workspace_id="ws1",
        evidence=ingested.evidence,
        kind=ArtifactKind.REPORT,
        mechanism=Mechanism.HARNESS,
        producer={"call_id": "c1"},
        custody=ingested.custody,
        path=str(source),
        turn_id="turn_1",
        not_ingested_size=ingested.not_ingested_size,
    )
    assert outcome is not None
    url = f"/v1/artifacts/{outcome.version.artifact_id}"
    for _ in range(2):
        made = body(
            client.post(
                f"{url}/renditions", params={"session_id": state.session.id}, json={"format": "pdf"}
            )
        )
        assert made["artifact"]["missing_characters"] == MISSING
    assert len(state.runs) == 1
    document = body(client.get(f"{url}/document"))
    # The document lacks nothing; its PDF does.
    assert document["missing_characters"] == []
    pdf = body(client.get(f"/v1/artifacts/{document['pdf_rendition_artifact_id']}/document"))
    assert pdf["missing_characters"] == MISSING


def test_a_file_preview_names_the_characters_no_font_has(client: TestClient) -> None:
    """A preview outside a conversation says the same, also when an earlier one serves."""
    state = client.app.state  # type: ignore[attr-defined]
    (state.root / "letter.docx").write_bytes(b"PK a document")
    for reused in (False, True):
        preview = body(
            client.post("/v1/workspaces/ws1/file-previews", json={"path": "letter.docx"})
        )
        assert (preview["reused"], preview["missing_characters"]) == (reused, MISSING)
