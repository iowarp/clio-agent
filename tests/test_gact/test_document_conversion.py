"""Documents become PDFs through the server's own routes, with the built documents helper.

The conversions need the helper (``npm ci --ignore-scripts && node build.mjs`` in
``tools/document-helper``, or ``CLIO_DOCUMENT_HELPER``) and a Node.js
(``CLIO_DOCUMENT_HELPER_NODE``, or the one on ``PATH``); printing Markdown needs a Chromium. Each
test is skipped, saying so, where its program is not there.
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import zipfile
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, HTTPServer
from io import BytesIO
from pathlib import Path
from typing import Any

import openpyxl
import psutil
import pytest
from docx import Document
from fastapi.testclient import TestClient
from PIL import Image
from pypdf import PdfReader

from clio_agent.gact.browser import install
from clio_agent.gact.documents import agent_render
from clio_agent.gact.documents.renditions import find_prepared_pdf
from clio_agent.runtime import document_helper, sandbox
from clio_agent.runtime.document_helper_contract import DocumentHelperError, DocumentHelperReason
from clio_agent.runtime.document_runtime import STACK_ROOT, run_document_action
from clio_agent.runtime.document_stack.process import DocumentCancelled, scratch_root, watched
from tests.test_gact._document_app import document_app

TOOL = Path(__file__).parents[2] / "tools" / "document-helper"
FILES = TOOL / "test" / "files"

# A conversion starts a sandbox and a Node.js that reads 13 MB of program, on a shared runner.
pytestmark = pytest.mark.timeout(300)


@pytest.fixture
def helper(monkeypatch: pytest.MonkeyPatch) -> None:
    """The built helper, where the server looks for it."""
    program = Path(os.environ.get("CLIO_DOCUMENT_HELPER") or TOOL / "dist" / "document-helper.mjs")
    node = os.environ.get("CLIO_DOCUMENT_HELPER_NODE") or shutil.which("node")
    if not program.is_file() or node is None:
        pytest.skip("The documents helper was not built: see tools/document-helper/ci.md.")
    monkeypatch.setenv("CLIO_DOCUMENT_HELPER", str(program))
    monkeypatch.setenv("CLIO_DOCUMENT_HELPER_NODE", node)


@pytest.fixture
def client(tmp_path: Path) -> TestClient:
    """The document routes over an empty workspace."""
    return TestClient(document_app(tmp_path))


def preview(client: TestClient, name: str) -> tuple[dict[str, Any], PdfReader]:
    """Ask for a workspace file's PDF as the app does, and read it."""
    made = client.post("/v1/workspaces/ws1/file-previews", json={"path": name})
    assert made.status_code == 200, made.text
    answer: dict[str, Any] = made.json()
    pdf = client.get(answer["content_url"])
    assert pdf.headers["content-type"] == "application/pdf"
    return answer, PdfReader(BytesIO(pdf.content))


def root_of(client: TestClient) -> Path:
    """The workspace's folder."""
    root: Path = client.app.state.root  # type: ignore[attr-defined]
    return root


@pytest.mark.usefixtures("helper")
@pytest.mark.parametrize(
    ("name", "text"),
    [("report.docx", "Quarterly"), ("book.xlsx", "Total"), ("deck.pptx", "Quarterly")],
)
def test_an_office_file_opens_as_its_pages(client: TestClient, name: str, text: str) -> None:
    """The preview is the helper's PDF, and the second one is the first one again."""
    shutil.copyfile(FILES / name, root_of(client) / name)
    first, pdf = preview(client, name)
    assert text in "".join(page.extract_text() for page in pdf.pages)
    assert first["converter"].startswith("document-helper ")
    assert (first["omitted"], first["missing_characters"], first["reused"]) == ([], [], False)
    second, _ = preview(client, name)
    assert second["reused"] and second["pdf_sha256"] == first["pdf_sha256"]


