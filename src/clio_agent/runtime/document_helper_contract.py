"""What CLIO asks of its documents helper and what the helper answers.

The helper is one Node.js program, ``document-helper.mjs``, built in ``tools/document-helper``.
One process answers one request: the request is JSON on its standard input, the answer one line
of JSON on its standard output. The JSON of the classes here is that wire, and
``src/request.mjs`` and ``src/main.mjs`` of the helper are its other end. This module starts
nothing and imports only the standard library, so the server and the programs of the document
environment read the same types.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import datetime, timezone
from enum import StrEnum
from pathlib import Path
from typing import Any


class DocumentHelperReason(StrEnum):
    """Why there is no output file."""

    UNSUPPORTED_FORMAT = "unsupported_format"
    DAMAGED_FILE = "damaged_file"
    PASSWORD_PROTECTED = "password_protected"
    #: The workbook takes values from other workbooks, so a new calculation would lose them.
    EXTERNAL_LINKS = "external_links"
    TOO_LARGE = "too_large"
    #: A workbook without a cell or a drawing, which has no page to show.
    EMPTY = "empty"
    #: Set by whoever starts the helper and stops it after its time.
    TIMED_OUT = "timed_out"
    #: Set by whoever starts the helper, when it or its Node.js is not on this computer.
    HELPER_MISSING = "helper_missing"
    #: Set by whoever starts the helper, when its sandbox could not be set up or the system
    #: did not start it.
    HELPER_NOT_STARTED = "helper_not_started"
    #: The process ended without an answer: it was killed, or ran out of memory.
    HELPER_STOPPED = "helper_stopped"
    #: The helper read the file and failed on it, which is a fault in the helper.
    HELPER_FAILED = "helper_failed"
    #: The request itself is wrong, which is a fault in the caller.
    INVALID_REQUEST = "invalid_request"


class DocumentHelperAction(StrEnum):
    """What one run of the helper does."""

    CONVERT = "convert"
    RECALCULATE = "recalculate"
    #: An old file as a new one in the format of today.
    MODERNIZE = "modernize"


class DocumentTarget(StrEnum):
    """What a file can be converted to."""

    PDF = "pdf"


class PaperSize(StrEnum):
    """The paper of a workbook that names none. Other files always name theirs."""

    LETTER = "letter"
    A4 = "a4"


class OmissionPlace(StrEnum):
    """What the places of an omission count."""

    PAGE = "page"
    SHEET = "sheet"
    SLIDE = "slide"


class LostKind(StrEnum):
    """What an old file has and the modern copy of it has not, as ``src/losses.mjs`` counts it."""

    #: They were accepted: what they delete is gone, and what they insert is ordinary text.
    TRACKED_CHANGES = "tracked_changes"
    #: They could not be accepted, so what they delete is ordinary text.
    TRACKED_CHANGES_KEPT = "tracked_changes_kept"
    #: The reader of them refused the file, which may have some.
    TRACKED_CHANGES_UNCHECKED = "tracked_changes_unchecked"
    #: The comment stays, and which words it is about does not.
    COMMENT_RANGES = "comment_ranges"
    FORM_FIELDS = "form_fields"
    CONTENTS_LISTS = "contents_lists"
    PROTECTION = "protection"
    TEXT_BOXES = "text_boxes"
    CHART_LABELS = "chart_labels"
    CONDITIONAL_FORMATS = "conditional_formats"
    DROP_DOWN_LISTS = "drop_down_lists"
    INPUT_RULES = "input_rules"
    FILTERS = "filters"
    MIXED_CELL_TEXT = "mixed_cell_text"
    NAMED_STYLES = "named_styles"
    CONTROLS = "controls"
    SKIPPED_SHEETS = "skipped_sheets"
    #: Their last values stay.
    FORMULAS = "formulas"
    SPEAKER_NOTES = "speaker_notes"
    TRANSITIONS = "transitions"
    ANIMATIONS = "animations"
    LINKS = "links"
    TITLE_BOXES = "title_boxes"
    MACROS = "macros"
    DOCUMENT_PROPERTIES = "document_properties"
    #: The two files could not be compared, so more may be missing.
    UNCHECKED = "unchecked"


#: The formats the helper converts, by extension.
CONVERTIBLE_SUFFIXES = frozenset(
    {
        *(".docx", ".docm", ".doc", ".rtf", ".odt"),
        *(".xlsx", ".xlsm", ".xls", ".ods", ".csv"),
        *(".pptx", ".pptm", ".ppt", ".odp"),
        *(".dot", ".xlt", ".pot", ".pps"),
    }
)


class DocumentHelperError(Exception):
    """The helper gave no output file.

    Attributes:
        reason: The fixed reason.
    """

    def __init__(self, reason: DocumentHelperReason, message: str) -> None:
        """Keep the reason beside the sentence for a person."""
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True, slots=True)
class HelperFont:
    """One face of one font file the helper may draw with.

    Attributes:
        family: The family name a document asks for it by.
        path: The font file, a ``.ttc`` collection included.
        bold: Whether this is the bold face.
        italic: Whether this is the italic face.
        face: Which font of a collection; 0 for any other file.
    """

    family: str
    path: Path
    bold: bool = False
    italic: bool = False
    face: int = 0

    def to_json(self) -> dict[str, Any]:
        """The font as the wire has it."""
        return {
            "family": self.family,
            "path": str(self.path),
            "bold": self.bold,
            "italic": self.italic,
            "face": self.face,
        }


@dataclass(frozen=True, slots=True)
class ConversionRequest:
    """One file to convert.

    Attributes:
        source: The file, absolute. Its extension says what it is.
        output_dir: The folder to write in, absolute. The output has the source's name and the
            target's extension, and an existing file of that name is refused.
        now: The time in the PDF and in date formulas. The same source, fonts and time give the
            same bytes, so pass the time the source was changed and not the clock's.
        fonts: What to draw with, the preferred first. The helper opens only the files it needs.
        target: What to convert to.
        paper: The paper of a workbook that names none.
    """

    source: Path
    output_dir: Path
    now: datetime
    fonts: tuple[HelperFont, ...] = ()
    target: DocumentTarget = DocumentTarget.PDF
    paper: PaperSize = PaperSize.LETTER

    def to_json(self) -> str:
        """The request as the helper reads it."""
        return json.dumps(
            {
                "action": DocumentHelperAction.CONVERT,
                "source": str(self.source),
                "output_dir": str(self.output_dir),
                "now": _utc(self.now),
                "target": self.target,
                "paper": self.paper,
                "fonts": [font.to_json() for font in self.fonts],
            }
        )


@dataclass(frozen=True, slots=True)
class RecalculationRequest:
    """One workbook to calculate again, into a copy.

    Attributes:
        source: The workbook, absolute.
        output_dir: The folder to write in, absolute. The copy has the workbook's own name, so
            this is not the workbook's folder.
        now: The time ``NOW`` and ``TODAY`` give.
    """

    source: Path
    output_dir: Path
    now: datetime

    def to_json(self) -> str:
        """The request as the helper reads it."""
        return json.dumps(
            {
                "action": DocumentHelperAction.RECALCULATE,
                "source": str(self.source),
                "output_dir": str(self.output_dir),
                "now": _utc(self.now),
            }
        )


@dataclass(frozen=True, slots=True)
class ModernizationRequest:
    """One old file to make a modern one of.

    Attributes:
        source: The old file, absolute, which is only read.
        output_dir: The folder to write in, absolute. The new file has the old one's name with a
            modern extension.
        now: The time of the run.
    """

    source: Path
    output_dir: Path
    now: datetime

    def to_json(self) -> str:
        """The request as the helper reads it."""
        return json.dumps(
            {
                "action": DocumentHelperAction.MODERNIZE,
                "source": str(self.source),
                "output_dir": str(self.output_dir),
                "now": _utc(self.now),
            }
        )


@dataclass(frozen=True, slots=True)
class ReplacedFont:
    """A font the document names and the one its text was drawn with."""

    wanted: str
    used: str


@dataclass(frozen=True, slots=True)
class Omission:
    """Something of the document that is not in the output.

    Attributes:
        kind: What it is, such as ``chart`` or ``picture``.
        reason: Why it was left out, as a sentence.
        unit: What ``places`` names.
        places: The pages, sheets or slides it is on; empty when that is not known.
    """

    kind: str
    reason: str
    unit: OmissionPlace
    places: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """The omission as the wire, a render's manifest and a document's answer have it."""
        return {
            "kind": self.kind,
            "reason": self.reason,
            "unit": self.unit.value,
            "places": list(self.places),
        }


@dataclass(frozen=True, slots=True)
class Lost:
    """Something of an old file that is not in the modern copy of it.

    Attributes:
        kind: What it is.
        count: How many.
        message: It said in English, with the count and without its places.
        unit: What ``places`` names; nothing for what has no place.
        places: The sheets or slides it is on.
    """

    kind: LostKind
    count: int
    message: str
    unit: OmissionPlace | None
    places: tuple[str, ...]

    def to_json(self) -> dict[str, Any]:
        """The loss as the wire, a tool's result and the app have it."""
        return {
            "kind": self.kind.value,
            "count": self.count,
            "message": self.message,
            "unit": self.unit.value if self.unit else None,
            "places": list(self.places),
        }


