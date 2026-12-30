"""The helper's PDFs beside the ones Microsoft Office made of the same files.

The files are the documents corpus: `tests/fixtures/documents/README.md` says what it is and how
these checks decide. The test needs three things and is skipped, with the reason, without them:

- the built helper and a Node.js, as `test_document_helper.py` does (`tools/document-helper/ci.md`);
- PyMuPDF, which draws and measures both PDFs;
- for the larger files, the corpus's archive (`CLIO_DOCUMENTS_CORPUS`, or its address in
  `corpus.json`).

A pair that fails is a finding about the helper. Its limits below are the plan's, and are not
raised to make a file pass.
"""

from __future__ import annotations

import importlib.util
import math
import os
import re
import shutil
import subprocess
import sys
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime
from difflib import SequenceMatcher
from functools import cache
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest

from clio_agent.runtime.document_helper_contract import (
    ConversionRequest,
    DocumentHelperError,
    DocumentHelperReason,
    DocumentHelperResult,
    HelperFont,
    helper_command,
    read_answer,
)

ROOT = Path(__file__).parents[2]
HELPER_FOLDER = ROOT / "tools" / "document-helper"

#: The plan's limit: the same number of pages within one in twenty.
PAGES_WITHIN = 1 / 20
#: The text of Office's page that are on the helper's page of that number. A replaced font has
#: other widths, so the last line or two of a page can move over its edge: about one line in ten.
#: With the same page count, less than this is a page break in another place.
WORDS_ON_PAGE = 0.90
#: The text of Office's PDF that is anywhere in the helper's. Nothing may be missing; the rest
#: is what two programs write differently into a PDF: a number cut into pieces, a field's date.
WORDS_IN_FILE = 0.98
#: An object smaller than this share of its page is an ornament: a bullet, an icon, a line.
OBJECT_AREA = 0.01
#: A drawing that covers more than this of its page is the page's background.
BACKGROUND_AREA = 0.85
#: The share of an object's place where the helper has to have drawn something too. Half: a chart
#: whose frame Office draws and the helper does not is still there, and an empty place is not.
OBJECT_COVERED = 0.5
#: How far an object may have moved on its page, of the page's height. A tenth is the line or two
#: that text above it can gain or lose, and a caption.
OBJECT_SHIFT = 0.1
#: An object with less than this share of the ink Office gave it is a blank box.
BLANK_INK = 0.1
#: Rows and columns of the page in which the ink is compared. A cell is about a paragraph: lines
#: that break elsewhere stay in it, and a column of another width does not.
LAYOUT_GRID = (8, 6)
#: The share of the ink that is in the same cells, over all pages. Read page beside page, the files
#: that look like Office's have 0.88 and more, and those with wider columns or a smaller
#: scale 0.75 and less.
LAYOUT_SAME = 0.8
#: Black pixels are darker than this, of 255. Dark blue and dark grey designs are above it.
BLACK = 24
#: More of a page that is solid black in the helper's PDF and not in Office's than this is a
#: black box. Half of the smallest object that counts.
BLACK_AREA = OBJECT_AREA / 2
#: Points between the squares the ink is measured in, a little more than a line of text.
SQUARE = 16
#: Scripts whose letters join or change with their neighbours: Arabic, and the Indic ones.
JOINING = re.compile(r"[\u0620-\u064a\u066e-\u06d3\u0900-\u0dff]")
#: The shapes a letter of those scripts has in Office's PDF, on average, from which the text counts
#: as joined. Office's own PDFs of the corpus have from 1.4, for a form with few such words, to 3.3.
SHAPES_JOINED = 1.3
#: The same in a PDF whose letters stand each for itself. It is 1 without joining; a second font
#: in the file can add a little.
SHAPES_APART = 1.2
#: What the longest file, of 182 pages, needs on a computer busy with other work.
CONVERSION_TIMEOUT_S = 600


def corpus_script() -> ModuleType:
    """`scripts/documents_corpus.py`, which knows the manifest and the files."""
    name = "documents_corpus"
    if name not in sys.modules:
        spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
        assert spec is not None and spec.loader is not None
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        spec.loader.exec_module(module)
    return sys.modules[name]


CORPUS = corpus_script().load()


