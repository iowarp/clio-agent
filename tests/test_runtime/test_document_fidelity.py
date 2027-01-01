"""The helper's PDFs beside the ones Microsoft Office made of the same files.

The files are the documents corpus: `tests/fixtures/documents/README.md` says what it is and how
these checks decide. The test needs three things and is skipped, with the reason, without them:

- the built helper and a Node.js, as `test_document_helper.py` does (`tools/document-helper/ci.md`);
- PyMuPDF, which draws and measures both PDFs;
- for the larger files, the corpus's archive, which only `CLIO_DOCUMENTS_CORPUS` names: the files in
  the repository are enough for the test.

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
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from difflib import SequenceMatcher
from functools import cache
from itertools import pairwise
from pathlib import Path
from types import ModuleType
from typing import Any

import numpy as np
import pytest

from clio_agent.runtime.document_fonts import (
    InstalledFace,
    fonts_for,
    installed_fonts,
    missing_scripts,
    pack_folder,
    read_pack,
)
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
#: How far a text that is whole on both pages may be from its place, of the page's diagonal: 20
#: points on a Letter page. That is two lines of ten points, or a label beside the next mark of an
#: axis. A replaced font moves one edge of a label or both, but not all of its start, middle and
#: end, of which the nearest counts. The workbooks' texts are within 0.016, a chart's label in a
#: wrong place was 0.09 to 0.14 away.
TEXT_SHIFT = 0.02
#: In a Word document text runs on from page to page, and under a paragraph whose lines break
#: elsewhere, for a replaced font, it goes up or down with them. There only the distance across the
#: page is compared; down the page a text may move as far as an object may.
TEXT_FLOW = OBJECT_SHIFT
#: Degrees between the directions of the same text. Office turns text by whole degrees, and its
#: PDFs round a sine to three places, which is a tenth of a degree.
TEXT_TURN = 3
#: How much wider or narrower the picture of a text may be for its height. A year is 2.2 times as
#: wide as high when level, and as wide as high at 45 degrees.
PICTURE_SHAPE = 1.6
#: The lines and curves of the outline of two letters, and more than a mark or a bar has.
OUTLINE_PARTS = 20
#: How high capitals are, as a share of the font's size: the height of a drawn text.
CAPITALS = 0.7
#: Letters further apart than this, of their size, are two texts: the columns of a table or the
#: labels of an axis. A space is a quarter to a third, and in justified text up to one.
TEXT_GAP = 1.2
#: The same for labels in a row, such as the years under a chart. A space is less than a third.
LABEL_GAP = 0.5
#: The most the red, green or blue of a text or a line may differ, of 255. Printing rounds a
#: colour of the theme by one or two, and Office thins the greys of dotted lines by up to 26. The
#: next colour of a design is further: two blues of one theme differ by 64.
COLOUR_SHIFT = 40
#: Lines of one colour count from this length together, of the page's width: an axis, or the line
#: of a small chart. Less is a tick or a bullet.
LINES_LENGTH = 0.25
#: The share of the length that has to be there in that colour. Half: dashes and lines drawn as
#: thin boxes measure shorter or longer.
LINES_SAME = 0.5
#: Lines lighter than this cannot be seen on white, and Office draws them around shaded cells.
LINE_VISIBLE = 225
#: A filled box thinner than this many points is a line.
LINE_THIN = 2
#: Points between the steps a line is measured in: less than the mark of an axis is long.
LINE_STEP = 3
#: A line of a paragraph that is this long and breaks elsewhere moves the lines under it.
LONG_TEXT = 20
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
        moved: Texts in another place on their page.
        turned: Texts in another direction.
        recoloured: Texts in another colour.
        lines: Colours of lines the helper's page has not, or not as long.
        placed: How many texts could be compared by place, direction and colour.
        apart: The scripts whose letters are joined in Office's PDF and stand apart here.
        replaced: The fonts the helper replaced, in its own words.
        omitted: What the helper says it left out.
        unfounded: Characters the helper says no font has, and a font of this computer that has them.
        unknown: The scripts no font here has, which the helper names and draws as question marks.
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
    moved: list[str] = field(default_factory=list)
    turned: list[str] = field(default_factory=list)
    recoloured: list[str] = field(default_factory=list)
    lines: list[str] = field(default_factory=list)
    placed: int = 0
    apart: list[str] = field(default_factory=list)
    replaced: list[str] = field(default_factory=list)
    omitted: list[str] = field(default_factory=list)
    unfounded: list[str] = field(default_factory=list)
    unknown: list[str] = field(default_factory=list)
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
            ("text in another place", self.moved),
            ("text turned another way", self.turned),
            ("text in another colour", self.recoloured),
            ("lines missing or in another colour", self.lines),
            ("letters not joined", self.apart),
            ("drawn as question marks though a font here has them", self.unfounded),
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


@dataclass(frozen=True, slots=True)
class Letter:
    """One letter of a page, on the page as it is seen."""

    text: str
    start: tuple[float, float]
    end: tuple[float, float]
    angle: float
    size: float
    colour: int


def lines_of(page: Any) -> list[list[Letter]]:
    """The letters of a page by line, without the second copy of one drawn twice to look bold."""
    import pymupdf

    lines = []
    seen: dict[str, list[tuple[float, float]]] = {}
    # Word can put whole paragraphs under an empty replacement text, which hides them otherwise.
    raw = page.get_text("rawdict", flags=pymupdf.TEXT_IGNORE_ACTUALTEXT)
    turned = page.rotation_matrix
    for block in raw["blocks"]:
        for line in block.get("lines", ()):
            letters = []
            along = pymupdf.Point(line["dir"]) * pymupdf.Matrix(*list(turned)[:4], 0, 0)
            angle = math.degrees(math.atan2(-along.y, along.x))
            for span in line["spans"]:
                near = min(1.0, span["size"] / 10)
                for letter in span["chars"]:
                    x, y = letter["origin"]
                    places = seen.setdefault(letter["c"], [])
                    if letter["c"].isspace() or not any(
                        abs(x - left) < near and abs(y - top) < near for left, top in places[-40:]
                    ):
                        places.append((x, y))
                        start = pymupdf.Point(x, y) * turned
                        # The box of a letter that is not level is wider than the letter.
                        box = pymupdf.Rect(letter["bbox"])
                        wide, high = map(abs, line["dir"])
                        length = box.width if high < 0.1 else box.height if wide < 0.1 else 0.0
                        letters.append(
                            Letter(
                                letter["c"],
                                (start.x, start.y),
                                (start.x + along.x * length, start.y + along.y * length),
                                angle,
                                span["size"],
                                span["color"],
                            )
                        )
            lines.append(letters)
    return lines


@dataclass(frozen=True, slots=True)
class Label:
    """Letters that stand together on one line: a cell, a label, or a line of a paragraph."""

    text: str
    start: tuple[float, float]
    end: tuple[float, float]
    angle: float
    size: float
    colours: tuple[int, ...]


def labels_of(lines: list[list[Letter]], gap: float = TEXT_GAP) -> list[Label]:
    """The texts of a page, put together by where their letters are and not by how they were drawn."""
    rows: dict[int, list[tuple[float, float, Letter]]] = {}
    for letter in (letter for line in lines for letter in line if not letter.text.isspace()):
        turn = math.radians(letter.angle)
        x, y = letter.start
        along, down = (
            x * math.cos(turn) - y * math.sin(turn),
            x * math.sin(turn) + y * math.cos(turn),
        )
        rows.setdefault(round(letter.angle), []).append((down, along, letter))
    found = []
    for letters in rows.values():
        letters.sort(key=lambda item: item[0])
        row: list[tuple[float, Letter]] = []
        last = -math.inf
        for down, along, letter in letters:
            # Less than a line, more than the rounding of a PDF.
            if down - last > 0.8 and row:
                found += _labels_of_row(row, gap)
                row = []
            row.append((along, letter))
            last = down
        found += _labels_of_row(row, gap)
    return found


def _labels_of_row(row: list[tuple[float, Letter]], most: float) -> list[Label]:
    letters = [letter for _, letter in sorted(row, key=lambda item: item[0])]
    groups = [[letters[0]]]
    for before, letter in pairwise(letters):
        gap = math.dist(before.end, letter.start)
        # A bullet is a label of its own. In a font of pictures it is another character in each
        # PDF, and the line beside it would then be compared only where both have that font.
        bullet = len(groups[-1]) == 1 and not before.text.isalnum()
        if gap > (min(most, LABEL_GAP) if bullet else most) * max(before.size, letter.size):
            groups.append([])
        groups[-1].append(letter)
    return [
        Label(
            unicodedata.normalize("NFKC", "".join(letter.text for letter in group)),
            group[0].start,
            group[-1].end,
            group[0].angle,
            group[0].size,
            tuple(letter.colour for letter in group),
        )
        for group in groups
    ]


def compare_labels(
    number: int,
    office: list[Label],
    helper: list[Label],
    page: Any,
    scale: tuple[float, float],
    flows: bool,
    result: Comparison,
) -> None:
    """Add the texts of a page that are on both, and not in the same place, direction or colour.

    A line that breaks elsewhere is another text and is not compared: `shared_text` has its words.

    Args:
        number: The page's number.
        office: The texts of Office's page.
        helper: Those of the helper's.
        page: Office's page.
        scale: How much wider and higher Office's page is.
        flows: Whether its text runs on from page to page, as in a Word document.
        result: Where the findings go.
    """
    by_text: dict[str, list[Label]] = {}
    for label in helper:
        by_text.setdefault(label.text, []).append(label)
    # The lines of running text that the helper's page breaks elsewhere, in the same column.
    broken = [
        label for label in office if len(label.text) >= LONG_TEXT and label.text not in by_text
    ]
    offsets = []
    for index, label in enumerate(office):
        # A single letter says too little of which one it is.
        for at, other in enumerate(by_text.get(label.text, ()) if len(label.text) > 1 else ()):
            start, end = (
                (theirs[0] * scale[0] - mine[0], theirs[1] * scale[1] - mine[1])
                for mine, theirs in ((label.start, other.start), (label.end, other.end))
            )
            middle = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2)
            offset = min(start, middle, end, key=lambda moved: math.hypot(*moved))
            offsets.append((math.hypot(*offset), index, at, offset))
    taken: set[tuple[str, int]] = set()
    done: set[int] = set()
    diagonal = math.hypot(page.rect.width, page.rect.height)
    # The nearest first: a number can be in a table many times.
    for _, index, at, (across, down) in sorted(offsets):
        label = office[index]
        if index in done or (label.text, at) in taken:
            continue
        done.add(index)
        taken.add((label.text, at))
        other = by_text[label.text][at]
        result.placed += 1
        name = f"{label.text[:24]!r} on {number}"
        pushed = flows or any(
            line.start[1] < label.start[1]
            and line.start[0] - TEXT_SHIFT * diagonal <= label.start[0] <= line.end[0]
            for line in broken
        )
        if (
            abs(across) > TEXT_SHIFT * diagonal or abs(down) > TEXT_FLOW * page.rect.height
            if pushed
            else math.hypot(across, down) > TEXT_SHIFT * diagonal
        ):
            result.moved.append(name)
        if abs((label.angle - other.angle + 180) % 360 - 180) > TEXT_TURN:
            result.turned.append(name)
        # A ligature is one letter in one PDF and two in the other.
        pairs = zip(label.colours, other.colours, strict=False)
        if any(_colours_apart(_channels(mine), _channels(theirs)) for mine, theirs in pairs):
            result.recoloured.append(name)


def compare_drawn_text(
    number: int,
    office: Any,
    texts: list[Label],
    helper: list[Label],
    scale: tuple[float, float],
    result: Comparison,
) -> None:
    """Add texts of the helper's that Office's PDF has as drawings of another shape.

    Office prints slanted text through a printer driver as one drawing for each text. A level label
    is wide and low, a slanted one as high as it is wide.
    """
    named = {label.text for label in texts}
    pictures = [
        box
        for box in (
            *(info["bbox"] for info in office.get_image_info()),
            *(
                tuple(drawing["rect"])
                for drawing in office.get_drawings()
                if drawing["type"] == "f" and len(drawing["items"]) >= OUTLINE_PARTS
            ),
        )
        if (box[2] - box[0]) * (box[3] - box[1]) < OBJECT_AREA * office.rect.get_area()
    ]
    near = TEXT_SHIFT * math.hypot(office.rect.width, office.rect.height)
    for label in helper:
        if label.text in named or len(label.text) < 2:
            continue
        turn = math.radians(label.angle)
        # The box of the text on the page: its length and its height, turned.
        length, high = (
            math.dist(label.start, label.end) or label.size * len(label.text) / 2,
            label.size * CAPITALS,
        )
        wide = length * abs(math.cos(turn)) + high * abs(math.sin(turn))
        tall = length * abs(math.sin(turn)) + high * abs(math.cos(turn))
        x = (label.start[0] + length * math.cos(turn) / 2) * scale[0]
        y = (label.start[1] - length * math.sin(turn) / 2) * scale[1]
        at = min(
            pictures,
            key=lambda box: math.dist(((box[0] + box[2]) / 2, (box[1] + box[3]) / 2), (x, y)),
            default=None,
        )
        if at is None or math.dist(((at[0] + at[2]) / 2, (at[1] + at[3]) / 2), (x, y)) > near:
            continue
        shape = (at[2] - at[0]) / max(1.0, at[3] - at[1])
        size = math.dist(at[:2], at[2:]) / math.hypot(wide, tall)
        if not 1 / PICTURE_SHAPE < size < PICTURE_SHAPE:
            continue  # Another thing, or a part of one.
        if not 1 / PICTURE_SHAPE < shape / (wide / tall) < PICTURE_SHAPE:
            result.turned.append(f"{label.text[:24]!r} on {number}")


def _channels(colour: int) -> tuple[int, int, int]:
    return colour >> 16 & 255, colour >> 8 & 255, colour & 255


def _colours_apart(mine: tuple[int, ...], theirs: tuple[int, ...]) -> bool:
    return max(abs(one - other) for one, other in zip(mine, theirs, strict=True)) > COLOUR_SHIFT


def lines_by_colour(page: Any) -> Counter[tuple[int, ...]]:
    """How long the lines of each colour are on a page, in points.

    Counted in steps of the page they go through, not along the lines: a program can draw one line
    twice, in dashes, or through ten thousand points of a series.
    """
    steps: dict[tuple[int, ...], set[tuple[int, int]]] = {}
    # A thin box in the colour of a larger one is a part of that area, and no line.
    areas = {
        drawing["fill"]
        for drawing in page.get_drawings()
        if drawing.get("fill") and min(drawing["rect"].width, drawing["rect"].height) > LINE_THIN
    }
    clips: list[tuple[int, Any]] = []
    for drawing in page.get_drawings(extended=True):
        # What is drawn outside its clip, as a series outside its plot is, cannot be seen.
        while clips and clips[-1][0] >= drawing["level"]:
            clips.pop()
        if drawing["type"] in {"clip", "group"}:
            if drawing["type"] == "clip":
                clips.append((drawing["level"], drawing["scissor"]))
            continue
        seen = page.rect
        for _, clip in clips:
            seen = seen & clip
        rect = drawing["rect"]
        parts: list[tuple[Any, Any]] = []
        if "s" in drawing["type"] and drawing.get("color") and drawing.get("stroke_opacity"):
            colour = drawing["color"]
            for item in drawing["items"]:
                if item[0] == "l":
                    parts.append((item[1], item[2]))
                elif item[0] == "c":
                    parts.append((item[1], item[4]))
                elif item[0] in {"re", "qu"}:
                    box = item[1].quad if item[0] == "re" else item[1]
                    corners = (box.ul, box.ur, box.lr, box.ll, box.ul)
                    parts += pairwise(corners)
        elif drawing.get("fill") and drawing["fill"] not in areas:
            if min(rect.width, rect.height) <= LINE_THIN:
                colour, parts = drawing["fill"], [(rect.tl, rect.br)]
        if not parts:
            continue
        there = steps.setdefault(tuple(round(part * 255) for part in colour), set())
        for start, end in parts:
            count = max(1, math.ceil(math.dist(start, end) / LINE_STEP))
            for at in range(count + 1):
                x = start[0] + (end[0] - start[0]) * at / count
                y = start[1] + (end[1] - start[1]) * at / count
                if seen.x0 - 1 <= x <= seen.x1 + 1 and seen.y0 - 1 <= y <= seen.y1 + 1:
                    there.add((int(x // LINE_STEP), int(y // LINE_STEP)))
    return Counter({colour: len(there) * LINE_STEP for colour, there in steps.items()})


def compare_lines(
    number: int, office: Any, helper: Any, scale: tuple[float, float], result: Comparison
) -> None:
    """Add the colours of Office's lines that the helper's page has not."""
    mine = lines_by_colour(helper)
    for colour, length in lines_by_colour(office).items():
        if length < LINES_LENGTH * office.rect.width or min(colour) > LINE_VISIBLE:
            continue
        there = sum(size for other, size in mine.items() if not _colours_apart(colour, other))
        if there * max(scale) < LINES_SAME * length:
            result.lines.append(f"#{bytes(colour).hex()} on {number}")


def text_of(lines: list[list[Letter]]) -> str:
    """The text of a page's lines."""
    return "\n".join("".join(letter.text for letter in line) for line in lines)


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


