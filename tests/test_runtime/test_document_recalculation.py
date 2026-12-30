"""The helper's calculation beside the values Excel stored in the same workbooks.

The workbooks are those of the documents corpus (`tests/fixtures/documents/README.md`), the ones
of its pairs included. Excel saved them last, so the value beside each formula is Excel's own. The
test takes the values away, has the helper calculate the workbook, and compares every formula cell.
It is skipped, with the reason, where the helper was not built or the archive is not to be had.
"""

from __future__ import annotations

import math
import os
import re
import shutil
import subprocess
import zipfile
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest

from clio_agent.runtime.document_helper_contract import (
    DocumentHelperError,
    DocumentHelperReason,
    RecalculationRequest,
    helper_command,
    read_answer,
)

from .test_document_fidelity import CORPUS, HELPER_FOLDER, archive_folder, corpus_script

#: Excel stores 15 digits. Sums over a column lose a few of them, in another order in each program.
RELATIVE = 1e-9
#: Next to zero a relative limit means nothing: what is left of two equal sums is not a value.
ABSOLUTE = 1e-9
#: Functions with another result on each run. Cells with one, and only those, are not compared.
RANDOM = re.compile(r"\b(?:RAND|RANDBETWEEN|RANDARRAY)\(", re.IGNORECASE)
#: The largest workbook has 170,000 formulas.
CALCULATION_TIMEOUT_S = 600
#: How many differing cells the report of one workbook names. All of them are counted.
NAMED_CELLS = 25

MAIN = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"
RELATION = "{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id"


@dataclass(frozen=True, slots=True)
class Value:
    """What a cell shows: a number, a text, a truth value, an error, or nothing."""

    kind: str
    text: str

    def agrees(self, other: Value) -> bool:
        """Whether two programs calculated the same."""
        if self.kind == other.kind == "number":
            return math.isclose(
                float(self.text), float(other.text), rel_tol=RELATIVE, abs_tol=ABSOLUTE
            )
        # An empty text and no value are one thing in a cell.
        return self == other or not (self.text or other.text)


@dataclass(slots=True)
class Calculation:
    """What one workbook gave."""

    formulas: int = 0
    skipped: int = 0
    different: list[str] = field(default_factory=list)
    functions: Counter[str] = field(default_factory=Counter)
    refused: str = ""

    @property
    def verdict(self) -> str:
        """``pass`` or ``FAIL``."""
        return "FAIL" if self.different or self.refused else "pass"


def _sheets(package: zipfile.ZipFile) -> Iterator[tuple[str, str]]:
    """The name and the part of every worksheet."""
    targets = {
        relation.get("Id"): relation.get("Target", "")
        for relation in ElementTree.fromstring(package.read("xl/_rels/workbook.xml.rels"))
    }
    book = ElementTree.fromstring(package.read("xl/workbook.xml"))
    for sheet in book.iter(f"{MAIN}sheet"):
        target = targets.get(sheet.get(RELATION), "")
        part = target.lstrip("/") if target.startswith("/") else f"xl/{target}"
        if part.startswith("xl/worksheets/"):
            yield sheet.get("name", ""), part


def _cell(cell: ElementTree.Element, shared: list[str]) -> Value:
    kind = cell.get("t", "n")
    text = cell.findtext(f"{MAIN}v") or ""
    if kind == "s":
        return Value("text", shared[int(text)] if text else "")
    if kind == "inlineStr":
        return Value("text", "".join(part.text or "" for part in cell.iter(f"{MAIN}t")))
    if kind in {"str", "d"}:
        return Value("text", text)
    if kind == "b":
        return Value("truth", text)
    if kind == "e":
        return Value("error", text)
    return Value("number" if text else "text", text)


def _shared(package: zipfile.ZipFile) -> list[str]:
    if "xl/sharedStrings.xml" not in package.namelist():
        return []
    root = ElementTree.fromstring(package.read("xl/sharedStrings.xml"))
    return [
        "".join(part.text or "" for part in item.iter(f"{MAIN}t"))
        for item in root.iter(f"{MAIN}si")
    ]


def values(path: Path) -> dict[tuple[str, str], tuple[Value, str | None]]:
    """The value of every cell that has one or a formula, and the formula.

    A formula that Excel shares between cells is written once; the others have an empty text.
    """
    found = {}
    with zipfile.ZipFile(path) as package:
        shared = _shared(package)
        for name, part in _sheets(package):
            root = ElementTree.fromstring(package.read(part))
            for cell in root.iter(f"{MAIN}c"):
                formula = cell.find(f"{MAIN}f")
                told = None if formula is None else formula.text or ""
                if formula is not None and formula.get("t") == "dataTable":
                    told = None
                found[name, cell.get("r", "")] = (_cell(cell, shared), told)
    return found