@dataclass(slots=True)
class Comparison:
    """What one pair gave.

    Attributes:
        office_pages: The pages of Office's PDF.
        helper_pages: The pages of the helper's, or nothing when it made none.
        on_page: The share of Office's text that is on the same page of the helper's PDF, word by
            word (`shared_text`).
        in_file: The share that is in the helper's PDF at all.
        in_order: Of the words on the same page, the share in Office's order. Not a limit: two
            programs may write a table's cells in another order.
        layout: The share of the ink that is in the same place, by a coarse grid.
        missing: Objects of Office's PDF without a counterpart, as page and kind.
        blank: Objects that are there without their contents.
        black: Pages with a black box Office does not have.
        apart: The scripts whose letters are joined in Office's PDF and stand apart here.
        replaced: The fonts the helper replaced, in its own words.
        omitted: What the helper says it left out.
        refused: The helper's reason and message, when it made no PDF.
    """

    office_pages: int
    helper_pages: int | None = None
    on_page: float = 0.0
    in_file: float = 0.0
    in_order: float = 0.0
    layout: float = 0.0
    missing: list[str] = field(default_factory=list)
    blank: list[str] = field(default_factory=list)
    black: list[str] = field(default_factory=list)
    apart: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    refused: str = ""

    def findings(self) -> list[str]:
        """Everything over a limit, as sentences; nothing when the pair passes."""
        if self.helper_pages is None:
            return [f"no PDF: {self.refused}"]
        found = []
        if abs(self.helper_pages - self.office_pages) > PAGES_WITHIN * self.office_pages:
            found.append(f"{self.helper_pages} pages, Office has {self.office_pages}")
        if self.in_file < WORDS_IN_FILE:
            found.append(f"{1 - self.in_file:.1%} of the text is missing")
        if self.on_page < WORDS_ON_PAGE:
            found.append(f"only {self.on_page:.0%} of the text is on its page")
        if self.layout < LAYOUT_SAME:
            found.append(f"only {self.layout:.0%} of the ink is in its place")
        for name, places in (
            ("missing", self.missing),
            ("blank", self.blank),
            ("black box", self.black),
            ("letters not joined", self.apart),
        ):
            if places:
                found.append(f"{name}: {_short(places)}")
        if self.omitted:
            found.append(f"left out, as the helper says itself: {_short(self.omitted, 3)}")
        return found

    @property
    def verdict(self) -> str:
        """``pass``, ``fail``, or ``pages differ`` when that is all and within the plan's limit."""
        if self.findings():
            return "FAIL"
        return "pass" if self.helper_pages == self.office_pages else "pages differ"


def _short(places: list[str], limit: int = 6) -> str:
    more = f" and {len(places) - limit} more" if len(places) > limit else ""
    return ", ".join(places[:limit]) + more


# --------------------------------------------------------------------------------------------------
# The two PDFs
# --------------------------------------------------------------------------------------------------


@dataclass(frozen=True, slots=True)
class DrawnObject:
    """A picture, or a group of lines and fills such as a table, a chart or a shape."""

    kind: str
    rect: Any


def visible_drawings(page: Any) -> list[dict[str, Any]]:
    """The lines and fills of a page, without white ones and without its background."""
    return [
        drawing
        for drawing in page.get_drawings()
        if drawing["type"] != "clip"
        and (drawing.get("color") is not None or min(drawing.get("fill") or (1.0,)) < 0.99)
        and drawing["rect"].get_area() <= BACKGROUND_AREA * page.rect.get_area()
    ]


def objects_of(page: Any) -> list[DrawnObject]:
    """The pictures of a page, and its groups of lines and fills, that are large enough to count."""
    whole = page.rect
    found = [DrawnObject("picture", info["bbox"]) for info in page.get_image_info()]
    visible = visible_drawings(page)
    if visible:
        found += [
            DrawnObject("drawing", cluster) for cluster in page.cluster_drawings(drawings=visible)
        ]
    inside = [DrawnObject(item.kind, whole & item.rect) for item in found]
    return [
        item
        for item in inside
        if not item.rect.is_empty
        and OBJECT_AREA <= item.rect.get_area() / whole.get_area() <= BACKGROUND_AREA
    ]


