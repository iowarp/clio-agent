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
from fastapi.testclient import TestClient

from clio_agent.gact.artifacts.cas import ingest_identity
from clio_agent.gact.artifacts.minting import mint_artifact_outcome
from clio_agent.gact.artifacts.records import ArtifactKind, Mechanism
from clio_agent.gact.documents import renditions
from clio_agent.gact.routes.comments import register_comment_routes
from clio_agent.runtime import document_fonts
from clio_agent.runtime.document_helper_contract import read_answer
from clio_agent.runtime.document_stack.process import find_native
from tests.test_gact._document_app import document_app

MISSING = ["\u1200", "\U0001f9ea"]
SCRIPTS = [
    {"script": "Ethiopic", "characters": 1, "font": "Noto Sans Ethiopic"},
    {"script": "symbol", "characters": 1, "font": "Noto Sans Symbols 2"},
]


def page(height: int) -> bytes:
    """A PDF of one page, 600 points high, with "ሀ the amount is due ሀ" at a height.

    As the helper draws it without a font: a question mark, with the letter in the page's text.
    """
    letter = "/Span<</ActualText<FEFF1200>>>BDC (?) Tj EMC"
    drawn = f"BT /F1 12 Tf 60 {height} Td {letter} ( the amount is due ) Tj {letter} ET"
    objects = [
        "<</Type/Catalog/Pages 2 0 R>>",
        "<</Type/Pages/Kids[3 0 R]/Count 1>>",
        "<</Type/Page/Parent 2 0 R/MediaBox[0 0 400 600]/Contents 4 0 R"
        "/Resources<</Font<</F1 5 0 R>>>>>>",
        f"<</Length {len(drawn)}>>stream\n{drawn}\nendstream",
        "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>",
    ]
    pdf, offsets = "%PDF-1.4\n", []
    for number, body in enumerate(objects, 1):
        offsets.append(len(pdf))
        pdf += f"{number} 0 obj{body}endobj\n"
    table = "".join(f"{offset:010} 00000 n \n" for offset in offsets)
    end = f"trailer<</Size 6/Root 1 0 R>>\nstartxref\n{len(pdf)}\n%%EOF"
    return f"{pdf}xref\n0 6\n0000000000 65535 f \n{table}{end}".encode()


def font(family: str, *scripts: str) -> document_fonts.InstalledFace:
    """A font of this computer that says it has these scripts."""
    path = Path(f"/fonts/{family}.ttf")
    return document_fonts.InstalledFace(
        path, 0, family, (family,), False, False, frozenset(scripts)
    )


def helper_answer(output: Path, missing: list[str] = MISSING) -> str:
    """One line of the helper, as `src/main.mjs` writes it."""
    return json.dumps(
        {
            "ok": True,
            "output": str(output),
            "helper_version": "1.0.0",
            "library_version": "3.11.0",
            "pages": 1,
            "sheets": [],
            "replaced_fonts": [],
            "omitted": [],
            "missing_characters": missing,
            "notes": [],
        }
    )


@pytest.fixture
def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """The routes of documents over one workspace, with the helper's answer in its place."""
    app = document_app(tmp_path)
    register_comment_routes(app, SimpleNamespace())  # type: ignore[arg-type]
    runs: list[Path] = []
    fonts = [font("Carlito")]
    monkeypatch.setattr(document_fonts, "installed_fonts", lambda: tuple(fonts))

    def convert(source: Path, output_dir: Path, **_: Any) -> renditions.ConvertedPdf:
        runs.append(source)
        pdf = output_dir / f"{source.stem}.pdf"
        # With the letters of its own font, a line is at another place of the page.
        whole = "Noto Sans Ethiopic" in {face.family for face in fonts}
        height = 300 if whole else 500
        pdf.write_bytes(page(height))
        missing = MISSING[1:] if whole else MISSING
        return renditions.ConvertedPdf.by_helper(read_answer(helper_answer(pdf, missing), 0))

    monkeypatch.setattr(renditions, "_convert_to_pdf", convert)
    app.state.runs, app.state.fonts = runs, fonts
    return TestClient(app)


def body(response: Any) -> dict[str, Any]:
    """The JSON of a request that worked."""
    assert response.status_code == 200, response.text
    answer: dict[str, Any] = response.json()
    return answer


def letter(client: TestClient) -> str:
    """The URL of a Word document the agent made."""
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
    return f"/v1/artifacts/{outcome.version.artifact_id}"


def rendered(client: TestClient, url: str, *, again: bool = False) -> dict[str, Any]:
    """The manifest of a document's PDF."""
    made = client.post(
        f"{url}/renditions",
        params={"session_id": client.app.state.session.id},  # type: ignore[attr-defined]
        json={"format": "pdf", "again": again},
    )
    artifact: dict[str, Any] = body(made)["artifact"]
    return artifact


def test_a_rendition_names_the_characters_no_font_has(client: TestClient) -> None:
    """The PDF's own manifest has them: when it is made, when it is used again, when it is read."""
    state = client.app.state  # type: ignore[attr-defined]
    url = letter(client)
    for _ in range(2):
        assert rendered(client, url)["missing_characters"] == MISSING
    assert len(state.runs) == 1
    document = body(client.get(f"{url}/document"))
    # The document lacks nothing; its PDF does.
    assert document["missing_characters"] == []
    pdf = body(client.get(f"/v1/artifacts/{document['pdf_rendition_artifact_id']}/document"))
    assert pdf["missing_characters"] == MISSING
    assert pdf["missing_scripts"] == SCRIPTS


