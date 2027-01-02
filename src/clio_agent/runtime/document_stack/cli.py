"""Document extraction, page images and formula checks, each with a manifest that lasts."""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import shutil
import sys
import uuid
from pathlib import Path
from typing import Any
from zipfile import BadZipFile

from contact_sheets import make_contact_sheets
from inspection import (
    MAX_TEXT_CHARS,
    inspect_document,
    select_pages,
    validate_source,
    workbook_calculation_evidence,
)
from process import DocumentError, end_on_termination


def _hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class ConversionFailed(DocumentError):
    """There is nothing to draw; ``reason`` is the fixed reason whoever converts gave."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


#: What a manifest keeps of the conversion before it.
_KEPT = (
    "converter",
    "sheet",
    "sheets",
    "problems",
    "screen",
    "replaced_fonts",
    "omitted",
    "missing_characters",
    "missing_scripts",
    "notes",
    "sandbox",
)


_REVIEW = (
    "pending: inspect contact sheets, then choose individual pages for closer review "
    "where the overview leaves text or layout unclear; revise and render again after fixes"
)


def _converted(conversion: dict[str, Any], output: Path) -> Path:
    """Put the file CLIO's documents helper made in this run's folder.

    CLIO converts before it starts this worker (``run_document_action``) and passes what came
    of it.
    """
    if "error" in conversion:
        raise ConversionFailed(conversion["reason"], conversion["error"])
    made = Path(conversion["output"])
    return Path(shutil.copyfile(made, output / made.name))


def _sheet_selection(
    sheet: str, pages: str, conversion: dict[str, Any] | None, page_count: int
) -> list[int]:
    """The pages to draw: those ``pages`` names, of the ones ``sheet`` is on when one is named."""
    if not sheet:
        return select_pages(pages, page_count)
    sheets = {row["name"]: row["pages"] for row in (conversion or {}).get("sheets", [])}
    if sheet not in sheets:
        raise ConversionFailed(
            "sheet_not_found",
            f"No sheet {sheet!r} is drawn; a hidden one never is. Available: {list(sheets)}",
        )
    taken = sheets[sheet]
    if not taken:
        raise ConversionFailed(
            "sheet_has_no_page",
            f"Sheet {sheet!r} is empty, so it has no page to draw.",
        )
    first, _, last = taken.partition("-")
    own = range(int(first), int(last or first) + 1)
    if not pages:
        try:
            return select_pages(taken, page_count)
        except DocumentError as exc:
            raise DocumentError(
                f"Sheet {sheet!r} is on pages {taken}; name at most 40 of them in pages"
            ) from exc
    selected = select_pages(pages, page_count)
    if not set(selected) <= set(own):
        raise DocumentError(f"Sheet {sheet!r} is on pages {taken}; pages names others: {pages}")
    return selected


def render(
    source: Path,
    output: Path,
    *,
    pages: str = "",
    sheet: str = "",
    dpi: int = 120,
    conversion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Draw selected pages of a PDF, or of the PDF ``conversion`` made of another document."""
    import pymupdf

    if not 72 <= dpi <= 200:
        raise DocumentError("dpi must be between 72 and 200")
    if source.suffix.lower() == ".pdf":
        pdf = source
    elif conversion is not None:
        pdf = _converted(conversion, output)
    else:
        raise DocumentError(f"Rendering is unsupported for {source.suffix}")
    if pictures := (conversion or {}).get("pictures"):
        return _pictured(pdf, [Path(path) for path in pictures], output, pages)
    images: list[dict[str, Any]] = []
    with pymupdf.open(pdf) as document:
        if document.needs_pass:
            raise DocumentError("Encrypted PDF requires a password")
        selected = _sheet_selection(sheet, pages, conversion, document.page_count)
        # Preflight the WHOLE requested render before allocating a pixel buffer.
        pixels = [
            math.ceil(document[number - 1].rect.width * dpi / 72)
            * math.ceil(document[number - 1].rect.height * dpi / 72)
            for number in selected
        ]
        if any(value > 20_000_000 for value in pixels) or sum(pixels) > 80_000_000:
            raise DocumentError("Render exceeds pixel budget; select fewer pages or lower dpi")
        written = 0
        for number in selected:
            page = document[number - 1]
            path = output / f"page-{number:04d}.png"
            page.get_pixmap(dpi=dpi, alpha=False).save(path)
            written += path.stat().st_size
            if written > 128 * 1024 * 1024:
                raise DocumentError("Rendered image output exceeds 128 MiB")
            images.append({"page": number, "path": str(path), "sha256": _hash(path)})
        return {
            "pdf": str(pdf),
            "pdf_sha256": _hash(pdf),
            "page_count": document.page_count,
            "selected_pages": selected,
            "images": images,
            "contact_sheets": make_contact_sheets(images, output),
            "dpi": dpi,
            "visual_review": _REVIEW,
        }


def _pictured(pdf: Path, pictures: list[Path], output: Path, pages: str) -> dict[str, Any]:
    """Keep the pictures ``pages`` names of a page that whoever converted it pictured."""
    selected = select_pages(pages, len(pictures))
    images = []
    for number in selected:
        path = Path(shutil.copyfile(pictures[number - 1], output / f"screen-{number:04d}.png"))
        images.append({"page": number, "path": str(path), "sha256": _hash(path)})
    return {
        "pdf": str(pdf),
        "pdf_sha256": _hash(pdf),
        "page_count": len(pictures),
        "selected_pages": selected,
        "images": images,
        "contact_sheets": make_contact_sheets(images, output),
        "visual_review": _REVIEW,
    }


