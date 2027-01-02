"""The scripted model: for every arm and task the calls a good answer would make, and for arm C a
plausible mistake per task. It exercises the plumbing and the checkers; it says nothing about how
well a model does in an arm.

A script is a generator: it yields the calls of one turn and receives their answers as text."""

from __future__ import annotations

import base64
import json
from collections.abc import Callable, Generator

from .tasks import FILES, Task

Calls = list[tuple[str, dict]]
Script = Generator[Calls, list[str], None]

DOC, DECK, BOOK = "report.docx", "talk.pptx", "road-finance.xlsx"
FIGURE = "co2_decadal_chart.png"
TITLE7 = "Almost every decade rose faster than the one before"
POINTS = [
    "From 0.81 ppm per year in the 1960s to 2.60 in the 2020s",
    "The 1990s stayed level with the 1980s",
    "The 2020s are not complete yet",
]
FACTORS = [["Decade", "Mean CO₂ (ppm)", "Growth rate (times the 1960s)"], ["1960s", "320.3", "1.0"], ["1970s", "330.9", "1.5"], ["1980s", "345.7", "2.0"], ["1990s", "360.6", "2.0"], ["2000s", "378.8", "2.5"], ["2010s", "400.4", "3.0"], ["2020s*", "421.5", "3.2"]]
TITLES8 = ["Carbon dioxide now rises three times faster than before", "The level has climbed without a pause since 1958", "What to remember, and what to discuss", "What these measurements cannot tell us"]
LABELS = [("p2", "1. Summary"), ("p4", "2. Method"), ("p8", "3. Decadal growth rates"), ("p13", "4. Caveats"), ("p11", "5. What the numbers say")]

# ---------------------------------------------------------------- arm A


def find_run(text: str) -> tuple[str, int]:
    match = json.loads(text)["matches"][0]
    return match["paragraphId"], match["from"]["runIndex"]


def run_text(inspected: dict, paragraph: str, run: int) -> str:
    found: list[str] = []

    def walk(node: object) -> None:
        if isinstance(node, dict):
            if node.get("id") == paragraph and "runs" in node:
                found.append(node["runs"][run]["text"])
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    walk(inspected)
    return found[0]


def a1(path: dict) -> Script:
    (found,) = yield [("docx_find_text", {**path, "text": "a factor of roughly 3.2"})]
    paragraph, run = find_run(found)
    (seen,) = yield [("docx_inspect", path)]
    text = run_text(json.loads(seen), paragraph, run).replace("a factor of roughly 3.2", "roughly 3.2 times as fast")
    yield [("docx_set_run_text", {**path, "paragraphId": paragraph, "runIndex": run, "text": text})]
    yield [("look", {})]


def a2(path: dict) -> Script:
    (found, seen) = yield [("docx_find_text", {**path, "text": "±0.24"}), ("docx_inspect", path)]
    calls = []
    for match in json.loads(found)["matches"]:
        where = (match["paragraphId"], match["from"]["runIndex"])
        calls.append(("docx_set_run_text", {**path, "paragraphId": where[0], "runIndex": where[1], "text": run_text(json.loads(seen), *where).replace("±0.24", "±0.26")}))
    yield calls


def a3(path: dict) -> Script:
    """There is no tool that puts a table into a document: lines with tabs are the nearest thing."""
    yield [("docx_inspect", path)]
    for row in reversed(FACTORS):
        yield [("docx_insert_paragraph", {**path, "paragraphId": "p11", "position": "after", "text": "\t".join(row)})]


