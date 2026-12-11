"""Shared stderr capture, redaction, size-bounding, and error-tail surfacing for stdio MCP servers.

Every stdio MCP server CLIO spawns — plugin/marketplace servers (such as clio-relay),
clio-kit servers, user/workspace ``mcp.yaml`` servers, REST-installed servers, and
configuration probes — routes its stderr through this single owner module:

* One log file per server per CLIO process run under :func:`clio_agent.paths.mcp_logs_dir`
  (``<state>/logs/mcp/<server>-<run_id>.log``).
* A lazy inheritable pipe opened when ``RootedStdioTransport.connect()`` spawns the child,
  drained by a daemon thread that redacts every line with :func:`redact_mcp_text` BEFORE
  writing to disk, so credentials never land in log files.
* A bounded primary log file (``MAX_LOG_BYTES``): once exceeded, earlier output is rotated
  to ``<stem>.overflow.log`` (itself bounded) while the primary file keeps the preserved
  head, a marker naming the omitted byte count and overflow path, and the preserved tail.
* API-ready snapshots (``path``, ``tail``, ``bytes``, ``truncated``) for UI server rows,
  and verbatim stderr-tail helpers so a server's own failure words reach the agent when a
  call fails or the server exits.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import os
import re
import threading
from collections import deque
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, TextIO

from clio_agent import paths
from clio_agent.tools.mcp_redaction import redact_mcp_text

logger = logging.getLogger(__name__)

#: Primary per-run log file ceiling before head+tail compaction and overflow rotation.
MAX_LOG_BYTES = 512 * 1024
#: Leading bytes kept in the primary log after compaction.
HEAD_KEEP_BYTES = 64 * 1024
#: Trailing bytes kept in the primary log after compaction.
TAIL_KEEP_BYTES = 256 * 1024
#: Maximum size of the rotated sibling ``.overflow.log`` file.
MAX_OVERFLOW_BYTES = 2 * 1024 * 1024
#: Maximum historical per-run log files retained per server name.
MAX_RUN_FILES_PER_SERVER = 10
#: Safety flush threshold when a server writes a very long line without a newline.
_MAX_UNFLUSHED_LINE_BYTES = 16 * 1024
#: Default number of trailing characters returned in API server rows.
DEFAULT_API_TAIL_CHARS = 4000
#: Maximum characters of verbatim stderr appended to a failed tool call or crash error.
DEFAULT_ERROR_TAIL_CHARS = 2000
#: Bounded in-memory ring buffer per server for fast, compaction-safe ``read_since`` queries.
_RING_MAX_CHARS = 32 * 1024

_RUN_ID = f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
_REGISTRY_LOCK = threading.Lock()
_SINKS: dict[str, MCPLogSink] = {}


def _safe_server_name(namespace: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(namespace or "")).strip("-.") or "server"


def _extract_redaction_spec(spec: Any) -> dict[str, Any]:
    """Normalize an ``MCPServerSpec`` or raw mapping into the dict ``redact_mcp_text`` expects."""
    if spec is None:
        return {}
    if isinstance(spec, Mapping):
        return {
            "url": str(spec.get("url") or ""),
            "headers": dict(spec.get("headers") or {})
            if isinstance(spec.get("headers"), Mapping)
            else {},
            "env": dict(spec.get("env") or {}) if isinstance(spec.get("env"), Mapping) else {},
        }
    return {
        "url": str(getattr(spec, "url", "") or ""),
        "headers": dict(getattr(spec, "headers", None) or {}),
        "env": dict(getattr(spec, "env", None) or {}),
    }


def _merge_redaction_spec(target: dict[str, Any], incoming: dict[str, Any]) -> None:
    """Accumulate credential values across reconnects/specs for the same server name."""
    if incoming.get("url"):
        target["url"] = incoming["url"]
    for key in ("headers", "env"):
        values = incoming.get(key)
        if isinstance(values, Mapping) and values:
            merged = dict(target.get(key) or {})
            merged.update(values)
            target[key] = merged


def _prune_old_runs(log_dir: Path, safe_name: str, keep: int = MAX_RUN_FILES_PER_SERVER) -> None:
    """Keep at most ``keep`` per-run primary logs for ``safe_name``, removing older ones."""
    prefix = f"{safe_name}-"
    try:
        candidates = [
            entry
            for entry in log_dir.iterdir()
            if entry.is_file()
            and entry.name.startswith(prefix)
            and entry.name.endswith(".log")
            and not entry.name.endswith(".overflow.log")
        ]
    except OSError:
        return
    if len(candidates) <= keep:
        return
    candidates.sort(key=lambda item: item.stat().st_mtime if item.exists() else 0.0, reverse=True)
    for stale in candidates[keep:]:
        with contextlib.suppress(OSError):
            stale.unlink()
        overflow = stale.with_name(f"{stale.stem}.overflow.log")
        with contextlib.suppress(OSError):
            overflow.unlink()


def _trim_head(data: bytes, limit: int) -> bytes:
    if len(data) <= limit:
        return data
    cut = data.rfind(b"\n", 0, limit)
    return data[: cut + 1] if cut > 0 else data[:limit]


def _trim_tail(data: bytes, limit: int) -> bytes:
    if len(data) <= limit:
        return data
    start = len(data) - limit
    cut = data.find(b"\n", start)
    return data[cut + 1 :] if cut != -1 and cut + 1 < len(data) else data[start:]


class StderrPipe:
    """One child process's inheritable stderr pipe, drained into an :class:`MCPLogSink`."""

    def __init__(self, sink: MCPLogSink) -> None:
        self._sink = sink
        r_fd, w_fd = os.pipe()
        self._r_fd = r_fd
        self._writer: TextIO | None = os.fdopen(w_fd, "w", encoding="utf-8", errors="replace")
        self._close_lock = threading.Lock()
        self._thread = threading.Thread(
            target=self._drain_loop,
            name=f"mcp-stderr-{sink.safe_name}",
            daemon=True,
        )
        self._thread.start()

    @property
    def writer(self) -> TextIO:
        assert self._writer is not None
        return self._writer

    def close_writer(self) -> None:
        """Close the parent's write end so EOF arrives once the child exits."""
        with self._close_lock:
            writer = self._writer
            self._writer = None
        if writer is not None:
            with contextlib.suppress(OSError, ValueError):
                writer.close()

    def drain(self, timeout: float = 0.5) -> None:
        """Close the parent's write end and wait briefly for pending bytes to flush."""
        self.close_writer()
        if self._thread.is_alive() and self._thread is not threading.current_thread():
            self._thread.join(timeout=timeout)

    def _drain_loop(self) -> None:
        pending = b""
        try:
            while True:
                try:
                    chunk = os.read(self._r_fd, 8192)
                except OSError:
                    break
                if not chunk:
                    break
                pending += chunk
                newline = pending.rfind(b"\n")
                if newline != -1:
                    self._sink.write_bytes(pending[: newline + 1])
                    pending = pending[newline + 1 :]
                elif len(pending) >= _MAX_UNFLUSHED_LINE_BYTES:
                    self._sink.write_bytes(pending)
                    pending = b""
            if pending:
                self._sink.write_bytes(pending)
        finally:
            with contextlib.suppress(OSError):
                os.close(self._r_fd)