def marks_of(page: Any) -> list[Any]:
    """The place of everything a page draws besides text, alone and in groups.

    A table is a group of lines, which cover nothing each. A shape can be too small a part of the
    page to be a group.
    """
    visible = visible_drawings(page)
    return [
        *(info["bbox"] for info in page.get_image_info()),
        *(tuple(drawing["rect"]) for drawing in visible),
        *(tuple(group) for group in (page.cluster_drawings(drawings=visible) if visible else ())),
    ]


def text_of(page: Any) -> str:
    """The text of a page, without the second copy of a letter drawn twice to look bold."""
    import pymupdf

    lines = []
    seen: dict[str, list[tuple[float, float]]] = {}
    # Word can put whole paragraphs under an empty replacement text, which hides them otherwise.
    raw = page.get_text("rawdict", flags=pymupdf.TEXT_IGNORE_ACTUALTEXT)
    for block in raw["blocks"]:
        for line in block.get("lines", ()):
            letters = []
            for span in line["spans"]:
                near = min(1.0, span["size"] / 10)
                for letter in span["chars"]:
                    x, y = letter["origin"]
                    places = seen.setdefault(letter["c"], [])
                    if letter["c"].isspace() or not any(
                        abs(x - left) < near and abs(y - top) < near for left, top in places[-40:]
                    ):
                        letters.append(letter["c"])
                        places.append((x, y))
            lines.append("".join(letters))
    return "\n".join(lines)


def shared_text(wanted: list[str], drawn: list[str], *, anywhere: bool = False) -> float:
    """How much of a text is in another, in letters.

    Words count whole and as often as they come. What is left on both sides is compared by its
    runs of three letters: letters set apart, and an index beside its letter, are one word in one
    PDF and several in the other. With ``anywhere``, single letters are enough when both sides
    have about as many left: it is then one text, cut and ordered in another way.
    """
    total = sum(map(len, wanted))
    if not total:
        return 1.0
    # A single Latin letter or digit says nothing by itself: it goes with what is left. A letter
    # of the scripts from Hebrew on is a word.
    common = Counter(
        {
            word: count
            for word, count in (Counter(wanted) & Counter(drawn)).items()
            if len(word) > 1 or word >= "\u0590"
        }
    )
    rest, other = _without(wanted, common), _without(drawn, common)
    run = 1 if anywhere and len(other) <= 1.25 * len(rest) else 3
    left = _runs(rest, run)
    again = (left & _runs(other, run)).total() / max(1, left.total())
    whole = sum(len(word) * count for word, count in common.items())
    return (whole + again * (total - whole)) / total


def _without(words: list[str], common: Counter[str]) -> str:
    rest, left = Counter(common), []
    for word in words:
        if rest[word]:
            rest[word] -= 1
        else:
            left.append(word)
    return "".join(left)


def _runs(text: str, length: int) -> Counter[str]:
    return Counter(text[at : at + length] for at in range(max(1, len(text) - length + 1)) if text)


def shapes_of(document: Any) -> dict[str, float]:
    """The shapes a letter has on average in each joining script of a PDF."""
    letters: dict[str, dict[str, set[tuple[str, int]]]] = {}
    for page in document:
        for span in page.get_texttrace():
            for code, glyph, *_ in span["chars"]:
                for letter in unicodedata.normalize("NFKC", chr(code)) if code > 0 else "":
                    name = unicodedata.name(letter, "")
                    if name and JOINING.match(letter):
                        script = name.split()[0].capitalize()
                        shapes = letters.setdefault(script, {}).setdefault(letter, set())
                        shapes.add((span["font"], glyph))
    return {
        script: sum(map(len, shapes.values())) / len(shapes) for script, shapes in letters.items()
    }


def pixels_of(page: Any) -> np.ndarray:
    """The page at one pixel per point, as the brightness of each pixel."""
    pixmap = page.get_pixmap(colorspace="gray", alpha=False, annots=False)
    return np.frombuffer(pixmap.samples, np.uint8).reshape(pixmap.height, pixmap.stride)[
        :, : pixmap.width
    ]


def squares(mask: np.ndarray) -> np.ndarray:
    """The share of set pixels in each square of the page."""
    high, wide = mask.shape[0] // SQUARE, mask.shape[1] // SQUARE
    cut = mask[: high * SQUARE, : wide * SQUARE]
    return cut.reshape(high, SQUARE, wide, SQUARE).mean(axis=(1, 3))