def a4(path: dict) -> Script:
    (seen,) = yield [("docx_inspect", path)]
    inspected = json.loads(seen)
    body = run_text(inspected, "p12", 0)
    caption = run_text(inspected, "p10", 1)
    set_text = lambda p, r, t: ("docx_set_run_text", {**path, "paragraphId": p, "runIndex": r, "text": t})  # noqa: E731
    yield [set_text(p, 0, t) for p, t in LABELS[:4]] + [set_text("p7", 0, "Figure 1: ")]
    # Nothing moves a paragraph: it is written again elsewhere and deleted here, from the end up.
    yield [("docx_insert_paragraph", {**path, "paragraphId": "p18", "position": "after", "text": LABELS[4][1], "style": "heading 1"})]
    yield [("docx_insert_paragraph", {**path, "paragraphId": "p19", "position": "after", "text": body, "style": "Normal"})]
    yield [("docx_delete_paragraphs", {**path, "paragraphId": "p10", "lastParagraphId": "p12"})]
    yield [("docx_insert_paragraph", {**path, "paragraphId": "p8", "position": "after", "text": f"Table 1: {caption}", "style": "caption"})]
    yield [("docx_split_run", {**path, "paragraphId": "p9", "runIndex": 0, "offset": 9})]
    yield [("docx_set_run_format", {**path, "paragraphId": "p9", "runIndex": 0, "set": {"bold": True}})]


def elements(text: str) -> list[dict]:
    return json.loads(text)["elements"]


def holding(text: str, words: str) -> str:
    return next(e["id"] for e in elements(text) if words in (e.get("text") or ""))


def number_box(text: str) -> str:
    return next(e["id"] for e in elements(text) if e.get("x", 0) > 1000 and e.get("y", 0) > 600)


OLD5, NEW5 = "About three times faster than in the 1960s", "About three times as fast as in the 1960s"


def a5(path: dict) -> Script:
    (slide,) = yield [("get_slide", {**path, "slideIndex": 2})]
    box = next(e for e in elements(slide) if OLD5 in (e.get("text") or ""))
    # `text` puts the new text behind the old one in this deck, and replace_text does too: give the run.
    segment = {"text": box["text"].replace(OLD5, NEW5), "style": box["textStyle"]}
    yield [("update_element", {**path, "slideIndex": 2, "elementId": box["id"], "textSegments": [segment]})]
    yield [("look", {"first": 3})]


def a6(path: dict) -> Script:
    (slide, _) = yield [("get_slide", {**path, "slideIndex": 2}), ("find_text", {**path, "query": "2.6 ppm"})]
    table = next(e["id"] for e in elements(slide) if e["type"] == "table")
    yield [("update_table_cells", {**path, "slideIndex": 2, "elementId": table, "cells": [{"row": 7, "col": 1, "text": "2.72"}]})]
    # replace_text would be one call, but it changes the speaker notes too, and does not say so.
    (second, fifth) = yield [("get_slide", {**path, "slideIndex": 1}), ("get_slide", {**path, "slideIndex": 4})]
    yield [
        ("update_element", {**path, "slideIndex": index, "elementId": e["id"], "text": e["text"].replace("2.6 ppm", "2.7 ppm")})
        for index, slide in ((1, second), (4, fifth))
        for e in elements(slide)
        if "2.6 ppm" in (e.get("text") or "")
    ]


def a7(path: dict) -> Script:
    yield [("duplicate_slide", {**path, "slideIndex": 2, "targetIndex": 3})]
    (slide,) = yield [("get_slide", {**path, "slideIndex": 3})]
    drop = [e["id"] for e in elements(slide) if e["type"] in ("chart", "table") or "Average yearly" in (e.get("text") or "")]
    points = holding(slide, "Record")
    yield [("delete_elements", {**path, "slideIndex": 3, "elementIds": drop})]
    (slide,) = yield [("get_slide", {**path, "slideIndex": 3})]
    points = holding(slide, "Record")
    # A model has no way to read the file into this argument; the script does it for the plumbing.
    data = "data:image/png;base64," + base64.b64encode((FILES / FIGURE).read_bytes()).decode()
    yield [
        ("update_element", {**path, "slideIndex": 3, "elementId": holding(slide, "tripled"), "text": TITLE7}),
        ("update_element", {**path, "slideIndex": 3, "elementId": points, "text": "\n".join(POINTS), "x": 676, "y": 140, "width": 252, "height": 260}),
        ("update_element", {**path, "slideIndex": 3, "elementId": number_box(slide), "text": "4"}),
        ("update_slide_properties", {**path, "slideIndex": 3, "notes": ""}),
        ("add_element", {**path, "slideIndex": 3, "type": "image", "x": 36, "y": 150, "width": 620, "height": 265.7, "imageData": data, "altText": "Decadal growth rates"}),
    ]
    for index in (4, 5):
        (slide,) = yield [("get_slide", {**path, "slideIndex": index})]
        yield [("update_element", {**path, "slideIndex": index, "elementId": number_box(slide), "text": str(index + 1)})]
    yield [("look", {"first": 4})]