@pytest.mark.usefixtures("helper")
def test_a_file_that_cannot_be_converted_says_why(
    client: TestClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The helper's reason, or that it is not there, reaches the view; nothing else is tried."""
    root = root_of(client)
    (root / "half.docx").write_bytes((FILES / "report.docx").read_bytes()[:4000])
    shutil.copyfile(FILES / "password.xlsx", root / "locked.xlsx")
    for name, reason in (("half.docx", "damaged_file"), ("locked.xlsx", "password_protected")):
        refused = client.post("/v1/workspaces/ws1/file-previews", json={"path": name})
        assert refused.status_code == 422, refused.text
        error = refused.json()["detail"]["error"]
        assert (error["error"], error["details"]["reason"]) == ("rendition_failed", reason)
    monkeypatch.setenv("CLIO_DOCUMENT_HELPER", str(root / "gone.mjs"))
    missing = client.post("/v1/workspaces/ws1/file-previews", json={"path": "half.docx"})
    assert missing.status_code == 501
    assert missing.json()["detail"]["error"]["details"]["reason"] == "helper_missing"


@pytest.fixture
def fence(monkeypatch: pytest.MonkeyPatch) -> sandbox.SandboxResult:
    """The sandbox a server has on this computer; the other tests run as if there were none."""
    monkeypatch.setattr(sandbox, "_STATE", None)
    return sandbox.install_sandbox()


@pytest.mark.usefixtures("helper", "fence")
def test_a_stopped_conversion_leaves_no_process(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A stop and the time limit end the helper and whatever its sandbox started."""
    source, seen = FILES / "report.docx", set[psutil.Process]()
    before = set(psutil.Process().children(recursive=True))

    def started() -> bool:
        seen.update(set(psutil.Process().children(recursive=True)) - before)
        # By then the sandbox, where there is one, has started Node.js in it.
        return any(Path(item.name()).stem == "node" for item in seen if item.is_running())

    def left() -> list[psutil.Process]:
        return psutil.wait_procs(seen, timeout=10)[1]

    with watched(started), pytest.raises(DocumentCancelled):
        document_helper.convert(source, tmp_path / "stopped")
    assert seen and left() == []
    monkeypatch.setattr(document_helper, "TIME_LIMIT_S", 0.5)
    with watched(lambda: started() and False), pytest.raises(DocumentHelperError) as raised:
        document_helper.convert(source, tmp_path / "late")
    assert raised.value.reason is DocumentHelperReason.TIMED_OUT
    assert left() == []


@pytest.fixture
def listener() -> Iterator[tuple[str, list[str]]]:
    """A web server on this computer, and the addresses it was asked for."""
    asked: list[str] = []

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            asked.append(self.path)
            self.send_response(200)
            self.end_headers()

        def log_message(self, *_: object) -> None:
            """Say nothing."""

    server = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}", asked
    server.shutdown()
    server.server_close()


def hostile(path: Path, address: str, secret: Path) -> None:
    """A Word file whose picture is on a server and whose text is linked from another file."""
    document = Document()
    document.add_paragraph("Visible text")
    document.save(str(path))
    parts = {}
    with zipfile.ZipFile(path) as package:
        parts = {name: package.read(name) for name in package.namelist()}
    kind = "http://schemas.openxmlformats.org/officeDocument/2006/relationships/image"
    links = "word/_rels/document.xml.rels"
    parts[links] = parts[links].replace(
        b"</Relationships>",
        f'<Relationship Id="rId90" Type="{kind}" Target="{address}/picture.png" '
        f'TargetMode="External"/><Relationship Id="rId91" Type="{kind}" '
        f'Target="{secret.as_uri()}" TargetMode="External"/></Relationships>'.encode(),
    )
    picture = "".join(
        '<w:p><w:r><w:pict><v:shape xmlns:v="urn:schemas-microsoft-com:vml" '
        f'style="width:99pt;height:99pt"><v:imagedata r:id="{link}"/></v:shape></w:pict></w:r></w:p>'
        for link in ("rId90", "rId91")
    )
    included = (
        f'<w:p><w:fldSimple w:instr=" INCLUDETEXT &quot;{secret}&quot; ">'
        "<w:r><w:t>old text</w:t></w:r></w:fldSimple></w:p>"
    )
    body = parts["word/document.xml"]
    parts["word/document.xml"] = body.replace(
        b"<w:sectPr", (picture + included).encode() + b"<w:sectPr", 1
    )
    with zipfile.ZipFile(path, "w") as package:
        for name, data in parts.items():
            package.writestr(name, data)


@pytest.mark.usefixtures("helper")
def test_a_document_reaches_no_server_and_no_other_file(
    client: TestClient,
    tmp_path: Path,
    listener: tuple[str, list[str]],
    fence: sandbox.SandboxResult,
) -> None:
    """What it names elsewhere is not fetched and not read, and the rest is still shown."""
    address, asked = listener
    secret = tmp_path / "secret.txt"
    secret.write_text("the-secret-words", encoding="utf-8")
    hostile(root_of(client) / "letter.docx", address, secret)
    _, pdf = preview(client, "letter.docx")
    text = "".join(page.extract_text() for page in pdf.pages)
    assert "Visible text" in text
    assert "the-secret-words" not in text
    assert asked == []
    if fence.active:
        held = document_helper.convert(FILES / "report.docx", tmp_path / "held").sandbox
        assert held.reads_limited


@pytest.mark.usefixtures("helper")
def test_the_agents_render_and_recalculation(tmp_path: Path) -> None:
    """The helper converts, the document environment draws and checks, one manifest says it all."""
    pytest.importorskip("pymupdf")
    pytest.importorskip("defusedxml")
    book = openpyxl.Workbook()
    book.active.append([4, 3, "=SUM(A1:B1)"])
    source = tmp_path / "budget.xlsx"
    book.save(source)
    runtime = {
        "helper_argv": [sys.executable, str(STACK_ROOT / "cli.py")],
        "output_directory": str(scratch_root(tmp_path) / "output"),
    }
    drawn = run_document_action(runtime, "render", source, [], cwd=tmp_path)
    assert (drawn["status"], len(drawn["images"])) == ("complete", 1), drawn
    assert Path(drawn["pdf"]).parent == Path(drawn["run_directory"])
    assert drawn["converter"].startswith("document-helper ")
    # A part of a sheet is the agent's to look at, and never what a preview of the workbook shows.
    part = tmp_path / "part.xlsx"
    shutil.copy(source, part)
    book["Sheet"]["A9"] = "outside"
    book.create_sheet("Notes")["A1"] = "elsewhere"
    book.save(part)
    convert = agent_render.conversion_of(part, tmp_path, sheet="Sheet", cell_range="A1:C1", width=0)
    drawn = run_document_action(
        runtime,
        "render",
        part,
        ["--sheet", "Sheet", "--cell-range", "A1:C1"],
        cwd=tmp_path,
        convert=convert,
    )
    assert (drawn["status"], drawn["selected_pages"]) == ("complete", [1]), drawn
    text = PdfReader(drawn["pdf"]).pages[0].extract_text()
    assert "4" in text and "outside" not in text
    assert find_prepared_pdf(tmp_path, drawn["source_sha256"]) is None
    calculated = run_document_action(runtime, "recalculate", source, [], cwd=tmp_path)
    assert (calculated["status"], calculated["formula_count"]) == ("complete", 1), calculated
    assert openpyxl.load_workbook(calculated["path"], data_only=True).active["C1"].value == 7
    assert openpyxl.load_workbook(calculated["path"]).active["C1"].value == "=SUM(A1:B1)"
    locked = run_document_action(runtime, "render", FILES / "password.docx", [], cwd=tmp_path)
    assert (locked["status"], locked["reason"]) == ("failed", "password_protected")
    assert json.loads(Path(locked["manifest"]).read_text(encoding="utf-8")) == locked


def _chromium() -> Path | None:
    """The folder of a Chromium that Playwright or CLIO installed on this computer."""
    if (own := install.chromium_executable()) is not None:
        return own.parents[1]
    named = Path(os.environ.get("PLAYWRIGHT_BROWSERS_PATH") or "/opt/pw-browsers")
    found = sorted(named.glob("chromium-*/INSTALLATION_COMPLETE"))
    return found[-1].parent if found else None


@pytest.fixture
def chromium(monkeypatch: pytest.MonkeyPatch, tmp_path_factory: pytest.TempPathFactory) -> None:
    """The managed browser, or a skip where no Chromium is installed."""
    folder = _chromium()
    if folder is None:
        pytest.skip("No Chromium is installed (PLAYWRIGHT_BROWSERS_PATH).")
    browsers = tmp_path_factory.mktemp("browsers")
    (browsers / f"chromium-{install.chromium_revision()}").symlink_to(folder)
    monkeypatch.setattr(install, "browsers_root", lambda: browsers)
    # Chromium's own sandbox does not start for root or where a container refuses namespaces.
    monkeypatch.setenv("CLIO_BROWSER_ALLOW_UNSANDBOXED", "1")


@pytest.mark.usefixtures("chromium")
def test_markdown_and_html_are_printed_without_a_network(
    client: TestClient, listener: tuple[str, list[str]]
) -> None:
    """Markdown is printed as the app's reading view draws it, pictures beside it included.

    What is missing is named: a remote picture, and a diagram that is none.
    """
    address, asked = listener
    root = root_of(client)
    (root / "figures").mkdir()
    (root / "notes").mkdir()
    Image.new("RGB", (80, 40), (200, 30, 30)).save(root / "figures" / "plot.png")
    (root / "notes" / "week.md").write_text(
        "---\ntitle: Kept out\n---\n# Week 12\n\n| Site | Runs |\n| --- | --- |\n| Tahoe | 31 |\n\n"
        "```python\nprint(31 * 2)\n```\n\n"
        "$$\\frac{\\alpha}{2}$$\n\n- [x] sampled[^1]\n\n[^1]: By hand.\n\n"
        "```mermaid\nflowchart LR\n  A[Sample] --> B[Count]\n```\n\n"
        "```mermaid\nno diagram\n```\n\n"
        f"![plot](../figures/plot.png)\n![remote]({address}/remote.png)\n",
        encoding="utf-8",
    )
    made, pdf = preview(client, "notes/week.md")
    text = "\n".join(page.extract_text() for page in pdf.pages)
    for part in ("Week 12", "Tahoe 31", "print(31 * 2)", "α", "Sample", "Count", "By hand."):
        assert part in text
    for source in ("| ---", "```", "\\frac", "[x]", "[^1]", "flowchart", "Kept out"):
        assert source not in text
    sizes = [image.image.size for page in pdf.pages for image in page.images]
    assert (80, 40) in sizes
    missing = {row["kind"]: row["reason"] for row in made["omitted"]}
    assert set(missing) == {"picture", "diagram"}
    assert f"{address}/remote.png" in missing["picture"]

    # The PDF is kept while the picture beside the file is, too.
    assert preview(client, "notes/week.md")[0]["reused"]
    Image.new("RGB", (50, 50), (30, 30, 200)).save(root / "figures" / "plot.png")
    made, pdf = preview(client, "notes/week.md")
    assert not made["reused"]
    assert (50, 50) in [image.image.size for page in pdf.pages for image in page.images]

    (root / "page.html").write_text(
        "<p id=said>not run</p><script>document.getElementById('said').textContent = 'script ran';"
        f"fetch('{address}/fetch'); new WebSocket('{address.replace('http', 'ws')}/socket');"
        "</script>",
        encoding="utf-8",
    )
    _, pdf = preview(client, "page.html")
    assert "script ran" in pdf.pages[0].extract_text()
    assert asked == []


@pytest.mark.usefixtures("chromium")
def test_the_agent_sees_all_of_a_long_page(tmp_path: Path) -> None:
    """An HTML page is pictured from its top to its end, with what scrolling makes appear."""
    pytest.importorskip("pymupdf")
    page = tmp_path / "report.html"
    page.write_text(
        "<body style='margin:0'><div style='height:4000px'></div>"
        "<div id=end style='height:300px'></div><script>new IntersectionObserver((seen) => "
        "seen.some((it) => it.isIntersecting) && (end.style.background = 'rgb(0, 128, 0)'))"
        ".observe(end)</script>",
        encoding="utf-8",
    )
    runtime = {
        "helper_argv": [sys.executable, str(STACK_ROOT / "cli.py")],
        "output_directory": str(tmp_path / "output"),
    }
    convert = agent_render.conversion_of(page, tmp_path, sheet="", cell_range="", width=390)
    drawn = run_document_action(runtime, "render", page, [], cwd=tmp_path, convert=convert)
    assert (drawn["status"], drawn["page_count"]) == ("complete", 3), drawn
    assert drawn["screen"]["page_height"] == 4300
    with Image.open(drawn["images"][-1]["path"]) as last:
        assert last.width == 390
        assert last.convert("RGB").getpixel((10, last.height - 10)) == (0, 128, 0)