def ink_in(pixels: np.ndarray, rect: Any) -> float:
    """How much a part of the page differs from its own most common brightness."""
    part = pixels[
        max(0, int(rect.y0)) : max(0, math.ceil(rect.y1)),
        max(0, int(rect.x0)) : max(0, math.ceil(rect.x1)),
    ]
    if part.size == 0:
        return 0.0
    ground = np.bincount(part.ravel(), minlength=256).argmax()
    return float((np.abs(part.astype(np.int16) - ground) > 24).mean())


def compare_page(number: int, office: Any, helper: Any, result: Comparison) -> float:
    """Add what a page of Office's has and the helper's page for it has not.

    Returns:
        The share of the two pages' ink that is in the same place.
    """
    import pymupdf

    whole = office.rect
    marks = marks_of(helper)
    office_pixels, helper_pixels = pixels_of(office), pixels_of(helper)
    scale_x = helper.rect.width / whole.width
    scale_y = helper.rect.height / whole.height
    steps = [0.0]
    for step in range(1, 6):
        steps += [step * OBJECT_SHIFT / 5, -step * OBJECT_SHIFT / 5]
    for wanted in objects_of(office):
        best, place = -1.0, wanted.rect
        for shift in steps:
            moved = pymupdf.Rect(
                wanted.rect.x0 * scale_x,
                (wanted.rect.y0 + shift * whole.height) * scale_y,
                wanted.rect.x1 * scale_x,
                (wanted.rect.y1 + shift * whole.height) * scale_y,
            )
            covered = _covered(moved, marks)
            if covered > best + 0.05:
                best, place = covered, moved
        name = f"{wanted.kind} on {number}"
        if best < OBJECT_COVERED:
            result.missing.append(name)
        elif ink_in(helper_pixels, place) < BLANK_INK * ink_in(office_pixels, wanted.rect):
            result.blank.append(name)
    # Whole squares, not pixels: thick letters and lines fill none of them. Where the design is
    # nearly black in Office's PDF too, the square is no fault.
    solid = squares(helper_pixels < BLACK) > 0.95
    light = squares(office_pixels > 3 * BLACK) > 0.5
    if solid.shape != light.shape:
        light = np.ones_like(solid)
    if (solid & light).mean() > BLACK_AREA:
        result.black.append(f"on {number}")
    mine, theirs = _ink_by_cell(helper_pixels), _ink_by_cell(office_pixels)
    total = float((mine + theirs).sum())
    return 1 - float(np.abs(mine - theirs).sum()) / total if total else 1.0


def _ink_by_cell(pixels: np.ndarray) -> np.ndarray:
    """The share of each cell of a coarse grid that is not the page's ground."""
    ground = np.bincount(pixels.ravel(), minlength=256).argmax()
    ink = np.abs(pixels.astype(np.int16) - ground) > 24
    rows, columns = LAYOUT_GRID
    return np.array(
        [
            [cell.mean() for cell in np.array_split(row, columns, axis=1)]
            for row in np.array_split(ink, rows, axis=0)
        ]
    )


def _covered(place: Any, rects: list[Any]) -> float:
    """The share of a place that rectangles lie over, sampled on a grid of 20 by 20."""
    if place.is_empty:
        return 0.0
    xs = np.linspace(place.x0, place.x1, 41)[1::2]
    ys = np.linspace(place.y0, place.y1, 41)[1::2]
    hit = np.zeros((20, 20), bool)
    for rect in rects:
        left, top, right, bottom = rect
        across = (xs >= left - 1) & (xs <= right + 1)
        down = (ys >= top - 1) & (ys <= bottom + 1)
        hit |= down[:, None] & across[None, :]
    return float(hit.mean())


