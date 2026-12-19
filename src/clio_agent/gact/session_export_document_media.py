"""Omit document-rendered images from portable session exports when requested.

Sharing a conversation about a licensed or paywalled document should keep the
transcript, tool activity, science log, and interactive app captures while
replacing rendered document pages or extracted document figures with short
placeholders naming the source document and page.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
from collections.abc import Mapping
from copy import deepcopy
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import parse_qs, unquote, urlsplit

from clio_agent.platform_paths import path_is_within, win_extended_path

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

_PAGE_RE = re.compile(r"^(?:page|pg|p)[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_SLIDE_RE = re.compile(r"^(?:slide|sheet)[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_CONTACT_RE = re.compile(r"^contact[-_]?sheet[-_]?0*([1-9]\d*)(?:[-_.].*)?$", re.IGNORECASE)
_FIGURE_RE = re.compile(r"^(?:fig(?:ure)?)[-_.]?0*([1-9]\d*[a-z]?)(?:[-_.].*)?$", re.IGNORECASE)
_DATA_IMAGE_RE = re.compile(r"^data:image/[a-z0-9.+-]+;base64,", re.IGNORECASE)


@dataclass(frozen=True)
class OmittedDocumentRender:
    """Metadata describing one omitted document-derived image or preview."""

    document: str
    page: str
    placeholder: str
    source_path: str = ""

    def omission_entry(
        self,
        *,
        session_id: str | None = None,
        path: str | None = None,
        artifact_id: str | None = None,
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "reason": "document_render_omitted",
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


def format_pages_label(pages: list[int] | tuple[int, ...]) -> str:
    """Format 1-based page numbers compactly."""
    clean = sorted({int(p) for p in pages if isinstance(p, int) and p > 0})
    if not clean:
        return "all pages"
    if len(clean) == 1:
        return f"page {clean[0]}"
    if clean[-1] - clean[0] + 1 == len(clean):
        return f"pages {clean[0]}–{clean[-1]}"
    joined = ", ".join(str(p) for p in clean[:6])
    if len(clean) > 6:
        joined += f", … ({len(clean)} pages)"
    return f"pages {joined}"


def build_placeholder(document: str, page: str) -> str:
    """Construct the short human-readable placeholder for an omitted render."""
    doc_label = document.strip() or "attached document"
    page_label = page.strip()
    if page_label:
        return f"Document image omitted ({doc_label}, {page_label})"
    return f"Document image omitted ({doc_label})"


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

    def rank(item: Path) -> tuple[int, int, int, str]:
        stem = item.stem.lower()
        ext_priority = 0 if item.suffix.lower() == ".pdf" else 1
        derived = 1 if stem.startswith(_DERIVED_DOC_PREFIXES) else 0
        generic = 1 if stem in _GENERIC_DOC_STEMS else 0
        return (derived, generic, ext_priority, item.name.lower())

    ordered = sorted(candidates, key=rank)
    best = ordered[0]
    if best.stem.lower() in _GENERIC_DOC_STEMS or best.stem.lower().startswith(
        _DERIVED_DOC_PREFIXES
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
    if match := _SLIDE_RE.match(stem):
        return f"slide {int(match.group(1))}"
    if match := _CONTACT_RE.match(stem):
        return f"contact sheet {int(match.group(1))}"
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
    return stem or "rendered view"


class DocumentRenderIndex:
    """Session-tree index of document-derived images and previews."""

    def __init__(self, app: FastAPI, transcript: Mapping[str, Any]) -> None:
        self._roots_by_wid: dict[str, list[Path]] = {}
        self._root_docs_by_wid: dict[str, list[str]] = {}
        self._dir_docs: dict[str, tuple[str, Path | None]] = {}
        self._by_norm_path: dict[str, OmittedDocumentRender] = {}
        self._by_sha: dict[str, OmittedDocumentRender] = {}
        self._by_spill_file: dict[tuple[str, str], OmittedDocumentRender] = {}
        self._by_call_id: dict[str, OmittedDocumentRender] = {}
        self._figure_page_cache: dict[str, dict[str, int]] = {}
        self._build(app, transcript)

    def _workspace_roots(self, app: FastAPI, wid: str) -> list[Path]:
        if wid in self._roots_by_wid:
            return self._roots_by_wid[wid]
        ws = app.state.workspaces.get(wid) if getattr(app.state, "workspaces", None) else None
        if ws is None:
            self._roots_by_wid[wid] = []
            return []
        values = [ws.root_path, *(ws.config.get("granted_write_roots", []) or [])]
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
        return "attached document"

    def _record_manifest_payload(self, payload: Mapping[str, Any]) -> None:
        if payload.get("schema") != "clio.document-preparation.v1":
            return
        source = str(payload.get("source") or payload.get("pdf") or "")
        doc_name = Path(source.replace("\\", "/")).name if source else "attached document"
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

    def _scan_workspace(self, wid: str, roots: list[Path]) -> None:
        sha_to_root_name: dict[str, str] = {}
        root_names: list[str] = []
        for root in roots:
            walk_root = Path(win_extended_path(root))
            if not walk_root.is_dir():
                continue
            root_docs: list[Path] = []
            try:
                for child in sorted(walk_root.iterdir()):
                    if child.is_file() and child.suffix.lower() in _DOCUMENT_EXTENSIONS:
                        root_docs.append(child)
                        if not child.stem.lower().startswith(_DERIVED_DOC_PREFIXES):
                            sha = _file_sha256(child)
                            if sha:
                                sha_to_root_name.setdefault(sha, child.name)
            except OSError:
                pass
            if root_docs:
                primary, _ = _choose_primary_document(root_docs, sha_to_root_name)
                if primary and primary not in root_names:
                    root_names.append(primary)

            for directory, dirs, files in os.walk(walk_root, followlinks=False):
                base = Path(directory)
                rel_parts = base.relative_to(walk_root).parts if base != walk_root else ()
                # Inspect .tmp/clio-documents/output/*/manifest.json, skip heavy caches.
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
                            self._record_manifest_payload(manifest_data)
                    except (OSError, ValueError):
                        pass
                    continue
                if rel_parts and rel_parts[0].startswith("."):
                    continue
                if base == walk_root:
                    continue
                doc_files = [
                    base / fname
                    for fname in files
                    if Path(fname).suffix.lower() in _DOCUMENT_EXTENSIONS
                ]
                if doc_files:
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
                    )
                return existing

        norm = _norm_path(raw_path) if raw_path else ""
        if norm and norm in self._by_norm_path:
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
            )

        if not raw_path:
            return None

        suffix = Path(raw_path).suffix.lower()
        if suffix not in _IMAGE_EXTENSIONS:
            return None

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
            if resolved_norm in self._by_norm_path:
                return self._by_norm_path[resolved_norm]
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
            # Walk ancestor directories strictly inside the workspace root.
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

        # Rendered page/slide/contact-sheet image in scratch or workspace root.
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
    ) -> None:
        if call_id:
            self._by_call_id[call_id] = info
        if raw_path:
            self._by_norm_path[_norm_path(raw_path)] = info
        if resolved_path is not None:
            self._by_norm_path[_norm_path(resolved_path)] = info
        for digest in (sha256, snapshot_sha256):
            if digest:
                self._by_sha.setdefault(digest, info)
        if snapshot_ref.startswith("clio-tool-output:"):
            rel = snapshot_ref.removeprefix("clio-tool-output:")
            parts = rel.split("/", 1)
            if len(parts) == 2:
                self._by_spill_file[(parts[0], parts[1])] = info
            elif sid:
                self._by_spill_file[(sid, parts[0])] = info

    @staticmethod
    def _unwrap_tool_result(output: Any) -> dict[str, Any] | None:
        if isinstance(output, Mapping):
            inner = output.get("structuredContent", output.get("structured_content", output))
            if isinstance(inner, Mapping):
                return dict(inner)
        return None

    def _build(self, app: FastAPI, transcript: Mapping[str, Any]) -> None:
        rows = [transcript, *(transcript.get("children") or ())]
        seen_wids: set[str] = set()
        for row in rows:
            wid = str((row.get("session") or {}).get("workspace_id") or "")
            if wid and wid not in seen_wids:
                seen_wids.add(wid)
                roots = self._workspace_roots(app, wid)
                self._scan_workspace(wid, roots)
            for context in row.get("context_files") or ():
                if isinstance(context, Mapping) and context.get("path"):
                    cpath = Path(str(context["path"]))
                    if cpath.suffix.lower() in _DOCUMENT_EXTENSIONS and wid:
                        existing = self._root_docs_by_wid.setdefault(wid, [])
                        if cpath.name not in existing:
                            existing.append(cpath.name)
            for record in row.get("tool_records") or ():
                if not isinstance(record, Mapping):
                    continue
                unwrapped = self._unwrap_tool_result(record.get("output"))
                if unwrapped is not None:
                    self._record_manifest_payload(unwrapped)

        # Two passes so workspace hits populate SHA-256 table before scratch copies are checked.
        pending: list[tuple[str, str, str, str, dict[str, Any]]] = []
        for row in rows:
            sid = str((row.get("session") or {}).get("id") or "")
            wid = str((row.get("session") or {}).get("workspace_id") or "")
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

        for _pass in range(2):
            for sid, wid, call_id, tool_name, desc in pending:
                if call_id and call_id in self._by_call_id:
                    continue
                raw_path = str(desc.get("path") or "")
                pages_raw = desc.get("pages")
                pages = (
                    [int(p) for p in pages_raw if isinstance(p, int)]
                    if isinstance(pages_raw, list)
                    else None
                )
                sha256 = str(desc.get("sha256") or "")
                snap_sha = str(desc.get("snapshot_sha256") or "")
                snap_ref = str(desc.get("snapshot") or "")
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
                    )

    def omitted_for_call(self, call_id: str) -> OmittedDocumentRender | None:
        return self._by_call_id.get(call_id)

    def omitted_for_spill_file(self, sid: str, source: Path) -> OmittedDocumentRender | None:
        direct = self._by_spill_file.get((sid, source.name))
        if direct is not None:
            return direct
        sha = _file_sha256(source)
        if sha and sha in self._by_sha:
            return self._by_sha[sha]
        return None

    def omitted_for_path(
        self, path: str | Path, *, wid: str = "", sha256: str = ""
    ) -> OmittedDocumentRender | None:
        return self._classify_candidate(
            str(path),
            wid=wid,
            sha256=sha256,
        )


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
    """Return a deep-copied transcript with document-render image payloads replaced."""
    cleaned = deepcopy(transcript)
    extra_omissions: list[dict[str, Any]] = []

    for row in [cleaned, *(cleaned.get("children") or [])]:
        sid = str((row.get("session") or {}).get("id") or "")
        wid = str((row.get("session") or {}).get("workspace_id") or "")
        default_doc = index._default_document_for_workspace(wid)

        omitted_turn_placeholders: list[str] = []
        new_messages: list[dict[str, Any]] = []
        for message in row.get("messages") or ():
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
                        p["content"] = _scrub_tool_output_value(
                            {"content": p.get("content") or []}, info
                        ).get("content", [])
                        meta = dict(p["metadata"]) if isinstance(p.get("metadata"), Mapping) else {}
                        if isinstance(meta.get("result"), Mapping):
                            meta["result"] = _scrub_descriptor_dict(meta["result"], info)
                        p["metadata"] = meta
                        p["presentation"] = _scrub_presentation(p.get("presentation"), info)
                new_parts.append(p)
            msg["parts"] = new_parts
            new_messages.append(msg)
        row["messages"] = new_messages

        new_records: list[dict[str, Any]] = []
        for record in row.get("tool_records") or ():
            rec = dict(record)
            call_id = str(rec.get("call_id") or "")
            info = index.omitted_for_call(call_id)
            if info is not None and "output" in rec:
                rec["output"] = _scrub_tool_output_value(rec["output"], info)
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
                    payload["result"] = _scrub_tool_output_value(payload["result"], info)
                if fallback_placeholder and ev.get("event_type") in {
                    "turn.started",
                    "user.message",
                }:
                    payload = _scrub_data_images_in_obj(payload, fallback_placeholder)
                ev["payload"] = payload
            new_events.append(ev)
        row["semantic_events"] = new_events

    return cleaned, extra_omissions


def scrub_snapshot_document_renders(
    snapshot: Mapping[str, Any],
    index: DocumentRenderIndex,
    manifest: Mapping[str, Any],
) -> dict[str, Any]:
    """Remove captured bytes of omitted document renders from visual_review.snapshot."""
    cleaned = deepcopy(dict(snapshot))
    responses = cleaned.get("responses")
    if not isinstance(responses, dict):
        return cleaned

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
        items = payload.get("artifacts") if isinstance(payload, Mapping) else None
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
        # GET /v1/workspaces/{wid}/files?path=...
        if len(parts) == 4 and parts[:2] == ["v1", "workspaces"] and parts[3] == "files":
            wid = parts[2]
            rel = (parse_qs(parsed.query).get("path") or [""])[0]
            if rel:
                info = index.omitted_for_path(rel, wid=wid)
        # GET /v1/artifacts/{aid}/bytes
        elif len(parts) == 4 and parts[:2] == ["v1", "artifacts"] and parts[3] == "bytes":
            aid = parts[2]
            apath, awid, asha = artifact_lookup.get(aid, ("", "", ""))
            if apath or asha:
                info = index.omitted_for_path(apath, wid=awid, sha256=asha)
        # GET /v1/workspaces/{wid}/resources/{rid}/preview
        elif (
            len(parts) == 5
            and parts[:2] == ["v1", "workspaces"]
            and parts[3] == "resources"
            and parts[4] == "preview"
        ):
            doc_title = resource_docs.get((parts[2], parts[3]))
            if doc_title:
                info = OmittedDocumentRender(
                    document=doc_title,
                    page="preview",
                    placeholder=build_placeholder(doc_title, "preview"),
                )
        if info is not None:
            responses[key] = {
                "status": 404,
                "error": {
                    "error": "document_render_omitted",
                    "message": info.placeholder,
                    "recoverable": False,
                },
            }
    return cleaned
