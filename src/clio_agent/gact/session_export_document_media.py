"""Omit attached source-document content from portable session exports.

Sharing a conversation about a licensed or paywalled document should keep the
transcript, tool activity, science log, and interactive app captures while
replacing rendered document pages, extracted document figures, and copied runs
of source-document text with short placeholders naming the document and page.
"""

from __future__ import annotations

import base64
import hashlib
import html
import json
import os
import re
import tempfile
import unicodedata
import xml.etree.ElementTree as ET
import zipfile
from collections import OrderedDict
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote, urlsplit

from clio_agent.gact.view_pdf_tool import resolved_view_pdf_pages
from clio_agent.gact.viewed_media import MANAGED_REFERENCE
from clio_agent.platform_paths import path_is_within, win_extended_path
from clio_agent.tools.servers.shell_spill_store import spill_directory

if TYPE_CHECKING:
    from fastapi import FastAPI

_DOCUMENT_EXTENSIONS = frozenset(
    {
        ".pdf",
        ".docx",
        ".doc",
        ".pptx",
        ".ppt",
        ".xlsx",
        ".xls",
        ".odt",
        ".odp",
        ".ods",
        ".epub",
        ".djvu",
        ".rtf",
        ".tex",
        ".dvi",
        ".ps",
        ".eps",
    }
)
_TEXT_ATTACHMENT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".rst",
        ".html",
        ".htm",
        ".xml",
    }
)
_SCRUBBABLE_ARCHIVE_TEXT_EXTENSIONS = frozenset(
    {
        ".txt",
        ".md",
        ".rst",
        ".json",
        ".jsonl",
        ".yaml",
        ".yml",
        ".toml",
        ".csv",
        ".tsv",
        ".html",
        ".htm",
        ".xml",
        ".tex",
        ".py",
        ".log",
    }
)
_IMAGE_EXTENSIONS = frozenset(
    {
        ".png",
        ".jpg",
        ".jpeg",
        ".webp",
        ".gif",
        ".bmp",
        ".tif",
        ".tiff",
        ".svg",
    }
)
_SKIP_SCAN_DIRS = frozenset(
    {
        ".git",
        ".venv",
        "node_modules",
        "__pycache__",
        ".clio",
        "wasm",
        "web",
        "dist",
        "build",
    }
)
_GENERIC_DOC_STEMS = frozenset({"document", "source", "input", "file", "manuscript", "article"})
_DERIVED_DOC_PREFIXES = ("annotated", "highlighted", "marked", "redacted")
_BROWSER_COMMENT_KINDS = frozenset({"browser-page", "a2ui-surface", "mcp-app", "agent-answer"})
_WRITE_TOOL_NAMES = frozenset(
    {
        "fs_write_file",
        "write_file",
        "create_artifact",
    }
)
_STRUCTURAL_DICT_KEYS = frozenset(
    {
        "id",
        "session_id",
        "parent_session_id",
        "workspace_id",
        "call_id",
        "event_id",
        "span_id",
        "turn_id",
        "artifact_id",
        "type",
        "event_type",
        "role",
        "status",
        "sha256",
        "snapshot_sha256",
        "uri",
        "mime_type",
        "media_type",
        "created_at",
        "updated_at",
        "timestamp",
        "schema",
    }
)

_PASSAGE_MIN_WORDS = 12
_PASSAGE_MIN_ALPHA_WORDS = 6
_PASSAGE_MIN_ALPHA_CHARS = 20
_MAX_TEXT_EXTRACT_BYTES = 32 * 1024 * 1024
_MAX_DOC_CACHE_ENTRIES = 64

