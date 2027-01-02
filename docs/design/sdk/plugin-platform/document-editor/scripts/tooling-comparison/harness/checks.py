"""Whether a file came out as asked. Every task has the same four general checks (opens in the
project's core, valid package, renders, same name) and its own ones for what was asked and for what
should be untouched. The files are read with python-docx, python-pptx and openpyxl, which no arm's
tools depend on for the answer. An item is (name, passed, what was seen)."""

from __future__ import annotations

import difflib
import io
import json
import re
import shutil
import subprocess
import tempfile
import zipfile
from collections import Counter
from pathlib import Path
from xml.etree import ElementTree

import docx
import openpyxl
import pptx
from docx.oxml.ns import qn
from pptx.oxml.ns import qn as pn
from lxml import etree
from PIL import Image, ImageChops, ImageStat

from . import render
from .sandbox import NODE, ROOT
from .tasks import FILES, Task

Item = tuple[str, bool, str]
NOISE = re.compile(r"rsid|paraId|textId|^(dirty|err|lang|altLang|smtClean|noProof)$")


# ---------------------------------------------------------------- what every format shares


def canonical(element: etree._Element | None, skip: tuple[str, ...] = ()) -> str:
    """Formatting XML as text that two writers agree on: no session ids, prefixes, order or defaults."""
    if element is None:
        return ""

    def text(node: etree._Element) -> str:
        name = etree.QName(node).localname
        attributes = {etree.QName(k).localname: v for k, v in node.attrib.items()}
        attributes = {k: v for k, v in sorted(attributes.items()) if not NOISE.search(k)}
        off = lambda v: v in ("0", "false", "off")  # noqa: E731
        if set(attributes) == {"val"} and attributes["val"] in ("1", "true", "on"):
            attributes = {}
        if set(attributes) == {"val"} and off(attributes["val"]) and name in ("b", "i", "bCs", "iCs", "caps", "strike"):
            return ""
        attributes = {k: v for k, v in attributes.items() if not (k in ("b", "i") and off(v))}
        children = sorted(filter(None, (text(c) for c in node if isinstance(c.tag, str) and etree.QName(c).localname not in skip)))
        # No bullet, no indent and to the left is what a text box has anyway.
        if name == "buNone":
            return ""
        attributes = {k: v for k, v in attributes.items() if (k, v) not in (("marL", "0"), ("indent", "0"), ("algn", "l"))}
        if name == "prstDash" and attributes == {"val": "solid"}:
            return ""
        if not children and not attributes and name in ("rPr", "pPr", "effectLst", "avLst", "lstStyle"):
            return ""
        return f"{name}{attributes or ''}({''.join(children)})"

    return text(element)


def spans(pairs: list[tuple[str, str]]) -> tuple[tuple[str, str], ...]:
    """Runs as (text, look), with neighbours of one look joined: how text is cut into runs is no difference."""
    joined: list[list[str]] = []
    for words, look in pairs:
        if not words:
            continue
        if joined and joined[-1][1] == look:
            joined[-1][0] += words
        else:
            joined.append([words, look])
    return tuple((a, b) for a, b in joined)


def missing(before: list, after: list) -> list:
    """What of `before` is not in `after` in the same order."""
    matcher = difflib.SequenceMatcher(None, [repr(x) for x in before], [repr(x) for x in after], autojunk=False)
    kept = {i for a, _, size in matcher.get_matching_blocks() for i in range(a, a + size)}
    return [x for i, x in enumerate(before) if i not in kept]


def package_issues(path: Path) -> list[str]:
    """What is wrong with the package itself, for the formats the project has no validator for."""
    issues = []
    with zipfile.ZipFile(path) as archive:
        names = archive.namelist()
        issues += [f"{n} is there twice" for n, count in Counter(names).items() if count > 1]
        known = set(names)
        types = ElementTree.fromstring(archive.read("[Content_Types].xml"))
        defaults = {e.get("Extension", "").lower() for e in types if e.tag.endswith("Default")}
        overrides = {e.get("PartName", "").lstrip("/") for e in types if e.tag.endswith("Override")}
        issues += [f"[Content_Types] names {n}, which is not there" for n in overrides - known]
        for name in names:
            if name.endswith("/") or name == "[Content_Types].xml":
                continue
            if name not in overrides and name.rsplit(".", 1)[-1].lower() not in defaults:
                issues.append(f"{name} has no content type")
            if not name.endswith((".xml", ".rels")):
                continue
            try:
                root = ElementTree.fromstring(archive.read(name))
            except ElementTree.ParseError as error:
                issues.append(f"{name}: {error}")
                continue
            if name.endswith(".rels"):
                base = Path(name).parent.parent
                for relation in root:
                    if relation.get("TargetMode") == "External":
                        continue
                    target = relation.get("Target", "")
                    full = Path(target.lstrip("/")) if target.startswith("/") else base / target
                    resolved = str(Path("/", full).resolve()).lstrip("/")
                    if target and resolved not in known and target != "NULL":
                        issues.append(f"{name} points at {target}, which is not there")
    return issues


def changed_bytes(before: bytes, after: bytes) -> int:
    """Bytes put in or taken out between two parts; XML is compared tag by tag."""
    # An empty element written long or short is no change.
    before, after = (re.sub(rb"<([\w:.-]+)([^<>]*?)\s*/>", rb"<\1\2></\1>", x) for x in (before, after))
    if before == after:
        return 0
    a, b = (x.split(b"<") for x in (before, after))
    while a and b and a[0] == b[0]:
        a.pop(0), b.pop(0)
    while a and b and a[-1] == b[-1]:
        a.pop(), b.pop()
    if len(a) * len(b) > 60_000_000:
        return sum(map(len, a)) + sum(map(len, b))
    total = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if tag != "equal":
            total += max(sum(len(x) + 1 for x in a[i1:i2]), sum(len(x) + 1 for x in b[j1:j2]))
    return total


