"""How the agent's look at a document (``prepare_document``) gets the pages of each format.

Office files and a sheet or a range of a workbook go to the documents helper. A Markdown or HTML
file is printed by the conversion its preview uses, an HTML page is pictured whole besides, as a
screen shows it (:mod:`.html_screens`), and a LaTeX paper is built by the one build
(:mod:`.latex.build`), so the agent looks at the pages the person gets. What could not be made
says why in the words of whoever tried.
"""

from __future__ import annotations

from collections.abc import Callable
from functools import partial
from pathlib import Path
from typing import Any

from clio.runtime import Runtime
from clio_agent.gact.documents import browser_pdf
from clio_agent.gact.documents.html_screens import (
    DESKTOP_PX,
    NARROWEST_PX,
    WIDEST_PX,
    Screens,
)
from clio_agent.gact.documents.latex.rendition import is_latex
from clio_agent.runtime import managed_runtimes
from clio_agent.runtime.document_runtime import helper_conversion
from clio_agent.runtime.workbook_part import (
    RANGED_SUFFIXES,
    SheetRangeError,
    copy_with_print_area,
)

__all__ = ["Conversion", "conversion_of", "not_ready", "refused_selection"]

#: Makes a PDF in the folder it is given and answers as
#: :func:`clio_agent.runtime.document_runtime.helper_conversion` does.
type Conversion = Callable[[Path], dict[str, Any]]

#: The workbooks whose sheets a render can choose among.
_BOOKS = RANGED_SUFFIXES | {".xls", ".xlt", ".ods"}
#: A build's problems kept beside its pages; ``latex_build`` has them all.
_PROBLEMS = 50
#: What a screen shows by scrolling, and not in pages.
_PAGES = browser_pdf.SUFFIXES - browser_pdf.MARKDOWN


def refused_selection(
    source: Path, action: str, *, sheet: str, cell_range: str, width: int
) -> dict[str, Any] | None:
    """The typed refusal of a ``sheet``, ``cell_range`` or ``width`` that ``action`` has no use for
    with this file, else ``None``."""
    suffix = source.suffix.lower()
    if width and (action != "render" or suffix not in _PAGES):
        return _refusal(
            "width_unsupported",
            "A width is of the window an .html page is rendered in; paper has its own. Leave "
            "width out.",
        )
    if width and not NARROWEST_PX <= width <= WIDEST_PX:
        return _refusal(
            "width_invalid", f"width is from {NARROWEST_PX} to {WIDEST_PX} pixels, not {width}."
        )
    if action == "recalculate":  # of the whole workbook, whatever part is named
        return None
    if sheet and suffix not in (_BOOKS if action == "render" else RANGED_SUFFIXES):
        what = (
            f"{suffix or source.name} has no sheets to choose among"
            if suffix not in _BOOKS
            else f"inspect reads no sheets of {suffix}; render draws one"
        )
        return _refusal("sheet_unsupported", f"{what}. Leave sheet out.")
    if cell_range and suffix not in RANGED_SUFFIXES:
        return _refusal(
            "cell_range_unsupported",
            f"A range of cells is {'drawn' if action == 'render' else 'read'} of .xlsx and .xlsm "
            f"only, not of {suffix or source.name}. Leave cell_range out.",
        )
    return None


def _refusal(reason: str, message: str) -> dict[str, Any]:
    return {"status": "failed", "reason": reason, "error": message}


def not_ready(source: Path) -> dict[str, Any] | None:
    """Wait for what converts ``source`` besides the document packages; the typed answer when it
    is not ready, else ``None``."""
    if source.suffix.lower() in browser_pdf.SUFFIXES:
        return managed_runtimes.wait(Runtime.chromium)
    return None  # the LaTeX build waits for its compiler itself


def conversion_of(
    source: Path, root: Path, *, sheet: str, cell_range: str, width: int
) -> Conversion | None:
    """What makes the PDF of ``source``, or ``None`` when the documents helper is given it as it
    is, or it is a PDF.

    Args:
        source: The document, which is only read.
        root: The workspace: a page names its pictures from there, and a build is staged there.
        sheet: The sheet ``cell_range`` is of.
        cell_range: The range to draw in the place of whole sheets; empty for the document.
        width: The window of an HTML page; 0 for a desktop's.
    """
    if is_latex(source.name):
        return partial(_built, source, root)
    if source.suffix.lower() in browser_pdf.SUFFIXES:
        return partial(_printed, source, root, width or DESKTOP_PX)
    if cell_range:
        return partial(_ranged, source, sheet, cell_range)
    return None


def _ranged(source: Path, sheet: str, cell_range: str, folder: Path) -> dict[str, Any]:
    folder.mkdir(parents=True, exist_ok=True)
    part = folder / source.name
    try:
        named = copy_with_print_area(source, part, sheet=sheet, cell_range=cell_range)
    except SheetRangeError as exc:
        return {"error": str(exc), "reason": exc.reason}
    answer = helper_conversion("render", part, folder / "pages")
    return answer if "error" in answer else {**answer, "sheet": named}


def _printed(source: Path, root: Path, width: int, folder: Path) -> dict[str, Any]:
    from clio_agent.gact.documents.renditions import (  # noqa: PLC0415
        RenditionError,
        _convert_to_pdf,
    )

    folder.mkdir(parents=True, exist_ok=True)
    screens = Screens(folder, width) if source.suffix.lower() in _PAGES else None
    try:
        made = _convert_to_pdf(
            source,
            folder,
            original=source,
            workspace=root,
            then=screens.take if screens else None,
        )
    except RenditionError as exc:
        return {"error": str(exc), "reason": exc.reason}
    return {
        "output": str(made.pdf),
        "converter": made.converter,
        "omitted": [entry.to_json() for entry in made.omitted],
        **(screens.answer() if screens else {}),
    }


def _built(source: Path, root: Path, folder: Path) -> dict[str, Any]:
    from clio_agent.gact.documents.latex.build import LatexBuildError, build_project  # noqa: PLC0415
    from clio_agent.gact.documents.latex.project import ProjectError  # noqa: PLC0415
    from clio_agent.gact.documents.latex.rendition import failure_text  # noqa: PLC0415

    try:
        built = build_project(source, workspace_root=root)
    except (ProjectError, LatexBuildError) as exc:
        return {"error": str(exc), "reason": exc.reason}
    problems = [item.as_dict() for item in built.diagnostics[:_PROBLEMS]]
    if not built.pdf:
        return {
            "error": failure_text(built),
            "reason": "latex_build_failed",
            "problems": problems,
        }
    folder.mkdir(parents=True, exist_ok=True)
    pdf = folder / f"{source.stem}.pdf"
    pdf.write_bytes(built.pdf)
    return {
        "output": str(pdf),
        "converter": "tectonic",
        **({"problems": problems} if problems else {}),
    }