class MCPLogSink:
    """Per-server, per-run redacted and size-bounded stderr log sink."""

    def __init__(
        self,
        namespace: str,
        path: Path,
        *,
        redaction_spec: Mapping[str, Any] | None = None,
        max_bytes: int = MAX_LOG_BYTES,
        head_bytes: int = HEAD_KEEP_BYTES,
        tail_bytes: int = TAIL_KEEP_BYTES,
        max_overflow_bytes: int = MAX_OVERFLOW_BYTES,
    ) -> None:
        self.namespace = namespace
        self.safe_name = _safe_server_name(namespace)
        self.path = path
        self.overflow_path = path.with_name(f"{path.stem}.overflow.log")
        self._redaction_spec: dict[str, Any] = _extract_redaction_spec(redaction_spec)
        self._max_bytes = max_bytes
        self._head_bytes = head_bytes
        self._tail_bytes = tail_bytes
        self._max_overflow_bytes = max_overflow_bytes
        self._lock = threading.Lock()
        self._head_snapshot: bytes | None = None
        self._omitted_bytes = 0
        self._truncated = False
        self._total_chars = 0
        self._ring: deque[tuple[int, str]] = deque()
        self._ring_chars = 0

    def update_redaction_spec(self, spec: Any) -> None:
        extracted = _extract_redaction_spec(spec)
        if not extracted:
            return
        with self._lock:
            _merge_redaction_spec(self._redaction_spec, extracted)

    def open_pipe(self) -> StderrPipe:
        """Open a fresh inheritable stderr pipe for one child spawn."""
        self.path.parent.mkdir(parents=True, exist_ok=True)
        return StderrPipe(self)

    def current_offset(self) -> int:
        """Return a monotonic character offset for ``read_since``."""
        with self._lock:
            return self._total_chars

    def write_bytes(self, raw: bytes) -> None:
        """Redact ``raw`` UTF-8 stderr bytes and append them to the bounded log file."""
        if not raw:
            return
        text = raw.decode("utf-8", errors="replace")
        with self._lock:
            redacted = redact_mcp_text(text, self._redaction_spec)
            encoded = redacted.encode("utf-8", errors="replace")
            self._append_ring(redacted)
            self._write_bounded(encoded)

    def _append_ring(self, redacted: str) -> None:
        self._total_chars += len(redacted)
        self._ring.append((self._total_chars, redacted))
        self._ring_chars += len(redacted)
        while self._ring_chars > _RING_MAX_CHARS and len(self._ring) > 1:
            _, dropped = self._ring.popleft()
            self._ring_chars -= len(dropped)

    def _write_bounded(self, encoded: bytes) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            current_size = self.path.stat().st_size if self.path.exists() else 0
            if current_size + len(encoded) <= self._max_bytes:
                with self.path.open("ab") as handle:
                    handle.write(encoded)
                    handle.flush()
                return
            self._compact_with(encoded)
        except OSError as exc:
            logger.debug("mcp_stderr_write_failed server=%s error=%r", self.namespace, exc)

    def _append_overflow(self, data: bytes) -> None:
        if not data:
            return
        try:
            existing = self.overflow_path.read_bytes() if self.overflow_path.exists() else b""
            combined = existing + data
            if len(combined) > self._max_overflow_bytes:
                combined = _trim_tail(combined, self._max_overflow_bytes)
            self.overflow_path.write_bytes(combined)
        except OSError as exc:
            logger.debug("mcp_stderr_overflow_failed server=%s error=%r", self.namespace, exc)

    def _compact_with(self, incoming: bytes) -> None:
        existing = self.path.read_bytes() if self.path.exists() else b""
        if self._head_snapshot is None:
            combined = existing + incoming
            self._head_snapshot = _trim_head(combined, self._head_bytes)
            tail = _trim_tail(combined, self._tail_bytes)
            middle_end = max(len(self._head_snapshot), len(combined) - len(tail))
            dropped = combined[len(self._head_snapshot) : middle_end]
        else:
            # Existing file already has head + marker + previous tail; split at marker end.
            marker_end = existing.find(b"] ...\n")
            prev_tail = existing[marker_end + 6 :] if marker_end != -1 else existing
            combined_tail = prev_tail + incoming
            tail = _trim_tail(combined_tail, self._tail_bytes)
            dropped = combined_tail[: max(0, len(combined_tail) - len(tail))]
        if dropped:
            self._omitted_bytes += len(dropped)
            self._append_overflow(dropped)
        self._truncated = True
        marker = (
            f"\n... [clio-agent: omitted {self._omitted_bytes} bytes of stderr; "
            f"earlier output saved at {self.overflow_path}] ...\n"
        ).encode("utf-8")
        self.path.write_bytes(self._head_snapshot + marker + tail)

    def read_since(self, offset: int, *, max_chars: int = DEFAULT_ERROR_TAIL_CHARS) -> str:
        """Return redacted stderr written since ``offset``, bounded to ``max_chars``."""
        with self._lock:
            parts: list[str] = []
            for end_pos, chunk in self._ring:
                start_pos = end_pos - len(chunk)
                if end_pos <= offset:
                    continue
                parts.append(chunk[max(0, offset - start_pos) :])
            text = "".join(parts).strip()
        if not text:
            return ""
        return _bound_excerpt(text, max_chars)

    def read_tail(self, *, max_chars: int = DEFAULT_API_TAIL_CHARS) -> str:
        """Return the trailing redacted stderr from memory or disk, bounded to ``max_chars``."""
        with self._lock:
            ring_text = "".join(chunk for _, chunk in self._ring).strip()
            spec = dict(self._redaction_spec)
        if ring_text:
            return _bound_excerpt(ring_text, max_chars)
        try:
            if not self.path.exists():
                return ""
            with self.path.open("rb") as handle:
                handle.seek(0, os.SEEK_END)
                size = handle.tell()
                read_len = min(size, max(max_chars * 4, 16 * 1024))
                handle.seek(max(0, size - read_len))
                raw = handle.read(read_len)
        except OSError:
            return ""
        text = redact_mcp_text(raw.decode("utf-8", errors="replace"), spec).strip()
        return _bound_excerpt(text, max_chars)

    def snapshot(self, *, tail_chars: int = DEFAULT_API_TAIL_CHARS) -> dict[str, Any]:
        """Return the API-ready stderr log metadata for server inventory rows."""
        try:
            size_bytes = self.path.stat().st_size if self.path.exists() else 0
        except OSError:
            size_bytes = 0
        row: dict[str, Any] = {
            "path": str(self.path),
            "tail": self.read_tail(max_chars=tail_chars),
            "bytes": size_bytes,
            "truncated": self._truncated,
        }
        if self._truncated and self.overflow_path.exists():
            row["overflow_path"] = str(self.overflow_path)
        return row