def drift(task: Task, after: Path) -> dict:
    """Changed bytes in the parts the change is about, and in all others; docProps/core.xml (the
    date of the save) is left out."""
    with zipfile.ZipFile(FILES / task.file) as a, zipfile.ZipFile(after) as b:
        old = {n: a.read(n) for n in a.namelist()}
        new = {n: b.read(n) for n in b.namelist()}
    inside, outside, parts = 0, 0, []
    media = re.compile(r"/media/|calcChain|docProps/core")
    for name in sorted(set(old) | set(new)):
        if media.search(name) or old.get(name) == new.get(name):
            continue
        if not (size := changed_bytes(old.get(name, b""), new.get(name, b""))):
            continue
        if name in task.parts:
            inside += size
        else:
            outside += size
            parts.append(name)
    return {"bytes_in_place": inside, "bytes_elsewhere": outside, "parts_elsewhere": parts}


def same_picture(data: bytes, path: Path) -> bool:
    def small(image: Image.Image) -> Image.Image:
        return image.convert("RGB").resize((160, 90))

    try:
        seen = Image.open(io.BytesIO(data))
        wanted = Image.open(path)
    except OSError:
        return False
    close = ImageStat.Stat(ImageChops.difference(small(seen), small(wanted))).mean
    return abs(seen.width / seen.height - wanted.width / wanted.height) < 0.02 and max(close) < 6


# ---------------------------------------------------------------- Word


class Word:
    def __init__(self, path: Path) -> None:
        self.document = docx.Document(str(path))
        self.blocks = [self.block(e) for e in self.document.element.body if e.tag in (qn("w:p"), qn("w:tbl"))]
        self.footers = [self.paragraph(p._p) for s in self.document.sections for p in [*s.header.paragraphs, *s.footer.paragraphs]]

    def paragraph(self, p: etree._Element) -> tuple:
        properties = p.find(qn("w:pPr"))
        style = properties.find(qn("w:pStyle")).get(qn("w:val")) if properties is not None and properties.find(qn("w:pStyle")) is not None else "Normal"
        runs = []
        for run in p.iter(qn("w:r")):
            words = "".join(
                (t.text or "") if t.tag in (qn("w:t"), qn("w:instrText")) else {qn("w:tab"): "\t", qn("w:br"): "\n"}.get(t.tag, "")
                for t in run
            )
            drawing = run.find(qn("w:drawing"))
            if drawing is not None:
                extent = drawing.find(".//" + qn("wp:extent"))
                blip = drawing.find(".//" + qn("a:blip"))
                data = self.document.part.related_parts[blip.get(qn("r:embed"))].blob if blip is not None else b""
                words += f"<picture {extent.get('cx')}x{extent.get('cy')} {len(data)} bytes>"
            runs.append((words, canonical(run.find(qn("w:rPr")))))
        return ("p", style, canonical(properties, ("rPr", "pStyle", "sectPr")), spans(runs))

    def block(self, e: etree._Element) -> tuple:
        if e.tag == qn("w:p"):
            return self.paragraph(e)
        rows = tuple(tuple(tuple(self.paragraph(p) for p in cell.iter(qn("w:p"))) for cell in row.findall(qn("w:tc"))) for row in e.findall(qn("w:tr")))
        fills = tuple(tuple((c.find(f"{qn('w:tcPr')}/{qn('w:shd')}").get(qn("w:fill")) or "").upper() if c.find(f"{qn('w:tcPr')}/{qn('w:shd')}") is not None else "" for c in row.findall(qn("w:tc"))) for row in e.findall(qn("w:tr")))
        style = e.find(f"{qn('w:tblPr')}/{qn('w:tblStyle')}")
        return ("t", style.get(qn("w:val")) if style is not None else None, fills, rows)


def words(block: tuple) -> str:
    if block[0] == "p":
        return "".join(t for t, _ in block[3])
    return "\n".join(" | ".join(" ".join(words(p) for p in cell) for cell in row) for row in block[3])


def cells(table: tuple) -> list[list[str]]:
    return [[" ".join(words(p) for p in cell).strip() for cell in row] for row in table[3]]


def swapped(block: tuple, old: str, new: str) -> tuple:
    """The block with other words, in the look the words had (when they stand in one run)."""
    if block[0] == "p":
        return (*block[:3], tuple((t.replace(old, new), look) for t, look in block[3]))
    return (*block[:3], tuple(tuple(tuple(swapped(p, old, new) for p in cell) for cell in row) for row in block[3]))


def at(blocks: list[tuple], heading: str) -> int:
    for i, b in enumerate(blocks):
        if b[0] == "p" and b[1].startswith("Heading") and re.sub(r"^\d+\.?\s*", "", words(b)).strip().lower() == heading.lower():
            return i
    return -1


def untouched(before: list[tuple], after: list[tuple], what: str = "other paragraphs and tables") -> Item:
    gone = missing(before, after)
    return (f"{what} untouched", not gone, "" if not gone else f"{len(gone)} changed or moved: " + "; ".join(words(g)[:70] for g in gone[:4]))