def pages_of(wanted: tuple[str, ...], helper: DocumentHelperResult) -> list[int]:
    """The pages of the helper's PDF that hold the sheets Office's holds."""
    pages: list[int] = []
    first = 0
    for sheet in helper.sheets:
        if sheet.name in wanted:
            pages += range(first, first + sheet.pages)
        first += sheet.pages
    assert {sheet.name for sheet in helper.sheets} >= set(wanted), "corpus.json names other sheets"
    return pages


def faces_with(characters: tuple[str, ...], installed: tuple[InstalledFace, ...]) -> list[str]:
    """The fonts of this computer that have one of the characters the helper found none for."""
    from fontTools.ttLib import TTFont, TTLibError

    wanted = {ord(character) for character in characters if len(character) == 1}
    found = []
    for face in installed if wanted else ():
        try:
            with TTFont(face.path, fontNumber=face.face, lazy=True) as font:
                has = wanted & set(font.getBestCmap() or ())
        except (TTLibError, OSError, AssertionError, KeyError):
            continue  # A font neither the helper can read.
        if has:
            found.append(f"{chr(min(has))} in {face.family}")
    return found


def compare(entry: Any, office_pdf: Path, helper: DocumentHelperResult) -> Comparison:
    """Compare the two PDFs of one source.

    Args:
        entry: The pair's entry in the manifest.
        office_pdf: Office's PDF.
        helper: What the helper made.
    """
    import pymupdf

    tokens = corpus_script().tokens
    flows = entry.office.application == "Word"
    with pymupdf.open(office_pdf) as office, pymupdf.open(helper.output) as mine:
        if entry.sheets:
            mine.select(pages_of(entry.sheets, helper))
        result = Comparison(
            office_pages=office.page_count,
            helper_pages=mine.page_count,
            replaced=[f"{font.wanted} by {font.used}" for font in helper.replaced_fonts],
            omitted=[
                f"{entry.kind} on {entry.unit} {', '.join(entry.places) or 'unknown'}"
                f" ({entry.reason.rstrip('.')})"
                for entry in helper.omitted
            ],
            unknown=[
                f"{found.characters} {found.script}"
                for found in missing_scripts(helper.missing_characters)
            ],
        )
        shapes = shapes_of(mine)
        result.apart = [
            script
            for script, count in shapes_of(office).items()
            if count >= SHAPES_JOINED and shapes.get(script, SHAPES_JOINED) <= SHAPES_APART
        ]
        # What no font here has is a question mark in the helper's PDF and named in its answer, as
        # CLIO promises. One it does not name stays itself here, and is then missing text.
        named = set(helper.missing_characters)
        office_lines = [
            [
                [replace(letter, text="?") if letter.text in named else letter for letter in line]
                for line in lines_of(page)
            ]
            for page in office
        ]
        helper_lines = [lines_of(page) for page in mine]
        wanted = [tokens(text_of(lines)) for lines in office_lines]
        drawn = [tokens(text_of(lines)) for lines in helper_lines]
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
            theirs, ours = office[number], mine[page]
            alike += compare_page(number + 1, theirs, ours, result)
            scale = (theirs.rect.width / ours.rect.width, theirs.rect.height / ours.rect.height)
            their_texts, our_texts = labels_of(office_lines[number]), labels_of(helper_lines[page])
            compare_labels(number + 1, their_texts, our_texts, theirs, scale, flows, result)
            apart = labels_of(helper_lines[page], LABEL_GAP)
            compare_drawn_text(number + 1, theirs, their_texts, apart, scale, result)
            compare_lines(number + 1, theirs, ours, scale, result)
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
def installed(tmp_path_factory: pytest.TempPathFactory) -> tuple[InstalledFace, ...]:
    """The fonts of this computer, which decide what a pair can look like here."""
    return installed_fonts(cache=tmp_path_factory.mktemp("fonts") / "installed.json")