def recalculate(output: Path, conversion: dict[str, Any]) -> dict[str, Any]:
    """Check every formula's stored value and every cell error of a calculated copy."""
    result = _converted(conversion, output)
    evidence = workbook_calculation_evidence(result)
    evidence.update(
        {
            "path": str(result),
            "sha256": _hash(result),
            "semantic_review": "pending: verify formulas and expected results against the task",
        }
    )
    return evidence


def prepare(
    source: Path,
    output_dir: Path,
    *,
    action: str = "inspect",
    pages: str = "",
    sheet: str = "",
    cell_range: str = "",
    dpi: int = 120,
    conversion: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Write a unique run manifest, recording failures and immutable source identity."""
    # A converted document was read by the helper already, which says more of what is wrong.
    source = validate_source(source) if conversion is None else source.resolve(strict=True)
    if action not in {"inspect", "render", "recalculate"}:
        raise DocumentError(f"Unknown document action: {action}")
    output_dir = output_dir.expanduser().resolve()
    if output_dir == source or output_dir.is_relative_to(source):
        raise DocumentError("Output directory cannot be the source file")
    output_dir.mkdir(parents=True, exist_ok=True)
    run_dir = output_dir / f"document-{uuid.uuid4().hex}"
    # Windows private temp directories exclude the host or sandbox account.
    # Inherit the already-authorized output parent's ACL at creation instead.
    run_dir.mkdir(mode=0o777 if sys.platform == "win32" else 0o700)
    run_dir = run_dir.resolve()
    manifest: dict[str, Any] = {
        "schema": "clio.document-preparation.v1",
        "action": action,
        "source": str(source),
        "source_sha256": _hash(source),
        "source_bytes": source.stat().st_size,
        "status": "processing",
        "visual_review": "not performed",
        "run_directory": str(run_dir),
        "manifest": str(run_dir / "manifest.json"),
        # A render of a part of a sheet is not the document's PDF, for whoever finds it here.
        **{key: value for key, value in (("sheet", sheet), ("cell_range", cell_range)) if value},
    }
    if conversion is not None:
        manifest.update({key: conversion[key] for key in _KEPT if key in conversion})
    try:
        if action == "inspect":
            result = inspect_document(source, pages=pages, sheet=sheet, cell_range=cell_range)
            content = json.dumps(result, indent=2, ensure_ascii=False, default=str)
            if len(content) > MAX_TEXT_CHARS:
                raise DocumentError(
                    "Extracted content exceeds 1 million characters; narrow the selection"
                )
            derivative = run_dir / "content.json"
            derivative.write_text(content + "\n", encoding="utf-8")
            manifest.update(
                {
                    "content": str(derivative),
                    "content_sha256": _hash(derivative),
                    "status": "complete",
                    "visual_review": "not performed",
                }
            )
            for name in (
                "page_count",
                "selected_pages",
                "slide_count",
                "selected_slides",
                "sheet_names",
            ):
                if name in result:
                    manifest[name] = result[name]
        elif action == "render":
            manifest.update(
                render(
                    source,
                    run_dir,
                    pages=pages,
                    sheet=manifest.get("sheet", ""),
                    dpi=dpi,
                    conversion=conversion,
                )
            )
            if named := manifest.get("sheet"):  # what was said of the sheets that are not drawn
                others = [f"{row['name']}: " for row in manifest["sheets"] if row["name"] != named]
                manifest["notes"] = [
                    note for note in manifest["notes"] if not note.startswith(tuple(others))
                ]
            manifest["status"] = "complete"
        else:
            manifest.update(recalculate(run_dir, conversion or {}))
        if _hash(source) != manifest["source_sha256"]:
            raise DocumentError(
                "Source changed during preparation; derivatives are not verified against its current revision"
            )
    except (
        OSError,
        ValueError,
        RuntimeError,
        LookupError,
        TypeError,
        SyntaxError,
        BadZipFile,
    ) as exc:
        manifest.update(
            {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)[:4000]}
        )
        if isinstance(exc, ConversionFailed):
            manifest["reason"] = exc.reason
    target = Path(manifest["manifest"])
    temporary = target.with_suffix(f".{uuid.uuid4().hex}.tmp")
    temporary.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    temporary.replace(target)
    return manifest


def main() -> int:
    """Run a preparation stage; failure is reflected in JSON and exit status."""
    end_on_termination()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("action", choices=("inspect", "render", "recalculate"))
    parser.add_argument("source", type=Path)
    parser.add_argument("output_dir", type=Path)
    parser.add_argument("--pages", default="")
    parser.add_argument("--sheet", default="")
    parser.add_argument("--cell-range", default="")
    parser.add_argument("--dpi", type=int, default=120)
    parser.add_argument("--conversion", type=Path, help="What CLIO's documents helper answered.")
    args = parser.parse_args()
    try:
        result = prepare(
            args.source,
            args.output_dir,
            action=args.action,
            pages=args.pages,
            sheet=args.sheet,
            cell_range=args.cell_range,
            dpi=args.dpi,
            conversion=(
                json.loads(args.conversion.read_text(encoding="utf-8")) if args.conversion else None
            ),
        )
    except (DocumentError, OSError, ValueError, BadZipFile) as exc:
        result = {"status": "failed", "error_type": type(exc).__name__, "error": str(exc)}
    print(json.dumps(result, ensure_ascii=False))
    return 1 if result["status"] == "failed" else 0


if __name__ == "__main__":
    sys.exit(main())