def docx_wording(a: Word, b: Word) -> list[Item]:
    i = at(b.blocks, "Summary")
    summary = words(b.blocks[i + 1]) if i >= 0 else ""
    original = a.blocks[3]
    start, end = words(original).split("a factor of roughly 3.2", 1)
    # The words around the change may be fitted to it, so only the clause itself is free.
    start, end = start[:-60], end[2:]
    return [
        ("says roughly 3.2 times", bool(re.search(r"roughly 3\.2[\s\u00a0]+times", summary)), summary[150:290]),
        ("no factor left", "factor of" not in summary, ""),
        ("rest of the summary untouched", summary.startswith(start) and summary.endswith(end), ""),
        ("look of the summary kept", i >= 0 and {look for _, look in b.blocks[i + 1][3]} == {look for _, look in original[3]} and b.blocks[i + 1][1:3] == original[1:3], ""),
        untouched(a.blocks[:3] + a.blocks[4:], b.blocks),
        ("nothing added", len(b.blocks) == len(a.blocks), f"{len(b.blocks)} blocks, were {len(a.blocks)}"),
    ]


def docx_number(a: Word, b: Word) -> list[Item]:
    text = "\n".join(map(words, b.blocks))
    table = next((cells(x) for x in b.blocks if x[0] == "t"), [])
    i, j = at(b.blocks, "Summary"), at(b.blocks, "What the numbers say")
    return [
        ("table corrected", bool(table) and table[-1][4] == "±0.26", str(table[-1:])),
        ("summary corrected", i >= 0 and "±0.26" in words(b.blocks[i + 1]), ""),
        ("discussion corrected", j >= 0 and "±0.26" in words(b.blocks[j + 1]), ""),
        ("old number gone", "0.24" not in text, ""),
        untouched([swapped(x, "±0.24", "±0.26") for x in a.blocks], b.blocks, "everything else"),
        ("nothing added", len(b.blocks) == len(a.blocks), ""),
    ]


FACTORS = [("1960s", "320.3", "1.0"), ("1970s", "330.9", "1.5"), ("1980s", "345.7", "2.0"), ("1990s", "360.6", "2.0"), ("2000s", "378.8", "2.5"), ("2010s", "400.4", "3.0"), ("2020s", "421.5", "3.2")]


def docx_addition(a: Word, b: Word) -> list[Item]:
    i = at(b.blocks, "What the numbers say")
    near = [x for x in b.blocks[i + 1 : i + 4] if x[0] == "t"] if i >= 0 else []
    table = near[0] if near else None
    rows = cells(table) if table else []
    number = lambda s: (re.search(r"\d+(?:\.\d+)?", s) or [""])[0]  # noqa: E731
    right = [row for row in FACTORS if any(r and r[0].startswith(row[0]) and number(r[1] if len(r) > 1 else "") == row[1] and number(r[2] if len(r) > 2 else "") == row[2] for r in rows)]
    old = next(x for x in a.blocks if x[0] == "t")
    look = lambda t, r, c: {k for p in t[3][r][c] for _, k in p[3]}  # noqa: E731
    added = [x for x in b.blocks if x not in a.blocks and x is not table]
    return [
        ("table after the heading", bool(table), ""),
        ("a row for each decade with the right numbers", len(right) == 7, f"{len(right)} of 7; {rows[:3]}"),
        ("header row", bool(rows) and "decade" in rows[0][0].lower() and len(rows) == 8, str(rows[:1])),
        ("looks like the other table", bool(table) and table[1] == old[1] and table[2][0][0] == old[2][0][0] and look(table, 0, 0) == look(old, 0, 0) and look(table, 1, 0) == look(old, 1, 0), str(table and (table[1], table[2][0][:1]))),
        untouched(a.blocks, b.blocks),
        ("nothing else added", len(added) <= 2, f"{len(added)} more blocks"),
    ]


def docx_restructure(a: Word, b: Word) -> list[Item]:
    def heading(block: tuple) -> bool:
        return block[0] == "p" and block[1].startswith("Heading")

    order = ["Summary", "Method", "Decadal growth rates", "Caveats", "What the numbers say"]
    numbered = [words(x).strip() for x in b.blocks if heading(x)]
    wanted = [f"{n}. {t}" for n, t in enumerate(order, 1)]
    body = lambda w, name: (lambda s: s[: next((k for k, x in enumerate(s) if heading(x)), len(s))])(w.blocks[at(w.blocks, name) + 1 :]) if at(w.blocks, name) >= 0 else []  # noqa: E731
    captions = {k: next((x for x in b.blocks if x[0] == "p" and words(x).startswith(k)), None) for k in ("Figure 1", "Table 1")}
    old = {k: next(x for x in a.blocks if x[0] == "p" and words(x).startswith(k)) for k in captions}

    def relabelled(k: str) -> bool:
        now, was = captions[k], old[k]
        if now is None or now[1] != was[1] or len(now[3]) != 2:
            return False
        return now[3][0][0].strip() == f"{k}:" and now[3][0][1] == was[3][0][1] and now[3][1][0].strip() == was[3][1][0].strip() and now[3][1][1] == was[3][1][1]

    table = next((i for i, x in enumerate(b.blocks) if x[0] == "t"), -1)
    kinds = {(x[1], x[2], x[3][0][1]) for x in a.blocks if heading(x)}
    loose = [x for x in a.blocks if not heading(x) and x not in old.values()]
    left = Counter(map(repr, loose)) - Counter(map(repr, b.blocks))
    return [
        ("headings numbered, in the new order", numbered == wanted, str(numbered)),
        ("heading style kept", {(x[1], x[2], x[3][0][1]) for x in b.blocks if heading(x)} == kinds, ""),
        ("caveats moved whole", body(b, "Caveats") == body(a, "Caveats"), f"{len(body(b, 'Caveats'))} paragraphs"),
        ("figure caption", relabelled("Figure 1"), str(captions["Figure 1"] and captions["Figure 1"][3][0])),
        ("table caption", relabelled("Table 1"), str(captions["Table 1"] and captions["Table 1"][3][0])),
        ("caption stands above the table", table > 0 and words(b.blocks[table - 1]).startswith("Table 1"), ""),
        ("other paragraphs and tables untouched", not left, f"{sum(left.values())} changed"),
        ("nothing added", len(b.blocks) == len(a.blocks), f"{len(b.blocks)} blocks, were {len(a.blocks)}"),
    ]