def told_fonts(installed: tuple[InstalledFace, ...]) -> str:
    """The fonts here for the scripts the pack beside the helper lacks: why a run differs from another."""
    told = [f"fonts here: {len({face.family for face in installed})} families"]
    for script in ("han", "kana", "hangul", "devanagari"):
        names = sorted({face.family for face in installed if script in face.scripts})
        told.append(f"{script}: {_short(names, 4) if names else 'none'}")
    return "; ".join(told)


@pytest.fixture(scope="module")
def fonts(
    command: list[str], installed: tuple[InstalledFace, ...]
) -> Callable[[Path], tuple[HelperFont, ...]]:
    """The fonts for one file, chosen as CLIO chooses them."""
    try:
        pack = read_pack(pack_folder(Path(command[-1])))
    except DocumentHelperError as error:
        pytest.skip(f"{error} See tools/document-helper/ci.md.")
    return lambda source: fonts_for(source, installed, pack)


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
    fonts: Callable[[Path], tuple[HelperFont, ...]],
    installed: tuple[InstalledFace, ...],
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
        fonts=fonts(source),
    )
    try:
        run = subprocess.run(
            command,
            input=request.to_json(),
            capture_output=True,
            encoding="utf-8",
            timeout=CONVERSION_TIMEOUT_S,
        )
        answer = read_answer(run.stdout, run.returncode, run.stderr)
    except (DocumentHelperError, subprocess.TimeoutExpired) as error:
        reason = getattr(error, "reason", DocumentHelperReason.TIMED_OUT)
        comparison = Comparison(office_pages=entry.pages, refused=f"{reason}: {error}")
    else:
        comparison = compare(entry, office_pdf, answer)
        comparison.unfounded = faces_with(answer.missing_characters, installed)
    results[entry.id] = comparison
    findings = comparison.findings()
    if findings:
        told = list(findings)
        if comparison.replaced:
            told.append(f"replaced fonts: {', '.join(comparison.replaced)}")
        if comparison.unknown:
            told.append(f"no font here for: {', '.join(comparison.unknown)} characters")
        told.append(told_fonts(installed))
        pytest.fail(f"{entry.source.name}: " + "\n  ".join(told), pytrace=False)