def test_a_file_preview_names_the_characters_no_font_has(client: TestClient) -> None:
    """A preview outside a conversation says the same, also when an earlier one serves."""
    state = client.app.state  # type: ignore[attr-defined]
    (state.root / "letter.docx").write_bytes(b"PK a document")
    for reused in (False, True):
        preview = body(
            client.post("/v1/workspaces/ws1/file-previews", json={"path": "letter.docx"})
        )
        assert (preview["reused"], preview["missing_characters"]) == (reused, MISSING)
        assert preview["missing_scripts"] == SCRIPTS


def test_a_font_installed_later_offers_a_new_rendition(client: TestClient) -> None:
    """The kept PDF stays until the person asks; the new one has the letters and is then kept."""
    state = client.app.state  # type: ignore[attr-defined]
    url = letter(client)
    first = rendered(client, url)
    preview = {"path": "letter.docx"}
    assert first["can_render_again"] is False
    # Nothing would be different, so asking gives the kept one.
    assert rendered(client, url, again=True)["artifact_id"] == first["artifact_id"]
    assert len(state.runs) == 1

    state.fonts.append(font("Noto Sans Ethiopic", "ethiopic"))
    kept = body(client.get(f"/v1/artifacts/{first['artifact_id']}/document"))
    assert kept["can_render_again"] is True
    assert rendered(client, url)["artifact_id"] == first["artifact_id"]

    second = rendered(client, url, again=True)
    assert second["artifact_id"] != first["artifact_id"]
    assert second["missing_scripts"] == SCRIPTS[1:]
    assert second["can_render_again"] is False
    source = body(client.get(f"{url}/document"))
    assert source["pdf_rendition_artifact_id"] == second["artifact_id"]
    # The preview of the same file, outside the conversation, is the new PDF too.
    shown = body(client.post("/v1/workspaces/ws1/file-previews", json=preview))
    assert (shown["reused"], shown["pdf_sha256"]) == (True, second["sha256"])
    assert len(state.runs) == 2


def test_a_font_that_lacks_the_character_is_offered_once(client: TestClient) -> None:
    """A font can name a script and not have every letter of it: trying it once is enough."""
    state = client.app.state  # type: ignore[attr-defined]
    (state.root / "letter.docx").write_bytes(b"PK a document")
    url = "/v1/workspaces/ws1/file-previews"
    body(client.post(url, json={"path": "letter.docx"}))
    state.fonts.append(font("Some Symbols", document_fonts.SYMBOLS))
    assert body(client.post(url, json={"path": "letter.docx"}))["can_render_again"] is True
    again = body(client.post(url, json={"path": "letter.docx", "again": True}))
    assert (again["reused"], again["missing_characters"]) == (False, MISSING)
    assert again["can_render_again"] is False


@pytest.mark.skipif(find_native("pdftotext") is None, reason="re-anchoring reads the PDF's words")
@pytest.mark.parametrize("through", ["rendition", "preview"])
def test_comments_are_carried_to_the_new_rendition(client: TestClient, through: str) -> None:
    """A comment is on the same words of the new pages, whichever viewer asked for them."""
    state = client.app.state  # type: ignore[attr-defined]
    url = letter(client)
    rendered(client, url)
    version = body(client.get(f"{url}/document"))
    top = [[0.15, 0.15, 0.4, 0.15, 0.4, 0.18, 0.15, 0.18]]
    last = [[0.41, 0.15, 0.43, 0.15, 0.43, 0.18, 0.41, 0.18]]
    words = {"profile": "pdf-quad", "exact": "amount is due", "page_index": 0, "quads": top}
    drawn = {**words, "exact": "?", "quads": last}
    gone = {**words, "exact": "words no page has"}
    region = {"profile": "region", "page_index": 0, "rect": [0.1, 0.1, 0.5, 0.2]}
    draft = {
        "session_id": state.session.id,
        "expected_version": version["version"],
        "expected_sha256": version["sha256"],
        "marks": [{"anchor": anchor, "comment": "why?"} for anchor in (words, drawn, gone, region)],
    }
    body(client.put(f"{url}/comment-drafts", json=draft))

    state.fonts.append(font("Noto Sans Ethiopic", "ethiopic"))
    if through == "rendition":
        rendered(client, url, again=True)
    else:
        asked = {"path": "letter.docx", "again": True}
        body(client.post("/v1/workspaces/ws1/file-previews", json=asked))
        assert rendered(client, url)["missing_scripts"] == SCRIPTS[1:]
    moved, letters, lost, kept = body(client.get(f"{url}/threads"))["threads"]
    assert [row["text"] for row in (moved, letters, lost, kept)] == ["why?"] * 4
    assert moved["anchor"]["exact"] == "amount is due"
    assert moved["anchor"]["quads"][0][1] == pytest.approx(0.48, abs=0.02)
    # The question mark the person selected, of the two on the line, is the letter it stood for.
    assert letters["anchor"]["exact"] == "\u1200"
    assert letters["anchor"]["quads"][0][:2] == pytest.approx([0.42, 0.48], abs=0.03)
    # Words that are not found and a region stay where the person put them.
    assert lost["anchor"]["quads"] == top
    assert kept["anchor"]["rect"] == region["rect"]