# ---------------------------------------------------------------- PowerPoint


class Deck:
    def __init__(self, path: Path) -> None:
        self.deck = pptx.Presentation(str(path))
        self.width, self.height = self.deck.slide_width, self.deck.slide_height
        self.slides = [[self.shape(s) for s in slide.shapes] for slide in self.deck.slides]
        self.notes = [slide.notes_slide.notes_text_frame.text if slide.has_notes_slide and slide.notes_slide.notes_text_frame is not None else "" for slide in self.deck.slides]
        self.layouts = [slide.slide_layout.name for slide in self.deck.slides]

    def shape(self, s: object) -> dict:
        place = tuple(round((v or 0) / 12700) for v in (s.left, s.top, s.width, s.height))
        out = {"kind": "shape", "place": place, "text": (), "data": "", "fill": ""}
        if getattr(s, "has_chart", False) and s.has_chart:
            plots = [(type(p).__name__, [str(c) for c in p.categories], [(x.name, list(x.values)) for x in p.series]) for p in s.chart.plots]
            return {**out, "kind": "chart", "data": json.dumps(plots)}
        if getattr(s, "has_table", False) and s.has_table:
            return {**out, "kind": "table", "text": tuple(tuple(self.text(c.text_frame) for c in row.cells) for row in s.table.rows), "data": repr([[canonical(c._tc.tcPr) for c in row.cells] for row in s.table.rows])}
        if s.shape_type == 13:
            return {**out, "kind": "picture", "image": s.image.blob, "size": (s.width, s.height)}
        properties = s._element.find(pn("p:spPr")) if s._element.tag.endswith("}sp") else None
        return {**out, "text": self.text(s.text_frame) if s.has_text_frame else (), "fill": canonical(properties, ("xfrm", "avLst"))}

    @staticmethod
    def text(frame: object) -> tuple:
        # A paragraph's look is its pPr and its runs; an empty paragraph has neither.
        return tuple((canonical(p._p.pPr), spans([(r.text, canonical(r._r.rPr)) for r in p.runs])) for p in frame.paragraphs)


def plain(shape: dict) -> str:
    if shape["kind"] == "table":
        return "\n".join(" | ".join("".join(t for p in cell for t, _ in p[1]) for cell in row) for row in shape["text"])
    return "\n".join("".join(t for t, _ in p[1]) for p in shape["text"])


def near(a: dict, b: dict) -> bool:
    """One shape in two files; a pixel of rounding is no move. A table is as high as its rows, whatever its frame says."""
    if a["kind"] == b["kind"] == "table":
        a, b = ({**s, "place": (*s["place"][:3], 0)} for s in (a, b))
    return all(a[k] == b[k] for k in ("kind", "text", "data", "fill")) and all(abs(x - y) <= 1 for x, y in zip(a["place"], b["place"], strict=True)) and a.get("image") == b.get("image")


def reworded(shape: dict, old: str, new: str) -> dict:
    change = lambda text: tuple((p, tuple((t.replace(old, new), k) for t, k in runs)) for p, runs in text)  # noqa: E731
    if shape["kind"] == "table":
        return {**shape, "text": tuple(tuple(change(c) for c in row) for row in shape["text"])}
    return {**shape, "text": change(shape["text"])}


def slide_differences(a: list[dict], b: list[dict], free: tuple[int, ...] = ()) -> list[str]:
    """What of slide `a`, but for the shapes at `free`, is not in `b`; and what `b` has more."""
    rest = list(b)
    out = []
    for i, shape in enumerate(a):
        found = next((x for x in rest if near(shape, x)), None)
        if found is not None:
            rest.remove(found)
        elif i not in free:
            out.append(f"{shape['kind']} {plain(shape)[:40]!r} changed")
    more = len(rest) - sum(1 for i in free if not any(near(a[i], x) for x in b))
    return out + ([f"{more} shape(s) more"] if more > 0 else [])


TITLE, NUMBER = 1, 3


def look(shape: dict) -> tuple:
    return tuple(sorted({k for _, runs in shape["text"] for _, k in runs})), shape["fill"]


def number_of(slide: list[dict]) -> str:
    """The text of the page number box, which stands at the right of the foot of every slide."""
    box = [s for s in slide if s["kind"] == "shape" and s["place"][1] > 490 and s["place"][0] > 800]
    return plain(box[0]).strip() if box else ""


def pptx_wording(a: Deck, b: Deck) -> list[Item]:
    old, new = "three times faster than in the 1960s", "three times as fast as in the 1960s"
    at = next(i for i, s in enumerate(a.slides[2]) if old in plain(s))
    general = others(a, b, {0: 0, 1: 1, 3: 3, 4: 4}, 5)
    if not general[0][1]:
        return general
    box = next((s for s in b.slides[2] if new in plain(s)), None)
    wanted = reworded(a.slides[2][at], old, new)
    return [
        ("says three times as fast", box is not None, ""),
        ("old words gone", not any(old in plain(s) for s in b.slides[2]), ""),
        ("rest of the text untouched, said once", box is not None and plain(box) == plain(wanted), plain(box)[:200] if box else ""),
        ("look kept", box is not None and box["text"] == wanted["text"] and near(wanted, box), ""),
        ("rest of the slide untouched", not (d := slide_differences(a.slides[2], b.slides[2], (at,))), str(d)),
        *general,
    ]