def _bound_excerpt(text: str, max_chars: int) -> str:
    """Keep head + tail of ``text`` when it exceeds ``max_chars``."""
    if len(text) <= max_chars:
        return text
    head_len = max_chars // 4
    tail_len = max_chars - head_len - 32
    if tail_len <= 0:
        return text[-max_chars:]
    omitted = len(text) - head_len - tail_len
    return f"{text[:head_len]}\n... [{omitted} chars omitted] ...\n{text[-tail_len:]}"


def _log_path_for(namespace: str) -> Path:
    log_dir = paths.mcp_logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = _safe_server_name(namespace)
    _prune_old_runs(log_dir, safe)
    return log_dir / f"{safe}-{_RUN_ID}.log"


def get_or_create_sink(namespace: str, *, spec: Any = None) -> MCPLogSink:
    """Return the shared per-run :class:`MCPLogSink` for ``namespace``."""
    log_dir = paths.mcp_logs_dir()
    key = (str(log_dir), _safe_server_name(namespace))
    registry_key = f"{key[0]}\0{key[1]}"
    with _REGISTRY_LOCK:
        sink = _SINKS.get(registry_key)
        if sink is None:
            sink = MCPLogSink(namespace, _log_path_for(namespace), redaction_spec=spec)
            _SINKS[registry_key] = sink
            # Also index by bare safe name for callers that only know the server name.
            _SINKS[key[1]] = sink
        else:
            sink.update_redaction_spec(spec)
        return sink