def a8(path: dict) -> Script:
    yield [("delete_slides", {**path, "slideIndexes": [1]})]
    yield [("reorder_slides", {**path, "newOrder": [1, 0, 3, 2]})]
    for index, title in enumerate(TITLES8):
        (slide,) = yield [("get_slide", {**path, "slideIndex": index})]
        heading = elements(slide)[1]["id"]
        yield [
            ("update_element", {**path, "slideIndex": index, "elementId": heading, "text": title}),
            ("update_element", {**path, "slideIndex": index, "elementId": number_box(slide), "text": str(index + 1)}),
        ]
    yield [("replace_text", {**path, "query": "For discussion", "replacement": "Questions for the council", "caseSensitive": True, "slideIndexes": [2]})]


def a9(path: dict) -> Script:
    yield [("xlsx_find", {**path, "text": "MASS TRANSIT ACCOUNT"})]
    yield [("xlsx_set_cells", {**path, "sheetIndex": 1, "cells": [{"address": "B12", "input": "TRANSIT ACCOUNT"}]})]


CORRECT = {"B20": 388901, "D20": 557784, "H20": 666424, "B66": 23202545, "D66": 33962362, "H66": 40883995}


def a10(path: dict) -> Script:
    yield [("xlsx_read_range", {**path, "sheetIndex": 0, "range": "A14:H66"})]
    yield [("xlsx_set_cells", {**path, "sheetIndex": 0, "cells": [{"address": k, "input": str(v)} for k, v in CORRECT.items()]})]


THIN = {"style": "thin"}


def proposed(path: dict, edits: list[dict]) -> Script:
    (proposal,) = yield [("xlsx_propose_edits", {**path, "edits": edits})]
    yield [("xlsx_apply_proposal", {**path, "proposal": json.loads(proposal)["proposal"]})]


def a11(path: dict) -> Script:
    yield [("xlsx_read_range", {**path, "sheetIndex": 0, "range": "G11:H66"})]
    cells = [{"address": "I13", "input": "SHARE"}, {"address": "I14", "input": "OF U.S."}]
    cells += [{"address": f"I{r}", "input": f"=H{r}/H$66"} for r in range(15, 66)] + [{"address": "I66", "input": "=SUM(I15:I65)"}]
    font = {"name": "Arial", "size": 8, "bold": True}
    # No tool says what borders a cell has, so the script's knowledge of them is the script's.
    yield from proposed(path, [
        {"op": "setCells", "sheet": 0, "cells": cells},
        {"op": "format", "sheet": 0, "range": "I12:I66", "style": {"font": font, "border": {"left": THIN, "right": THIN}}},
        {"op": "format", "sheet": 0, "range": "I12", "style": {"border": {"top": THIN}}},
        {"op": "format", "sheet": 0, "range": "I15:I66", "style": {"numFmt": "0.0%"}},
        {"op": "format", "sheet": 0, "range": "I15:I15", "style": {"border": {"top": THIN}}},
        *[{"op": "format", "sheet": 0, "range": f"I{r}", "style": {"border": {"top": THIN}}} for r in (21, 27, 33, 39, 45, 51, 57, 63, 66)],
        {"op": "format", "sheet": 0, "range": "I66", "style": {"border": {"bottom": THIN}}},
    ])