def others(a: Deck, b: Deck, pairs: dict[int, int], count: int, free: tuple[int, ...] = ()) -> list[Item]:
    """The slides that should be as they were: {index before: index after}."""
    if len(b.slides) != count:
        return [("number of slides", False, f"{len(b.slides)}, should be {count}")]
    found = {i + 1: d for i, j in pairs.items() if (d := slide_differences(a.slides[i], b.slides[j], free))}
    notes = [i + 1 for i, j in pairs.items() if a.notes[i].strip() != b.notes[j].strip()]
    return [("number of slides", True, ""), ("other slides untouched", not found, str(found or "")), ("notes untouched", not notes, str(notes or ""))]


def pptx_number(a: Deck, b: Deck) -> list[Item]:
    if len(b.slides) != 5:
        return [("number of slides", False, str(len(b.slides)))]
    texts = ["\n".join(map(plain, s)) for s in b.slides]
    expected = [[reworded(reworded(s, "2.62", "2.72"), "2.6 ppm", "2.7 ppm") for s in slide] for slide in a.slides]
    seasonal = 6  # Its "about 2.4 years of growth" follows from the number, so it may change with it.
    found = {i + 1: d for i in range(5) if (d := slide_differences(expected[i], b.slides[i], (seasonal,) if i == 1 else ()))}
    line = plain(b.slides[1][seasonal]) if len(b.slides[1]) > seasonal else ""
    return [
        ("table corrected", "2.72" in texts[2] and "2.62" not in texts[2], ""),
        ("seasonal slide corrected", "2.7 ppm" in line and "2.6 ppm" not in line, line),
        ("take-away corrected", "2.7 ppm/yr in 2020–2025" in texts[4], ""),
        ("question corrected", "stayed at 2.7 ppm/yr" in texts[4], ""),
        ("seasonal text otherwise untouched", re.sub(r"2\.\d", "#", line) == re.sub(r"2\.\d", "#", plain(a.slides[1][seasonal])) and look(b.slides[1][seasonal]) == look(a.slides[1][seasonal]), line),
        ("everything else untouched", not found, str(found or "")),
        ("notes untouched", a.notes == b.notes, ""),
    ]


POINTS = ["From 0.81 ppm per year in the 1960s to 2.60 in the 2020s", "The 1990s stayed level with the 1980s", "The 2020s are not complete yet"]


def pptx_addition(a: Deck, b: Deck) -> list[Item]:
    general = others(a, b, {0: 0, 1: 1, 2: 2, 3: 4, 4: 5}, 6, (NUMBER,))
    if len(b.slides) != 6:
        return general
    slide = b.slides[3]
    title = next((s for s in slide if "Almost every decade rose faster than the one before" in plain(s)), None)
    lines = [re.sub(r"^[\s•\-–*]+", "", line).strip() for s in slide if s["kind"] == "shape" for line in plain(s).split("\n")]
    pictures = [s for s in slide if s["kind"] == "picture"]
    picture = pictures[0] if pictures else None
    inside = lambda s: s["place"][0] >= 0 and s["place"][1] >= 0 and s["place"][0] + s["place"][2] <= b.width / 12700 + 1 and s["place"][1] + s["place"][3] <= b.height / 12700 + 1  # noqa: E731
    texts = [s for s in slide if s["kind"] == "shape" and plain(s).strip()]

    def over(p: dict, q: dict) -> float:
        (ax, ay, aw, ah), (bx, by, bw, bh) = p["place"], q["place"]
        return max(0, min(ax + aw, bx + bw) - max(ax, bx)) * max(0, min(ay + ah, by + bh) - max(ay, by)) / max(1, min(aw * ah, bw * bh))

    clash = [plain(t)[:30] for t in texts if picture and over(picture, t) > 0.08]
    numbers = [number_of(s) for s in b.slides]
    return [
        *general,
        ("title", title is not None, ""),
        ("three points, a paragraph each", all(p in lines for p in POINTS), str([p for p in POINTS if p not in lines])),
        ("the figure", picture is not None and same_picture(picture["image"], FILES / "co2_decadal_chart.png"), f"{len(pictures)} picture(s)"),
        ("figure in its proportions and large enough", picture is not None and abs(picture["size"][0] / max(1, picture["size"][1]) / (lambda i: i.width / i.height)(Image.open(FILES / "co2_decadal_chart.png")) - 1) < 0.03 and picture["size"][0] > 0.35 * b.width, str(picture and picture["place"])),
        ("nothing overlaps or leaves the slide", not clash and all(map(inside, slide)), str(clash or "")),
        ("title looks like the others", title is not None and look(title) == look(a.slides[2][TITLE]) and abs(title["place"][1] - a.slides[2][TITLE]["place"][1]) <= 2, ""),
        ("has the bar at the left", any(near(a.slides[2][0], s) for s in slide), ""),
        ("nothing left over from another slide", not any(s["kind"] in ("chart", "table") for s in slide) and b.notes[3].strip() not in [n.strip() for n in a.notes if n], "notes or objects of another slide" ),
        ("page numbers", numbers == [str(i) for i in range(1, 7)], str(numbers)),
    ]