def compare(office_pdf: Path, helper: DocumentHelperResult) -> Comparison:
    """Compare the two PDFs of one source."""
    import pymupdf

    tokens = corpus_script().tokens
    with pymupdf.open(office_pdf) as office, pymupdf.open(helper.output) as mine:
        result = Comparison(
            office_pages=office.page_count,
            helper_pages=mine.page_count,
            replaced=[f"{font.wanted} by {font.used}" for font in helper.replaced_fonts],
            omitted=[
                f"{entry.kind} on {entry.unit} {', '.join(entry.places) or 'unknown'}"
                f" ({entry.reason.rstrip('.')})"
                for entry in helper.omitted
            ],
        )
        shapes = shapes_of(mine)
        result.apart = [
            script
            for script, count in shapes_of(office).items()
            if count >= SHAPES_JOINED and shapes.get(script, SHAPES_JOINED) <= SHAPES_APART
        ]
        wanted = [tokens(text_of(page)) for page in office]
        drawn = [tokens(text_of(page)) for page in mine]
        counts = [Counter(page) for page in drawn]
        letters = [sum(map(len, page)) for page in wanted]
        on_page = matched = ordered = 0.0
        for number, words in enumerate(wanted[: len(drawn)]):
            on_page += shared_text(words, drawn[number]) * letters[number]
            matched += (Counter(words) & counts[number]).total()
            matcher = SequenceMatcher(None, words, drawn[number], autojunk=False)
            ordered += sum(block.size for block in matcher.get_matching_blocks())
        result.on_page = on_page / sum(letters) if any(letters) else 1.0
        result.in_file = shared_text(sum(wanted, []), sum(drawn, []), anywhere=True)
        result.in_order = ordered / matched if matched else 1.0
        alike = 0.0
        for number, words in enumerate(wanted):
            # A page break in another place is counted once, above, and not once more for every
            # object after it: an object is looked for on the page that has its page's words.
            near = range(max(0, number - 12), min(len(drawn), number + 13))
            if not near:
                near = range(len(drawn) - 1, len(drawn))
            page = max(
                near,
                key=lambda other: (
                    (Counter(words) & counts[other]).total(),
                    -abs(other - number),
                ),
            )
            alike += compare_page(number + 1, office[number], mine[page], result)
        result.layout = alike / len(wanted)
    return result


# --------------------------------------------------------------------------------------------------
# What the test needs
# --------------------------------------------------------------------------------------------------


@pytest.fixture(scope="module")
def command() -> list[str]:
    """The command of one run of the helper."""
    pytest.importorskip("pymupdf", reason="PyMuPDF, of the dev extra, is not installed.")
    program = Path(
        os.environ.get("CLIO_DOCUMENT_HELPER", HELPER_FOLDER / "dist" / "document-helper.mjs")
    )
    node = os.environ.get("CLIO_DOCUMENT_HELPER_NODE") or shutil.which("node")
    if not program.is_file() or node is None:
        pytest.skip("The documents helper was not built: see tools/document-helper/ci.md.")
    return helper_command(Path(node), program)


@pytest.fixture(scope="module")
def fonts() -> tuple[HelperFont, ...]:
    """The fonts of this computer, the free replacements of Office's own first."""
    from PIL import ImageFont

    if shutil.which("fc-list"):
        listed = subprocess.run(
            ["fc-list", "--format", "%{file}\n"], capture_output=True, encoding="utf-8", check=True
        ).stdout.splitlines()
    else:
        folders = (Path(os.environ.get("WINDIR", "C:/Windows")) / "Fonts", Path("/Library/Fonts"))
        folders += (Path("/System/Library/Fonts"),)
        listed = [str(path) for folder in folders for path in folder.rglob("*")]
    found = []
    for name in sorted(set(listed)):
        path = Path(name)
        if path.suffix.lower() not in {".ttf", ".otf", ".ttc"}:
            continue
        for face in range(64 if path.suffix.lower() == ".ttc" else 1):
            try:
                family, style = ImageFont.truetype(name, 12, index=face).getname()
            except OSError:
                # Past the last face of a collection, or a font no library reads.
                break
            style = (style or "").lower()
            found.append(
                HelperFont(
                    family or path.stem,
                    path,
                    "bold" in style,
                    "italic" in style or "oblique" in style,
                    face,
                )
            )
    first = ("Carlito", "Caladea", "Liberation Sans", "Liberation Serif", "Liberation Mono")
    if not found:
        pytest.skip("No TrueType or OpenType font was found on this computer.")

    def rank(font: HelperFont) -> tuple[int, bool, str, bool, bool]:
        # Unifont is made of dots: it is the last choice for a character nothing else has.
        place = first.index(font.family) if font.family in first else len(first)
        return place, "Unifont" in font.family, font.family, font.bold, font.italic

    return tuple(sorted(found, key=rank))


