"""Pages as pictures, and calculated workbooks, with CLIO's documents helper (ooxml-core 3.11.0, patched)."""

from __future__ import annotations

import json
import subprocess
import tempfile
from functools import cache
from pathlib import Path

from PIL import Image, ImageDraw

from .sandbox import NODE, ROOT

HELPER = ROOT / "helper"


@cache
def fonts() -> list[dict]:
    pack = json.loads((HELPER / "fonts/pack.json").read_text())
    return [
        {**{k: f[k] for k in ("family", "bold", "italic")}, "path": str(HELPER / "fonts" / f["file"])}
        for f in pack["files"]
    ]


def helper(action: str, source: Path, folder: Path) -> dict:
    """The helper's answer; its `output` is the file it wrote."""
    request = {
        "action": action,
        "source": str(source),
        "output_dir": str(folder),
        "now": "2027-01-02T12:00:00Z",
        **({"target": "pdf", "paper": "letter", "fonts": fonts()} if action == "convert" else {}),
    }
    done = subprocess.run(
        [f"{NODE}/node", str(HELPER / "document-helper.mjs")],
        input=json.dumps(request).encode(),
        capture_output=True,
        timeout=180,
        env={"PATH": f"{NODE}:/usr/bin:/bin"},
    )
    try:
        return json.loads(done.stdout)
    except ValueError:
        return {"ok": False, "reason": "helper_failed", "message": done.stderr.decode()[-500:]}


def pages(pdf: Path, folder: Path, first: int, last: int, size: int) -> list[Path]:
    stem = folder / f"page-{size}"
    subprocess.run(
        ["pdftoppm", "-png", "-scale-to", str(size), "-f", str(first), "-l", str(last), str(pdf), str(stem)],
        check=True,
        capture_output=True,
        timeout=120,
    )
    return sorted(folder.glob(f"page-{size}-*.png"))


def look(source: Path, arguments: dict) -> dict:
    """The `look` tool: up to three pages or slides as pictures, and what the renderer left out."""
    with tempfile.TemporaryDirectory() as temporary:
        folder = Path(temporary)
        answer = helper("convert", source, folder)
        if not answer["ok"]:
            return {"error": f"The file could not be rendered: {answer['message']}"}
        offset, count, name = 0, answer["pages"], "page"
        if sheet := arguments.get("sheet"):
            before = 0
            for entry in answer["sheets"]:
                if entry["name"] == sheet:
                    offset, count, name = before, entry["pages"], f"{sheet}, page"
                    break
                before += entry["pages"]
            else:
                names = ", ".join(s["name"] for s in answer["sheets"])
                return {"error": f"There is no sheet {sheet} with pages; there are {names}"}
        first = int(arguments.get("first", 1))
        last = min(int(arguments.get("last", first)), count, first + 2)
        if not 1 <= first <= count:
            return {"error": f"There are {count} pages."}
        images = [p.read_bytes() for p in pages(Path(answer["output"]), folder, offset + first, offset + last, 1100)]
        text = f"{name} {first} to {last} of {count}" if last > first else f"{name} {first} of {count}"
        for entry in answer["omitted"]:
            text += f"\nNot drawn by this renderer: {entry['kind']} on {entry['unit']} {', '.join(entry['places'])}"
        return {"text": text, "images": images}


def recalculated(source: Path, folder: Path) -> Path:
    """A copy of a workbook with every formula calculated."""
    folder.mkdir(parents=True, exist_ok=True)
    answer = helper("recalculate", source, folder)
    if not answer["ok"]:
        raise RuntimeError(answer["message"])
    return Path(answer["output"])


def contact_sheet(before: Path | None, after: Path | None, target: Path, title: str) -> None:
    """Two rows of pages, before and after, for a person to look at."""
    with tempfile.TemporaryDirectory() as temporary:
        rows = []
        for name, pdf in (("before", before), ("after", after)):
            folder = Path(temporary) / name
            folder.mkdir()
            shown = pages(pdf, folder, 1, 8, 620) if pdf else []
            rows.append((name, [Image.open(p).convert("RGB") for p in shown]))
        gap = 16
        width = max([sum(i.width + gap for i in images) for _, images in rows] + [400]) + gap
        height = 40 + sum(max([i.height for i in images] + [60]) + 40 for _, images in rows)
        sheet = Image.new("RGB", (width, height), "#d8dade")
        draw = ImageDraw.Draw(sheet)
        draw.text((gap, 12), title, fill="black")
        y = 36
        for name, images in rows:
            draw.text((gap, y), name if images else f"{name}: could not be rendered", fill="black")
            x = gap
            for image in images:
                sheet.paste(image, (x, y + 18))
                x += image.width + gap
            y += max([i.height for i in images] + [60]) + 40
        target.parent.mkdir(parents=True, exist_ok=True)
        sheet.save(target)