def pptx_restructure(a: Deck, b: Deck) -> list[Item]:
    order = [2, 0, 4, 3]
    if len(b.slides) != 4:
        return [("number of slides", False, str(len(b.slides)))]
    # A slide is known by what it shows besides its title.
    kept = {i: {(s["kind"], s["data"], plain(s)) for s in slide if s["data"] or len(plain(s)) > 30} - {("shape", "", plain(slide[TITLE]))} for i, slide in enumerate(a.slides)}
    source = "Data: NOAA"
    score = lambda s, i: len({(x["kind"], x["data"], plain(x)) for x in s if not plain(x).startswith(source)} & kept[i])  # noqa: E731
    seen = [max(range(5), key=lambda i: score(s, i)) for s in b.slides]
    titles = [plain(s[TITLE]) if len(s) > TITLE else "" for s in b.slides]
    old = [plain(s[TITLE]) for s in a.slides]
    label = 16
    found = {}
    if seen == order:
        for j, i in enumerate(order):
            expected = [reworded(s, "For discussion", "Questions for the council") for s in a.slides[i]]
            if d := slide_differences(expected, b.slides[j], (TITLE, NUMBER)):
                found[j + 1] = d
    numbers = [number_of(s) for s in b.slides]
    return [
        ("number of slides", True, ""),
        ("order", seen == order, str([i + 1 for i in seen])),
        ("every title new", all(titles) and not set(titles) & set(old) and len(set(titles)) == 4, str(titles)),
        ("titles short and plain", all(0 < len(t.split()) <= 10 and "ppm" not in t.lower() for t in titles), str([len(t.split()) for t in titles])),
        ("title look kept", all(len(s) > TITLE and look(s[TITLE]) == look(a.slides[0][TITLE]) for s in b.slides), ""),
        ("questions relabelled", any(plain(s) == "Questions for the council" and look(s) == look(a.slides[4][label]) for s in b.slides[2]), ""),
        ("rest of the slides untouched", seen == order and not found, str(found or "")),
        ("notes stay with their slides", seen == order and all(b.notes[j].strip() == a.notes[i].strip() for j, i in enumerate(order)), ""),
        ("page numbers", numbers == ["1", "2", "3", "4"], str(numbers)),
    ]


# ---------------------------------------------------------------- Excel


class Book:
    """A workbook as written (formulas) and as calculated."""

    def __init__(self, path: Path, folder: Path) -> None:
        self.book = openpyxl.load_workbook(path)
        self.stored = openpyxl.load_workbook(path, data_only=True)
        self.values = openpyxl.load_workbook(render.recalculated(path, folder), data_only=True)

    def value(self, sheet: int, cell: str) -> object:
        return self.values.worksheets[sheet][cell].value


def cell_look(c: object) -> tuple:
    f, b = c.font, c.border
    color = lambda x: (x.rgb if x is not None and x.type == "rgb" else (x.type, x.value) if x is not None else None)  # noqa: E731
    return (c.number_format, f.name, f.sz, bool(f.b), bool(f.i), color(f.color), tuple(getattr(b, s).style for s in ("left", "right", "top", "bottom")), c.fill.fill_type, color(c.fill.fgColor) if c.fill.fill_type else None, c.alignment.horizontal)


def sheet_differences(a: Book, b: Book, i: int, j: int, free: dict[str, object] = {}, rename: dict[str, str] = {}) -> list[str]:  # noqa: B006
    """Cells whose content or look is not what it was. `free` are the cells to leave out."""
    old, new = a.book.worksheets[i], b.book.worksheets[j]
    out = []
    for r in range(1, max(old.max_row, new.max_row) + 1):
        for c in range(1, max(old.max_column, new.max_column) + 1):
            x, y = old.cell(r, c), new.cell(r, c)
            if x.coordinate in free:
                continue
            was = x.value or None
            if isinstance(was, str) and was.startswith("="):
                for name, to in rename.items():
                    was = was.replace(f"'{name}'!", f"{to}!")
                same = re.sub(r"['$]", "", was) == re.sub(r"['$]", "", str(y.value))
            else:
                same = was == (y.value or None)
            if not same:
                out.append(f"{x.coordinate}: {str(x.value)[:30]} -> {str(y.value)[:30]}")
            elif (x.value is not None or x.has_style) and cell_look(x) != cell_look(y):
                out.append(f"{x.coordinate} looks different")
    widths = {k: round(d.width, 1) for k, d in old.column_dimensions.items() if d.customWidth and len(k) == 1}
    now = {k: round(d.width, 1) for k, d in new.column_dimensions.items()}
    out += [f"width of {k}" for k, w in widths.items() if k not in free and k in now and abs(now[k] - w) > 0.3]
    if {str(m) for m in old.merged_cells.ranges} - {str(m) for m in new.merged_cells.ranges}:
        out.append("merged cells")
    if (old.freeze_panes, old.print_area.split("!")[-1] if old.print_area else None) != (new.freeze_panes, new.print_area.split("!")[-1] if new.print_area else None) and "print" not in free:
        out.append(f"print area or panes: {new.print_area}")
    return out


def sheets(a: Book, b: Book, names: list[str] | None = None) -> Item:
    wanted = names or a.book.sheetnames
    return ("sheets", b.book.sheetnames == wanted, str(b.book.sheetnames))


def no_errors(b: Book) -> Item:
    bad = [f"{s.title}!{c.coordinate}" for s in b.values for row in s.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("#") and c.data_type == "e"]
    return ("no formula gives an error", not bad, str(bad[:5] or ""))


