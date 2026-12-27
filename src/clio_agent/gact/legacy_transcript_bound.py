"""One-time spill-and-compact for legacy oversized transcript chunks.

Sessions written before the write-side payload bounds (97f43b1f) can hold
multi-megabyte ``tool_result`` text, ``structured_content``, inline base64 media
blocks, giant ``presentation`` blocks, or tens of megabytes of
``metadata.tools_called`` inside their ``_events/m`` chunks.

When :mod:`clio_agent.gact.transcript_pages` reads a chunk for a page, this
module checks whether any live atom in that chunk exceeds the current bounds:

* Post-fix chunks pass the fast check untouched (zero disk writes, zero store
  rewrites).
* Legacy oversized chunks have every full original payload spilled durably to
  ``<data_dir>/tool-output/<session_id>/legacy-spill/``, replaced in the atom
  with a head+tail preview (or file reference for binary media) naming the spill
  file, and the single chunk is rewritten once in ``clio-core`` (delete + put
  under the lane lock so the shrunk blob frees the stale tail).

Because compaction runs per touched chunk on demand, opening or paging a long
legacy session stays O(page) in time and memory and never loads unrelated
oversized messages such as a 191 MB historical turn.
"""

from __future__ import annotations

import base64
import binascii
import copy
import hashlib
import json
import logging
import mimetypes
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import msgspec

from clio_agent.arc.schema import Segment
from clio_agent.gact.evidence import _bounded_tool_call_result
from clio_agent.gact.structured_wire_bound import (
    BOUNDED_MARKER,
    bounded_structured_content,
    tool_structured_bytes,
)
from clio_agent.gact.tool_observer_parts import bound_tools_called_row
from clio_agent.paths import user_data_dir
from clio_agent.runtime.stream_audit import stream_audit
from clio_agent.tools.mcp_result_projection import (
    head_tail_preview,
    transcript_tool_result_chars,
)
from clio_agent.tools.mcp_results import CONTENT_BLOCK_BINARY_REF_REASON

logger = logging.getLogger(__name__)

#: Audited once when a legacy oversized chunk is spilled and compacted in place.
LEGACY_CHUNK_COMPACTED_EVENT = "legacy_transcript_chunk_compacted"
#: Audited if in-place store rewrite fails (the bounded in-memory copy is still served).
LEGACY_CHUNK_REWRITE_FAILED_EVENT = "legacy_transcript_chunk_rewrite_failed"

#: Non-tool part text bound (normal prose stays untouched; megabyte dumps spill).
_PROSE_TEXT_CAP = 65_536
#: Maximum bytes for tool ``arguments`` / ``input`` fields before spilling.
_ARGS_BYTES_CAP = 16_384
#: Maximum bytes for an envelope's ``metadata.tools_called`` list after row bounding.
_TOOLS_CALLED_TOTAL_BYTES_CAP = 65_536
#: Head/tail rows retained when a legacy ``tools_called`` list has hundreds of rows.
_TOOLS_CALLED_EDGE_ROWS = 20
#: Maximum bytes for any other single legacy metadata value before spilling.
_META_VALUE_BYTES_CAP = 65_536
#: Part types whose ``text`` / ``content`` use the tool-result preview cap.
_TOOL_PART_TYPES = frozenset({"tool_result", "tool_call"})

_SAFE_NAME_RE = re.compile(r"[^A-Za-z0-9._-]+")


def _safe_token(value: Any, fallback: str = "item") -> str:
    text = _SAFE_NAME_RE.sub("_", str(value or "").strip()).strip("._")
    return text[:64] if text else fallback


LEGACY_SPILL_SUBDIR = "legacy-spill"
LEGACY_TEXT_SPILL_RE = re.compile(
    r"\n\[Full legacy output \([\d,]+ chars\) saved to ([^\r\n]+)\]\Z"
)


def legacy_spill_dir(session_id: str) -> Path:
    """Return the data-store directory used by legacy transcript compaction."""
    return (
        user_data_dir() / "tool-output" / _safe_token(session_id, "session") / LEGACY_SPILL_SUBDIR
    )


def _write_spill_text(spill_dir: Path, stem: str, ext: str, text: str) -> Path:
    spill_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(text.encode("utf-8", errors="replace")).hexdigest()[:12]
    path = spill_dir / f"{stem}_{digest}{ext}"
    if not path.exists():
        path.write_text(text, encoding="utf-8")
    return path