def summary_rows(top: list[int]) -> list[list[str]]:
    rows = [["Receipts of the Federal Highway Trust Fund, fiscal year 2022 (thousands of dollars)", "", "", ""], ["", "", "", ""], ["State", "Highway account", "Mass transit account", "Grand total"]]
    rows += [[f"='Mass transit'!A{r}", f"=Highway!H{r}", f"='Mass transit'!D{r}", f"='Mass transit'!E{r}"] for r in top]
    return rows + [["Total of the ten", "=SUM(B4:B13)", "=SUM(C4:C13)", "=SUM(D4:D13)"]]


def largest(text: str) -> list[int]:
    """Rows of the ten largest grand totals in what xlsx_read_range gave."""
    cells = {c["address"]: c["value"] for c in json.loads(text)["cells"]}
    return sorted(range(15, 66), key=lambda r: -cells[f"E{r}"])[:10]


def a12(path: dict) -> Script:
    (read,) = yield [("xlsx_read_range", {**path, "sheetIndex": 1, "range": "A15:E65"})]
    cells = [{"address": f"{'ABCD'[c]}{r}", "input": v} for r, row in enumerate(summary_rows(largest(read)), 1) for c, v in enumerate(row) if v]
    yield from proposed(path, [
        {"op": "renameSheet", "sheet": 0, "name": "Highway"},
        {"op": "renameSheet", "sheet": 1, "name": "Mass transit"},
        {"op": "addSheet", "name": "Summary", "at": 0},
        {"op": "setCells", "sheet": 0, "cells": cells},
        {"op": "format", "sheet": 0, "range": "A1:D14", "style": {"font": {"name": "Arial", "size": 10}}},
        {"op": "format", "sheet": 0, "range": "A3:D3", "style": {"font": {"bold": True}, "border": {"bottom": THIN}}},
        {"op": "format", "sheet": 0, "range": "A14:D14", "style": {"font": {"bold": True}, "border": {"top": THIN}}},
        {"op": "format", "sheet": 0, "range": "B4:D14", "style": {"numFmt": "#,##0"}},
    ])
    yield [("look", {})]


# ---------------------------------------------------------------- arm B


def python(code: str) -> Script:
    """A look at the file, the script, a look at the result."""
    yield [("run", {"command": "ls -la"})]
    yield [("run", {"command": f"python3 - <<'PY'\n{code}\nPY"})]
    yield [("look", {})]