def without_values(source: Path, target: Path) -> None:
    """Copy a workbook with no value left beside a formula."""
    with (
        zipfile.ZipFile(source) as package,
        zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as copy,
    ):
        parts = {part for _, part in _sheets(package)}
        for item in package.infolist():
            data = package.read(item)
            if item.filename in parts:
                data = re.sub(
                    rb"(<f\b(?:[^>]*/>|[^>]*>[^<]*</f>))\s*<v(?:\s[^>]*)?(?:/>|>[^<]*</v>)",
                    rb"\1",
                    data,
                )
            copy.writestr(item, data)


@pytest.fixture(scope="module")
def command() -> list[str]:
    """The command of one run of the helper."""
    program = Path(
        os.environ.get("CLIO_DOCUMENT_HELPER", HELPER_FOLDER / "dist" / "document-helper.mjs")
    )
    node = os.environ.get("CLIO_DOCUMENT_HELPER_NODE") or shutil.which("node")
    if not program.is_file() or node is None:
        pytest.skip("The documents helper was not built: see tools/document-helper/ci.md.")
    return helper_command(Path(node), program)


@pytest.fixture(scope="module")
def results() -> Iterator[dict[str, Calculation]]:
    """What the workbooks of this run gave, for the table."""
    yield {}


# The largest workbook calculated twice over, for a computer busy with other work.
@pytest.mark.timeout(CALCULATION_TIMEOUT_S * 2)
@pytest.mark.parametrize("entry", CORPUS.workbooks(), ids=lambda entry: entry.id)
def test_a_workbook_has_the_values_excel_stored(
    entry: Any, command: list[str], results: dict[str, Calculation], tmp_path: Path
) -> None:
    """Every formula cell has Excel's number, text, truth value or error."""
    script = corpus_script()
    folder = archive_folder() if entry.store is script.CorpusStore.ARCHIVE else script.SMALL
    source = folder / entry.source.name
    assert script.sha256_of(source) == entry.source.sha256, "the source is not the manifest's file"
    cleared = tmp_path / source.name
    without_values(source, cleared)
    wanted = values(source)
    left = [
        place
        for place, (value, formula) in values(cleared).items()
        if formula is not None and value.text
    ]
    assert not left, "a formula kept its value, so nothing would be tried"
    result = Calculation(formulas=sum(formula is not None for _, formula in wanted.values()))
    results[entry.id] = result
    # The moment Excel saved it: a date the workbook takes from the clock is then the same.
    saved = datetime.fromisoformat(entry.office.saved or entry.fetched).replace(tzinfo=UTC)
    request = RecalculationRequest(
        source=cleared, output_dir=tmp_path / "out", now=saved + timedelta(hours=12)
    )
    try:
        run = subprocess.run(
            command,
            input=request.to_json(),
            capture_output=True,
            encoding="utf-8",
            timeout=CALCULATION_TIMEOUT_S,
        )
        answer = read_answer(run.stdout, run.returncode)
    except (DocumentHelperError, subprocess.TimeoutExpired) as error:
        reason = getattr(error, "reason", DocumentHelperReason.TIMED_OUT)
        result.refused = f"{reason}: {error}"
        pytest.fail(f"{source.name}: {result.refused}", pytrace=False)
    got = values(answer.output)
    nothing = (Value("text", ""), None)
    for place, (value, formula) in wanted.items():
        if formula is None:
            continue
        if RANDOM.search(formula):
            result.skipped += 1
            continue
        mine = got.get(place, nothing)[0]
        if not value.agrees(mine):
            sheet, cell = place
            told = formula if len(formula) < 90 else f"{formula[:87]}..."
            result.different.append(
                f"{sheet}!{cell}: Excel {value.text!r} ({value.kind}), helper {mine.text!r}"
                f" ({mine.kind}){f', ={told}' if told else ''}"
            )
            result.functions.update(set(re.findall(r"\b([A-Z][A-Z0-9.]+)\(", formula)))
    if result.different:
        more = len(result.different) - NAMED_CELLS
        lines = result.different[:NAMED_CELLS] + ([f"and {more} more"] if more > 0 else [])
        pytest.fail(
            f"{source.name}: {len(result.different)} of {result.formulas} formulas differ\n  "
            + "\n  ".join(lines),
            pytrace=False,
        )


def test_the_table_of_this_run(
    results: dict[str, Calculation], capsys: pytest.CaptureFixture[str]
) -> None:
    """Print a line for every workbook that was calculated."""
    if not results:
        pytest.skip("No workbook was calculated.")
    names = {entry.id: entry.source.name for entry in CORPUS.workbooks()}
    lines = ["", f"{'file':32} {'formulas':>9} {'differ':>7} {'skipped':>8}  verdict"]
    for name, result in results.items():
        lines.append(
            f"{names[name][:32]:32} {result.formulas:9} {len(result.different):7}"
            f" {result.skipped:8}  {result.verdict}"
        )
        if result.refused:
            lines.append(f"{'':34}{result.refused}")
        if result.functions:
            common = ", ".join(f"{key} {count}" for key, count in result.functions.most_common(6))
            lines.append(f"{'':34}functions in the differing cells: {common}")
    with capsys.disabled():
        print("\n".join(lines))