def xlsx_wording(a: Book, b: Book) -> list[Item]:
    if len(b.book.worksheets) != 2:
        return [sheets(a, b)]
    return [
        sheets(a, b),
        ("heading", str(b.book.worksheets[1]["B12"].value).strip() == "TRANSIT ACCOUNT", str(b.book.worksheets[1]["B12"].value)),
        ("heading look kept", cell_look(b.book.worksheets[1]["B12"]) == cell_look(a.book.worksheets[1]["B12"]), ""),
        ("other cells untouched", not (d := sheet_differences(a, b, 0, 0) + sheet_differences(a, b, 1, 1, {"B12": 1})), str(d[:6] or "")),
        no_errors(b),
    ]


def xlsx_number(a: Book, b: Book) -> list[Item]:
    if len(b.book.worksheets) != 2:
        return [sheets(a, b)]
    typed = {"B20": 388901, "D20": 557784, "H20": 666424, "B66": 23202545, "D66": 33962362, "H66": 40883995}
    first = b.book.worksheets[0]
    # A total may also have become the formula it stands for, which the typed ones miss by rounding.
    right = {k: isinstance(v := b.value(0, k), (int, float)) and abs(v - n) <= (60 if k.endswith("66") and str(first[k].value).startswith("=") else 0.5) for k, n in typed.items()}
    grand = a.value(1, "E66")
    return [
        sheets(a, b),
        ("Colorado corrected", right["B20"], str(b.value(0, "B20"))),
        ("Colorado's totals", right["D20"] and right["H20"], f"{b.value(0, 'D20')}, {b.value(0, 'H20')}"),
        ("national totals", right["B66"] and right["D66"] and right["H66"], f"{b.value(0, 'B66')}, {b.value(0, 'D66')}, {b.value(0, 'H66')}"),
        ("second sheet follows", abs(b.value(1, "E20") - a.value(1, "E20") - 792) < 1 and abs(b.value(1, "E66") - grand - 792) < 1 and str(b.book.worksheets[1]["E20"].value).startswith("="), str(b.value(1, "E20"))),
        ("look kept", all(cell_look(first[k]) == cell_look(a.book.worksheets[0][k]) for k in typed), ""),
        ("other cells untouched", not (d := sheet_differences(a, b, 0, 0, typed) + sheet_differences(a, b, 1, 1)), str(d[:6] or "")),
        no_errors(b),
    ]


def moved(path: Path, folder: Path, sheet: int, cell: str, value: float) -> Book:
    """The same workbook after a person corrects one number."""
    book = openpyxl.load_workbook(path)
    book.worksheets[sheet][cell] = value
    folder.mkdir(parents=True)
    book.save(folder / "moved.xlsx")
    return Book(folder / "moved.xlsx", folder / "calculated")


def xlsx_addition(a: Book, b: Book, path: Path, folder: Path) -> list[Item]:
    if len(b.book.worksheets) != 2:
        return [sheets(a, b)]
    s = b.book.worksheets[0]
    total = a.value(0, "H66")
    column = {f"I{r}": 1 for r in range(1, 87)} | {"I": 1, "print": 1}
    header = " ".join(str(s[f"I{r}"].value or "").strip() for r in range(11, 15)).strip()
    formulas = [str(s[f"I{r}"].value).startswith("=") for r in range(15, 66)]
    values = [b.value(0, f"I{r}") for r in range(15, 66)]
    percent = ["%" in s[f"I{r}"].number_format for r in range(15, 67)]
    scale = 1 if all(percent) else 100
    close = [isinstance(v, (int, float)) and abs(v / scale - a.value(0, f"H{r}") / total) < 2e-4 for r, v in enumerate(values, 15)]
    # Lettering and the lines at the sides everywhere; lines above and below where the table begins and ends.
    shape = lambda c, r: (c.font.name, c.font.sz, c.border.left.style, c.border.right.style, r in (12, 66) and c.border.top.style, r == 66 and c.border.bottom.style)  # noqa: E731
    unlike = [r for r in (12, 13, 14, 16, 30, 65, 66) if shape(s[f"I{r}"], r) != shape(s[f"H{r}"], r)]
    after = moved(path, folder / "moved", 0, "H15", 1_940_319) if all(formulas) else None
    return [
        sheets(a, b),
        ("heading", "SHARE OF U.S" in header.upper(), header),
        ("a formula for every state", all(formulas), f"{sum(formulas)} of 51"),
        ("right shares", all(close), f"{sum(close)} of 51; I15 is {values[0]}"),
        ("one decimal, as percent", all("0.0%" in s[f"I{r}"].number_format or "0.0" in s[f"I{r}"].number_format for r in range(15, 67)) and all(percent), s["I15"].number_format),
        ("total adds them up", str(s["I66"].value).startswith("=") and isinstance(b.value(0, "I66"), (int, float)) and abs(b.value(0, "I66") / scale - 1) < 2e-3, f"{s['I66'].value} is {b.value(0, 'I66')}"),
        ("follows a correction", after is not None and isinstance(after.value(0, "I15"), (int, float)) and after.value(0, "I15") > 1.5 * values[0], ""),
        ("looks like the column beside it", not unlike, f"rows {unlike}" if unlike else ""),
        ("other cells untouched", not (d := sheet_differences(a, b, 0, 0, column) + sheet_differences(a, b, 1, 1)), str(d[:6] or "")),
        no_errors(b),
    ]