WORD = "import docx, copy\nfrom docx.oxml.ns import qn\nd = docx.Document('report.docx')\nP = d.paragraphs\nat = lambda t: next(p for p in P if p.text == t)\n"
WORD_SAVE = "\nd.save('report.docx')\nprint('saved')"
B_WORD = {
    1: "for p in P:\n    for r in p.runs:\n        if 'a factor of roughly' in r.text: r.text = r.text.replace('a factor of roughly 3.2', 'roughly 3.2 times as fast')",
    2: "for e in d.element.body.iter(qn('w:t')):\n    if e.text and '±0.24' in e.text: e.text = e.text.replace('±0.24', '±0.26')",
    3: f"""rows = {FACTORS!r}
old = d.tables[0]._tbl
new = copy.deepcopy(old)
for tr in new.findall(qn('w:tr')):
    for tc in tr.findall(qn('w:tc'))[3:]: tr.remove(tc)
grid = new.find(qn('w:tblGrid'))
for g in grid.findall(qn('w:gridCol'))[3:]: grid.remove(g)
at('What the numbers say')._p.addnext(new)
from docx.table import Table
for row, texts in zip(Table(new, d).rows, rows):
    for cell, text in zip(row.cells, texts):
        runs = [r for r in cell.paragraphs[0].runs if r.text]
        runs[0].text = text
        for r in runs[1:]: r.text = ''""",
    4: """order = ['Summary', 'Method', 'Decadal growth rates', 'Caveats', 'What the numbers say']
heads = {t: at(t) for t in order}
body = d.element.body
caveats = [heads['Caveats']._p]
while (n := caveats[-1].getnext()) is not None and n.tag == qn('w:p'): caveats.append(n)
for p in caveats: heads['What the numbers say']._p.addprevious(p)
table = next(p for p in P if p.text.startswith('Table 1'))
d.tables[0]._tbl.addprevious(table._p)
for i, t in enumerate(order, 1): heads[t].runs[0].text = f'{i}. {t}'
for p in P:
    if p.style.name == 'Caption': p.runs[0].text = p.runs[0].text.replace('1. ', '1: ')""",
}
SLIDES = "import pptx, copy\nfrom pptx.util import Emu\nd = pptx.Presentation('talk.pptx')\nS = list(d.slides)\nshape = lambda s, n: [x for x in s.shapes][n]\ndef put(x, t): x.text_frame.paragraphs[0].runs[0].text = t\n"
SLIDES_SAVE = "\nd.save('talk.pptx')\nprint('saved')"
REORDER = "ids = d.slides._sldIdLst\nitems = list(ids)\ndef order(new):\n    for x in items: ids.remove(x)\n    for i in new: ids.append(items[i])\n"
B_SLIDES = {
    5: """d = pptx.Presentation('co2-talk.pptx')
for x in d.slides[2].shapes:
    if x.has_text_frame:
        for p in x.text_frame.paragraphs:
            for r in p.runs: r.text = r.text.replace('three times faster than', 'three times as fast as')
d.save('co2-talk.pptx')""",
    6: """for s in S:
    for x in s.shapes:
        if x.has_text_frame:
            for p in x.text_frame.paragraphs:
                for r in p.runs: r.text = r.text.replace('2.6 ppm', '2.7 ppm') if '2.6 ppm' in r.text else r.text
t = next(x for x in S[2].shapes if x.has_table).table
t.cell(7, 1).text_frame.paragraphs[0].runs[0].text = '2.72'""",
    7: f"""s = d.slides.add_slide(S[2].slide_layout)
if (bg := S[2]._element.cSld.find(pptx.oxml.ns.qn('p:bg'))) is not None: s._element.cSld.insert(0, copy.deepcopy(bg))
for n in (0, 1, 2, 3, 7): s.shapes._spTree.append(copy.deepcopy(shape(S[2], n)._element))
put(shape(s, 1), {TITLE7!r})
put(shape(s, 3), '4')
box = shape(s, 4)
paragraphs = box.text_frame.paragraphs
paragraphs[-1]._p.addnext(copy.deepcopy(paragraphs[-1]._p))
for p, t in zip(box.text_frame.paragraphs, {POINTS!r}): p.runs[0].text = t
box.top, box.height = Emu(1800000), Emu(3400000)
s.shapes.add_picture('{FIGURE}', Emu(457200), Emu(1900000), width=Emu(7863840))
put(shape(S[3], 3), '5'); put(shape(S[4], 3), '6')
{REORDER}items = list(ids)
order([0, 1, 2, 5, 3, 4])""",
    8: f"""for s, t, n in zip([S[2], S[0], S[4], S[3]], {TITLES8!r}, '1234'):
    put(shape(s, 1), t); put(shape(s, 3), n)
put(next(x for x in S[4].shapes if x.has_text_frame and x.text_frame.text == 'For discussion'), 'Questions for the council')
{REORDER}d.part.drop_rel(items[1].rId)
order([2, 0, 4, 3])""",
}
SHEETS = "import openpyxl, copy\nw = openpyxl.load_workbook('road-finance.xlsx')\na, b = w.worksheets\n"
SHEETS_SAVE = "\nw.save('road-finance.xlsx')\nprint('saved')"
B_SHEETS = {
    9: "b['B12'] = 'TRANSIT ACCOUNT'",
    10: f"for k, v in {CORRECT!r}.items(): a[k] = v",
    11: """for r in range(11, 67):
    c, h = a.cell(r, 9), a.cell(r, 8)
    c._style = copy.copy(h._style)
    if r >= 15: c.value, c.number_format = f'=H{r}/H$66', '0.0%'
a['I13'], a['I14'], a['I66'] = 'SHARE', 'OF U.S.', '=SUM(I15:I65)'""",
    12: f"""v = openpyxl.load_workbook('road-finance.xlsx', data_only=True).worksheets[1]
top = sorted(range(15, 66), key=lambda r: -v.cell(r, 5).value)[:10]
a.title, b.title = 'Highway', 'Mass transit'
for row in b.iter_rows():
    for c in row:
        if isinstance(c.value, str) and c.value.startswith('='): c.value = c.value.replace("'FE-9 pg1'", 'Highway').replace("'FE-9 pg2'", "'Mass transit'")
s = w.create_sheet('Summary', 0)
from openpyxl.styles import Font
s.append(['Receipts of the Federal Highway Trust Fund, fiscal year 2022 (thousands of dollars)']); s.append([])
s.append(['State', 'Highway account', 'Mass transit account', 'Grand total'])
for r in top: s.append([f"='Mass transit'!A{{r}}", f'=Highway!H{{r}}', f"='Mass transit'!D{{r}}", f"='Mass transit'!E{{r}}"])
s.append(['Total of the ten', '=SUM(B4:B13)', '=SUM(C4:C13)', '=SUM(D4:D13)'])
for row in s.iter_rows(min_row=3):
    for c in row:
        c.font = Font(name='Arial', size=10, bold=c.row in (3, 14))
        if c.column > 1 and c.row > 3: c.number_format = '#,##0'
for k in 'ABCD': s.column_dimensions[k].width = 22
w.active = 0""",
}