_PAGE_RE = re.compile(r"^(?:page|pg|p)[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_BARE_PAGE_RE = re.compile(r"^0*([1-9]\d{0,3})$")
_TRAILING_PAGE_RE = re.compile(
    r"(?:^|[-_.])(?:page|paper|pg|doc|document)[-_.]*0*([1-9]\d{0,3})$",
    re.IGNORECASE,
)
_SLIDE_RE = re.compile(r"^(?:slide|sheet)[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_CONTACT_RE = re.compile(r"^contact[-_]?0*sheet[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_FIGURE_RE = re.compile(r"^(?:fig(?:ure)?)[-_.]?0*([1-9]\d*[a-z]?)(?:[-_.].*)?$", re.IGNORECASE)
_HEX_STEM_RE = re.compile(r"^[0-9a-f]{12,64}$", re.IGNORECASE)
_DOC_RENDER_MARKERS = (
    "fitz.",
    "import fitz",
    "pymupdf",
    "pypdfium2",
    "pdfdocument",
    "pdfreader",
    "pdf2image",
    "pdftoppm",
    "pdfimages",
    "arxiv.org/src/",
    "arxiv.org/pdf/",
)
_PLOT_LIBRARY_MARKERS = (
    "matplotlib",
    "plt.savefig",
    "fig.savefig",
    "plotly",
)
_IMG_PATH_IN_TEXT_RE = re.compile(
    r"""(?P<path>(?:[A-Za-z]:[\\/]|/)(?:[^\r\n"'`<>|*?]+?\.(?:png|jpe?g|webp|gif|bmp|tiff?)))""",
    re.IGNORECASE,
)
_DIR_PATH_IN_TEXT_RE = re.compile(
    r"""(?P<path>(?:[A-Za-z]:[\\/]|/)[^\r\n"'`<>|*?]{4,240})""",
)
_DATA_IMAGE_RE = re.compile(r"^data:image/[a-z0-9.+-]+;base64,", re.IGNORECASE)
_DEHYPHEN_RE = re.compile(
    r"([A-Za-z])-\s*(?:(?:\\+r)?\\+n|\r?\n)(?:[ \t]*\d{1,6}(?:\t|\\+t))?\s*([a-z])"
)
_HTML_TAG_RE = re.compile(r"<[^>]+>")
_SLIDE_XML_RE = re.compile(r"^ppt/slides/slide(\d+)\.xml$", re.IGNORECASE)
_DOC_PATH_IN_TEXT_RE = re.compile(
    r"""(?P<path>(?:[A-Za-z]:[\\/]|/)(?:[^\r\n"'`<>|*?]+?\.(?:pdf|docx|pptx|xlsx|odt|epub|rtf|tex)))""",
    re.IGNORECASE,
)
_ESCAPE_OR_WORD_RE = re.compile(
    r"""(?:\A|\r?\n|(?:\\+r)?\\+n)[ \t]*\d{1,6}(?:\t|\\+t)"""
    r"""|\\+(?:u[0-9a-fA-F]{4}|x[0-9a-fA-F]{2}|[nrtbfv'"])|\\+|([^\W_]+(?:\u00ad[^\W_]+)*)""",
    re.UNICODE,
)
_BINARY_BASE64_PREFIXES = (
    "iVBOR",  # PNG
    "/9j/",  # JPEG
    "R0lGOD",  # GIF
    "UklGR",  # WebP
    "JVBERi",  # PDF
    "UEsDB",  # ZIP/DOCX/XLSX/PARQUET
    "PAR1",
)

_DOC_UNITS_CACHE: OrderedDict[tuple[str, int, int], list[tuple[str, int, str]]] = OrderedDict()


@dataclass(frozen=True)
class OmittedDocumentRender:
    """Metadata describing one omitted document-derived image, preview, or file."""

    document: str
    page: str
    placeholder: str
    source_path: str = ""
    reason: str = "document_render_omitted"
    is_image: bool = True

    def omission_entry(
        self,
        *,
        session_id: str | None = None,
        path: str | None = None,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "reason": self.reason,
            "document": self.document,
            "page": self.page,
            "placeholder": self.placeholder,
        }
        if session_id:
            entry["session_id"] = session_id
        if path or self.source_path:
            entry["path"] = path or self.source_path
        if artifact_id:
            entry["artifact_id"] = artifact_id
        return entry


@dataclass
class _IndexedStream:
    doc_idx: int
    document: str
    unit_prefix: str
    tokens: list[str]
    units: list[int]


@dataclass
class _PassageSpan:
    token_start: int
    token_end: int
    char_start: int
    char_end: int
    doc_idx: int
    document: str
    unit_prefix: str
    start_unit: int
    end_unit: int
    signature: tuple[str, int, int, tuple[str, ...], tuple[str, ...]]


def _clean_doc_label(document: str) -> str:
    cleaned = re.sub(r'[\r\n\t"\\`]+', " ", document).strip()
    return cleaned or "attached document"


def format_pages_label(pages: list[int] | tuple[int, ...]) -> str:
    """Format 1-based page numbers compactly."""
    clean = sorted({int(p) for p in pages if isinstance(p, int) and p > 0})
    if not clean:
        return "all pages"
    if len(clean) == 1:
        return f"page {clean[0]}"
    if clean[-1] - clean[0] + 1 == len(clean):
        return f"pages {clean[0]}-{clean[-1]}"
    joined = ", ".join(str(p) for p in clean[:6])
    if len(clean) > 6:
        joined += f", ... ({len(clean)} pages)"
    return f"pages {joined}"


def build_placeholder(document: str, page: str) -> str:
    """Construct the short human-readable placeholder for an omitted render."""
    doc_label = _clean_doc_label(document)
    page_label = page.strip()
    if page_label:
        return f"Document image omitted ({doc_label}, {page_label})"
    return f"Document image omitted ({doc_label})"


def build_document_file_placeholder(document: str) -> str:
    """Construct the placeholder for an omitted source or derived document file."""
    return f"Attached document omitted ({_clean_doc_label(document)})"


def build_passage_placeholder(
    document: str, unit_prefix: str, start_unit: int, end_unit: int
) -> str:
    """Construct the placeholder for an omitted copied passage."""
    doc_label = _clean_doc_label(document)
    if unit_prefix == "p." and start_unit > 0:
        loc = f"p. {start_unit}" if end_unit <= start_unit else f"pp. {start_unit}-{end_unit}"
        return f"Passage from {doc_label}, {loc}, omitted"
    if unit_prefix and start_unit > 0:
        loc = (
            f"{unit_prefix} {start_unit}"
            if end_unit <= start_unit
            else f"{unit_prefix}s {start_unit}-{end_unit}"
        )
        return f"Passage from {doc_label}, {loc}, omitted"
    return f"Passage from {doc_label} omitted"


def _norm_path(raw: str | Path) -> str:
    value = str(raw).removeprefix("\\\\?\\").replace("\\", "/")
    if len(value) > 1 and value[1] == ":":
        return value[0].lower() + value[1:]
    return value


def _is_app_capture_path(raw: str) -> bool:
    norm = _norm_path(raw).lower()
    if "/browser/screenshots/" in norm or "/a2ui/" in norm:
        return True
    name = norm.rsplit("/", 1)[-1]
    if name.startswith(("127.0.0.1-", "localhost-", "0.0.0.0-")):
        return True
    return False


def _file_sha256(path: Path) -> str | None:
    try:
        extended = Path(win_extended_path(path))
        if not extended.is_file():
            return None
        digest = hashlib.sha256()
        with extended.open("rb") as handle:
            for chunk in iter(lambda: handle.read(1024 * 1024), b""):
                digest.update(chunk)
        return digest.hexdigest()
    except OSError:
        return None


def _choose_primary_document(
    candidates: list[Path], sha_to_root_name: Mapping[str, str]
) -> tuple[str, Path | None]:
    """Pick the most informative document filename in a directory."""
    if not candidates:
        return ("", None)

    def rank(item: Path) -> tuple[int, int, int, int, str]:
        stem = item.stem.lower()
        ext_priority = 0 if item.suffix.lower() == ".pdf" else 1
        derived = 1 if stem.startswith(_DERIVED_DOC_PREFIXES) else 0
        hex_hash = 1 if _HEX_STEM_RE.match(stem) else 0
        generic = 1 if stem in _GENERIC_DOC_STEMS else 0
        return (derived, hex_hash, generic, ext_priority, item.name.lower())

    ordered = sorted(candidates, key=rank)
    best = ordered[0]
    best_stem = best.stem.lower()
    if (
        best_stem in _GENERIC_DOC_STEMS
        or best_stem.startswith(_DERIVED_DOC_PREFIXES)
        or _HEX_STEM_RE.match(best_stem)
    ):
        sha = _file_sha256(best)
        if sha and sha in sha_to_root_name:
            return (sha_to_root_name[sha], best)
    return (best.name, best)


def _pdf_figure_pages(pdf_path: Path) -> dict[str, int]:
    """Best-effort map from figure number ('2') to 1-based page in a PDF."""
    mapping: dict[str, int] = {}
    try:
        from pypdf import PdfReader  # noqa: PLC0415

        reader = PdfReader(str(Path(win_extended_path(pdf_path))))
        pattern = re.compile(r"\bfig(?:ure|\.)?\s*([1-9]\d*[a-z]?)\b", re.IGNORECASE)
        for index, page in enumerate(reader.pages, start=1):
            text = page.extract_text() or ""
            for match in pattern.finditer(text):
                key = match.group(1).lower()
                mapping.setdefault(key, index)
    except Exception:
        return mapping
    return mapping


def _extract_pdf_units(extended: Path) -> list[tuple[str, int, str]]:
    from pypdf import PdfReader  # noqa: PLC0415

    reader = PdfReader(str(extended))
    return [
        ("p.", idx, page.extract_text() or "") for idx, page in enumerate(reader.pages, start=1)
    ]


def _extract_docx_units(extended: Path) -> list[tuple[str, int, str]]:
    with zipfile.ZipFile(extended) as zf:
        raw_xml = zf.read("word/document.xml")
    root = ET.fromstring(raw_xml)
    page_no = 1
    current: list[str] = []
    units: list[tuple[str, int, str]] = []
    w_ns = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"
    for elem in root.iter():
        tag = elem.tag
        if tag == f"{w_ns}t" and elem.text:
            current.append(elem.text)
        elif tag == f"{w_ns}p":
            current.append("\n")
        elif tag == f"{w_ns}lastRenderedPageBreak" or (
            tag == f"{w_ns}br" and elem.attrib.get(f"{w_ns}type") == "page"
        ):
            joined = "".join(current).strip()
            if joined:
                units.append(("p.", page_no, joined))
            current = []
            page_no += 1
    tail = "".join(current).strip()
    if tail or not units:
        units.append(("p.", page_no, tail))
    return units


def _extract_pptx_units(extended: Path) -> list[tuple[str, int, str]]:
    slides: list[tuple[int, str]] = []
    with zipfile.ZipFile(extended) as zf:
        for name in zf.namelist():
            match = _SLIDE_XML_RE.match(name)
            if not match:
                continue
            slide_no = int(match.group(1))
            root = ET.fromstring(zf.read(name))
            texts = [el.text for el in root.iter() if el.text and el.tag.endswith("}t")]
            slides.append((slide_no, " ".join(texts)))
    slides.sort(key=lambda item: item[0])
    return [("slide", slide_no, text) for slide_no, text in slides]


def _extract_xlsx_units(extended: Path) -> list[tuple[str, int, str]]:
    import openpyxl  # noqa: PLC0415

    wb = openpyxl.load_workbook(str(extended), read_only=True, data_only=True)
    units: list[tuple[str, int, str]] = []
    try:
        for idx, sheet in enumerate(wb.worksheets, start=1):
            cells: list[str] = []
            for row in sheet.iter_rows(values_only=True):
                for val in row:
                    if isinstance(val, str) and val.strip():
                        cells.append(val.strip())
            if cells:
                units.append(("sheet", idx, "\n".join(cells)))
    finally:
        wb.close()
    return units


def _extract_odf_units(extended: Path) -> list[tuple[str, int, str]]:
    with zipfile.ZipFile(extended) as zf:
        root = ET.fromstring(zf.read("content.xml"))
    return [("p.", 1, " ".join(t.strip() for t in root.itertext() if t.strip()))]


def _extract_epub_units(extended: Path) -> list[tuple[str, int, str]]:
    units: list[tuple[str, int, str]] = []
    with zipfile.ZipFile(extended) as zf:
        names = [
            n
            for n in sorted(zf.namelist())
            if Path(n).suffix.lower() in {".xhtml", ".html", ".htm"}
        ]
        for idx, name in enumerate(names, start=1):
            raw = zf.read(name).decode("utf-8", errors="replace")
            stripped = html.unescape(_HTML_TAG_RE.sub(" ", raw))
            if stripped.strip():
                units.append(("section", idx, stripped))
    return units


def _extract_document_units(path: Path) -> list[tuple[str, int, str]]:
    """Extract paginated or sectioned text units from a source document."""
    try:
        extended = Path(win_extended_path(path))
        st = extended.stat()
    except OSError:
        return []
    if st.st_size <= 0 or st.st_size > _MAX_TEXT_EXTRACT_BYTES:
        return []

    cache_key = (_norm_path(path), st.st_mtime_ns, st.st_size)
    cached = _DOC_UNITS_CACHE.get(cache_key)
    if cached is not None:
        _DOC_UNITS_CACHE.move_to_end(cache_key)
        return cached

    suffix = path.suffix.lower()
    units: list[tuple[str, int, str]] = []
    try:
        if suffix == ".pdf":
            units = _extract_pdf_units(extended)
        elif suffix == ".docx":
            units = _extract_docx_units(extended)
        elif suffix == ".pptx":
            units = _extract_pptx_units(extended)
        elif suffix == ".xlsx":
            units = _extract_xlsx_units(extended)
        elif suffix in {".odt", ".odp", ".ods"}:
            units = _extract_odf_units(extended)
        elif suffix == ".epub":
            units = _extract_epub_units(extended)
        elif suffix in {".rtf", ".tex", *_TEXT_ATTACHMENT_EXTENSIONS}:
            raw = extended.read_bytes().decode("utf-8", errors="replace")
            if suffix in {".html", ".htm", ".xml"}:
                raw = html.unescape(_HTML_TAG_RE.sub(" ", raw))
            units = [("", 0, raw)]
    except Exception:
        units = []

    _DOC_UNITS_CACHE[cache_key] = units
    if len(_DOC_UNITS_CACHE) > _MAX_DOC_CACHE_ENTRIES:
        _DOC_UNITS_CACHE.popitem(last=False)
    return units


def _normalize_unicode_token(raw: str) -> str:
    if raw.isascii():
        low = raw.lower()
        return low if low.isalnum() else "".join(ch for ch in low if ch.isalnum())
    cleaned = unicodedata.normalize("NFKC", raw.replace("\u00ad", "")).casefold()
    return "".join(ch for ch in cleaned if ch.isalnum())


def _normalize_ascii_alpha_token(raw: str) -> str:
    if raw.isascii():
        low = raw.lower()
        return low if low.isalpha() else "".join(ch for ch in low if "a" <= ch <= "z")
    cleaned = unicodedata.normalize("NFKC", raw.replace("\u00ad", "")).casefold()
    return "".join(ch for ch in cleaned if "a" <= ch <= "z")


def _shingle_is_prose(window: tuple[str, ...], *, alpha_only: bool) -> bool:
    if alpha_only:
        alpha_chars = sum(len(tok) for tok in window)
        long_words = sum(1 for tok in window if len(tok) >= 3)
        return alpha_chars >= 28 and long_words >= 4
    alpha_words = 0
    alpha_chars = 0
    for tok in window:
        letters = sum(1 for ch in tok if ch.isalpha())
        if letters > 0:
            alpha_words += 1
            alpha_chars += letters
    return alpha_words >= _PASSAGE_MIN_ALPHA_WORDS and alpha_chars >= _PASSAGE_MIN_ALPHA_CHARS


def _extract_location_label(
    path_str: str,
    *,
    explicit_pages: list[int] | None = None,
    doc_path: Path | None = None,
    figure_page_cache: dict[str, dict[str, int]] | None = None,
) -> str:
    if explicit_pages:
        return format_pages_label(explicit_pages)
    name = Path(path_str.replace("\\", "/")).name
    # Strip stacked image extensions such as fig2.jpg.png -> fig2
    stem = name
    while True:
        suffix = Path(stem).suffix.lower()
        if suffix in _IMAGE_EXTENSIONS or suffix in _DOCUMENT_EXTENSIONS:
            stem = Path(stem).stem
        else:
            break

    if match := _PAGE_RE.match(stem):
        return f"page {int(match.group(1))}"
    if match := _TRAILING_PAGE_RE.search(stem):
        return f"page {int(match.group(1))}"
    if match := _SLIDE_RE.match(stem):
        return f"slide {int(match.group(1))}"
    if match := _CONTACT_RE.match(stem):
        return f"contact sheet {int(match.group(1))}"
    norm_full = _norm_path(path_str).lower()
    if (doc_path is not None or "/pages/" in norm_full) and (match := _BARE_PAGE_RE.match(stem)):
        return f"page {int(match.group(1))}"
    if match := _FIGURE_RE.match(stem):
        fig_id = match.group(1).lower()
        if doc_path is not None and doc_path.suffix.lower() == ".pdf":
            cache_key = _norm_path(doc_path)
            if figure_page_cache is not None:
                fig_map = figure_page_cache.get(cache_key)
                if fig_map is None:
                    fig_map = _pdf_figure_pages(doc_path)
                    figure_page_cache[cache_key] = fig_map
            else:
                fig_map = _pdf_figure_pages(doc_path)
            if fig_id in fig_map:
                return f"page {fig_map[fig_id]} (figure {fig_id})"
        return f"figure {fig_id}"
    if "/scratch/" in norm_full or "/.tmp" in norm_full or "/temp/" in norm_full:
        return "rendered view"
    return stem or "rendered view"


class DocumentRenderIndex:
    """Session-tree index of attached/read source documents, passages, and renders."""

    def __init__(self, app: FastAPI, transcript: Mapping[str, Any]) -> None:
        self._roots_by_wid: dict[str, list[Path]] = {}
        self._root_docs_by_wid: dict[str, list[str]] = {}
        self._dir_docs: dict[str, tuple[str, Path | None]] = {}
        self._by_norm_path: dict[str, OmittedDocumentRender] = {}
        self._by_sha: dict[str, OmittedDocumentRender] = {}
        self._by_spill_file: dict[tuple[str, str], OmittedDocumentRender] = {}
        self._by_call_id: dict[str, OmittedDocumentRender] = {}
        self._doc_file_by_norm_path: dict[str, OmittedDocumentRender] = {}
        self._doc_file_by_sha: dict[str, OmittedDocumentRender] = {}
        self._doc_path_by_name: dict[str, Path] = {}
        self._figure_page_cache: dict[str, dict[str, int]] = {}

        self._ordered_documents: list[str] = []
        self._streams: list[_IndexedStream] = []
        self._alnum_shingles: dict[tuple[str, ...], list[tuple[int, int]]] = {}
        self._alpha_shingles: dict[tuple[str, ...], list[tuple[int, int]]] = {}
        self._ascii_alpha_shingles: dict[tuple[str, ...], list[tuple[int, int]]] = {}
        self._token_vocab: set[str] = set()
        self._text_cache: dict[str, str] = {}
        self._passage_hits_by_doc: dict[str, set[tuple[Any, ...]]] = {}
        self._image_hits_by_doc: dict[str, set[str]] = {}
        self._placeholder_guard_re = re.compile(
            r"Passage from [^\r\n\t\\]{1,120}?(?:, (?:pp?\.|slides?|sheets?|sections?) [0-9-]+)?,? omitted"
        )
        self._build(app, transcript)

    @property
    def has_passage_index(self) -> bool:
        return bool(self._streams)

    def _register_document_name(self, doc_name: str) -> None:
        clean = _clean_doc_label(doc_name)
        if clean and clean not in self._ordered_documents:
            self._ordered_documents.append(clean)

    def record_omitted_image(self, info: OmittedDocumentRender, *, key: str) -> None:
        if not info.is_image:
            return
        doc_name = _clean_doc_label(info.document)
        self._register_document_name(doc_name)
        dedup_key = (
            info.page
            if info.page and info.page not in {"rendered view", "rendered page", "commented page"}
            else (_norm_path(info.source_path) if info.source_path else key)
        )
        self._image_hits_by_doc.setdefault(doc_name, set()).add(dedup_key)

    def document_omission_summary(self) -> dict[str, Any]:
        all_docs = list(self._ordered_documents)
        for doc_name in sorted(set(self._passage_hits_by_doc) | set(self._image_hits_by_doc)):
            if doc_name not in all_docs:
                all_docs.append(doc_name)
        rows: list[dict[str, Any]] = []
        total_passages = 0
        total_images = 0
        for doc_name in all_docs:
            p_count = len(self._passage_hits_by_doc.get(doc_name, ()))
            i_count = len(self._image_hits_by_doc.get(doc_name, ()))
            if p_count == 0 and i_count == 0:
                continue
            rows.append(
                {
                    "document": doc_name,
                    "passages": p_count,
                    "images": i_count,
                }
            )
            total_passages += p_count
            total_images += i_count
        return {
            "documents": rows,
            "total_passages": total_passages,
            "total_images": total_images,
        }

    def _workspace_roots(self, app: FastAPI, wid: str) -> list[Path]:
        if wid in self._roots_by_wid:
            return self._roots_by_wid[wid]
        ws = app.state.workspaces.get(wid) if getattr(app.state, "workspaces", None) else None
        if ws is None:
            self._roots_by_wid[wid] = []
            return []
        config_map = getattr(ws, "config", None) or {}
        values = [ws.root_path, *(config_map.get("granted_write_roots", []) or [])]
        roots = list(dict.fromkeys(Path(p).resolve() for p in values if str(p).strip()))
        self._roots_by_wid[wid] = roots
        return roots

    def _default_document_for_workspace(self, wid: str) -> str:
        root_docs = self._root_docs_by_wid.get(wid) or []
        if root_docs:
            return root_docs[0]
        for dir_key, (doc_name, _) in self._dir_docs.items():
            for root in self._roots_by_wid.get(wid, ()):
                if dir_key.startswith(_norm_path(root)) and doc_name:
                    return doc_name
        if self._ordered_documents:
            return self._ordered_documents[0]
        return "attached document"

    def _register_document_file(self, doc_name: str, path: Path | None) -> None:
        clean = _clean_doc_label(doc_name)
        self._register_document_name(clean)
        if path is None:
            return
        self._doc_path_by_name.setdefault(clean, path)
        display = str(path).removeprefix("\\\\?\\")
        info = OmittedDocumentRender(
            document=clean,
            page="source document",
            placeholder=build_document_file_placeholder(clean),
            source_path=display,
            reason="document_content_omitted",
            is_image=False,
        )
        self._doc_file_by_norm_path[_norm_path(display)] = info
        try:
            resolved = Path(display).resolve()
            self._doc_file_by_norm_path[_norm_path(resolved)] = info
        except OSError:
            pass
        sha = _file_sha256(path)
        if sha:
            self._doc_file_by_sha.setdefault(sha, info)

    def _add_token_stream(
        self,
        *,
        doc_idx: int,
        doc_name: str,
        unit_prefix: str,
        tokens: list[str],
        units: list[int],
        shingle_table: dict[tuple[str, ...], list[tuple[int, int]]],
        alpha_only: bool,
    ) -> None:
        if len(tokens) < _PASSAGE_MIN_WORDS:
            return
        self._token_vocab.update(tokens)
        stream_idx = len(self._streams)
        self._streams.append(
            _IndexedStream(
                doc_idx=doc_idx,
                document=doc_name,
                unit_prefix=unit_prefix,
                tokens=tokens,
                units=units,
            )
        )
        limit = len(tokens) - _PASSAGE_MIN_WORDS + 1
        for pos in range(limit):
            window = tuple(tokens[pos : pos + _PASSAGE_MIN_WORDS])
            if not _shingle_is_prose(window, alpha_only=alpha_only):
                continue
            bucket = shingle_table.setdefault(window, [])
            if len(bucket) < 8:
                bucket.append((stream_idx, pos))

    def _matching_existing_document(self, units: list[tuple[str, int, str]]) -> str | None:
        if not self._alpha_shingles:
            return None
        sample_tokens: list[str] = []
        for _prefix, _num, text in units:
            dehyph = _DEHYPHEN_RE.sub(r"\1\2", text)
            for match in _ESCAPE_OR_WORD_RE.finditer(dehyph):
                raw_word = match.group(1)
                if raw_word and len(raw_word) <= 80:
                    tok = _normalize_unicode_token(raw_word)
                    if tok and any(ch.isalpha() for ch in tok):
                        sample_tokens.append(tok)
            if len(sample_tokens) >= 600:
                break
        if len(sample_tokens) < _PASSAGE_MIN_WORDS:
            return None
        checked = 0
        hits_by_doc: dict[str, int] = {}
        step = max(1, (len(sample_tokens) - _PASSAGE_MIN_WORDS) // 40)
        for pos in range(0, len(sample_tokens) - _PASSAGE_MIN_WORDS + 1, step):
            window = tuple(sample_tokens[pos : pos + _PASSAGE_MIN_WORDS])
            if not _shingle_is_prose(window, alpha_only=True):
                continue
            checked += 1
            entries = self._alpha_shingles.get(window)
            if entries:
                matched_doc = self._streams[entries[0][0]].document
                hits_by_doc[matched_doc] = hits_by_doc.get(matched_doc, 0) + 1
        if checked >= 3 and hits_by_doc:
            best_doc, best_hits = max(hits_by_doc.items(), key=lambda kv: kv[1])
            if best_hits / checked >= 0.45:
                return best_doc
        return None

    def _index_document_units(
        self,
        doc_name: str,
        units: list[tuple[str, int, str]],
        *,
        source_path: Path | None = None,
        deduplicate_derived: bool = False,
    ) -> None:
        if not units:
            return
        if deduplicate_derived:
            existing_doc = self._matching_existing_document(units)
            if existing_doc is not None:
                self._register_document_file(existing_doc, source_path)
                return

        clean_name = _clean_doc_label(doc_name)
        self._register_document_file(clean_name, source_path)
        doc_idx = self._ordered_documents.index(clean_name)
        unit_prefix = next((u[0] for u in units if u[0]), "")

        raw_tokens: list[str] = []
        raw_units: list[int] = []
        dehyph_tokens: list[str] = []
        dehyph_units: list[int] = []
        alpha_tokens: list[str] = []
        alpha_units: list[int] = []
        ascii_tokens: list[str] = []
        ascii_units: list[int] = []

        for _uprefix, unum, page_text in units:
            if not page_text:
                continue
            for match in re.finditer(r"[^\W_]+(?:\u00ad[^\W_]+)*", page_text, re.UNICODE):
                raw_word = match.group(0)
                if len(raw_word) > 80:
                    continue
                tok = _normalize_unicode_token(raw_word)
                if tok:
                    raw_tokens.append(tok)
                    raw_units.append(unum)

            dehyph = _DEHYPHEN_RE.sub(r"\1\2", page_text)
            for match in re.finditer(r"[^\W_]+(?:\u00ad[^\W_]+)*", dehyph, re.UNICODE):
                raw_word = match.group(0)
                if len(raw_word) > 80:
                    continue
                tok = _normalize_unicode_token(raw_word)
                if tok:
                    dehyph_tokens.append(tok)
                    dehyph_units.append(unum)
                    if any(ch.isalpha() for ch in tok):
                        alpha_tokens.append(tok)
                        alpha_units.append(unum)
                ascii_tok = _normalize_ascii_alpha_token(raw_word)
                if ascii_tok:
                    ascii_tokens.append(ascii_tok)
                    ascii_units.append(unum)

        self._add_token_stream(
            doc_idx=doc_idx,
            doc_name=clean_name,
            unit_prefix=unit_prefix,
            tokens=raw_tokens,
            units=raw_units,
            shingle_table=self._alnum_shingles,
            alpha_only=False,
        )
        self._add_token_stream(
            doc_idx=doc_idx,
            doc_name=clean_name,
            unit_prefix=unit_prefix,
            tokens=dehyph_tokens,
            units=dehyph_units,
            shingle_table=self._alnum_shingles,
            alpha_only=False,
        )
        self._add_token_stream(
            doc_idx=doc_idx,
            doc_name=clean_name,
            unit_prefix=unit_prefix,
            tokens=alpha_tokens,
            units=alpha_units,
            shingle_table=self._alpha_shingles,
            alpha_only=True,
        )
        self._add_token_stream(
            doc_idx=doc_idx,
            doc_name=clean_name,
            unit_prefix=unit_prefix,
            tokens=ascii_tokens,
            units=ascii_units,
            shingle_table=self._ascii_alpha_shingles,
            alpha_only=True,
        )

    def _record_manifest_payload(self, payload: Mapping[str, Any]) -> str:
        if payload.get("schema") != "clio.document-preparation.v1":
            return ""
        source = str(payload.get("source") or payload.get("pdf") or "")
        doc_name = ""
        if source:
            src_norm = _norm_path(source)
            if src_norm in self._doc_file_by_norm_path:
                doc_name = self._doc_file_by_norm_path[src_norm].document
            else:
                src_sha = _file_sha256(Path(source))
                if src_sha and src_sha in self._doc_file_by_sha:
                    doc_name = self._doc_file_by_sha[src_sha].document
            if not doc_name:
                doc_name = Path(source.replace("\\", "/")).name
        if not doc_name:
            doc_name = "attached document"
        self._register_document_name(doc_name)
        for item in payload.get("images") or ():
            if not isinstance(item, Mapping):
                continue
            page_num = item.get("page")
            page_label = (
                f"page {int(page_num)}"
                if isinstance(page_num, int) and page_num > 0
                else "rendered page"
            )
            img_path = str(item.get("path") or "")
            info = OmittedDocumentRender(
                document=doc_name,
                page=page_label,
                placeholder=build_placeholder(doc_name, page_label),
                source_path=img_path,
            )
            if img_path:
                self._by_norm_path[_norm_path(img_path)] = info
            sha = str(item.get("sha256") or "")
            if sha:
                self._by_sha[sha] = info
        for sheet in payload.get("contact_sheets") or ():
            if not isinstance(sheet, Mapping):
                continue
            pages = [p for p in (sheet.get("pages") or ()) if isinstance(p, int)]
            page_label = format_pages_label(pages) if pages else "contact sheet"
            sheet_path = str(sheet.get("path") or "")
            info = OmittedDocumentRender(
                document=doc_name,
                page=page_label,
                placeholder=build_placeholder(doc_name, page_label),
                source_path=sheet_path,
            )
            if sheet_path:
                self._by_norm_path[_norm_path(sheet_path)] = info
            sha = str(sheet.get("sha256") or "")
            if sha:
                self._by_sha[sha] = info
        return source

    def _scan_workspace(
        self, wid: str, roots: list[Path]
    ) -> tuple[list[tuple[str, Path]], list[tuple[str, Path]]]:
        sha_to_root_name: dict[str, str] = {}
        root_names: list[str] = []
        primary_docs: list[tuple[str, Path]] = []
        derived_docs: list[tuple[str, Path]] = []

        for root in roots:
            walk_root = Path(win_extended_path(root))
            if not walk_root.is_dir():
                continue
            root_docs: list[Path] = []
            try:
                for child in sorted(walk_root.iterdir()):
                    if (
                        child.is_file()
                        and not child.is_symlink()
                        and child.suffix.lower() in _DOCUMENT_EXTENSIONS
                    ):
                        root_docs.append(child)
                        plain_child = Path(str(child).removeprefix("\\\\?\\"))
                        if not child.stem.lower().startswith(_DERIVED_DOC_PREFIXES):
                            sha = _file_sha256(child)
                            if sha:
                                sha_to_root_name.setdefault(sha, child.name)
                            primary_docs.append((child.name, plain_child))
                        else:
                            derived_docs.append((child.name, plain_child))
            except OSError:
                pass
            if root_docs:
                primary, _ = _choose_primary_document(root_docs, sha_to_root_name)
                if primary and primary not in root_names:
                    root_names.append(primary)

            for directory, dirs, files in os.walk(walk_root, followlinks=False):
                base = Path(directory)
                rel_parts = base.relative_to(walk_root).parts if base != walk_root else ()
                for dname in list(dirs):
                    if dname in _SKIP_SCAN_DIRS or (
                        dname.startswith(".clio-") and dname != ".clio-documents"
                    ):
                        dirs.remove(dname)
                if (
                    len(rel_parts) >= 3
                    and rel_parts[0] == ".tmp"
                    and rel_parts[1] == "clio-documents"
                    and "manifest.json" in files
                ):
                    try:
                        manifest_data = json.loads(
                            (base / "manifest.json").read_text(encoding="utf-8")
                        )
                        if isinstance(manifest_data, Mapping):
                            src = self._record_manifest_payload(manifest_data)
                            if src:
                                src_path = Path(src)
                                if not src_path.is_absolute():
                                    src_path = root / src_path
                                if src_path.is_file() and path_is_within(src_path.resolve(), root):
                                    primary_docs.append((src_path.name, src_path.resolve()))
                    except (OSError, ValueError):
                        pass
                if base == walk_root:
                    continue
                if rel_parts and rel_parts[0].startswith(".") and rel_parts[0] != ".tmp":
                    continue
                doc_files: list[Path] = []
                for fname in sorted(files):
                    if Path(fname).suffix.lower() not in _DOCUMENT_EXTENSIONS:
                        continue
                    f_candidate = base / fname
                    if f_candidate.is_symlink():
                        continue
                    doc_files.append(f_candidate)
                    plain_doc = Path(str(f_candidate).removeprefix("\\\\?\\"))
                    if Path(fname).stem.lower().startswith(_DERIVED_DOC_PREFIXES):
                        derived_docs.append((fname, plain_doc))
                    else:
                        primary_docs.append((fname, plain_doc))
                if doc_files and not (rel_parts and rel_parts[0] == ".tmp"):
                    chosen_name, chosen_path = _choose_primary_document(doc_files, sha_to_root_name)
                    if chosen_name:
                        self._dir_docs[_norm_path(Path(str(base).removeprefix("\\\\?\\")))] = (
                            chosen_name,
                            Path(str(chosen_path).removeprefix("\\\\?\\"))
                            if chosen_path is not None
                            else None,
                        )
        self._root_docs_by_wid[wid] = root_names
        # Index image digests inside subdirectories that hold a source document.
        for _dir_norm, (doc_name, doc_path) in list(self._dir_docs.items()):
            if doc_path is None:
                continue
            doc_dir = Path(win_extended_path(doc_path.parent))
            if not doc_dir.is_dir():
                continue
            for directory, dirs, files in os.walk(doc_dir, followlinks=False):
                for dname in list(dirs):
                    if dname in _SKIP_SCAN_DIRS or dname.startswith("."):
                        dirs.remove(dname)
                base = Path(directory)
                for fname in files:
                    if Path(fname).suffix.lower() not in _IMAGE_EXTENSIONS:
                        continue
                    candidate = base / fname
                    display = Path(str(candidate).removeprefix("\\\\?\\"))
                    if _is_app_capture_path(str(display)):
                        continue
                    sha = _file_sha256(candidate)
                    if not sha:
                        continue
                    page_label = _extract_location_label(
                        str(display),
                        doc_path=doc_path,
                        figure_page_cache=self._figure_page_cache,
                    )
                    info = OmittedDocumentRender(
                        document=doc_name,
                        page=page_label,
                        placeholder=build_placeholder(doc_name, page_label),
                        source_path=str(display),
                    )
                    self._by_norm_path.setdefault(_norm_path(display), info)
                    self._by_sha.setdefault(sha, info)
        return primary_docs, derived_docs

    def _classify_candidate(
        self,
        raw_path: str,
        *,
        wid: str,
        tool_name: str = "",
        descriptor_type: str = "",
        explicit_pages: list[int] | None = None,
        sha256: str = "",
        snapshot_sha256: str = "",
    ) -> OmittedDocumentRender | None:
        if not raw_path and not sha256 and not snapshot_sha256:
            return None
        if raw_path and _is_app_capture_path(raw_path):
            return None

        for digest in (sha256, snapshot_sha256):
            if digest and digest in self._by_sha:
                existing = self._by_sha[digest]
                if raw_path and not existing.source_path:
                    return OmittedDocumentRender(
                        document=existing.document,
                        page=existing.page,
                        placeholder=existing.placeholder,
                        source_path=raw_path,
                        reason=existing.reason,
                        is_image=existing.is_image,
                    )
                return existing
            if digest and digest in self._doc_file_by_sha and tool_name != "view_pdf":
                return self._doc_file_by_sha[digest]

        norm = _norm_path(raw_path) if raw_path else ""
        if norm and norm in self._by_norm_path and tool_name != "view_pdf":
            return self._by_norm_path[norm]

        # Direct paginated document inspection (e.g. view_pdf).
        if (
            tool_name == "view_pdf"
            or descriptor_type == "clio.workspace_pdf.v1"
            or (raw_path and Path(raw_path).suffix.lower() == ".pdf" and explicit_pages is not None)
        ):
            doc_name = Path(
                raw_path.replace("\\", "/")
            ).name or self._default_document_for_workspace(wid)
            page_label = format_pages_label(explicit_pages or [])
            return OmittedDocumentRender(
                document=doc_name,
                page=page_label,
                placeholder=build_placeholder(doc_name, page_label),
                source_path=raw_path,
                reason="document_render_omitted",
                is_image=True,
            )

        if not raw_path:
            return None

        if norm in self._doc_file_by_norm_path:
            return self._doc_file_by_norm_path[norm]

        roots = self._roots_by_wid.get(wid, [])
        resolved: Path | None = None
        candidate_path = Path(raw_path)
        if candidate_path.is_absolute():
            try:
                resolved = candidate_path.resolve()
            except OSError:
                resolved = candidate_path
        elif roots:
            try:
                resolved = (roots[0] / candidate_path).resolve()
            except OSError:
                resolved = roots[0] / candidate_path

        if resolved is not None:
            resolved_norm = _norm_path(resolved)
            if resolved_norm in self._doc_file_by_norm_path:
                return self._doc_file_by_norm_path[resolved_norm]
            if resolved_norm in self._by_norm_path:
                return self._by_norm_path[resolved_norm]

        suffix = Path(raw_path).suffix.lower()
        if suffix not in _IMAGE_EXTENSIONS:
            return None

        if resolved is not None:
            resolved_norm = _norm_path(resolved)
            if "/.tmp/clio-documents/output/" in resolved_norm.lower():
                doc_name = self._default_document_for_workspace(wid)
                page_label = _extract_location_label(
                    raw_path,
                    explicit_pages=explicit_pages,
                    figure_page_cache=self._figure_page_cache,
                )
                return OmittedDocumentRender(
                    document=doc_name,
                    page=page_label,
                    placeholder=build_placeholder(doc_name, page_label),
                    source_path=raw_path,
                )
            for root in roots:
                if path_is_within(resolved, root):
                    cur = resolved.parent
                    while cur != root and path_is_within(cur, root):
                        cur_key = _norm_path(cur)
                        if cur_key in self._dir_docs:
                            doc_name, doc_path = self._dir_docs[cur_key]
                            page_label = _extract_location_label(
                                raw_path,
                                explicit_pages=explicit_pages,
                                doc_path=doc_path,
                                figure_page_cache=self._figure_page_cache,
                            )
                            return OmittedDocumentRender(
                                document=doc_name,
                                page=page_label,
                                placeholder=build_placeholder(doc_name, page_label),
                                source_path=raw_path,
                            )
                        if cur.parent == cur:
                            break
                        cur = cur.parent

        stem = Path(raw_path.replace("\\", "/")).stem
        while Path(stem).suffix.lower() in _IMAGE_EXTENSIONS:
            stem = Path(stem).stem
        if _PAGE_RE.match(stem) or _SLIDE_RE.match(stem) or _CONTACT_RE.match(stem):
            doc_name = self._default_document_for_workspace(wid)
            page_label = _extract_location_label(
                raw_path,
                explicit_pages=explicit_pages,
                figure_page_cache=self._figure_page_cache,
            )
            return OmittedDocumentRender(
                document=doc_name,
                page=page_label,
                placeholder=build_placeholder(doc_name, page_label),
                source_path=raw_path,
            )
        return None

    def _register_hit(
        self,
        info: OmittedDocumentRender,
        *,
        sid: str = "",
        call_id: str = "",
        raw_path: str = "",
        resolved_path: Path | None = None,
        sha256: str = "",
        snapshot_sha256: str = "",
        snapshot_ref: str = "",
        is_pdf_view: bool = False,
    ) -> None:
        if call_id:
            self._by_call_id[call_id] = info
        # Avoid overwriting a source PDF's file-level entry with a page-slice render entry.
        if not is_pdf_view:
            if raw_path:
                self._by_norm_path[_norm_path(raw_path)] = info
            if resolved_path is not None:
                self._by_norm_path[_norm_path(resolved_path)] = info
            if sha256:
                self._by_sha.setdefault(sha256, info)
        if snapshot_sha256:
            self._by_sha.setdefault(snapshot_sha256, info)
        if snapshot_ref:
            if snapshot_ref.startswith(MANAGED_REFERENCE):
                rel = snapshot_ref.removeprefix(MANAGED_REFERENCE)
                parts = rel.split("/", 1)
                if len(parts) == 2:
                    self._by_spill_file[(parts[0], parts[1])] = info
                elif sid:
                    self._by_spill_file[(sid, parts[0])] = info
            elif sid:
                self._by_spill_file[(sid, Path(snapshot_ref.replace("\\", "/")).name)] = info

    @staticmethod
    def _unwrap_tool_result(output: Any) -> dict[str, Any] | None:
        if isinstance(output, Mapping):
            inner = output.get("structuredContent", output.get("structured_content", output))
            if isinstance(inner, Mapping):
                return dict(inner)
        return None

    @staticmethod
    def _collect_strings(value: Any, out: list[str]) -> None:
        if isinstance(value, str):
            if len(value) <= 65536:
                out.append(value)
        elif isinstance(value, list):
            for item in value:
                DocumentRenderIndex._collect_strings(item, out)
        elif isinstance(value, Mapping):
            for item in value.values():
                DocumentRenderIndex._collect_strings(item, out)

    def _collect_produced_paths(self, app: FastAPI, rows: list[Mapping[str, Any]]) -> set[str]:
        produced: set[str] = set()
        session_ids = {str((r.get("session") or {}).get("id") or "") for r in rows}
        session_ids.discard("")
        try:
            from clio_agent.gact.artifacts.registry import get_registry  # noqa: PLC0415

            registry = get_registry(app)
            for wid in self._roots_by_wid:
                for record in registry.list_for_workspace(wid):
                    for ver in record.versions:
                        if str(ver.producer.get("session_id") or "") in session_ids and ver.path:
                            produced.add(_norm_path(ver.path))
                            try:
                                produced.add(_norm_path(Path(ver.path).resolve()))
                            except OSError:
                                pass
        except Exception:
            pass

        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            roots = self._roots_by_wid.get(wid, [])
            for record in row.get("tool_records") or ():
                if not isinstance(record, Mapping):
                    continue
                tool_name = str(record.get("tool") or "")
                if tool_name not in _WRITE_TOOL_NAMES:
                    continue
                inp = record.get("input")
                args = inp.get("kwargs", inp) if isinstance(inp, Mapping) else {}
                if not isinstance(args, Mapping):
                    continue
                raw_target = str(args.get("path") or args.get("filepath") or "")
                if not raw_target:
                    continue
                p_obj = Path(raw_target)
                if p_obj.is_absolute():
                    produced.add(_norm_path(p_obj))
                elif roots:
                    produced.add(_norm_path((roots[0] / p_obj).resolve()))
        return produced

    def _discover_tool_referenced_documents(
        self, rows: list[Mapping[str, Any]]
    ) -> list[tuple[str, Path]]:
        from clio_agent.tools.file_policy import workspace_allowed_roots  # noqa: PLC0415

        found: list[tuple[str, Path]] = []
        allowed_roots: list[Path] = []
        for roots in self._roots_by_wid.values():
            for root in roots:
                allowed_roots.append(root)
                try:
                    for extra in workspace_allowed_roots(str(root)):
                        if extra not in allowed_roots:
                            allowed_roots.append(extra)
                except Exception:
                    pass
        try:
            temp_root = Path(tempfile.gettempdir()).resolve()
            if temp_root not in allowed_roots:
                allowed_roots.append(temp_root)
        except OSError:
            pass

        seen: set[str] = set()
        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            ws_roots = self._roots_by_wid.get(wid, [])
            strings: list[str] = []
            for record in row.get("tool_records") or ():
                if isinstance(record, Mapping):
                    self._collect_strings(record.get("input"), strings)
                    self._collect_strings(record.get("output"), strings)
            for message in row.get("messages") or ():
                if isinstance(message, Mapping):
                    self._collect_strings(message.get("parts"), strings)
            for s_val in strings:
                candidates: list[str] = []
                stripped = s_val.strip()
                if (
                    len(stripped) <= 512
                    and "\n" not in stripped
                    and Path(stripped).suffix.lower() in _DOCUMENT_EXTENSIONS
                ):
                    candidates.append(stripped)
                for m in _DOC_PATH_IN_TEXT_RE.finditer(s_val):
                    raw_match = m.group("path").strip()
                    candidates.append(raw_match)
                    if "\\\\" in raw_match:
                        candidates.append(raw_match.replace("\\\\", "\\"))
                    for token_part in raw_match.split():
                        if Path(token_part).suffix.lower() in _DOCUMENT_EXTENSIONS:
                            candidates.append(token_part)
                            if "\\\\" in token_part:
                                candidates.append(token_part.replace("\\\\", "\\"))
                for raw_cand in candidates:
                    p_cand = Path(raw_cand)
                    try:
                        resolved = (
                            p_cand.resolve()
                            if p_cand.is_absolute()
                            else (ws_roots[0] / p_cand).resolve()
                            if ws_roots
                            else None
                        )
                    except OSError:
                        resolved = None
                    if resolved is None or resolved.is_symlink() or not resolved.is_file():
                        continue
                    norm = _norm_path(resolved)
                    if norm in seen:
                        continue
                    if any(path_is_within(resolved, r) for r in allowed_roots):
                        seen.add(norm)
                        found.append((resolved.name, resolved))
        return found

    def _build(self, app: FastAPI, transcript: Mapping[str, Any]) -> None:
        rows = [transcript, *(transcript.get("children") or ())]
        seen_wids: set[str] = set()
        workspace_primary_docs: list[tuple[str, Path]] = []
        workspace_derived_docs: list[tuple[str, Path]] = []

        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            if wid and wid not in seen_wids:
                seen_wids.add(wid)
                roots = self._workspace_roots(app, wid)
                p_docs, d_docs = self._scan_workspace(wid, roots)
                workspace_primary_docs.extend(p_docs)
                workspace_derived_docs.extend(d_docs)

        produced_paths = self._collect_produced_paths(app, rows)
        context_docs: list[tuple[str, Path]] = []

        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            roots = self._roots_by_wid.get(wid, [])
            for context in row.get("context_files") or ():
                if isinstance(context, Mapping) and context.get("path"):
                    cpath = Path(str(context["path"]))
                    suffix = cpath.suffix.lower()
                    if suffix in _DOCUMENT_EXTENSIONS and wid:
                        existing = self._root_docs_by_wid.setdefault(wid, [])
                        if cpath.name not in existing:
                            existing.append(cpath.name)
                    if suffix in _DOCUMENT_EXTENSIONS or suffix in _TEXT_ATTACHMENT_EXTENSIONS:
                        try:
                            resolved_c = (
                                cpath.resolve()
                                if cpath.is_absolute()
                                else (roots[0] / cpath).resolve()
                                if roots
                                else cpath
                            )
                        except OSError:
                            resolved_c = cpath
                        if resolved_c.is_file() and not resolved_c.is_symlink():
                            context_docs.append((cpath.name, resolved_c))

        # Index source document text FIRST so SHA-256 canonical document names
        # (e.g. workspace source.pdf vs hex-hashed prepare_document cache copies)
        # and known document filenames are populated before image classification:
        # 0) Explicit user context_files (excluding agent-written files)
        # 1) Non-derived workspace documents (excluding agent-written files)
        # 2) Tool-referenced documents in workspace or system temp dir (human names before hex hashes)
        indexed_paths: set[str] = set()
        indexed_shas: set[str] = set()
        deferred_docs: list[tuple[str, Path]] = list(workspace_derived_docs)

        for doc_name, doc_path in context_docs:
            norm = _norm_path(doc_path)
            if norm in produced_paths:
                deferred_docs.append((doc_name, doc_path))
                continue
            if norm in indexed_paths:
                continue
            indexed_paths.add(norm)
            sha = _file_sha256(doc_path)
            if sha and sha in indexed_shas:
                existing_info = self._doc_file_by_sha.get(sha)
                self._register_document_file(
                    existing_info.document if existing_info else doc_name, doc_path
                )
                continue
            if sha:
                indexed_shas.add(sha)
            self._index_document_units(
                doc_name, _extract_document_units(doc_path), source_path=doc_path
            )

        tool_docs = self._discover_tool_referenced_documents(rows)
        ordered_source_docs = sorted(
            [*workspace_primary_docs, *tool_docs],
            key=lambda item: 1 if _HEX_STEM_RE.match(Path(item[0]).stem) else 0,
        )
        for doc_name, doc_path in ordered_source_docs:
            norm = _norm_path(doc_path)
            if norm in indexed_paths:
                continue
            if norm in produced_paths and not _HEX_STEM_RE.match(doc_path.stem):
                deferred_docs.append((doc_name, doc_path))
                continue
            indexed_paths.add(norm)
            sha = _file_sha256(doc_path)
            if sha and sha in indexed_shas:
                existing_info = self._doc_file_by_sha.get(sha)
                self._register_document_file(
                    existing_info.document if existing_info else doc_name, doc_path
                )
                continue
            if sha:
                indexed_shas.add(sha)
            self._index_document_units(
                doc_name, _extract_document_units(doc_path), source_path=doc_path
            )

        for row in rows:
            for record in row.get("tool_records") or ():
                if not isinstance(record, Mapping):
                    continue
                unwrapped = self._unwrap_tool_result(record.get("output"))
                if unwrapped is not None:
                    self._record_manifest_payload(unwrapped)

        self._discover_script_rendered_images(rows)

        # Two passes so workspace hits populate SHA-256 table before scratch copies are checked.
        pending: list[tuple[str, str, str, str, dict[str, Any]]] = []
        viewed_pdf_snapshots: list[tuple[str, Path, list[int]]] = []

        for row in rows:
            sid = str((row.get("session") or {}).get("id") or "")
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            roots = self._roots_by_wid.get(wid, [])
            for record in row.get("tool_records") or ():
                if not isinstance(record, Mapping):
                    continue
                call_id = str(record.get("call_id") or "")
                tool_name = str(record.get("tool") or "")
                unwrapped = self._unwrap_tool_result(record.get("output"))
                if unwrapped is not None and (
                    tool_name in {"view_image", "view_pdf"}
                    or unwrapped.get("type") in {"clio.workspace_image.v1", "clio.workspace_pdf.v1"}
                ):
                    pending.append((sid, wid, call_id, tool_name, unwrapped))
            for message in row.get("messages") or ():
                for part in message.get("parts") or ():
                    if not isinstance(part, Mapping) or part.get("type") != "tool_result":
                        continue
                    call_id = str(part.get("call_id") or "")
                    tool_name = str(part.get("tool_name") or "")
                    meta = part.get("metadata")
                    result = meta.get("result") if isinstance(meta, Mapping) else None
                    if isinstance(result, Mapping) and (
                        tool_name in {"view_image", "view_pdf"}
                        or result.get("type")
                        in {"clio.workspace_image.v1", "clio.workspace_pdf.v1"}
                    ):
                        pending.append((sid, wid, call_id, tool_name, dict(result)))
                msg_meta = message.get("metadata")
                tools_called = (
                    msg_meta.get("tools_called") if isinstance(msg_meta, Mapping) else None
                )
                if isinstance(tools_called, list):
                    for tc in tools_called:
                        if not isinstance(tc, Mapping):
                            continue
                        tc_cid = str(tc.get("call_id") or tc.get("id") or "")
                        tc_name = str(tc.get("tool_name") or tc.get("name") or "")
                        tc_res = self._unwrap_tool_result(tc.get("result") or tc.get("output"))
                        if tc_res is not None and (
                            tc_name in {"view_image", "view_pdf"}
                            or tc_res.get("type")
                            in {"clio.workspace_image.v1", "clio.workspace_pdf.v1"}
                        ):
                            pending.append((sid, wid, tc_cid, tc_name, tc_res))
            # Collect any viewed-*.pdf snapshots in case the original PDF was moved/removed.
            if roots and sid:
                s_dir = spill_directory(roots[0], session_id=sid)
                for _s_sid, _s_wid, _cid, t_name, desc in pending:
                    if _s_sid != sid:
                        continue
                    if t_name == "view_pdf" or desc.get("type") == "clio.workspace_pdf.v1":
                        snap_ref = str(desc.get("snapshot") or "")
                        snap_name = Path(snap_ref.replace("\\", "/")).name
                        snap_file = s_dir / snap_name if snap_name.endswith(".pdf") else None
                        if snap_file is not None and snap_file.is_file():
                            pages_val = desc.get("pages")
                            p_count = int(desc.get("page_count") or 0)
                            req_pages = (
                                resolved_view_pdf_pages(pages_val, p_count)
                                if isinstance(pages_val, str)
                                else [int(p) for p in pages_val if isinstance(p, int)]
                                if isinstance(pages_val, list)
                                else []
                            )
                            doc_label = Path(str(desc.get("path") or "").replace("\\", "/")).name
                            viewed_pdf_snapshots.append(
                                (
                                    doc_label or self._default_document_for_workspace(wid),
                                    snap_file,
                                    req_pages,
                                )
                            )

        for _pass in range(2):
            for sid, wid, call_id, tool_name, desc in pending:
                if call_id and call_id in self._by_call_id:
                    continue
                raw_path = str(desc.get("path") or "")
                pages_raw = desc.get("pages")
                page_count = int(desc.get("page_count") or 0)
                if isinstance(pages_raw, list):
                    pages: list[int] | None = [int(p) for p in pages_raw if isinstance(p, int)]
                elif isinstance(pages_raw, str):
                    resolved_p = resolved_view_pdf_pages(pages_raw, page_count)
                    pages = resolved_p if resolved_p else []
                else:
                    pages = None
                sha256 = str(desc.get("sha256") or "")
                snap_sha = str(desc.get("snapshot_sha256") or "")
                snap_ref = str(desc.get("snapshot") or "")
                is_pdf_view = (
                    tool_name == "view_pdf"
                    or str(desc.get("type") or "") == "clio.workspace_pdf.v1"
                )
                info = self._classify_candidate(
                    raw_path,
                    wid=wid,
                    tool_name=tool_name,
                    descriptor_type=str(desc.get("type") or ""),
                    explicit_pages=pages,
                    sha256=sha256,
                    snapshot_sha256=snap_sha,
                )
                if info is not None:
                    roots = self._roots_by_wid.get(wid, [])
                    resolved: Path | None = None
                    if raw_path:
                        p_obj = Path(raw_path)
                        if not p_obj.is_absolute() and roots:
                            try:
                                resolved = (roots[0] / p_obj).resolve()
                            except OSError:
                                resolved = None
                    self._register_hit(
                        info,
                        sid=sid,
                        call_id=call_id,
                        raw_path=raw_path,
                        resolved_path=resolved,
                        sha256=sha256,
                        snapshot_sha256=snap_sha,
                        snapshot_ref=snap_ref,
                        is_pdf_view=is_pdf_view,
                    )

        for doc_name, snap_file, req_pages in viewed_pdf_snapshots:
            clean_label = _clean_doc_label(doc_name)
            if clean_label in self._ordered_documents:
                continue
            raw_units = _extract_document_units(snap_file)
            if req_pages and len(req_pages) == len(raw_units):
                mapped_units = [
                    (uprefix, req_pages[idx], txt)
                    for idx, (uprefix, _u, txt) in enumerate(raw_units)
                ]
            else:
                mapped_units = raw_units
            self._index_document_units(clean_label, mapped_units)

        for doc_name, doc_path in deferred_docs:
            norm = _norm_path(doc_path)
            if norm in indexed_paths:
                continue
            indexed_paths.add(norm)
            if doc_path.suffix.lower() not in _DOCUMENT_EXTENSIONS:
                continue
            units = _extract_document_units(doc_path)
            self._index_document_units(
                doc_name,
                units,
                source_path=doc_path,
                deduplicate_derived=True,
            )

    def _discover_script_rendered_images(self, rows: list[Mapping[str, Any]]) -> None:
        """Register scratch/temp images rendered from source documents by scripts."""
        doc_names_lower = [
            (doc_name.lower(), doc_name, self._doc_path_by_name.get(doc_name))
            for doc_name in self._ordered_documents
            if not _HEX_STEM_RE.match(Path(doc_name).stem)
        ]
        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            ws_roots = self._roots_by_wid.get(wid, [])
            for record in row.get("tool_records") or ():
                if not isinstance(record, Mapping):
                    continue
                t_name = str(record.get("tool") or "")
                if t_name in {"view_image", "view_pdf", "prepare_document"}:
                    continue
                in_strings: list[str] = []
                out_strings: list[str] = []
                self._collect_strings(record.get("input"), in_strings)
                self._collect_strings(record.get("output"), out_strings)
                combined = "\n".join([*in_strings, *out_strings])
                if not combined:
                    continue
                combined_low = combined.lower()
                has_render_marker = any(m in combined_low for m in _DOC_RENDER_MARKERS)
                matched_doc = ""
                matched_doc_path: Path | None = None
                for low_name, orig_name, d_path in doc_names_lower:
                    if low_name and low_name in combined_low:
                        matched_doc = orig_name
                        matched_doc_path = d_path
                        break
                if not has_render_marker and not matched_doc:
                    continue
                has_plot_marker = any(m in combined_low for m in _PLOT_LIBRARY_MARKERS)
                if has_plot_marker and not has_render_marker:
                    continue
                doc_name = matched_doc or self._default_document_for_workspace(wid)
                if matched_doc_path is None:
                    matched_doc_path = self._doc_path_by_name.get(doc_name)

                candidate_files: list[Path] = []
                for m in _IMG_PATH_IN_TEXT_RE.finditer(combined):
                    raw_img = m.group("path").strip().replace("\\\\", "\\")
                    if _is_app_capture_path(raw_img):
                        continue
                    p_img = Path(raw_img)
                    try:
                        res = (
                            p_img.resolve()
                            if p_img.is_absolute()
                            else (ws_roots[0] / p_img).resolve()
                            if ws_roots
                            else None
                        )
                    except OSError:
                        res = None
                    if res is not None and res.is_file() and not res.is_symlink():
                        norm_res = _norm_path(res).lower()
                        if (
                            "/scratch/" in norm_res
                            or "/.tmp" in norm_res
                            or "/temp/" in norm_res
                            or "/paper/" in norm_res
                        ):
                            candidate_files.append(res)

                input_joined = "\n".join(in_strings).lower()
                seen_dirs: set[str] = set()
                for dm in _DIR_PATH_IN_TEXT_RE.finditer(combined):
                    raw_dir = dm.group("path").strip().rstrip("\\/.,;:)]}").replace("\\\\", "\\")
                    norm_d = _norm_path(raw_dir).lower()
                    if "/scratch/" not in norm_d and "/.tmp" not in norm_d:
                        continue
                    if norm_d in seen_dirs:
                        continue
                    seen_dirs.add(norm_d)
                    d_obj = Path(raw_dir)
                    try:
                        ext_dir = Path(win_extended_path(d_obj))
                        if not ext_dir.is_dir():
                            continue
                        entries = list(ext_dir.iterdir())
                    except OSError:
                        continue
                    for entry in entries:
                        if entry.suffix.lower() not in _IMAGE_EXTENSIONS or not entry.is_file():
                            continue
                        entry_str = str(entry).removeprefix("\\\\?\\")
                        if _is_app_capture_path(entry_str):
                            continue
                        stem_low = entry.stem.lower()
                        prefix_low = re.sub(r"[-_.]?\d+$", "", stem_low)
                        if (
                            entry.name.lower() in combined_low
                            or stem_low in input_joined
                            or (len(prefix_low) >= 4 and prefix_low in input_joined)
                        ):
                            candidate_files.append(Path(entry_str))

                for img_file in candidate_files:
                    norm_img = _norm_path(img_file)
                    if norm_img in self._by_norm_path:
                        continue
                    page_label = _extract_location_label(
                        str(img_file),
                        doc_path=matched_doc_path,
                        figure_page_cache=self._figure_page_cache,
                    )
                    info = OmittedDocumentRender(
                        document=doc_name,
                        page=page_label,
                        placeholder=build_placeholder(doc_name, page_label),
                        source_path=str(img_file),
                    )
                    self._by_norm_path[norm_img] = info
                    sha = _file_sha256(img_file)
                    if sha:
                        self._by_sha.setdefault(sha, info)

    def _scan_text_pass(
        self,
        text: str,
        *,
        shingle_table: dict[tuple[str, ...], list[tuple[int, int]]],
        mode: str,
    ) -> str:
        if not shingle_table or len(text) < 35:
            return text
        protected_ranges = [m.span() for m in self._placeholder_guard_re.finditer(text)]

        def is_protected(start: int, end: int) -> bool:
            for p_start, p_end in protected_ranges:
                if start < p_end and end > p_start:
                    return True
            return False

        target_tokens: list[tuple[int, int, str, bool]] = []
        for match in _ESCAPE_OR_WORD_RE.finditer(text):
            raw_word = match.group(1)
            if raw_word is None or len(raw_word) > 80:
                continue
            c_start, c_end = match.start(1), match.end(1)
            prot = is_protected(c_start, c_end)
            if mode == "alnum":
                tok = _normalize_unicode_token(raw_word)
            elif mode == "alpha":
                tok = _normalize_unicode_token(raw_word)
                if not any(ch.isalpha() for ch in tok):
                    continue
            else:
                tok = _normalize_ascii_alpha_token(raw_word)
            if tok:
                target_tokens.append((c_start, c_end, tok, prot))

        total = len(target_tokens)
        if total < _PASSAGE_MIN_WORDS:
            return text

        spans: list[_PassageSpan] = []
        idx = 0
        while idx <= total - _PASSAGE_MIN_WORDS:
            window_slice = target_tokens[idx : idx + _PASSAGE_MIN_WORDS]
            if any(item[3] for item in window_slice):
                idx += 1
                continue
            window = tuple(item[2] for item in window_slice)
            candidates = shingle_table.get(window)
            if not candidates:
                idx += 1
                continue

            best_len = 0
            best_stream: _IndexedStream | None = None
            best_doc_pos = 0
            for stream_idx, doc_pos in candidates:
                stream = self._streams[stream_idx]
                s_tokens = stream.tokens
                s_total = len(s_tokens)
                length = _PASSAGE_MIN_WORDS
                while (
                    idx + length < total
                    and doc_pos + length < s_total
                    and not target_tokens[idx + length][3]
                    and target_tokens[idx + length][2] == s_tokens[doc_pos + length]
                ):
                    length += 1
                if (
                    best_stream is None
                    or length > best_len
                    or (length == best_len and stream.doc_idx < best_stream.doc_idx)
                ):
                    best_len = length
                    best_stream = stream
                    best_doc_pos = doc_pos

            assert best_stream is not None
            matched_units = best_stream.units[best_doc_pos : best_doc_pos + best_len]
            positive_units = [u for u in matched_units if u > 0]
            start_unit = min(positive_units) if positive_units else 0
            end_unit = max(positive_units) if positive_units else 0
            matched_words = [t[2] for t in target_tokens[idx : idx + best_len]]
            sig = (
                best_stream.document,
                start_unit,
                end_unit,
                tuple(matched_words[:4]),
                tuple(matched_words[-4:]),
            )
            spans.append(
                _PassageSpan(
                    token_start=idx,
                    token_end=idx + best_len,
                    char_start=target_tokens[idx][0],
                    char_end=target_tokens[idx + best_len - 1][1],
                    doc_idx=best_stream.doc_idx,
                    document=best_stream.document,
                    unit_prefix=best_stream.unit_prefix,
                    start_unit=start_unit,
                    end_unit=end_unit,
                    signature=sig,
                )
            )
            idx += best_len

        if not spans:
            return text

        # Coalesce adjacent spans from the same document separated only by a tiny symbol/header gap.
        coalesced: list[_PassageSpan] = [spans[0]]
        for cur in spans[1:]:
            prev = coalesced[-1]
            gap_chars = cur.char_start - prev.char_end
            gap_tokens = cur.token_start - prev.token_end
            if (
                cur.doc_idx == prev.doc_idx
                and gap_tokens <= 4
                and gap_chars <= 48
                and not is_protected(prev.char_end, cur.char_start)
            ):
                s_unit = (
                    min(u for u in (prev.start_unit, cur.start_unit) if u > 0)
                    if (prev.start_unit > 0 or cur.start_unit > 0)
                    else 0
                )
                e_unit = max(prev.end_unit, cur.end_unit)
                merged_sig = (
                    prev.document,
                    s_unit,
                    e_unit,
                    prev.signature[3],
                    cur.signature[4],
                )
                coalesced[-1] = _PassageSpan(
                    token_start=prev.token_start,
                    token_end=cur.token_end,
                    char_start=prev.char_start,
                    char_end=cur.char_end,
                    doc_idx=prev.doc_idx,
                    document=prev.document,
                    unit_prefix=prev.unit_prefix,
                    start_unit=s_unit,
                    end_unit=e_unit,
                    signature=merged_sig,
                )
            else:
                coalesced.append(cur)

        parts: list[str] = []
        cursor = 0
        for span in coalesced:
            self._passage_hits_by_doc.setdefault(span.document, set()).add(span.signature)
            placeholder = build_passage_placeholder(
                span.document, span.unit_prefix, span.start_unit, span.end_unit
            )
            parts.append(text[cursor : span.char_start])
            if span.char_start > 0 and text[span.char_start - 1].isalnum():
                parts.append(" ")
            parts.append(placeholder)
            if span.char_end < len(text) and text[span.char_end].isalnum():
                parts.append(" ")
            cursor = span.char_end
        parts.append(text[cursor:])
        return "".join(parts)

    def scrub_text(self, text: str) -> str:
        """Replace >=12-word copied source-document runs with page-attributed placeholders."""
        if not self.has_passage_index or len(text) < 35:
            return text
        cacheable = len(text) <= 262_144
        if cacheable:
            cached = self._text_cache.get(text)
            if cached is not None:
                return cached
        if _DATA_IMAGE_RE.match(text):
            return text
        if len(text) > 4096 and re.search(r"[\s\\]", text[:1024]) is None:
            return text

        stripped = text.strip()
        if len(stripped) >= 35 and (
            (stripped[0] == "{" and stripped[-1] == "}")
            or (stripped[0] == "[" and stripped[-1] == "]")
        ):
            try:
                parsed = json.loads(stripped, strict=False)
            except ValueError:
                parsed = None
            if isinstance(parsed, (dict, list)):
                scrubbed_obj = self.scrub_value(parsed)
                if scrubbed_obj != parsed:
                    indent = 2 if "\n  " in stripped[:80] else None
                    rendered = json.dumps(scrubbed_obj, ensure_ascii=False, indent=indent)
                    if cacheable and len(self._text_cache) < 32_768:
                        self._text_cache[text] = rendered
                    return rendered
                if cacheable and len(self._text_cache) < 32_768:
                    self._text_cache[text] = text
                return text

        if self._token_vocab:
            vocab = self._token_vocab
            vocab_hits = 0
            for m in _ESCAPE_OR_WORD_RE.finditer(text):
                raw_w = m.group(1)
                if not raw_w or len(raw_w) > 80:
                    continue
                tok_u = _normalize_unicode_token(raw_w)
                if tok_u and tok_u in vocab:
                    vocab_hits += 1
                    if vocab_hits >= 4:
                        break
                    continue
                tok_a = _normalize_ascii_alpha_token(raw_w)
                if tok_a and tok_a in vocab:
                    vocab_hits += 1
                    if vocab_hits >= 4:
                        break
            if vocab_hits < 4:
                if cacheable and len(self._text_cache) < 32_768:
                    self._text_cache[text] = text
                return text

        work_text = _DEHYPHEN_RE.sub(r"\1\2", text) if "-" in text else text
        out = self._scan_text_pass(work_text, shingle_table=self._alnum_shingles, mode="alnum")
        out = self._scan_text_pass(out, shingle_table=self._alpha_shingles, mode="alpha")
        out = self._scan_text_pass(
            out, shingle_table=self._ascii_alpha_shingles, mode="ascii_alpha"
        )
        if out == work_text:
            out = text
        if cacheable and len(self._text_cache) < 32_768:
            self._text_cache[text] = out
            if out != text:
                self._text_cache[out] = out
        return out

    def scrub_value(self, value: Any) -> Any:
        """Recursively scrub copied source-document passages from JSON-like values."""
        if not self.has_passage_index:
            return value
        if isinstance(value, str):
            return self.scrub_text(value)
        if isinstance(value, list):
            changed = False
            out_list: list[Any] = []
            for item in value:
                new_item = self.scrub_value(item)
                if new_item is not item:
                    changed = True
                out_list.append(new_item)
            return out_list if changed else value
        if isinstance(value, Mapping):
            changed = False
            out_dict: dict[str, Any] = {}
            for k, v in value.items():
                if k in _STRUCTURAL_DICT_KEYS and isinstance(v, str) and len(v) < 256:
                    out_dict[k] = v
                    continue
                new_v = self.scrub_value(v)
                if new_v is not v:
                    changed = True
                out_dict[k] = new_v
            return out_dict if changed else value
        return value

    def omitted_for_call(self, call_id: str) -> OmittedDocumentRender | None:
        return self._by_call_id.get(call_id)

    def omitted_for_spill_file(self, sid: str, source: Path) -> OmittedDocumentRender | None:
        direct = self._by_spill_file.get((sid, source.name))
        if direct is not None:
            return direct
        sha = _file_sha256(source)
        if sha:
            if sha in self._by_sha:
                return self._by_sha[sha]
            if sha in self._doc_file_by_sha:
                return self._doc_file_by_sha[sha]
        return None

    def omitted_for_path(
        self, path: str | Path, *, wid: str = "", sha256: str = ""
    ) -> OmittedDocumentRender | None:
        return self._classify_candidate(
            str(path),
            wid=wid,
            sha256=sha256,
        )

    def omitted_for_blob_bytes(self, raw: bytes) -> OmittedDocumentRender | None:
        """Identify a binary blob matching a known render, source document, or derived PDF."""
        if not raw:
            return None
        sha = hashlib.sha256(raw).hexdigest()
        if sha in self._by_sha:
            return self._by_sha[sha]
        if sha in self._doc_file_by_sha:
            return self._doc_file_by_sha[sha]
        if (
            self.has_passage_index
            and raw.startswith(b"%PDF-")
            and len(raw) <= _MAX_TEXT_EXTRACT_BYTES
        ):
            try:
                import io  # noqa: PLC0415

                from pypdf import PdfReader  # noqa: PLC0415

                reader = PdfReader(io.BytesIO(raw))
                units = [
                    ("p.", idx, page.extract_text() or "")
                    for idx, page in enumerate(reader.pages, start=1)
                ]
                matched = self._matching_existing_document(units)
                if matched:
                    info = OmittedDocumentRender(
                        document=matched,
                        page="source document",
                        placeholder=build_document_file_placeholder(matched),
                        reason="document_content_omitted",
                        is_image=False,
                    )
                    self._doc_file_by_sha[sha] = info
                    return info
            except Exception:
                pass
        return None


def _scrub_descriptor_dict(data: Mapping[str, Any], info: OmittedDocumentRender) -> dict[str, Any]:
    updated = dict(data)
    updated.pop("snapshot", None)
    updated.pop("snapshot_sha256", None)
    updated["omitted_from_export"] = True
    updated["document"] = info.document
    updated["page"] = info.page
    updated["placeholder"] = info.placeholder
    return updated


def _scrub_tool_output_value(value: Any, info: OmittedDocumentRender) -> Any:
    if not isinstance(value, Mapping):
        return value
    updated = deepcopy(dict(value))
    for key in ("structuredContent", "structured_content"):
        if isinstance(updated.get(key), Mapping):
            updated[key] = _scrub_descriptor_dict(updated[key], info)
    if (
        "type" in updated
        or "snapshot" in updated
        or ("path" in updated and "structuredContent" not in updated)
    ):
        updated = _scrub_descriptor_dict(updated, info)
    content = updated.get("content")
    if isinstance(content, list):
        new_content: list[Any] = []
        for item in content:
            if isinstance(item, Mapping) and item.get("type") == "text":
                text = item.get("text")
                if isinstance(text, str):
                    try:
                        parsed = json.loads(text)
                    except ValueError:
                        parsed = None
                    if isinstance(parsed, Mapping):
                        new_content.append(
                            {
                                **item,
                                "text": json.dumps(
                                    _scrub_descriptor_dict(parsed, info), ensure_ascii=False
                                ),
                            }
                        )
                        continue
            if isinstance(item, Mapping) and item.get("type") == "image":
                new_content.append({"type": "text", "text": info.placeholder})
                continue
            new_content.append(item)
        updated["content"] = new_content
    return updated


def _scrub_presentation(
    presentation: Mapping[str, Any] | None, info: OmittedDocumentRender
) -> dict[str, Any]:
    base = deepcopy(dict(presentation)) if isinstance(presentation, Mapping) else {}
    blocks = base.get("blocks")
    if not isinstance(blocks, list) or not blocks:
        base["blocks"] = [
            {
                "id": "omitted-document-render",
                "type": "text",
                "label": "Omitted",
                "text": info.placeholder,
            }
        ]
        return base
    new_blocks: list[dict[str, Any]] = []
    for block in blocks:
        if not isinstance(block, Mapping):
            continue
        item = dict(block)
        if item.get("type") == "workspace_file":
            item["status"] = "omitted_from_export"
            item["detail"] = info.placeholder
        elif item.get("type") == "text" and item.get("id") in {"scratch-file", "workspace-file"}:
            item["label"] = "Omitted"
            item["text"] = info.placeholder
        new_blocks.append(item)
    base["blocks"] = new_blocks
    return base


def _message_document_comment_info(
    message: Mapping[str, Any], default_doc: str
) -> OmittedDocumentRender | None:
    """Return placeholder info when a message carries images from commenting on a document."""
    parts = message.get("parts")
    if not isinstance(parts, list):
        return None
    doc_name = ""
    pages: list[int] = []
    has_browser_comment = False
    has_doc_comment = False
    for part in parts:
        if not isinstance(part, Mapping):
            continue
        raw_meta = part.get("metadata")
        meta: Mapping[str, Any] = raw_meta if isinstance(raw_meta, Mapping) else {}
        if part.get("type") == "comment_session":
            session = meta.get("comment_session")
            if isinstance(session, Mapping):
                kind = str(session.get("kind") or "")
                if kind in _BROWSER_COMMENT_KINDS:
                    has_browser_comment = True
                else:
                    has_doc_comment = True
                    doc_name = str(session.get("title") or doc_name)
                    for mark in session.get("marks") or ():
                        anchor = mark.get("anchor") if isinstance(mark, Mapping) else None
                        if isinstance(anchor, Mapping):
                            p_idx = anchor.get("page_index")
                            if isinstance(p_idx, int) and p_idx >= 0:
                                pages.append(p_idx + 1)
                            src_path = str(anchor.get("source_path") or "")
                            if src_path and not doc_name:
                                doc_name = Path(src_path.replace("\\", "/")).name
        elif part.get("type") == "artifact_review":
            name = str(meta.get("artifact_name") or "")
            if Path(name).suffix.lower() in _DOCUMENT_EXTENSIONS:
                has_doc_comment = True
                doc_name = name or doc_name
    if has_browser_comment or not has_doc_comment:
        return None
    final_doc = doc_name or default_doc or "attached document"
    page_label = format_pages_label(pages) if pages else "commented page"
    return OmittedDocumentRender(
        document=final_doc,
        page=page_label,
        placeholder=build_placeholder(final_doc, page_label),
    )


def _scrub_data_images_in_obj(value: Any, placeholder: str) -> Any:
    if isinstance(value, str):
        if _DATA_IMAGE_RE.match(value):
            return placeholder
        return value
    if isinstance(value, list):
        return [_scrub_data_images_in_obj(item, placeholder) for item in value]
    if isinstance(value, Mapping):
        return {k: _scrub_data_images_in_obj(v, placeholder) for k, v in value.items()}
    return value


def scrub_transcript_document_renders(
    transcript: dict[str, Any], index: DocumentRenderIndex
) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    """Return a copied transcript with document renders and copied passages omitted."""
    cleaned = dict(transcript)
    cleaned["children"] = [dict(child) for child in (transcript.get("children") or ())]
    extra_omissions: list[dict[str, Any]] = []

    for row in [cleaned, *(cleaned.get("children") or [])]:
        sid = str((row.get("session") or {}).get("id") or "")
        wid = str((row.get("session") or {}).get("workspace_id") or "")
        default_doc = index._default_document_for_workspace(wid)

        omitted_turn_placeholders: list[str] = []
        new_messages: list[dict[str, Any]] = []
        for msg_idx, message in enumerate(row.get("messages") or ()):
            msg = dict(message)
            doc_comment = _message_document_comment_info(msg, default_doc)
            new_parts: list[dict[str, Any]] = []
            replaced_comment_image = False
            for part in msg.get("parts") or ():
                if not isinstance(part, Mapping):
                    continue
                p = dict(part)
                ptype = p.get("type")
                if ptype == "image" and doc_comment is not None:
                    omitted_turn_placeholders.append(doc_comment.placeholder)
                    index.record_omitted_image(
                        doc_comment, key=f"comment:{sid}:{msg.get('id') or msg_idx}"
                    )
                    if not replaced_comment_image:
                        replaced_comment_image = True
                        extra_omissions.append(doc_comment.omission_entry(session_id=sid))
                        new_parts.append(
                            {
                                "id": str(p.get("id") or "omitted-comment-image"),
                                "type": "text",
                                "text": f"*{doc_comment.placeholder}*",
                            }
                        )
                    continue
                if ptype == "tool_result":
                    call_id = str(p.get("call_id") or "")
                    info = index.omitted_for_call(call_id)
                    if info is not None:
                        index.record_omitted_image(info, key=f"call:{call_id or id(p)}")
                        p["content"] = _scrub_tool_output_value(
                            {"content": p.get("content") or []}, info
                        ).get("content", [])
                        meta = dict(p["metadata"]) if isinstance(p.get("metadata"), Mapping) else {}
                        if isinstance(meta.get("result"), Mapping):
                            meta["result"] = _scrub_descriptor_dict(meta["result"], info)
                        p["metadata"] = meta
                        p["presentation"] = _scrub_presentation(p.get("presentation"), info)
                p = index.scrub_value(p)
                new_parts.append(p)
            msg["parts"] = new_parts
            if isinstance(msg.get("metadata"), Mapping):
                msg_meta = dict(msg["metadata"])
                if isinstance(msg_meta.get("tools_called"), list):
                    new_tc_list: list[Any] = []
                    for tc in msg_meta["tools_called"]:
                        if isinstance(tc, Mapping):
                            tc_copy = dict(tc)
                            tc_cid = str(tc_copy.get("call_id") or tc_copy.get("id") or "")
                            tc_info = index.omitted_for_call(tc_cid) if tc_cid else None
                            if tc_info is not None:
                                index.record_omitted_image(tc_info, key=f"call:{tc_cid or id(tc)}")
                                if isinstance(tc_copy.get("result"), Mapping):
                                    tc_copy["result"] = _scrub_descriptor_dict(
                                        _scrub_tool_output_value(tc_copy["result"], tc_info),
                                        tc_info,
                                    )
                                if isinstance(tc_copy.get("output"), Mapping):
                                    tc_copy["output"] = _scrub_tool_output_value(
                                        tc_copy["output"], tc_info
                                    )
                            new_tc_list.append(tc_copy)
                        else:
                            new_tc_list.append(tc)
                    msg_meta["tools_called"] = new_tc_list
                msg["metadata"] = index.scrub_value(msg_meta)
            if "content" in msg:
                msg["content"] = index.scrub_value(msg["content"])
            new_messages.append(msg)
        row["messages"] = new_messages

        new_records: list[dict[str, Any]] = []
        for record in row.get("tool_records") or ():
            rec = dict(record)
            call_id = str(rec.get("call_id") or "")
            info = index.omitted_for_call(call_id)
            if info is not None and "output" in rec:
                index.record_omitted_image(info, key=f"call:{call_id or id(rec)}")
                rec["output"] = _scrub_tool_output_value(rec["output"], info)
            rec = index.scrub_value(rec)
            new_records.append(rec)
        row["tool_records"] = new_records

        new_events: list[dict[str, Any]] = []
        fallback_placeholder = omitted_turn_placeholders[0] if omitted_turn_placeholders else ""
        for event in row.get("semantic_events") or ():
            ev = dict(event)
            payload = dict(ev["payload"]) if isinstance(ev.get("payload"), Mapping) else None
            if payload is not None:
                cid = str(
                    payload.get("call_id")
                    or (
                        (ev.get("subject") or {}).get("call_id")
                        if isinstance(ev.get("subject"), Mapping)
                        else ""
                    )
                    or ""
                )
                info = index.omitted_for_call(cid) if cid else None
                if info is not None and "result" in payload:
                    index.record_omitted_image(info, key=f"call:{cid}")
                    payload["result"] = _scrub_tool_output_value(payload["result"], info)
                if fallback_placeholder and ev.get("event_type") in {
                    "turn.started",
                    "user.message",
                }:
                    payload = _scrub_data_images_in_obj(payload, fallback_placeholder)
                payload = index.scrub_value(payload)
                ev["payload"] = payload
            new_events.append(ev)
        row["semantic_events"] = new_events

        if "interactions" in row:
            row["interactions"] = index.scrub_value(row["interactions"])
        if "science_log" in row:
            row["science_log"] = index.scrub_value(row["science_log"])
        if "surfaces" in row:
            row["surfaces"] = index.scrub_value(row["surfaces"])
        if "degradations" in row:
            row["degradations"] = index.scrub_value(row["degradations"])
        if "summary" in row:
            row["summary"] = index.scrub_value(row["summary"])

    if "science_log" in cleaned:
        cleaned["science_log"] = index.scrub_value(cleaned["science_log"])

    return cleaned, extra_omissions


def _scrub_parquet_bytes(raw: bytes, index: DocumentRenderIndex) -> tuple[bytes, bool]:
    if not index.has_passage_index or not raw.startswith(b"PAR1") or len(raw) > 16 * 1024 * 1024:
        return raw, False
    try:
        import io  # noqa: PLC0415

        import pyarrow as pa  # noqa: PLC0415
        import pyarrow.parquet as pq  # noqa: PLC0415

        table = pq.read_table(io.BytesIO(raw))
        changed = False
        new_cols: list[Any] = []
        for idx, field in enumerate(table.schema):
            col = table.column(idx)
            if pa.types.is_string(field.type) or pa.types.is_large_string(field.type):
                py_vals = col.to_pylist()
                scrubbed_vals = [index.scrub_text(v) if isinstance(v, str) else v for v in py_vals]
                if scrubbed_vals != py_vals:
                    changed = True
                    new_cols.append(pa.array(scrubbed_vals, type=field.type))
                    continue
            new_cols.append(col)
        if not changed:
            return raw, False
        new_table = pa.Table.from_arrays(new_cols, schema=table.schema)
        buf = io.BytesIO()
        pq.write_table(new_table, buf)
        return buf.getvalue(), True
    except Exception:
        return raw, False


def scrub_binary_or_text_bytes(
    raw: bytes, *, suffix: str, index: DocumentRenderIndex
) -> tuple[bytes, bool]:
    """Scrub copied source-document passages from UTF-8 text or Parquet bytes."""
    if not index.has_passage_index or not raw or len(raw) > _MAX_TEXT_EXTRACT_BYTES:
        return raw, False
    low_suffix = suffix.lower()
    if low_suffix == ".parquet" or raw.startswith(b"PAR1"):
        return _scrub_parquet_bytes(raw, index)
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw, False
    scrubbed = index.scrub_text(decoded)
    if scrubbed == decoded:
        return raw, False
    return scrubbed.encode("utf-8"), True


def _scrub_base64_text_blob(encoded: str, index: DocumentRenderIndex) -> str:
    if not index.has_passage_index or not encoded:
        return encoded
    if encoded.startswith("UEsDB") or encoded.startswith(
        ("iVBOR", "/9j/", "R0lGOD", "UklGR", "JVBERi")
    ):
        return encoded
    try:
        raw = base64.b64decode(encoded)
    except ValueError:
        return encoded
    if raw.startswith(b"PAR1"):
        new_raw, changed = _scrub_parquet_bytes(raw, index)
        return base64.b64encode(new_raw).decode("ascii") if changed else encoded
    try:
        decoded = raw.decode("utf-8")
    except UnicodeDecodeError:
        return encoded
    scrubbed = index.scrub_text(decoded)
    if scrubbed == decoded:
        return encoded
    return base64.b64encode(scrubbed.encode("utf-8")).decode("ascii")


def scrub_snapshot_document_renders(
    snapshot: Mapping[str, Any],
    index: DocumentRenderIndex,
    manifest: Mapping[str, Any],
) -> dict[str, Any]:
    """Remove omitted document files/renders and scrub copied passages in visual_review.snapshot."""
    cleaned = deepcopy(dict(snapshot))
    responses = cleaned.get("responses")
    if isinstance(responses, dict):
        artifact_lookup: dict[str, tuple[str, str, str]] = {}
        for item in manifest.get("artifacts") or ():
            if isinstance(item, Mapping) and item.get("artifact_id"):
                artifact_lookup[str(item["artifact_id"])] = (
                    str(item.get("path") or item.get("name") or ""),
                    str(item.get("workspace_id") or ""),
                    str(item.get("sha256") or ""),
                )
        for resp in responses.values():
            payload = resp.get("json") if isinstance(resp, Mapping) else None
            if not isinstance(payload, Mapping):
                continue
            items = payload.get("artifacts")
            if isinstance(items, list):
                for entry in items:
                    if isinstance(entry, Mapping) and entry.get("id"):
                        artifact_lookup.setdefault(
                            str(entry["id"]),
                            (
                                str(entry.get("path") or entry.get("name") or ""),
                                str(entry.get("workspace_id") or ""),
                                str(entry.get("sha256") or ""),
                            ),
                        )
            if payload.get("artifact_id"):
                artifact_lookup.setdefault(
                    str(payload["artifact_id"]),
                    (
                        str(payload.get("path") or payload.get("name") or ""),
                        str(payload.get("workspace_id") or ""),
                        str(payload.get("sha256") or ""),
                    ),
                )

        resource_docs: dict[tuple[str, str], str] = {}
        for key, resp in responses.items():
            if not key.startswith("GET "):
                continue
            parsed_key = urlsplit(key.removeprefix("GET ").strip())
            segs = [unquote(seg) for seg in parsed_key.path.split("/") if seg]
            if len(segs) == 4 and segs[:2] == ["v1", "workspaces"] and segs[3] == "resources":
                wid = segs[2]
                payload = resp.get("json") if isinstance(resp, Mapping) else None
                rlist = payload.get("resources") if isinstance(payload, Mapping) else None
                if isinstance(rlist, list):
                    for ritem in rlist:
                        if not isinstance(ritem, Mapping) or not ritem.get("id"):
                            continue
                        rname = str(ritem.get("name") or ritem.get("title") or "")
                        rmime = str(ritem.get("mime_type") or "").lower()
                        if (
                            Path(rname).suffix.lower() in _DOCUMENT_EXTENSIONS
                            or rmime == "application/pdf"
                            or "officedocument" in rmime
                        ):
                            resource_docs[(wid, str(ritem["id"]))] = rname or "attached document"

        for key in list(responses.keys()):
            if not key.startswith("GET "):
                continue
            parsed = urlsplit(key.removeprefix("GET ").strip())
            parts = [unquote(seg) for seg in parsed.path.split("/") if seg]
            info: OmittedDocumentRender | None = None
            entry_val = responses.get(key)
            raw_blob: bytes | None = None
            if isinstance(entry_val, Mapping) and isinstance(entry_val.get("bytes"), str):
                try:
                    raw_blob = base64.b64decode(entry_val["bytes"])
                except ValueError:
                    raw_blob = None
            if (
                len(parts) in {4, 5}
                and parts[:2] == ["v1", "workspaces"]
                and (parts[3] == "files" or parts[3:5] == ["files", "read"])
            ):
                wid = parts[2]
                rel = (parse_qs(parsed.query).get("path") or [""])[0]
                if rel:
                    info = index.omitted_for_path(rel, wid=wid)
            elif len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "bytes":
                aid = parts[2]
                apath, awid, asha = artifact_lookup.get(aid, ("", "", ""))
                if apath or asha:
                    info = index.omitted_for_path(apath, wid=awid, sha256=asha)
            elif (
                len(parts) == 6
                and parts[:2] == ["v1", "workspaces"]
                and parts[3] == "resources"
                and parts[5] == "preview"
            ):
                doc_title = resource_docs.get((parts[2], parts[4]))
                if doc_title:
                    info = OmittedDocumentRender(
                        document=doc_title,
                        page="preview",
                        placeholder=build_placeholder(doc_title, "preview"),
                    )
            if info is None and raw_blob is not None:
                info = index.omitted_for_blob_bytes(raw_blob)
            if info is not None:
                if info.is_image:
                    index.record_omitted_image(info, key=f"snapshot:{key}")
                responses[key] = {
                    "status": 404,
                    "error": {
                        "error": info.reason,
                        "message": info.placeholder,
                        "recoverable": False,
                    },
                }
                continue

            if isinstance(entry_val, dict):
                if "json" in entry_val:
                    entry_val["json"] = index.scrub_value(entry_val["json"])
                if isinstance(entry_val.get("bytes"), str):
                    entry_val["bytes"] = _scrub_base64_text_blob(entry_val["bytes"], index)

    if "sessions" in cleaned:
        cleaned["sessions"] = index.scrub_value(cleaned["sessions"])
    if "tables" in cleaned:
        cleaned["tables"] = index.scrub_value(cleaned["tables"])
    if "failures" in cleaned:
        cleaned["failures"] = index.scrub_value(cleaned["failures"])
    return cleaned


def can_scrub_archive_text_file(path: Path) -> bool:
    """Return True when an archived workspace/artifact file may carry text or Parquet."""
    suffix = path.suffix.lower()
    return suffix in _SCRUBBABLE_ARCHIVE_TEXT_EXTENSIONS or suffix == ".parquet"