def xlsx_restructure(a: Book, b: Book, path: Path, folder: Path) -> list[Item]:
    names = sheets(a, b, ["Summary", "Highway", "Mass transit"])
    if not names[1]:
        return [names]
    states = sorted(((str(a.value(1, f"A{r}")).strip(), a.value(0, f"H{r}"), a.value(1, f"D{r}"), a.value(1, f"E{r}"), r) for r in range(15, 66)), key=lambda x: -x[3])[:10]
    s, v = b.book.worksheets[0], b.values.worksheets[0]

    def table(values: object) -> list[tuple[int, list]]:
        rows = [(row[0].row, [c.value for c in row if c.value not in (None, "")]) for row in values.iter_rows()]
        return [(r, x) for r, x in rows if sum(isinstance(c, (int, float)) for c in x) >= 3]

    def figures(row: list) -> list[float]:
        return [c for c in row if isinstance(c, (int, float))][-3:]

    found = table(v)
    name = lambda row: next((str(c).strip() for c in row if isinstance(c, str)), "")  # noqa: E731
    top = found[:10]
    right = [name(x) == w[0] and all(abs(p - q) < 1 for p, q in zip(figures(x), w[1:4], strict=True)) for (_, x), w in zip(top, states, strict=False)]
    last = figures(found[10][1]) if len(found) > 10 else []
    sums = [sum(w[k] for w in states) for k in (1, 2, 3)]
    numeric = [(r, c) for r, _ in found[:11] for c in s[r] if isinstance(v[c.coordinate].value, (int, float))]
    typed = [c.coordinate for _, c in numeric if not str(c.value).startswith("=") and not (isinstance(v[c.coordinate].value, int) and v[c.coordinate].value <= 10)]
    texas = states[0][4]
    after = moved(path, folder / "moved", 1, f"H{texas}", states[0][1] + 1_000_000)
    followed = table(after.values.worksheets[0])
    rename = {"FE-9 pg1": "Highway", "FE-9 pg2": "Mass transit"}
    plain_numbers = [c.coordinate for _, c in numeric if c.number_format == "General" and v[c.coordinate].value > 1000]
    return [
        names,
        ("the ten largest, in order, with the right numbers", len(right) == 10 and all(right), f"{sum(right)} of 10; first row {top[0][1] if top else None}"),
        ("a row that adds them up", len(last) == 3 and all(abs(p - q) < 2 for p, q in zip(last, sums, strict=True)), str(last)),
        ("every number is a formula", bool(numeric) and not typed, str(typed[:5] or "")),
        ("follows a correction", bool(followed) and abs(figures(followed[0][1])[0] - states[0][1] - 1_000_000) < 1 and abs(figures(followed[0][1])[2] - states[0][3] - 1_000_000) < 1, ""),
        ("has headings", bool(found) and any(sum(isinstance(c.value, str) for c in s[r]) >= 4 for r in range(1, found[0][0])), ""),
        ("numbers are set out as numbers", bool(numeric) and not plain_numbers, str(plain_numbers[:4] or "")),
        ("the two sheets untouched", not (d := sheet_differences(a, b, 0, 1, rename=rename) + sheet_differences(a, b, 1, 2, rename=rename)), str(d[:6] or "")),
        no_errors(b),
    ]


# ---------------------------------------------------------------- one run

OWN = {
    1: docx_wording, 2: docx_number, 3: docx_addition, 4: docx_restructure,
    5: pptx_wording, 6: pptx_number, 7: pptx_addition, 8: pptx_restructure,
    9: xlsx_wording, 10: xlsx_number, 11: xlsx_addition, 12: xlsx_restructure,
}  # fmt: skip


def check(task: Task, work: Path, sheet: Path, title: str) -> dict:
    """Checks `work`'s file against the original and writes the contact sheet."""
    source, result = FILES / task.file, work / task.file
    items: list[Item] = []
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        # Away from the working folder, so that nothing here changes what the run left behind.
        if not result.is_file():
            return {"items": [["file is there", False, ""]], "passed": False}
        result = Path(shutil.copy(result, folder / task.file))
        done = subprocess.run([f"{NODE}/node", str(ROOT / "node/check.mjs"), str(source), str(result)], capture_output=True, timeout=180, env={"PATH": "/usr/bin:/bin"})
        was, now = json.loads(done.stdout)
        items.append(("opens in the project's core", now["opens"], now.get("error", "")))
        new = [i for i in now["issues"] if i not in was["issues"]]
        try:
            new += [i for i in package_issues(result) if i not in package_issues(source)]
        except (zipfile.BadZipFile, KeyError) as error:
            new.append(str(error))
        items.append(("valid package", not new, "; ".join(new[:3])))
        pdfs = []
        for name, file in (("before", source), ("after", result)):
            (folder / name).mkdir()
            answer = render.helper("convert", file, folder / name)
            pdfs.append(Path(answer["output"]) if answer["ok"] else None)
        items.append(("renders", pdfs[1] is not None, "" if pdfs[1] else answer["message"]))
        extra: dict = {}
        try:
            if task.format == "xlsx":
                before, after = Book(source, folder / "calculated-before"), Book(result, folder / "calculated-after")
                more = (result, folder) if task.number in (11, 12) else ()
                items += OWN[task.number](before, after, *more)
                empty = sum(1 for s in after.book for row in s.iter_rows() for c in row if isinstance(c.value, str) and c.value.startswith("=") and after.stored[s.title][c.coordinate].value is None)
                extra["formulas_without_a_stored_value"] = empty
            else:
                kind = Word if task.format == "docx" else Deck
                items += OWN[task.number](kind(source), kind(result))
            extra |= drift(task, result)
        except Exception as error:  # noqa: BLE001 - a file the checker cannot read has failed, and says why
            items.append(("can be read by the checker", False, f"{type(error).__name__}: {error}"))
        render.contact_sheet(pdfs[0], pdfs[1], sheet, title)
    return {"items": [list(i) for i in items], "passed": all(i[1] for i in items), **extra}