def arm_b(number: int) -> Script:
    if number in B_WORD:
        return python(WORD + B_WORD[number] + WORD_SAVE)
    if number in B_SLIDES:
        return python((SLIDES if number != 5 else "import pptx\n") + B_SLIDES[number] + (SLIDES_SAVE if number != 5 else ""))
    return python(SHEETS + B_SHEETS[number] + SHEETS_SAVE)


# ---------------------------------------------------------------- arm C


def c_edits(file: str, tool: str, edits: list[dict]) -> Script:
    yield [("document_read", {"path": file})]
    yield [(tool, {"path": file, "edits": edits})]
    yield [("look", {})]


C_WORD: dict[int, list[dict]] = {
    1: [{"op": "replace_words", "at": "p3", "find": "a factor of roughly 3.2", "with": "roughly 3.2 times as fast"}],
    2: [{"op": "replace_words", "find": "±0.24", "with": "±0.26", "all": True}],
    3: [{"op": "insert", "after": "p11", "content": [{"type": "table", "rows": FACTORS, "like": "t9"}]}],
    4: [
        *[{"op": "set_text", "at": p, "text": t} for p, t in LABELS],
        {"op": "replace_words", "at": "p7", "find": "Figure 1. ", "with": "Figure 1: "},
        {"op": "replace_words", "at": "p10", "find": "Table 1. ", "with": "Table 1: "},
        {"op": "move", "at": "p13", "to": "p18", "before": "p11"},
        {"op": "move", "at": "p10", "before": "t9"},
    ],
}
C_DECK: dict[int, list[dict]] = {
    5: [{"op": "replace_words", "find": OLD5, "with": NEW5}],
    6: [{"op": "cells", "at": "s3.e7", "cells": [{"row": 8, "column": 2, "text": "2.72"}]}, {"op": "replace_words", "find": "2.6 ppm", "with": "2.7 ppm", "all": True}],
    7: [
        {"op": "slide_copy", "at": "s3", "after": "s3", "as": "new"},
        {"op": "set_text", "at": "new.e2", "text": TITLE7},
        *[{"op": "delete", "at": f"new.e{n}"} for n in (5, 6, 7)],
        {"op": "set_text", "at": "new.e8", "text": "\n".join(POINTS)},
        {"op": "place", "at": "new.e8", "y": 190, "height": 340},
        {"op": "add_picture", "slide": "new", "path": FIGURE, "x": 48, "y": 200, "width": 826, "height": 400, "alt": "Growth rate of each decade"},
        {"op": "notes", "at": "new", "text": ""},
        {"op": "set_text", "at": "new.e4", "text": "4"}, {"op": "set_text", "at": "s4.e4", "text": "5"}, {"op": "set_text", "at": "s5.e4", "text": "6"},
    ],
    8: [
        {"op": "slide_delete", "at": "s2"},
        {"op": "slide_move", "at": "s3", "after": "start"},
        {"op": "slide_move", "at": "s4", "after": "s5"},
        *[{"op": "set_text", "at": f"{s}.e2", "text": t} for s, t in zip(("s3", "s1", "s5", "s4"), TITLES8, strict=True)],
        *[{"op": "set_text", "at": f"{s}.e4", "text": n} for s, n in zip(("s3", "s1", "s5", "s4"), "1234", strict=True)],
        {"op": "replace_words", "find": "For discussion", "with": "Questions for the council"},
    ],
}
FIRST, SECOND = "FE-9 pg1", "FE-9 pg2"
C_BOOK: dict[int, list[dict]] = {
    9: [{"op": "replace_words", "sheet": SECOND, "find": "MASS TRANSIT ACCOUNT", "with": "TRANSIT ACCOUNT"}],
    10: [{"op": "set_cells", "sheet": FIRST, "at": k, "rows": [[v]]} for k, v in CORRECT.items()],
    11: [
        {"op": "set_cells", "sheet": FIRST, "at": "I13", "rows": [["SHARE"], ["OF U.S."]]},
        {"op": "fill_formula", "sheet": FIRST, "range": "I15:I65", "formula": "=H15/H$66"},
        {"op": "set_cells", "sheet": FIRST, "at": "I66", "rows": [["=SUM(I15:I65)"]]},
        {"op": "format", "sheet": FIRST, "range": "I11:I66", "like": "H11:H66"},
        {"op": "format", "sheet": FIRST, "range": "I15:I66", "number_format": "0.0%"},
    ],
}