def _write_spill_bytes(spill_dir: Path, stem: str, ext: str, data: bytes) -> Path:
    spill_dir.mkdir(parents=True, exist_ok=True)
    digest = hashlib.sha256(data).hexdigest()[:12]
    path = spill_dir / f"{stem}_{digest}{ext}"
    if not path.exists():
        path.write_bytes(data)
    return path


def _json_dumps(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _json_bytes(value: Any) -> int:
    try:
        return len(_json_dumps(value).encode("utf-8"))
    except (TypeError, ValueError):
        return len(repr(value).encode("utf-8"))


def _ext_for_mime(mime_type: str) -> str:
    ext = ""
    if mime_type:
        base_mime = mime_type.split(";", 1)[0].strip().lower()
        ext = mimetypes.guess_extension(base_mime) or ""
    if not ext or ext == ".jpe":
        return ".jpg" if ext == ".jpe" else ".bin"
    return ext


def _bound_text_with_spill(
    text: str,
    *,
    limit: int,
    spill_dir: Path,
    stem: str,
) -> tuple[str, bool]:
    if len(text) <= limit:
        return text, False
    path = _write_spill_text(spill_dir, stem, ".txt", text)
    suffix = f"\n[Full legacy output ({len(text):,} chars) saved to {path}]"
    preview_budget = max(128, limit - len(suffix))
    preview = head_tail_preview(text, preview_budget)
    bounded = f"{preview}{suffix}"
    if len(bounded) > limit:
        keep = max(64, limit - len(suffix))
        bounded = f"{preview[:keep]}{suffix}"
    return bounded, True


def _spill_binary_block(
    block: Mapping[str, Any],
    field: str,
    *,
    spill_dir: Path,
    stem: str,
) -> tuple[dict[str, Any], bool]:
    encoded = block.get(field)
    if not isinstance(encoded, str) or not encoded:
        return dict(block), False
    try:
        raw = base64.b64decode(encoded, validate=False)
    except (binascii.Error, ValueError):
        return dict(block), False
    mime = str(block.get("mimeType") or block.get("mime_type") or "")
    path = _write_spill_bytes(spill_dir, stem, _ext_for_mime(mime), raw)
    out = {k: v for k, v in block.items() if k != field}
    out["path"] = str(path)
    out["bytes"] = len(raw)
    out["elided"] = CONTENT_BLOCK_BINARY_REF_REASON
    return out, True


def _bound_content_blocks(
    blocks: list[Any],
    *,
    text_limit: int,
    spill_dir: Path,
    stem: str,
) -> tuple[list[Any], bool]:
    changed = False
    out: list[Any] = []
    for idx, block in enumerate(blocks):
        if not isinstance(block, Mapping):
            out.append(block)
            continue
        btype = block.get("type")
        if btype == "text":
            text = block.get("text")
            if isinstance(text, str) and len(text) > text_limit and not block.get("truncated"):
                path = _write_spill_text(spill_dir, f"{stem}_cb{idx}", ".txt", text)
                preview = head_tail_preview(text, text_limit)
                if len(preview) > text_limit:
                    preview = preview[:text_limit]
                out.append(
                    {
                        **block,
                        "text": preview,
                        "truncated": True,
                        "original_chars": len(text),
                        "full_output_path": str(path),
                    }
                )
                changed = True
                continue
        elif btype in ("image", "audio") and isinstance(block.get("data"), str) and block["data"]:
            spilled, did = _spill_binary_block(
                block, "data", spill_dir=spill_dir, stem=f"{stem}_cb{idx}"
            )
            out.append(spilled)
            changed = changed or did
            continue
        elif btype == "resource" and isinstance(block.get("resource"), Mapping):
            res = dict(block["resource"])
            res_changed = False
            rtext = res.get("text")
            if isinstance(rtext, str) and len(rtext) > text_limit and not res.get("truncated"):
                path = _write_spill_text(spill_dir, f"{stem}_cb{idx}_res", ".txt", rtext)
                preview = head_tail_preview(rtext, text_limit)
                if len(preview) > text_limit:
                    preview = preview[:text_limit]
                res["text"] = preview
                res["truncated"] = True
                res["original_chars"] = len(rtext)
                res["full_output_path"] = str(path)
                res_changed = True
            if isinstance(res.get("blob"), str) and res["blob"]:
                res, did = _spill_binary_block(
                    res, "blob", spill_dir=spill_dir, stem=f"{stem}_cb{idx}_blob"
                )
                res_changed = res_changed or did
            if res_changed:
                out.append({**block, "resource": res})
                changed = True
                continue
        out.append(block)
    return out, changed


def _bound_presentation(
    pres: Mapping[str, Any],
    *,
    text_limit: int,
    spill_dir: Path,
    stem: str,
) -> tuple[dict[str, Any], bool]:
    blocks = pres.get("blocks")
    if not isinstance(blocks, list):
        return dict(pres), False
    changed = False
    new_blocks: list[Any] = []
    for idx, block in enumerate(blocks):
        if not isinstance(block, Mapping):
            new_blocks.append(block)
            continue
        bcopy: dict[str, Any] | None = None
        for field in ("text", "detail"):
            val = block.get(field)
            if isinstance(val, str) and len(val) > text_limit:
                bounded, did = _bound_text_with_spill(
                    val,
                    limit=text_limit,
                    spill_dir=spill_dir,
                    stem=f"{stem}_pres{idx}_{field}",
                )
                if did:
                    if bcopy is None:
                        bcopy = dict(block)
                    bcopy[field] = bounded
                    changed = True
        new_blocks.append(bcopy if bcopy is not None else block)
    if not changed:
        return dict(pres), False
    out = dict(pres)
    out["blocks"] = new_blocks
    return out, True


def _bound_part_dict(
    part: Mapping[str, Any],
    *,
    msg_id: str,
    text_limit: int,
    struct_limit: int,
    spill_dir: Path,
) -> tuple[dict[str, Any] | None, int]:
    """Return ``(compacted_part, spilled_count)`` or ``(None, 0)`` if already bounded."""
    part_type = str(part.get("type") or "")
    part_id = _safe_token(part.get("id") or part.get("call_id"), "part")
    stem = f"{_safe_token(msg_id, 'msg')}_{part_id}"
    eff_text_limit = text_limit if part_type in _TOOL_PART_TYPES else _PROSE_TEXT_CAP

    out: dict[str, Any] | None = None
    spilled = 0

    def _mut() -> dict[str, Any]:
        nonlocal out
        if out is None:
            out = copy.deepcopy(dict(part))
        return out

    for field in ("text", "content"):
        val = part.get(field)
        if isinstance(val, str) and len(val) > eff_text_limit:
            bounded, did = _bound_text_with_spill(
                val,
                limit=eff_text_limit,
                spill_dir=spill_dir,
                stem=f"{stem}_{field}",
            )
            if did:
                _mut()[field] = bounded
                spilled += 1

    sc = part.get("structured_content")
    if sc is not None and not (isinstance(sc, Mapping) and sc.get(BOUNDED_MARKER)):
        sc_size = _json_bytes(sc)
        if sc_size > struct_limit:
            path = _write_spill_text(spill_dir, f"{stem}_structured", ".json", _json_dumps(sc))
            env = bounded_structured_content(sc, limit=struct_limit)
            if isinstance(env, dict):
                env["full_output_path"] = str(path)
            _mut()["structured_content"] = env
            spilled += 1

    cblocks = part.get("content_blocks")
    if isinstance(cblocks, list) and cblocks:
        bounded_cb, did = _bound_content_blocks(
            cblocks, text_limit=text_limit, spill_dir=spill_dir, stem=stem
        )
        if did:
            _mut()["content_blocks"] = bounded_cb
            spilled += 1

    pres = part.get("presentation")
    if isinstance(pres, Mapping):
        bounded_pres, did = _bound_presentation(
            pres, text_limit=text_limit, spill_dir=spill_dir, stem=stem
        )
        if did:
            _mut()["presentation"] = bounded_pres
            spilled += 1

    for field in ("arguments", "input"):
        val = part.get(field)
        if val is not None and not (isinstance(val, Mapping) and val.get("truncated") is True):
            size = len(val) if isinstance(val, str) else _json_bytes(val)
            if size > _ARGS_BYTES_CAP:
                raw_text = val if isinstance(val, str) else _json_dumps(val)
                ext = ".txt" if isinstance(val, str) else ".json"
                path = _write_spill_text(spill_dir, f"{stem}_{field}", ext, raw_text)
                if isinstance(val, str):
                    bounded, _ = _bound_text_with_spill(
                        val, limit=_ARGS_BYTES_CAP, spill_dir=spill_dir, stem=f"{stem}_{field}"
                    )
                    _mut()[field] = bounded
                else:
                    _mut()[field] = {
                        "truncated": True,
                        "original_bytes": size,
                        "preview": head_tail_preview(raw_text, 4096),
                        "full_output_path": str(path),
                    }
                spilled += 1

    meta = part.get("metadata")
    if isinstance(meta, Mapping) and "result" in meta:
        res = meta["result"]
        already_bounded = isinstance(res, Mapping) and (
            res.get("truncated") is True or bool(res.get(BOUNDED_MARKER))
        )
        if res is not None and not already_bounded and _json_bytes(res) > text_limit:
            path = _write_spill_text(spill_dir, f"{stem}_meta_result", ".json", _json_dumps(res))
            bounded_res = _bounded_tool_call_result(res, max_result_chars=text_limit)
            if isinstance(bounded_res, dict):
                bounded_res["full_output_path"] = str(path)
            _mut()["metadata"]["result"] = bounded_res
            spilled += 1

    return out, spilled


def _bound_envelope_dict(
    message: Mapping[str, Any],
    *,
    msg_id: str,
    text_limit: int,
    spill_dir: Path,
) -> tuple[dict[str, Any] | None, int]:
    """Return ``(compacted_envelope, spilled_count)`` or ``(None, 0)`` if bounded."""
    meta = message.get("metadata")
    if not isinstance(meta, Mapping) or not meta:
        return None, 0

    stem = _safe_token(msg_id, "msg")
    out_meta: dict[str, Any] | None = None
    spilled = 0

    def _mut_meta() -> dict[str, Any]:
        nonlocal out_meta
        if out_meta is None:
            out_meta = copy.deepcopy(dict(meta))
        return out_meta

    tools_called = meta.get("tools_called")
    if isinstance(tools_called, list) and tools_called and not meta.get("tools_called_spill_path"):
        tc_bytes = _json_bytes(tools_called)
        if tc_bytes > _TOOLS_CALLED_TOTAL_BYTES_CAP or any(
            isinstance(r, Mapping) and _json_bytes(r) > text_limit for r in tools_called
        ):
            path = _write_spill_text(
                spill_dir, f"{stem}_tools_called", ".json", _json_dumps(tools_called)
            )
            bounded_rows = [
                bound_tools_called_row(str(r.get("name") or ""), copy.deepcopy(dict(r)))
                if isinstance(r, Mapping)
                else r
                for r in tools_called
            ]
            if (
                _json_bytes(bounded_rows) > _TOOLS_CALLED_TOTAL_BYTES_CAP
                and len(bounded_rows) > _TOOLS_CALLED_EDGE_ROWS * 2
            ):
                total = len(bounded_rows)
                bounded_rows = [
                    *bounded_rows[:_TOOLS_CALLED_EDGE_ROWS],
                    {
                        "name": "_omitted",
                        "omitted_count": total - (_TOOLS_CALLED_EDGE_ROWS * 2),
                        "full_output_path": str(path),
                    },
                    *bounded_rows[-_TOOLS_CALLED_EDGE_ROWS:],
                ]
                _mut_meta()["tools_called_truncated"] = True
                _mut_meta()["tools_called_total"] = total
            _mut_meta()["tools_called"] = bounded_rows
            _mut_meta()["tools_called_spill_path"] = str(path)
            spilled += 1

    for key, val in meta.items():
        if key == "tools_called" or val is None:
            continue
        if isinstance(val, Mapping) and val.get("truncated") is True:
            continue
        size = len(val) if isinstance(val, str) else _json_bytes(val)
        if size > _META_VALUE_BYTES_CAP:
            raw_text = val if isinstance(val, str) else _json_dumps(val)
            ext = ".txt" if isinstance(val, str) else ".json"
            path = _write_spill_text(spill_dir, f"{stem}_meta_{_safe_token(key)}", ext, raw_text)
            _mut_meta()[key] = {
                "truncated": True,
                "original_bytes": size,
                "preview": head_tail_preview(raw_text, 4096),
                "full_output_path": str(path),
            }
            spilled += 1

    if out_meta is None:
        return None, 0
    out_msg = dict(message)
    out_msg["metadata"] = out_meta
    return out_msg, spilled


def bound_legacy_chunk_segments(
    segments: list[Segment],
    *,
    session_id: str,
    spill_dir: Path | None = None,
) -> tuple[list[Segment], bool, int]:
    """Return ``(segments, changed, spilled_fields)`` with legacy oversized atoms bounded."""
    text_limit = transcript_tool_result_chars()
    struct_limit = tool_structured_bytes()
    resolved_dir = spill_dir or legacy_spill_dir(session_id)

    changed = False
    spilled_total = 0
    out: list[Segment] = []

    for seg in segments:
        if seg.status != "live" or not isinstance(seg.content, Mapping):
            out.append(seg)
            continue
        content = seg.content
        msg_id = str(content.get("message_id") or "")
        new_content: dict[str, Any] | None = None

        if isinstance(content.get("part"), Mapping):
            new_part, spilled = _bound_part_dict(
                content["part"],
                msg_id=msg_id,
                text_limit=text_limit,
                struct_limit=struct_limit,
                spill_dir=resolved_dir,
            )
            if new_part is not None:
                new_content = dict(content)
                new_content["part"] = new_part
                spilled_total += spilled

        if isinstance(content.get("message"), Mapping):
            new_msg, spilled = _bound_envelope_dict(
                content["message"],
                msg_id=msg_id,
                text_limit=text_limit,
                spill_dir=resolved_dir,
            )
            if new_msg is not None:
                if new_content is None:
                    new_content = dict(content)
                new_content["message"] = new_msg
                spilled_total += spilled

        if new_content is not None:
            out.append(msgspec.structs.replace(seg, content=new_content))
            changed = True
            continue

        out.append(seg)

    return out, changed, spilled_total


def compact_legacy_chunk_if_needed(
    store: Any,
    session_id: str,
    scope: str,
    segments: list[Segment],
) -> list[Segment]:
    """Bound any oversized legacy atoms in ``segments`` and shrink the chunk once in store.

    Caller must hold the lane lock for ``(session_id, MESSAGE_PART_SCOPE)``.
    """
    compacted, changed, spilled = bound_legacy_chunk_segments(segments, session_id=session_id)
    if not changed:
        return segments

    name = store._record_name(session_id, scope)
    before_bytes = 0
    sizes = getattr(store._store, "sizes", None)
    if callable(sizes):
        try:
            sizes_map = sizes("segments", [name])
            if isinstance(sizes_map, Mapping):
                before_bytes = int(sizes_map.get(name, 0) or 0)
        except Exception:  # noqa: BLE001
            before_bytes = 0

    try:
        with store._lock_for(session_id, scope):
            delete_fn = getattr(store._store, "delete", None)
            if callable(delete_fn):
                delete_fn("segments", name)
            store._put_scope(session_id, scope, compacted, mark=None)
            key = (session_id, scope)
            if key in store._loaded:
                store._scopes[key] = list(compacted)
        after_bytes = 0
        if callable(sizes):
            try:
                sizes_map = sizes("segments", [name])
                if isinstance(sizes_map, Mapping):
                    after_bytes = int(sizes_map.get(name, 0) or 0)
            except Exception:  # noqa: BLE001
                after_bytes = 0
        stream_audit(
            LEGACY_CHUNK_COMPACTED_EVENT,
            session_id=session_id,
            scope=scope,
            before_bytes=before_bytes,
            after_bytes=after_bytes,
            spilled_fields=spilled,
        )
        logger.info(
            "reason=%s session=%s scope=%s before_bytes=%d after_bytes=%d spilled=%d",
            LEGACY_CHUNK_COMPACTED_EVENT,
            session_id,
            scope,
            before_bytes,
            after_bytes,
            spilled,
        )
    except Exception as exc:  # noqa: BLE001 - still serve bounded segments to caller
        stream_audit(
            LEGACY_CHUNK_REWRITE_FAILED_EVENT,
            session_id=session_id,
            scope=scope,
            spilled_fields=spilled,
            error=str(exc),
        )
        logger.warning(
            "reason=%s session=%s scope=%s error=%s",
            LEGACY_CHUNK_REWRITE_FAILED_EVENT,
            session_id,
            scope,
            exc,
        )
    return compacted


__all__ = [
    "LEGACY_CHUNK_COMPACTED_EVENT",
    "LEGACY_CHUNK_REWRITE_FAILED_EVENT",
    "LEGACY_SPILL_SUBDIR",
    "LEGACY_TEXT_SPILL_RE",
    "bound_legacy_chunk_segments",
    "compact_legacy_chunk_if_needed",
    "legacy_spill_dir",
]
