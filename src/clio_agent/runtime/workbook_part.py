"""A copy of a workbook that prints one range of one sheet.

The documents helper prints a sheet as its page setup says, its print area included. So a range
is drawn by giving the sheet that print area in a copy: one name in the workbook's own part,
with every other part of the package as it was. The sheet's own scale, orientation and headings
still hold, and only the paper that is not the range is gone.
"""

from __future__ import annotations

import os
import re
import zipfile
from pathlib import Path
from typing import Any

__all__ = ["RANGED_SUFFIXES", "SheetRangeError", "copy_with_print_area"]

#: The workbooks a range of can be drawn: the packages whose print areas are names in XML.
RANGED_SUFFIXES = frozenset({".xlsx", ".xlsm"})

_RELATIONSHIPS = "{http://schemas.openxmlformats.org/package/2006/relationships}"
_PRINT_AREA = "_xlnm.Print_Area"
_RANGE = re.compile(r"^\$?([A-Z]{1,3})\$?([1-9]\d{0,6})(?::\$?([A-Z]{1,3})\$?([1-9]\d{0,6}))?$")
#: What may stand before the names in a workbook part (ECMA-376, 18.2.27).
_BEFORE_NAMES = frozenset(
    {
        *("fileVersion", "fileSharing", "workbookPr", "AlternateContent", "revisionPtr"),
        *("workbookProtection", "bookViews", "sheets", "functionGroups", "externalReferences"),
    }
)


class SheetRangeError(ValueError):
    """The range cannot be drawn; ``reason`` is the typed cause."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def _absolute(cell_range: str) -> str:
    """``A1:D20`` as a print area has it: ``$A$1:$D$20``."""
    found = _RANGE.match(cell_range.strip().upper())
    if found is None:
        raise SheetRangeError(
            "cell_range_invalid",
            f"{cell_range!r} is not a range of cells: name one rectangle, such as A1:D20",
        )
    left, top, right, bottom = found.groups()
    return f"${left}${top}:${right or left}${bottom or top}"


def copy_with_print_area(source: Path, target: Path, *, sheet: str, cell_range: str) -> str:
    """Copy ``source`` to ``target`` with ``cell_range`` as the one print area of ``sheet``.

    Args:
        source: An ``.xlsx`` or ``.xlsm``, which is only read.
        target: The copy, with the time of its original.
        sheet: The sheet; empty for the only one of a workbook that has one.
        cell_range: One rectangle, such as ``A1:D20``.

    Returns:
        The sheet's name.

    Raises:
        SheetRangeError: The range or the sheet is not one of this workbook.
    """
    from lxml import etree  # noqa: PLC0415 - only for a range

    area = _absolute(cell_range)
    try:
        with zipfile.ZipFile(source) as package:
            part = _workbook_part(package)
            book = _parsed(package.read(part))
            name = _print_only(book, sheet, area)
            with zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as copy:
                for entry in package.infolist():
                    data = (
                        etree.tostring(
                            book, xml_declaration=True, encoding="UTF-8", standalone=True
                        )
                        if entry.filename == part
                        else package.read(entry)
                    )
                    copy.writestr(entry, data, zipfile.ZIP_DEFLATED)
    except (zipfile.BadZipFile, KeyError, StopIteration, etree.XMLSyntaxError) as exc:
        raise SheetRangeError(
            "damaged_file", f"{source.name} is not a workbook that can be read: {exc}"
        ) from exc
    changed = source.stat()
    os.utime(target, ns=(changed.st_atime_ns, changed.st_mtime_ns))
    return name


def _parsed(data: bytes) -> Any:
    """A part of somebody's file as XML, which names no other file and no entity."""
    from lxml import etree  # noqa: PLC0415

    return etree.fromstring(data, etree.XMLParser(resolve_entities=False, no_network=True))


def _workbook_part(package: zipfile.ZipFile) -> str:
    """The name of the workbook's own part in the package."""
    links = _parsed(package.read("_rels/.rels")).iter(f"{_RELATIONSHIPS}Relationship")
    target = next(
        link.get("Target") for link in links if link.get("Type", "").endswith("/officeDocument")
    )
    return str(target).lstrip("/")


def _print_only(book: Any, sheet: str, area: str) -> str:
    """Give ``sheet`` the one print area ``area`` in the workbook part ``book``."""
    from lxml import etree  # noqa: PLC0415

    space = book.tag.rpartition("}")[0] + "}"
    sheets = [row.get("name") for row in book.iterfind(f"{space}sheets/{space}sheet")]
    if not sheet and len(sheets) != 1:
        raise SheetRangeError(
            "sheet_required", f"A range is of one sheet; name it in sheet. Available: {sheets}"
        )
    name = sheet or sheets[0]
    if name not in sheets:
        raise SheetRangeError("sheet_not_found", f"Unknown sheet {name!r}; available: {sheets}")
    place = str(sheets.index(name))
    names = book.find(f"{space}definedNames")
    if names is None:
        names = etree.Element(f"{space}definedNames")
        after = [row for row in book if etree.QName(row).localname in _BEFORE_NAMES]
        after[-1].addnext(names)
    for row in names.findall(f"{space}definedName"):
        if row.get("name") == _PRINT_AREA and row.get("localSheetId") == place:
            names.remove(row)
    added = etree.SubElement(names, f"{space}definedName", name=_PRINT_AREA, localSheetId=place)
    quoted = name.replace("'", "''")
    added.text = f"'{quoted}'!{area}"
    return name