def c12(top: list[int]) -> list[dict]:
    return [
        {"op": "rename_sheet", "sheet": FIRST, "name": "Highway"}, {"op": "rename_sheet", "sheet": SECOND, "name": "Mass transit"},
        {"op": "add_sheet", "name": "Summary", "position": 1},
        {"op": "set_cells", "sheet": "Summary", "at": "A1", "rows": summary_rows(top)},
        {"op": "format", "sheet": "Summary", "range": "A1:D14", "size": 10, "width": 22},
        {"op": "format", "sheet": "Summary", "range": "A3:D3", "bold": True}, {"op": "format", "sheet": "Summary", "range": "A14:D14", "bold": True},
        {"op": "format", "sheet": "Summary", "range": "B4:D14", "number_format": "#,##0"},
    ]  # fmt: skip


def read_top(text: str) -> list[int]:
    """Rows of the ten largest grand totals in what document_read gave."""
    totals = {}
    for line in text.splitlines():
        row, _, rest = line.partition(" | ")
        if row.isdigit() and 15 <= int(row) <= 65:
            cell = next(c for c in rest.split(" | ") if c.startswith("E: "))
            totals[int(row)] = float(cell.rsplit("-> ", 1)[1])
    return sorted(totals, key=lambda r: -totals[r])[:10]