@pytest.fixture(scope="module")
def results() -> Iterator[dict[str, Comparison]]:
    """What the pairs of this run gave, for the table."""
    yield {}


@cache
def _archive() -> Path | str:
    """The folder with the archive's files, or why there is none; asked once in a run."""
    script = corpus_script()
    try:
        return script.ready_archive(CORPUS)
    except script.CorpusError as error:
        return str(error)


def archive_folder() -> Path:
    """The folder with the archive's files, or a skip that says where they are to come from."""
    found = _archive()
    if isinstance(found, str):
        pytest.skip(found)
    return found


# --------------------------------------------------------------------------------------------------
# The checks
# --------------------------------------------------------------------------------------------------


# One conversion of the longest report, twice over for a busy computer, and its measuring.
@pytest.mark.timeout(CONVERSION_TIMEOUT_S * 2)
@pytest.mark.parametrize("entry", CORPUS.pairs(), ids=lambda entry: entry.id)
def test_a_pdf_is_faithful_to_office(
    entry: Any,
    command: list[str],
    fonts: tuple[HelperFont, ...],
    results: dict[str, Comparison],
    tmp_path: Path,
) -> None:
    """The pages, the words, the objects and the colours of one file are Office's."""
    script = corpus_script()
    folder = archive_folder() if entry.store is script.CorpusStore.ARCHIVE else script.SMALL
    source, office_pdf = folder / entry.source.name, folder / entry.pdf.name
    assert script.sha256_of(source) == entry.source.sha256, "the source is not the manifest's file"
    assert script.sha256_of(office_pdf) == entry.pdf.sha256, "the PDF is not the manifest's file"
    request = ConversionRequest(
        source=source,
        output_dir=tmp_path / "out",
        # The day of Office's export: dates in headers are then the same.
        now=datetime.fromisoformat(entry.office.exported or entry.fetched).replace(
            hour=12, tzinfo=UTC
        ),
        fonts=fonts,
    )
    try:
        run = subprocess.run(
            command,
            input=request.to_json(),
            capture_output=True,
            encoding="utf-8",
            timeout=CONVERSION_TIMEOUT_S,
        )
        answer = read_answer(run.stdout, run.returncode)
    except (DocumentHelperError, subprocess.TimeoutExpired) as error:
        reason = getattr(error, "reason", DocumentHelperReason.TIMED_OUT)
        comparison = Comparison(office_pages=entry.pages, refused=f"{reason}: {error}")
    else:
        comparison = compare(office_pdf, answer)
    results[entry.id] = comparison
    findings = comparison.findings()
    if findings:
        told = list(findings)
        if comparison.replaced:
            told.append(f"replaced fonts: {', '.join(comparison.replaced)}")
        pytest.fail(f"{entry.source.name}: " + "\n  ".join(told), pytrace=False)


def test_the_table_of_this_run(
    results: dict[str, Comparison], capsys: pytest.CaptureFixture[str]
) -> None:
    """Print a line for every pair that was compared."""
    if not results:
        pytest.skip("No pair was compared.")
    lines = [
        "",
        f"{'file':30} {'pages':>9} {'on page':>8} {'in file':>8} {'in order':>8} {'layout':>7}"
        f" {'missing':>8} {'blank':>6} {'black':>6} {'apart':>6}  verdict",
    ]
    names = {entry.id: entry.source.name for entry in CORPUS.pairs()}
    for name, result in results.items():
        pages = f"{result.office_pages}/{result.helper_pages or '-'}"
        lines.append(
            f"{names[name][:30]:30} {pages:>9} {result.on_page:8.1%} {result.in_file:8.1%}"
            f" {result.in_order:8.1%} {result.layout:7.2f} {len(result.missing):8} {len(result.blank):6}"
            f" {len(result.black):6} {len(result.apart):6}  {result.verdict}"
        )
        lines += [f"{'':32}{finding}" for finding in result.findings()]
        if result.replaced:
            lines.append(f"{'':32}replaced: {', '.join(result.replaced)}")
    verdicts = Counter(result.verdict for result in results.values())
    lines.append(", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common()))
    with capsys.disabled():
        print("\n".join(lines))
