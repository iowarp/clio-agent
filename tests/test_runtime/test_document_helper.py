"""The built documents helper, driven through the types the server uses.

`tools/document-helper` tests the conversions themselves. This is the boundary between the two
languages: a request in Python's types, the real program, an answer in Python's types. It needs
the built program (`npm ci --ignore-scripts && node build.mjs` in `tools/document-helper`, or
``CLIO_DOCUMENT_HELPER``) and a Node.js (``CLIO_DOCUMENT_HELPER_NODE``, or the one on ``PATH``),
and is skipped where the program was not built.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import openpyxl
import pytest
from openpyxl.chart import BarChart, Reference
from pypdf import PdfReader

from clio_agent.runtime.document_helper_contract import (
    ConversionRequest,
    DocumentHelperError,
    DocumentHelperReason,
    DocumentHelperResult,
    HelperFont,
    LostKind,
    ModernizationRequest,
    OmissionPlace,
    PaperSize,
    RecalculationRequest,
    helper_command,
    read_answer,
)

HELPER_FOLDER = Path(__file__).parents[2] / "tools" / "document-helper"
FILES = HELPER_FOLDER / "test" / "files"
NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)


@pytest.fixture(scope="module")
def command() -> list[str]:
    """The command of one run, or a skip where the helper was not built."""
    program = Path(
        os.environ.get("CLIO_DOCUMENT_HELPER", HELPER_FOLDER / "dist" / "document-helper.mjs")
    )
    node = os.environ.get("CLIO_DOCUMENT_HELPER_NODE") or shutil.which("node")
    if not program.is_file() or node is None:
        pytest.skip("The documents helper was not built: see tools/document-helper/ci.md.")
    return helper_command(Path(node), program)


def answer(
    command: list[str],
    request: ConversionRequest | RecalculationRequest | ModernizationRequest,
) -> DocumentHelperResult:
    """Run the helper for one request."""
    run = subprocess.run(
        command, input=request.to_json(), capture_output=True, encoding="utf-8", timeout=100
    )
    return read_answer(run.stdout, run.returncode)


def workbook(path: Path) -> Path:
    """A workbook with formulas of several kinds and a chart, as openpyxl writes it."""
    book = openpyxl.Workbook()
    sheet = book.active
    for row in [["Region", "Sales"], ["North", 3], ["South", 5], ["East", 2]]:
        sheet.append(row)
    sheet["D1"] = "=SUM(B2:B4)"
    sheet["D2"] = "=AVERAGE(B2:B4)*3"
    sheet["D3"] = '=IF(B3>B2,"South","North")'
    sheet["D4"] = '=VLOOKUP("East",A2:B4,2,FALSE)+D1'
    sheet["D5"] = "=TODAY()"
    chart = BarChart()
    chart.add_data(Reference(sheet, min_col=2, min_row=1, max_row=4), titles_from_data=True)
    sheet.add_chart(chart, "F2")
    book.save(path)
    return path


def test_a_file_becomes_a_pdf_and_an_answer_in_types(command: list[str], tmp_path: Path) -> None:
    """The output, its pages and what was replaced arrive as the contract names them."""
    fonts = sorted(HELPER_FOLDER.glob("node_modules/pdfjs-dist/standard_fonts/*-Regular.ttf"))
    result = answer(
        command,
        ConversionRequest(
            source=FILES / "book.xlsx",
            output_dir=tmp_path / "out",
            now=NOW,
            fonts=tuple(HelperFont("Liberation Sans", path) for path in fonts),
            paper=PaperSize.A4,
        ),
    )
    assert result.output == tmp_path / "out" / "book.pdf"
    pdf = PdfReader(result.output)
    assert result.pages == len(pdf.pages) == 2
    assert "Total" in pdf.pages[0].extract_text()
    assert "Second page" in pdf.pages[1].extract_text()
    # A4, which the workbook does not name and the request does.
    assert [round(float(side)) for side in pdf.pages[0].mediabox[2:]] == [595, 842]
    assert result.omitted == ()
    assert {font.wanted for font in result.replaced_fonts} == {"Calibri"}
    assert result.library_version == "3.11.0"


def test_a_recalculated_workbook_has_the_values_openpyxl_reads(
    command: list[str], tmp_path: Path
) -> None:
    """Every formula has its value, its text and the chart is still there."""
    source = workbook(tmp_path / "book.xlsx")
    result = answer(
        command, RecalculationRequest(source=source, output_dir=tmp_path / "out", now=NOW)
    )
    values = openpyxl.load_workbook(result.output, data_only=True).active
    assert [values[f"D{row}"].value for row in range(1, 5)] == [10, 10, "South", 12]
    assert values["D5"].value in (46024, datetime(2026, 1, 2))
    formulas = openpyxl.load_workbook(result.output).active
    assert formulas["D1"].value == "=SUM(B2:B4)"
    assert len(formulas._charts) == 1


def test_an_old_file_becomes_a_modern_one_with_its_losses_in_types(
    command: list[str], tmp_path: Path
) -> None:
    """What was not carried over arrives by kind and place, and every kind is one Python has."""
    request = ModernizationRequest(FILES / "everything.ppt", tmp_path / "out", NOW)
    result = answer(command, request)
    assert result.output == tmp_path / "out" / "everything.pptx"
    assert [(lost.kind, lost.unit, lost.places) for lost in result.not_carried_over] == [
        (LostKind.SPEAKER_NOTES, OmissionPlace.SLIDE, ("1",)),
        (LostKind.TRANSITIONS, OmissionPlace.SLIDE, ("2",)),
    ]
    source = (HELPER_FOLDER / "src" / "losses.mjs").read_text(encoding="utf-8")
    kinds = source.partition("const KINDS = {")[2].partition("\n};")[0]
    assert re.findall(r"^\t(\w+):", kinds, re.MULTILINE) == [kind.value for kind in LostKind]


def test_a_file_it_cannot_read_raises_the_reason(command: list[str], tmp_path: Path) -> None:
    """A damaged and a protected file are told apart, and leave no output."""
    damaged = tmp_path / "half.docx"
    whole = (FILES / "report.docx").read_bytes()
    damaged.write_bytes(whole[: len(whole) // 2])
    for source, reason in (
        (damaged, DocumentHelperReason.DAMAGED_FILE),
        (FILES / "password.xlsx", DocumentHelperReason.PASSWORD_PROTECTED),
        (tmp_path / "notes.txt", DocumentHelperReason.UNSUPPORTED_FORMAT),
    ):
        with pytest.raises(DocumentHelperError) as raised:
            answer(command, ConversionRequest(source=source, output_dir=tmp_path / "out", now=NOW))
        assert raised.value.reason is reason
    assert not (tmp_path / "out").exists()


def test_a_killed_helper_is_a_stopped_one(command: list[str]) -> None:
    """A process that dies before it answers gives the reason for that and nothing else."""
    process = subprocess.Popen(
        command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, encoding="utf-8"
    )
    process.send_signal(signal.SIGTERM if sys.platform == "win32" else signal.SIGKILL)
    stdout, _ = process.communicate()
    with pytest.raises(DocumentHelperError) as raised:
        read_answer(stdout, process.returncode)
    assert raised.value.reason is DocumentHelperReason.HELPER_STOPPED


def test_a_helper_its_launcher_cannot_run_says_what_and_why() -> None:
    """`env` ends with 126 for a program the sandbox keeps it from; its words are in the error."""
    said = "env: /work/.venv/bin/python: Operation not permitted\n"
    with pytest.raises(DocumentHelperError) as raised:
        read_answer("", 126, said)
    assert raised.value.reason is DocumentHelperReason.HELPER_NOT_STARTED
    assert said.strip() in str(raised.value)


def test_a_helper_that_is_not_installed_has_its_reason(tmp_path: Path) -> None:
    """Whoever starts it learns that it is missing before a process fails."""
    with pytest.raises(DocumentHelperError) as raised:
        helper_command(Path(sys.executable), tmp_path / "document-helper.mjs")
    assert raised.value.reason is DocumentHelperReason.HELPER_MISSING