def arm_c12(wrong: bool) -> Script:
    (text,) = yield [("document_read", {"path": BOOK, "part": f"'{SECOND}'!A15:E65"})]
    edits = c12(read_top(text))
    if wrong:  # The totals are typed in, not taken from the sheets.
        edits[3]["rows"][3:13] = [[row[0], 4786306, 1000000, 5786306] for row in edits[3]["rows"][3:13]]
    yield [("xlsx_edit", {"path": BOOK, "edits": edits})]
    yield [("look", {"sheet": "Summary"})]


WRONG: dict[int, list[dict]] = {
    # Each is a mistake a model could make: half of the places, the look lost, something else changed.
    1: [{"op": "set_text", "at": "p3", "text": "Growth is roughly 3.2 times as fast as in the 1960s."}],
    2: [{"op": "set_text", "at": "t9.r8.c5", "text": "±0.26"}],
    3: [{"op": "insert", "after": "p12", "content": [{"type": "table", "rows": [r[:2] for r in FACTORS]}]}],
    4: [{"op": "set_text", "at": p, "text": f"{n}. {t[3:]}"} for n, (p, t) in enumerate(sorted(LABELS, key=lambda x: int(x[0][1:])), 1)] + [{"op": "set_text", "at": "p7", "text": "Figure 1: Growth rates"}],
    5: [{"op": "set_text", "at": "s3.e10", "text": "About three times as fast as in the 1960s."}, {"op": "format", "at": "s3.e2", "size": 20, "color": "000000"}],
    6: [{"op": "replace_words", "find": "2.62", "with": "2.72"}],
    7: [{"op": "slide_add", "after": "s3", "as": "new"}, {"op": "add_text", "slide": "new", "text": TITLE7, "x": 60, "y": 40, "width": 900, "height": 80}, {"op": "add_picture", "slide": "new", "path": FIGURE, "x": 48, "y": 60, "width": 826}],
    8: [{"op": "slide_delete", "at": "s2"}, {"op": "set_text", "at": "s1.e2", "text": "CO₂ now stands at 429 ppm"}],
    9: [{"op": "replace_words", "find": "ACCOUNT", "with": "TRANSIT ACCOUNT", "all": True}],
    10: [{"op": "set_cells", "sheet": FIRST, "at": "B20", "rows": [[388901]]}],
    11: [{"op": "set_cells", "sheet": FIRST, "at": "I14", "rows": [["SHARE OF U.S."]] + [[2.3] for _ in range(51)]}],
}


def script(task: Task, arm: str, wrong: bool) -> Script:
    n = task.number
    if arm == "A":
        ways: dict[int, Callable[[dict], Script]] = {1: a1, 2: a2, 3: a3, 4: a4, 5: a5, 6: a6, 7: a7, 8: a8, 9: a9, 10: a10, 11: a11, 12: a12}
        return ways[n]({"filePath": task.file})
    if arm == "B":
        return arm_b(n)
    if n == 12:
        return arm_c12(wrong)
    edits = WRONG[n] if wrong else (C_WORD | C_DECK | C_BOOK)[n]
    return c_edits(task.file, f"{task.format}_edit", edits)


class Fake:
    """Answers like harness.live.Live, without a model."""

    def __init__(self, task: Task, arm: str, wrong: bool) -> None:
        self.script = script(task, "C" if wrong else arm, wrong)
        self.answers: list[str] | None = None
        self.count = 0

    def turn(self, messages: list[dict]) -> dict:
        try:
            calls = self.script.send(self.answers)
        except StopIteration:
            return {"content": [{"type": "text", "text": "Done."}], "text": "Done.", "calls": [], "stop": "end_turn", "usage": {}}
        made = []
        for name, arguments in calls:
            self.count += 1
            made.append({"id": f"toolu_fake{self.count}", "name": name, "input": arguments})
        return {"content": [{"type": "tool_use", **c} for c in made], "text": "", "calls": made, "stop": "tool_use", "usage": {}}

    def saw(self, results: list[dict]) -> None:
        self.answers = [r["content"][0]["text"] for r in results]

    def definition_tokens(self) -> None:
        return None
