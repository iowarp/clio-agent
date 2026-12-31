"""Lossless, on-demand compressed archive pieces (``clio.archive-pieces.v1``).

Splits an interactive HTML session archive into inert
``<script type="application/octet-stream" data-clio-piece="...">`` blocks
(gzip + contiguous base64) so the browser decompresses only the small boot
index and active session view on load, while retaining 100% of every session's
messages, tool calls/results, semantic events, loaded skills, science log, and
spilled tool outputs inside the single ``.html`` file.
"""

from __future__ import annotations

import base64
import binascii
import gzip
import hashlib
import io
import json
import re
import zipfile
from collections import deque
from collections.abc import Iterator, Mapping
from typing import Any
from urllib.parse import quote

from clio_agent.gact.protocol.v3.tool_reference import (
    TOOL_INLINE_CHARS,
    approximate_chars,
    bound_input,
    stamp_body_revisions,
    tool_reference,
)
from clio_agent.gact.session_export_document import escape
from clio_agent.gact.session_export_projection import project_session_archive_view

ARCHIVE_PIECES_FORMAT = "clio.archive-pieces.v1"
BLOB_STRING_MIN_CHARS = 16_384
TOOL_BUCKET_MAX_CHARS = 131_072
RAW_TOOL_BUCKET_MAX_ITEMS = 50
RAW_EVENT_BUCKET_MAX_ITEMS = 250
RAW_BUCKET_MAX_CHARS = 262_144
SPAWN_OUTPUT_INLINE_CHARS = 4_096
SNAPSHOT_BYTES_INLINE_CHARS = 4_096
SNAPSHOT_JSON_INLINE_CHARS = 65_536

_BASE64_RAW_CHUNK_BYTES = 3 * 32_768  # 98,304 bytes -> exact base64 quantum boundary
_ENCODE_FLUSH_BYTES = 128 * 1024

_SPAWN_TOOL_NAMES = frozenset({"spawn_agent_task", "spawn_agents_parallel", "fork", "run_workflow"})
_SPAWN_OUTPUT_KEYS = frozenset({"session_id", "child_session_id", "forked", "handle"})
_RAW_META_KNOWN_KEYS = frozenset(
    {
        "version",
        "export_schema",
        "mode",
        "exported_at",
        "transforms",
        "science_log",
        "children",
        "session",
        "workspace",
        "relationship",
        "context_files",
        "messages",
        "tool_records",
        "semantic_events",
        "loaded_skills",
        "interactions",
        "recording",
    }
)

_PIECE_RE = re.compile(
    r'<script\s+type="application/octet-stream"\s+id="clio-piece-[^"]+"\s+'
    r'data-clio-piece="([^"]+)">([A-Za-z0-9+/=]*)</script>'
)


