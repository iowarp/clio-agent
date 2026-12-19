"""Read the Utah group's own results for sample 1: the overview slides and the two workbooks.

Runs on the site with the standard library only. Prints the slide text and the
head and tail of each worksheet, so the reference numbers and the human
conclusions can be recorded before CLIO's blind run.
"""

from __future__ import annotations

import re
import zipfile
from xml.etree import ElementTree as ET

ROOT = "/mnt/common/jcernudagarcia/clio-stage-2/data/utah"
A = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
M = "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}"


def slides() -> None:
    """Print each slide's text on one line."""
    deck = zipfile.ZipFile(ROOT + "/Sample1_LowerLeg1_Overview.pptx")
    names = sorted(
        (n for n in deck.namelist() if re.match(r"ppt/slides/slide\d+\.xml", n)),
        key=lambda n: int(re.findall(r"\d+", n)[0]),
    )
    print("== slides:", len(names))
    for name in names:
        paragraphs = [
            " ".join(t.text or "" for t in p.iter(A + "t")).strip()
            for p in ET.fromstring(deck.read(name)).iter(A + "p")
        ]
        text = " // ".join(p for p in paragraphs if p)
        print("--", name.split("/")[-1], "|", text[:1200])


def workbook(name: str) -> None:
    """Print the first rows and the last rows of each sheet of one workbook."""
    book = zipfile.ZipFile(ROOT + "/1-DragonflySegmentation/" + name)
    shared: list[str] = []
    if "xl/sharedStrings.xml" in book.namelist():
        shared = [
            "".join(t.text or "" for t in si.iter(M + "t"))
            for si in ET.fromstring(book.read("xl/sharedStrings.xml")).iter(M + "si")
        ]
    for sheet in sorted(n for n in book.namelist() if n.startswith("xl/worksheets/sheet")):
        rows = list(ET.fromstring(book.read(sheet)).iter(M + "row"))
        print("==", name, sheet, "rows:", len(rows))
        for row in rows[:5] + rows[-2:]:
            cells = []
            for cell in row.iter(M + "c"):
                value = cell.find(M + "v")
                if value is None or value.text is None:
                    cells.append("")
                elif cell.get("t") == "s":
                    cells.append(shared[int(value.text)][:24])
                else:
                    cells.append(value.text[:24])
            print("   ", cells[:16])


if __name__ == "__main__":
    slides()
    workbook("Sample1-VoidMeasurements.xlsx")
    workbook("Sample1-LargestPoreROIArea.xlsx")