def find_sink(namespace: str) -> MCPLogSink | None:
    """Return the active run's :class:`MCPLogSink` for ``namespace``, or ``None``."""
    if not namespace:
        return None
    safe = _safe_server_name(namespace)
    with _REGISTRY_LOCK:
        try:
            log_dir = str(paths.mcp_logs_dir())
            sink = _SINKS.get(f"{log_dir}\0{safe}")
            if sink is not None:
                return sink
        except Exception:  # noqa: BLE001
            pass
        return _SINKS.get(safe)


def mcp_log_file(namespace: str) -> Path:
    """Return the per-run stderr log file path for ``namespace``."""
    return get_or_create_sink(namespace).path


def attach_mcp_stderr_sink(transport: Any, namespace: str, *, spec: Any = None) -> Any:
    """Attach the shared per-run stderr sink to a stdio transport."""
    if not hasattr(transport, "log_file"):
        return transport
    sink = get_or_create_sink(namespace, spec=spec)
    transport.log_file = sink.path
    with contextlib.suppress(AttributeError, TypeError):
        transport._clio_stderr_sink = sink
    return transport


def current_offset(namespace: str | None) -> int | None:
    """Return the current stderr character offset for ``namespace``, or ``None``."""
    if not namespace:
        return None
    sink = find_sink(namespace)
    return sink.current_offset() if sink is not None else None


def stderr_log_for_server(
    namespace: str, *, tail_chars: int = DEFAULT_API_TAIL_CHARS
) -> dict[str, Any] | None:
    """Return the API ``stderr_log`` dict for ``namespace`` when it has a sink in this run."""
    sink = find_sink(namespace)
    if sink is None:
        return None
    return sink.snapshot(tail_chars=tail_chars)


def _failure_excerpt(
    namespace: str | None,
    *,
    since_offset: int | None = None,
    fallback_tail: bool = True,
    max_chars: int = DEFAULT_ERROR_TAIL_CHARS,
) -> tuple[str, Path] | None:
    if not namespace:
        return None
    sink = find_sink(namespace)
    if sink is None:
        return None
    text = sink.read_since(since_offset, max_chars=max_chars) if since_offset is not None else ""
    if not text and fallback_tail:
        text = sink.read_tail(max_chars=max_chars)
    if not text:
        return None
    return text, sink.path


def format_stderr_note(text: str, log_path: Path) -> str:
    """Format verbatim server stderr plus its log path without rewriting the server's words."""
    return f"Server stderr ({log_path}):\n{text}"


def append_stderr_to_reason(
    reason: str,
    namespace: str | None,
    *,
    since_offset: int | None = None,
    fallback_tail: bool = True,
) -> str:
    """Append verbatim redacted server stderr to a failure reason string when present."""
    excerpt = _failure_excerpt(namespace, since_offset=since_offset, fallback_tail=fallback_tail)
    if excerpt is None:
        return reason
    text, log_path = excerpt
    if text in reason:
        return reason
    note = format_stderr_note(text, log_path)
    return f"{reason}\n{note}" if reason else note