@dataclass(frozen=True, slots=True)
class SheetPages:
    """A sheet of a workbook and how many pages of the PDF it takes; the sheets are in order."""

    name: str
    pages: int


@dataclass(frozen=True, slots=True)
class DocumentHelperResult:
    """The output of one run.

    Attributes:
        output: The file it wrote.
        helper_version: The version of the helper.
        library_version: The version of ``ooxml-core`` in it.
        pages: The pages of the PDF; nothing for a recalculated workbook.
        sheets: The printed sheets of a workbook, for a PDF of one.
        replaced_fonts: The fonts that are not on this computer.
        omitted: What is missing from the output.
        missing_characters: Characters none of the fonts has, drawn as a question mark.
        notes: What may look different from Office, as sentences.
        not_carried_over: What a modern copy lacks of the old file it was made of.
    """

    output: Path
    helper_version: str
    library_version: str
    pages: int | None = None
    sheets: tuple[SheetPages, ...] = ()
    replaced_fonts: tuple[ReplacedFont, ...] = ()
    omitted: tuple[Omission, ...] = ()
    missing_characters: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    not_carried_over: tuple[Lost, ...] = ()

    @property
    def converter(self) -> str:
        """The name a record keeps of what made the output."""
        return f"document-helper {self.helper_version}"