def test_the_table_of_this_run(
    results: dict[str, Comparison],
    installed: tuple[InstalledFace, ...],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """Print a line for every pair that was compared."""
    if not results:
        pytest.skip("No pair was compared.")
    lines = [
        "",
        told_fonts(installed),
        f"{'file':30} {'pages':>9} {'on page':>8} {'in file':>8} {'in order':>8} {'layout':>7}"
        f" {'missing':>8} {'blank':>6} {'black':>6} {'apart':>6} {'texts':>6} {'moved':>6} {'turned':>7}"
        f" {'colour':>7} {'lines':>6}  verdict",
    ]
    names = {entry.id: entry.source.name for entry in CORPUS.pairs()}
    for name, result in results.items():
        pages = f"{result.office_pages}/{result.helper_pages or '-'}"
        lines.append(
            f"{names[name][:30]:30} {pages:>9} {result.on_page:8.1%} {result.in_file:8.1%}"
            f" {result.in_order:8.1%} {result.layout:7.2f} {len(result.missing):8} {len(result.blank):6}"
            f" {len(result.black):6} {len(result.apart):6} {result.placed:6} {len(result.moved):6}"
            f" {len(result.turned):7} {len(result.recoloured):7} {len(result.lines):6}  {result.verdict}"
        )
        lines += [f"{'':32}{finding}" for finding in result.findings()]
        if result.replaced:
            lines.append(f"{'':32}replaced: {', '.join(result.replaced)}")
        if result.unknown:
            lines.append(f"{'':32}no font here for: {', '.join(result.unknown)} characters")
    verdicts = Counter(result.verdict for result in results.values())
    lines.append(", ".join(f"{count} {verdict}" for verdict, count in verdicts.most_common()))
    with capsys.disabled():
        # A Windows console has no letters for the Japanese names of fonts.
        encoding = sys.stdout.encoding or "utf-8"
        print("\n".join(lines).encode(encoding, "backslashreplace").decode(encoding))