class _Base64ChunkSink(io.RawIOBase):
    """Writable binary sink that emits contiguous base64 strings on 3-byte boundaries."""

    def __init__(self) -> None:
        self._pending = bytearray()
        self._chunks: deque[str] = deque()
        self._written = 0

    def writable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._written

    def write(self, b: Any) -> int:
        data = bytes(b)
        self._pending.extend(data)
        self._written += len(data)
        if len(self._pending) >= _BASE64_RAW_CHUNK_BYTES:
            n = (len(self._pending) // 3) * 3
            self._chunks.append(base64.b64encode(self._pending[:n]).decode("ascii"))
            del self._pending[:n]
        return len(data)

    def drain(self) -> Iterator[str]:
        while self._chunks:
            yield self._chunks.popleft()

    def finish(self) -> str:
        if not self._pending:
            return ""
        tail = base64.b64encode(self._pending).decode("ascii")
        self._pending.clear()
        return tail


def _gzip_bytes(raw_bytes: bytes) -> bytes:
    sink = io.BytesIO()
    with gzip.GzipFile(filename="", fileobj=sink, mode="wb", mtime=0) as gz:
        for offset in range(0, len(raw_bytes), _ENCODE_FLUSH_BYTES):
            gz.write(raw_bytes[offset : offset + _ENCODE_FLUSH_BYTES])
    return sink.getvalue()


def iter_gzip_piece(piece_id: str, gz_bytes: bytes) -> Iterator[str]:
    """Yield one inert ``<script type="application/octet-stream">`` element from gzip bytes."""
    safe_id = escape(piece_id)
    yield (
        f'<script type="application/octet-stream" id="clio-piece-{safe_id}" '
        f'data-clio-piece="{safe_id}">'
    )
    for offset in range(0, len(gz_bytes), _BASE64_RAW_CHUNK_BYTES):
        yield base64.b64encode(gz_bytes[offset : offset + _BASE64_RAW_CHUNK_BYTES]).decode("ascii")
    yield "</script>"


def iter_bytes_piece(piece_id: str, raw_bytes: bytes) -> Iterator[str]:
    """Stream-compress ``raw_bytes`` into one inert base64 gzip piece element."""
    safe_id = escape(piece_id)
    yield (
        f'<script type="application/octet-stream" id="clio-piece-{safe_id}" '
        f'data-clio-piece="{safe_id}">'
    )
    sink = _Base64ChunkSink()
    with gzip.GzipFile(filename="", fileobj=sink, mode="wb", mtime=0) as gz:
        for offset in range(0, len(raw_bytes), _ENCODE_FLUSH_BYTES):
            gz.write(raw_bytes[offset : offset + _ENCODE_FLUSH_BYTES])
            yield from sink.drain()
    yield from sink.drain()
    tail = sink.finish()
    if tail:
        yield tail
    yield "</script>"


def iter_json_piece(piece_id: str, value: Any) -> Iterator[str]:
    """Stream JSON directly through gzip and base64 into one inert piece element."""
    safe_id = escape(piece_id)
    yield (
        f'<script type="application/octet-stream" id="clio-piece-{safe_id}" '
        f'data-clio-piece="{safe_id}">'
    )
    sink = _Base64ChunkSink()
    encoder = json.JSONEncoder(ensure_ascii=False, separators=(",", ":"))
    buf = bytearray()
    with gzip.GzipFile(filename="", fileobj=sink, mode="wb", mtime=0) as gz:
        for token in encoder.iterencode(value):
            buf.extend(token.encode("utf-8"))
            if len(buf) >= _ENCODE_FLUSH_BYTES:
                gz.write(buf)
                buf.clear()
                yield from sink.drain()
        if buf:
            gz.write(buf)
            buf.clear()
            yield from sink.drain()
    yield from sink.drain()
    tail = sink.finish()
    if tail:
        yield tail
    yield "</script>"


def viewer_loader_script() -> str:
    """Return the sole executable bootstrap script that inflates and evaluates ``viewer-js``."""
    return (
        "(()=>{"
        "const fail=(error)=>{"
        "const el=document.getElementById('archive-status');"
        "if(el)el.textContent='Interactive review could not start; "
        "the saved document remains readable. '+error;"
        "};"
        "try{"
        "const node=document.getElementById('clio-piece-viewer-js');"
        "const raw=node?(node.textContent||''):'';"
        "let off=0;"
        "const stream=new ReadableStream({"
        "pull(controller){"
        "if(off>=raw.length){controller.close();return;}"
        "const bin=atob(raw.slice(off,off+65536));"
        "off+=65536;"
        "const out=new Uint8Array(bin.length);"
        "for(let i=0;i<bin.length;i+=1)out[i]=bin.charCodeAt(i);"
        "controller.enqueue(out);"
        "}"
        "});"
        "new Response(stream.pipeThrough(new DecompressionStream('gzip')))"
        ".text().then((source)=>(0,eval)(source)).catch(fail);"
        "}catch(error){fail(error);}"
        "})();"
    )


class BlobCollector:
    """Lossless content-addressed deduplicator for large strings and binary payloads.

    Every string with ``len(s) >= min_chars`` is replaced by
    ``{"__clio_blob__": blob_id, "kind": "utf8", "chars": len(s)}`` where
    ``blob_id`` is ``"blob-" + sha256(utf8_bytes)[:24]``. Any input dict that
    already contains ``"__clio_blob__"`` or ``"__clio_escaped__"`` is wrapped
    as ``{"__clio_escaped__": encoded_dict}`` so encoding is a strict bijection.
    """

    def __init__(self, *, min_chars: int = BLOB_STRING_MIN_CHARS) -> None:
        self.min_chars = min_chars
        self._seen: set[str] = set()
        self._pending: dict[str, bytes] = {}

    def put_bytes(self, raw_bytes: bytes) -> str:
        """Store ``raw_bytes`` gzipped once by content hash and return its ``blob_id``."""
        blob_id = "blob-" + hashlib.sha256(raw_bytes).hexdigest()[:24]
        if blob_id not in self._seen:
            self._seen.add(blob_id)
            self._pending[blob_id] = _gzip_bytes(raw_bytes)
        return blob_id

    def put_utf8(self, text: str) -> str:
        """Store UTF-8 bytes of ``text`` once by content hash and return its ``blob_id``."""
        return self.put_bytes(text.encode("utf-8"))

    def encode(self, value: Any) -> Any:
        """Recursively replace large strings with content-addressed blob references."""
        if isinstance(value, str):
            if len(value) >= self.min_chars:
                blob_id = self.put_utf8(value)
                return {"__clio_blob__": blob_id, "kind": "utf8", "chars": len(value)}
            return value
        if isinstance(value, dict):
            encoded = {key: self.encode(item) for key, item in value.items()}
            if "__clio_blob__" in value or "__clio_escaped__" in value:
                return {"__clio_escaped__": encoded}
            return encoded
        if isinstance(value, list):
            return [self.encode(item) for item in value]
        if isinstance(value, tuple):
            return [self.encode(item) for item in value]
        return value

    def drain_pieces(self) -> Iterator[str]:
        """Yield inert HTML piece elements for newly recorded blobs and release memory."""
        while self._pending:
            blob_id, gz_bytes = self._pending.popitem()
            yield from iter_gzip_piece(blob_id, gz_bytes)


def _is_spawn_tool(tool: Mapping[str, Any]) -> bool:
    name = tool.get("name")
    if isinstance(name, str) and name in _SPAWN_TOOL_NAMES:
        return True
    output = tool.get("output")
    if isinstance(output, Mapping):
        if _SPAWN_OUTPUT_KEYS.intersection(output.keys()):
            return True
        structured = output.get("structuredContent", output.get("structured_content"))
        if isinstance(structured, Mapping) and _SPAWN_OUTPUT_KEYS.intersection(structured.keys()):
            return True
    presentation = tool.get("presentation")
    if isinstance(presentation, Mapping):
        for block in presentation.get("blocks") or ():
            if isinstance(block, Mapping) and block.get("target") == "session":
                return True
    return False


def _slim_spawn_tool(
    tool: dict[str, Any],
    message_id: str,
    *,
    body_piece: str | None = None,
    full_chars: int | None = None,
) -> dict[str, Any]:
    slim = tool_reference(tool, message_id)
    if (
        "output" not in slim
        and "output" in tool
        and approximate_chars(tool["output"], SPAWN_OUTPUT_INLINE_CHARS)
        <= SPAWN_OUTPUT_INLINE_CHARS
    ):
        slim["output"] = tool["output"]
    if isinstance(slim.get("body"), dict):
        stamp_body_revisions([slim])
        if full_chars is not None:
            slim["body"]["full_chars"] = full_chars
        if body_piece is not None:
            slim["body"]["piece"] = body_piece
    return slim


def _tool_message_map(view: Mapping[str, Any]) -> dict[str, str]:
    mapping: dict[str, str] = {}
    for message in view.get("messages") or ():
        if not isinstance(message, Mapping):
            continue
        msg_id = str(message.get("id") or "")
        for block in message.get("blocks") or ():
            if isinstance(block, Mapping) and block.get("type") == "tool":
                tid = str(block.get("tool_id") or "")
                if tid and tid not in mapping:
                    mapping[tid] = msg_id
    return mapping


def _iter_session_view_pieces(
    idx: int,
    row: dict[str, Any],
    manifest: dict[str, Any],
    blobs: BlobCollector,
    spawn_tools: dict[str, list[dict[str, Any]]],
    tool_body_pieces: dict[str, dict[str, str]],
) -> Iterator[str]:
    sid = str(row["session"]["id"])
    view = project_session_archive_view(row, manifest)
    msg_by_tool = _tool_message_map(view)

    session_spawns: list[dict[str, Any]] = []
    session_tool_pieces: dict[str, str] = {}
    slim_tools: list[dict[str, Any]] = []

    current_bucket: dict[str, Any] = {}
    current_chars = 2
    bucket_idx = 0

    for tool in view.get("tools") or ():
        if not isinstance(tool, dict):
            continue
        tid = str(tool.get("id") or "")
        message_id = msg_by_tool.get(tid, "")
        slim = tool_reference(tool, message_id)
        if (
            "body" not in slim
            and approximate_chars(tool.get("input"), TOOL_INLINE_CHARS) > TOOL_INLINE_CHARS
        ):
            bound_input(slim)
            if slim.get("input_truncated"):
                slim["body"] = {"message_id": message_id}

        assigned_piece: str | None = None
        tool_full_chars: int | None = None

        if "body" in slim:
            stamp_body_revisions([slim])
            tool_full_chars = approximate_chars(tool)
            slim["body"]["full_chars"] = tool_full_chars
            encoded_full = blobs.encode(tool)
            item_chars = approximate_chars(encoded_full)
            if current_bucket and current_chars + item_chars > TOOL_BUCKET_MAX_CHARS:
                yield from iter_json_piece(f"tools-{idx}-{bucket_idx}", current_bucket)
                bucket_idx += 1
                current_bucket = {}
                current_chars = 2
            assigned_piece = f"tools-{idx}-{bucket_idx}"
            current_bucket[tid] = encoded_full
            current_chars += len(tid) + 6 + item_chars
            slim["body"]["piece"] = assigned_piece
            session_tool_pieces[tid] = assigned_piece
            slim_tools.append(slim)
            if current_chars >= TOOL_BUCKET_MAX_CHARS:
                yield from iter_json_piece(assigned_piece, current_bucket)
                bucket_idx += 1
                current_bucket = {}
                current_chars = 2
        else:
            slim_tools.append(tool)

        if _is_spawn_tool(tool):
            session_spawns.append(
                _slim_spawn_tool(
                    tool,
                    message_id,
                    body_piece=assigned_piece,
                    full_chars=tool_full_chars,
                )
            )

    if current_bucket:
        yield from iter_json_piece(f"tools-{idx}-{bucket_idx}", current_bucket)

    spawn_tools[sid] = session_spawns
    tool_body_pieces[sid] = session_tool_pieces

    view["tools"] = slim_tools
    yield from iter_json_piece(f"view-{idx}", blobs.encode(view))


def _iter_raw_session_pieces(
    idx: int,
    row: dict[str, Any],
    blobs: BlobCollector,
) -> Iterator[str]:
    tool_records = row.get("tool_records") or []
    tool_record_summaries: list[dict[str, Any]] = []
    tool_record_piece_ids: list[str] = []

    raw_tool_bucket: list[dict[str, Any]] = []
    raw_tool_chars = 2
    raw_tool_bkt = 0
    for i, record in enumerate(tool_records):
        rec_chars = approximate_chars(record, RAW_BUCKET_MAX_CHARS)
        if raw_tool_bucket and (
            len(raw_tool_bucket) >= RAW_TOOL_BUCKET_MAX_ITEMS
            or raw_tool_chars + rec_chars > RAW_BUCKET_MAX_CHARS
        ):
            piece_id = f"raw-tools-{idx}-{raw_tool_bkt}"
            yield from iter_json_piece(piece_id, blobs.encode(raw_tool_bucket))
            tool_record_piece_ids.append(piece_id)
            raw_tool_bkt += 1
            raw_tool_bucket = []
            raw_tool_chars = 2
        piece_id = f"raw-tools-{idx}-{raw_tool_bkt}"
        raw_tool_bucket.append(record)
        raw_tool_chars += rec_chars
        tool_record_summaries.append(
            {
                "index": i,
                "call_id": record.get("call_id"),
                "tool": record.get("tool"),
                "error": record.get("error"),
                "piece": piece_id,
            }
        )
        if (
            len(raw_tool_bucket) >= RAW_TOOL_BUCKET_MAX_ITEMS
            or raw_tool_chars >= RAW_BUCKET_MAX_CHARS
        ):
            yield from iter_json_piece(piece_id, blobs.encode(raw_tool_bucket))
            tool_record_piece_ids.append(piece_id)
            raw_tool_bkt += 1
            raw_tool_bucket = []
            raw_tool_chars = 2
    if raw_tool_bucket:
        piece_id = f"raw-tools-{idx}-{raw_tool_bkt}"
        yield from iter_json_piece(piece_id, blobs.encode(raw_tool_bucket))
        tool_record_piece_ids.append(piece_id)

    semantic_events = row.get("semantic_events") or []
    semantic_event_piece_ids: list[str] = []

    event_bucket: list[dict[str, Any]] = []
    event_chars = 2
    event_bkt = 0
    for event in semantic_events:
        ev_chars = approximate_chars(event, RAW_BUCKET_MAX_CHARS)
        if event_bucket and (
            len(event_bucket) >= RAW_EVENT_BUCKET_MAX_ITEMS
            or event_chars + ev_chars > RAW_BUCKET_MAX_CHARS
        ):
            piece_id = f"raw-events-{idx}-{event_bkt}"
            yield from iter_json_piece(piece_id, blobs.encode(event_bucket))
            semantic_event_piece_ids.append(piece_id)
            event_bkt += 1
            event_bucket = []
            event_chars = 2
        piece_id = f"raw-events-{idx}-{event_bkt}"
        event_bucket.append(event)
        event_chars += ev_chars
        if len(event_bucket) >= RAW_EVENT_BUCKET_MAX_ITEMS or event_chars >= RAW_BUCKET_MAX_CHARS:
            yield from iter_json_piece(piece_id, blobs.encode(event_bucket))
            semantic_event_piece_ids.append(piece_id)
            event_bkt += 1
            event_bucket = []
            event_chars = 2
    if event_bucket:
        piece_id = f"raw-events-{idx}-{event_bkt}"
        yield from iter_json_piece(piece_id, blobs.encode(event_bucket))
        semantic_event_piece_ids.append(piece_id)

    raw_meta = {
        "session": row["session"],
        "workspace": row.get("workspace"),
        "relationship": row.get("relationship"),
        "context_files": row.get("context_files", []),
        "messages": row.get("messages", []),
        "loaded_skills": row.get("loaded_skills", []),
        "interactions": row.get("interactions", []),
        "recording": row.get("recording"),
        "extra_fields": {key: val for key, val in row.items() if key not in _RAW_META_KNOWN_KEYS},
        "tool_record_summaries": tool_record_summaries,
        "tool_record_pieces": tool_record_piece_ids,
        "semantic_event_pieces": semantic_event_piece_ids,
    }
    yield from iter_json_piece(f"raw-meta-{idx}", blobs.encode(raw_meta))


def iter_archive_piece_elements(
    archive: zipfile.ZipFile,
    transcript: dict[str, Any],
    manifest: dict[str, Any],
    snapshot: Mapping[str, Any],
    javascript: str,
    *,
    spilled_raw: dict[str, bytes] | None = None,
) -> Iterator[str]:
    """Stream all inert ``clio.archive-pieces.v1`` script elements for one archive HTML."""
    yield from iter_bytes_piece("viewer-js", javascript.encode("utf-8"))

    blobs = BlobCollector()
    rows = [transcript, *transcript.get("children", [])]
    root_sid = str(transcript["session"]["id"])

    science_log = transcript.get("science_log")
    science_log_piece_id: str | None = None
    if isinstance(science_log, dict):
        science_log_piece_id = "science-log"
        yield from iter_json_piece(science_log_piece_id, blobs.encode(science_log))
        yield from blobs.drain_pieces()

    session_entries: list[dict[str, Any]] = []
    spawn_tools: dict[str, list[dict[str, Any]]] = {}
    tool_body_pieces: dict[str, dict[str, str]] = {}

    for idx, row in enumerate(rows):
        yield from _iter_session_view_pieces(
            idx, row, manifest, blobs, spawn_tools, tool_body_pieces
        )
        yield from _iter_raw_session_pieces(idx, row, blobs)
        yield from blobs.drain_pieces()
        session_entries.append(
            {
                "index": idx,
                "session": row["session"],
                "workspace": row.get("workspace"),
                "relationship": row.get("relationship"),
                "recording": row.get("recording"),
                "counts": {
                    "messages": len(row.get("messages", [])),
                    "tool_records": len(row.get("tool_records", [])),
                    "semantic_events": len(row.get("semantic_events", [])),
                    "loaded_skills": len(row.get("loaded_skills", [])),
                },
                "view_piece": f"view-{idx}",
                "raw_meta_piece": f"raw-meta-{idx}",
            }
        )

    spilled_output_pieces: dict[str, dict[str, Any]] = {}
    embedded_tool_outputs: dict[str, dict[str, Any]] = {}
    for item in manifest.get("tool_output_files", []):
        source_path = str(item["source_path"])
        archive_path = str(item["archive_path"])
        raw = (
            spilled_raw.pop(archive_path)
            if spilled_raw is not None and archive_path in spilled_raw
            else archive.read(archive_path)
        )
        try:
            text_str = raw.decode("utf-8")
        except UnicodeDecodeError:
            blob_id = blobs.put_bytes(raw)
            spilled_output_pieces[source_path] = {
                "piece": blob_id,
                "bytes": len(raw),
                "encoding": "bytes",
            }
            embedded_tool_outputs[archive_path] = {
                "encoding": "piece_bytes",
                "piece": blob_id,
                "bytes": len(raw),
            }
        else:
            blob_id = blobs.put_utf8(text_str)
            spilled_output_pieces[source_path] = {
                "piece": blob_id,
                "bytes": len(raw),
                "chars": len(text_str),
                "encoding": "utf8",
            }
            embedded_tool_outputs[archive_path] = {
                "encoding": "spilled_ref",
                "key": source_path,
            }
        yield from blobs.drain_pieces()

    science_log_resp_key = f"GET /v1/sessions/{root_sid}/science-log"
    processed_responses: dict[str, Any] = {}
    resp_n = 0
    raw_responses = snapshot.get("responses")
    if isinstance(raw_responses, Mapping):
        for key, entry in raw_responses.items():
            if (
                isinstance(entry, Mapping)
                and isinstance(entry.get("bytes"), str)
                and len(entry["bytes"]) > SNAPSHOT_BYTES_INLINE_CHARS
            ):
                try:
                    raw_b = base64.b64decode(entry["bytes"])
                except (ValueError, binascii.Error):
                    processed_responses[key] = entry
                else:
                    blob_id = blobs.put_bytes(raw_b)
                    processed_responses[key] = {
                        **{k: v for k, v in entry.items() if k != "bytes"},
                        "piece_bytes": blob_id,
                    }
                    yield from blobs.drain_pieces()
            elif (
                isinstance(entry, Mapping)
                and "json" in entry
                and approximate_chars(entry["json"], SNAPSHOT_JSON_INLINE_CHARS)
                > SNAPSHOT_JSON_INLINE_CHARS
            ):
                piece_id = f"resp-{resp_n}"
                resp_n += 1
                payload = entry["json"]
                yield from iter_json_piece(piece_id, blobs.encode(payload))
                yield from blobs.drain_pieces()
                resp_stub: dict[str, Any] = {
                    **{k: v for k, v in entry.items() if k != "json"},
                    "piece_json": piece_id,
                }
                if (
                    isinstance(payload, Mapping)
                    and isinstance(payload.get("total"), int)
                    and not isinstance(payload.get("total"), bool)
                ):
                    resp_stub["total"] = payload["total"]
                processed_responses[key] = resp_stub
            else:
                processed_responses[key] = entry

    if isinstance(science_log, dict):
        if approximate_chars(science_log, SNAPSHOT_JSON_INLINE_CHARS) <= SNAPSHOT_JSON_INLINE_CHARS:
            processed_responses[science_log_resp_key] = {"status": 200, "json": science_log}
        else:
            processed_responses[science_log_resp_key] = {
                "status": 200,
                "piece_json": science_log_piece_id,
            }
        # The study is one for all of its conversations.
        for branch in science_log.get("branches") or ():
            if (name := branch["session_id"]) != root_sid:
                same = {"status": 200, "same_as": science_log_resp_key}
                processed_responses[f"GET /v1/sessions/{name}/science-log"] = same
        for name, record in (science_log.get("calls") or {}).items():
            key = f"GET /v1/transforms/{quote(name, safe='')}"
            processed_responses[key] = {"status": 200, "json": {"transform": record}}

    processed_tables: dict[str, Any] = {}
    table_n = 0
    raw_tables = snapshot.get("tables")
    if isinstance(raw_tables, Mapping):
        for table_key, table_val in raw_tables.items():
            if (
                approximate_chars(table_val, SNAPSHOT_JSON_INLINE_CHARS)
                > SNAPSHOT_JSON_INLINE_CHARS
            ):
                piece_id = f"table-{table_n}"
                table_n += 1
                yield from iter_json_piece(piece_id, blobs.encode(table_val))
                yield from blobs.drain_pieces()
                processed_tables[table_key] = {"piece_json": piece_id}
            else:
                processed_tables[table_key] = table_val

    # The files of plugin pages, each once: views of one plugin share theirs, and all the kit.
    page_files = {
        digest: blobs.put_bytes(content)
        for digest, content in (snapshot.get("page_files") or {}).items()
    }

    yield from blobs.drain_pieces()

    index: dict[str, Any] = {
        "format": ARCHIVE_PIECES_FORMAT,
        "version": str(transcript.get("version", "1")),
        "export_schema": str(transcript.get("export_schema", "clio.session-export.v2")),
        "mode": str(manifest.get("mode", transcript.get("mode", "transcript"))),
        "exported_at": transcript.get("exported_at"),
        "transforms": transcript.get("transforms", []),
        "in_study": isinstance(science_log, dict),
        "science_log_piece": science_log_piece_id,
        "manifest": manifest,
        "totals": {
            "sessions": len(rows),
            "messages": sum(len(row.get("messages", [])) for row in rows),
            "tool_records": sum(len(row.get("tool_records", [])) for row in rows),
            "semantic_events": sum(len(row.get("semantic_events", [])) for row in rows),
            "loaded_skills": sum(len(row.get("loaded_skills", [])) for row in rows),
        },
        "sessions": session_entries,
        "spawn_tools": spawn_tools,
        "tool_body_pieces": tool_body_pieces,
        "spilled_output_pieces": spilled_output_pieces,
        "embedded_tool_outputs": embedded_tool_outputs,
        "snapshot": {
            "responses": processed_responses,
            "sessions": snapshot.get("sessions", {}),
            "tables": processed_tables,
            "failures": snapshot.get("failures", []),
            "views": [
                {
                    **view,
                    "page": [
                        {
                            "path": file["path"],
                            "type": file["type"],
                            "piece": page_files[file["sha256"]],
                        }
                        for file in view["page"]
                    ],
                }
                for view in snapshot.get("views", [])
            ],
            "unsaved_views": snapshot.get("unsaved_views", []),
        },
    }
    yield from iter_json_piece("archive-index", index)


def decode_blobs(value: Any, pieces: Mapping[str, bytes]) -> Any:
    """Invert :meth:`BlobCollector.encode` losslessly using decoded piece bytes."""
    if isinstance(value, dict):
        if (
            len(value) == 1
            and "__clio_escaped__" in value
            and isinstance(value["__clio_escaped__"], dict)
        ):
            return {
                key: decode_blobs(item, pieces) for key, item in value["__clio_escaped__"].items()
            }
        if (
            "__clio_blob__" in value
            and isinstance(value["__clio_blob__"], str)
            and value.get("kind") == "utf8"
        ):
            return pieces[value["__clio_blob__"]].decode("utf-8")
        return {key: decode_blobs(item, pieces) for key, item in value.items()}
    if isinstance(value, list):
        return [decode_blobs(item, pieces) for item in value]
    return value


def parse_pieces_from_html(html: str) -> dict[str, bytes]:
    """Extract and gunzip every ``clio.archive-pieces.v1`` piece block from an HTML export."""
    pieces: dict[str, bytes] = {}
    for match in _PIECE_RE.finditer(html):
        piece_id, payload = match.group(1), match.group(2)
        pieces[piece_id] = gzip.decompress(base64.b64decode(payload))
    return pieces


def reconstruct_export_from_html(html: str) -> dict[str, Any]:
    """Losslessly reconstruct the raw transcript, spilled outputs, and index from HTML."""
    pieces = parse_pieces_from_html(html)
    if "archive-index" not in pieces:
        raise ValueError("HTML does not contain clio-piece-archive-index")

    def read_json(piece_id: str) -> Any:
        return json.loads(pieces[piece_id].decode("utf-8"))

    index: dict[str, Any] = read_json("archive-index")
    if index.get("format") != ARCHIVE_PIECES_FORMAT:
        raise ValueError(f"unsupported archive piece format: {index.get('format')!r}")

    def reconstruct_row(entry: Mapping[str, Any]) -> dict[str, Any]:
        raw_meta: dict[str, Any] = decode_blobs(read_json(str(entry["raw_meta_piece"])), pieces)
        tool_records: list[dict[str, Any]] = []
        for piece_id in raw_meta.get("tool_record_pieces", []):
            tool_records.extend(decode_blobs(read_json(piece_id), pieces))
        semantic_events: list[dict[str, Any]] = []
        for piece_id in raw_meta.get("semantic_event_pieces", []):
            semantic_events.extend(decode_blobs(read_json(piece_id), pieces))
        row: dict[str, Any] = {
            "session": raw_meta["session"],
            "workspace": raw_meta.get("workspace"),
            "messages": raw_meta.get("messages", []),
            "context_files": raw_meta.get("context_files", []),
            "semantic_events": semantic_events,
            "tool_records": tool_records,
            "loaded_skills": raw_meta.get("loaded_skills", []),
            "interactions": raw_meta.get("interactions", []),
            "recording": raw_meta.get("recording"),
        }
        if raw_meta.get("relationship") is not None:
            row["relationship"] = raw_meta["relationship"]
        extra = raw_meta.get("extra_fields")
        if isinstance(extra, dict):
            for key, val in extra.items():
                row[key] = val
        return row

    session_entries: list[dict[str, Any]] = index.get("sessions", [])
    if not session_entries:
        raise ValueError("archive-index contains no sessions")
    root_row = reconstruct_row(session_entries[0])
    children = [reconstruct_row(entry) for entry in session_entries[1:]]

    reconstructed_transcript: dict[str, Any] = {
        "version": index["version"],
        "export_schema": index["export_schema"],
        "mode": index["mode"],
        **({"exported_at": index["exported_at"]} if index.get("exported_at") is not None else {}),
        "transforms": index.get("transforms", []),
        **root_row,
        "children": children,
    }
    science_log_piece = index.get("science_log_piece")
    if isinstance(science_log_piece, str) and science_log_piece in pieces:
        reconstructed_transcript["science_log"] = decode_blobs(read_json(science_log_piece), pieces)

    reconstructed_spilled: dict[str, bytes] = {}
    for source_path, meta in (index.get("spilled_output_pieces") or {}).items():
        if isinstance(meta, Mapping) and isinstance(meta.get("piece"), str):
            reconstructed_spilled[str(source_path)] = pieces[meta["piece"]]

    return {
        "transcript": reconstructed_transcript,
        "spilled_outputs": reconstructed_spilled,
        "index": index,
    }


__all__ = [
    "ARCHIVE_PIECES_FORMAT",
    "BLOB_STRING_MIN_CHARS",
    "BlobCollector",
    "decode_blobs",
    "iter_archive_piece_elements",
    "iter_bytes_piece",
    "iter_gzip_piece",
    "iter_json_piece",
    "parse_pieces_from_html",
    "reconstruct_export_from_html",
    "viewer_loader_script",
]