def helper_command(node: Path, program: Path) -> list[str]:
    """The command of one run, which then reads its request from standard input.

    Args:
        node: The managed Node.js.
        program: ``document-helper.mjs``.

    Raises:
        DocumentHelperError: One of the two is not there.
    """
    for path, name in ((node, "Node.js"), (program, "The documents helper")):
        if not path.is_file():
            raise DocumentHelperError(
                DocumentHelperReason.HELPER_MISSING, f"{name} is not installed at {path}."
            )
    return [str(node), str(program)]


#: What ``env``, a shell, ``sandbox-exec`` and CLIO's launchers end with when they cannot start the
#: program they were given. The helper itself ends with none of them.
_NOT_STARTED_CODES = frozenset({71, 126, 127})


def _said(stderr: str) -> str:
    """The end of what a run wrote on standard error, for the message about it."""
    lines = [line.strip() for line in stderr.splitlines() if line.strip()]
    return f" It said: {' '.join(lines[-5:])[-600:]}" if lines else " It said nothing about why."


def read_answer(stdout: str, returncode: int, stderr: str = "") -> DocumentHelperResult:
    """The answer of a run that has ended.

    Args:
        stdout: Everything it wrote on standard output.
        returncode: Its exit code.
        stderr: What it, or what was to start it, wrote on standard error.

    Returns:
        What it made.

    Raises:
        DocumentHelperError: It made nothing, with the reason it gave, or
            ``HELPER_NOT_STARTED`` when its launcher could not run it, or ``HELPER_STOPPED``
            when it ended before it answered. The last two say what was written about it.
    """
    lines = stdout.splitlines()
    try:
        answer = json.loads(lines[-1]) if lines else None
    except ValueError:
        answer = None
    if returncode != 0 or not isinstance(answer, dict) or "ok" not in answer:
        if returncode in _NOT_STARTED_CODES:
            raise DocumentHelperError(
                DocumentHelperReason.HELPER_NOT_STARTED,
                f"The documents helper could not be started (code {returncode}).{_said(stderr)}",
            )
        raise DocumentHelperError(
            DocumentHelperReason.HELPER_STOPPED,
            f"The documents helper ended with code {returncode} and gave no answer.{_said(stderr)}",
        )
    if not answer["ok"]:
        raise DocumentHelperError(DocumentHelperReason(answer["reason"]), answer["message"])
    return DocumentHelperResult(
        output=Path(answer["output"]),
        helper_version=answer["helper_version"],
        library_version=answer["library_version"],
        pages=answer["pages"],
        sheets=tuple(SheetPages(**sheet) for sheet in answer["sheets"]),
        replaced_fonts=tuple(ReplacedFont(**font) for font in answer["replaced_fonts"]),
        omitted=tuple(
            Omission(
                kind=entry["kind"],
                reason=entry["reason"],
                unit=OmissionPlace(entry["unit"]),
                places=tuple(entry["places"]),
            )
            for entry in answer["omitted"]
        ),
        missing_characters=tuple(answer["missing_characters"]),
        notes=tuple(answer["notes"]),
        not_carried_over=tuple(
            Lost(
                kind=LostKind(entry["kind"]),
                count=entry["count"],
                message=entry["message"],
                unit=OmissionPlace(entry["unit"]) if entry["unit"] else None,
                places=tuple(entry["places"]),
            )
            for entry in answer.get("not_carried_over", ())
        ),
    )


def _utc(moment: datetime) -> str:
    """A time as the wire has it; one without a zone is this computer's."""
    return moment.astimezone(timezone.utc).isoformat(timespec="milliseconds")