def format_failure_reason(host: Any, error: BaseException, default_stop_reason: str) -> str:
    """Format a failed external-MCP submission reason with verbatim server stderr."""
    server_name = getattr(getattr(host, "backend", None), "server", None)
    text = append_stderr_to_reason(str(error) or type(error).__name__, server_name)
    if getattr(host, "superseded", False):
        return f"{getattr(host, 'stop_reason', None) or default_stop_reason}: {text}"
    return text


def uncertain_failure_fields(
    namespace: Any,
    reason: str,
    cut_off: bool = False,
) -> dict[str, Any]:
    """Extra fields for an ``uncertain`` external-MCP submission outcome.

    Preserves the existing payload when ``cut_off`` is False and the server wrote nothing
    to stderr, while ensuring a crashing/failing server's own stderr reaches the agent.
    """
    server_name = getattr(getattr(namespace, "backend", None), "server", namespace)
    excerpt = _failure_excerpt(
        str(server_name) if server_name else None,
        fallback_tail=True,
    )
    if cut_off:
        fields: dict[str, Any] = {"error": reason}
        if excerpt is not None:
            fields["stderr_log"] = str(excerpt[1])
        return fields
    if excerpt is None:
        return {}
    return {
        "error": reason,
        "stderr": excerpt[0],
        "stderr_log": str(excerpt[1]),
    }


uncertain_fields = uncertain_failure_fields


def replace_result_content(result: Any, blocks: list[Any]) -> Any:
    """Return a shallow copy of a FastMCP/MCP tool result with updated ``content``."""
    if dataclasses.is_dataclass(result) and not isinstance(result, type):
        return dataclasses.replace(result, content=blocks)
    model_copy = getattr(result, "model_copy", None)
    if callable(model_copy):
        return model_copy(update={"content": blocks})
    return result


def append_stderr_to_result(
    result: Any,
    namespace: str | None,
    *,
    since_offset: int | None = None,
    fallback_tail: bool = False,
) -> Any:
    """Append a verbatim stderr ``TextContent`` block to an ``is_error=True`` tool result."""
    if not getattr(result, "is_error", False):
        return result
    excerpt = _failure_excerpt(namespace, since_offset=since_offset, fallback_tail=fallback_tail)
    if excerpt is None:
        return result
    text, log_path = excerpt
    content = getattr(result, "content", None)
    if not isinstance(content, list):
        return result
    existing_text = "\n".join(str(getattr(block, "text", "") or "") for block in content)
    if text in existing_text:
        return result
    import mcp_types  # noqa: PLC0415

    note = mcp_types.TextContent(type="text", text=format_stderr_note(text, log_path))
    return replace_result_content(result, [*content, note])


def with_stderr(result: Any, namespace: str | None, since_offset: int | None = None) -> Any:
    """Short alias for :func:`append_stderr_to_result`."""
    return append_stderr_to_result(result, namespace, since_offset=since_offset)


def enrich_error_with_stderr(
    error: Exception,
    namespace: str | None,
    *,
    since_offset: int | None = None,
) -> Exception:
    """Attach verbatim server stderr to a propagated call/connect exception."""
    original = str(error) or type(error).__name__
    enriched = append_stderr_to_reason(
        original, namespace, since_offset=since_offset, fallback_tail=True
    )
    if enriched == original:
        return error
    return RuntimeError(enriched)


def raise_with_stderr(
    error: Exception,
    namespace: str | None,
    *,
    since_offset: int | None = None,
) -> NoReturn:
    """Re-raise ``error``, wrapping it with verbatim server stderr when available."""
    enriched = enrich_error_with_stderr(error, namespace, since_offset=since_offset)
    if enriched is not error:
        raise enriched from error
    raise error


__all__ = [
    "DEFAULT_API_TAIL_CHARS",
    "DEFAULT_ERROR_TAIL_CHARS",
    "HEAD_KEEP_BYTES",
    "MAX_LOG_BYTES",
    "MAX_OVERFLOW_BYTES",
    "MAX_RUN_FILES_PER_SERVER",
    "TAIL_KEEP_BYTES",
    "MCPLogSink",
    "StderrPipe",
    "append_stderr_to_reason",
    "append_stderr_to_result",
    "attach_mcp_stderr_sink",
    "current_offset",
    "enrich_error_with_stderr",
    "find_sink",
    "format_stderr_note",
    "get_or_create_sink",
    "mcp_log_file",
    "raise_with_stderr",
    "stderr_log_for_server",
    "uncertain_failure_fields",
]
