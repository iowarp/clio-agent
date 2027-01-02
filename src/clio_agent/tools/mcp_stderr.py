"""Shared stderr capture, redaction, and error-tail surfacing for stdio MCP servers.

Every stdio MCP server CLIO spawns — plugin/marketplace servers (such as clio-relay),
clio-kit servers, user/workspace ``mcp.yaml`` servers, REST-installed servers, and
configuration probes — routes its stderr through this single owner module:

* One log file per server launch under :func:`clio_agent.paths.mcp_logs_dir`
  (``<state>/logs/mcp/<server>-<run_id>.log``). Each launch of a server process
  (initial spawn, reconnect, restart, or config probe) gets its own ``run_id``
  and file while keeping up to ``MAX_RUN_FILES_PER_SERVER`` (10) runs per server.
* A lazy inheritable pipe opened when ``RootedStdioTransport.connect()`` spawns the child,
  drained by a daemon thread that redacts every line with :func:`redact_mcp_text` BEFORE
  writing to disk, so credentials never land in log files.
* The complete redacted stream for each run is kept whole on disk with no byte cap; disk
  usage is managed by pruning old runs (``MAX_RUN_FILES_PER_SERVER`` per server), never by
  cutting a live run.
* API snapshots (``path``, ``tail``, ``bytes``, ``truncated``) and agent failure notes
  keep a bounded head + tail excerpt plus the full log path so neither the UI nor the
  agent context is flooded.
"""

from __future__ import annotations

import contextlib
import dataclasses
import logging
import os
import re
import threading
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NoReturn, TextIO

from clio_agent import paths
from clio_agent.tools.mcp_redaction import redact_mcp_text

logger = logging.getLogger(__name__)

#: Maximum historical per-run log files retained per server name.
MAX_RUN_FILES_PER_SERVER = 10
#: Safety flush threshold when a server writes a very long line without a newline.
_MAX_UNFLUSHED_LINE_BYTES = 16 * 1024
#: Default number of characters returned in API server rows (head + tail excerpt).
DEFAULT_API_TAIL_CHARS = 4000
#: Maximum characters of verbatim stderr appended to a failed tool call or crash error.
DEFAULT_ERROR_TAIL_CHARS = 800

_PROCESS_RUN_ID = f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{os.getpid()}"
_RUN_ID_RE = re.compile(r"^\d{8}-\d{6}-\d+(?:-\d+)?$")
_REGISTRY_LOCK = threading.RLock()
_LAUNCH_SEQ = 0
_SINKS: dict[str, MCPLogSink] = {}


def _next_run_id() -> str:
    """Allocate a monotonic per-launch run identifier (sortable even within 1 second)."""
    global _LAUNCH_SEQ
    with _REGISTRY_LOCK:
        _LAUNCH_SEQ += 1
        seq = _LAUNCH_SEQ
    return f"{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{os.getpid()}-{seq:04d}"


def _run_sort_key(run_id: str) -> tuple[str, int, int]:
    """Return a chronological sort key ``(YYYYMMDD-HHMMSS, seq, pid)`` for ``run_id``."""
    parts = run_id.split("-")
    ts = f"{parts[0]}-{parts[1]}" if len(parts) >= 2 else run_id
    pid = int(parts[2]) if len(parts) >= 3 and parts[2].isdigit() else 0
    seq = int(parts[3]) if len(parts) >= 4 and parts[3].isdigit() else 0
    return (ts, seq, pid)


def current_run_id(namespace: str = "") -> str:
    """Return the active launch's run identifier for ``namespace`` (or process id if omitted)."""
    if not namespace:
        return _PROCESS_RUN_ID
    sink = find_sink(namespace)
    if sink is not None and (sink.launched or sink.path.is_file()):
        return sink.run_id
    return ""


def _safe_server_name(namespace: str) -> str:
    return re.sub(r"[^A-Za-z0-9_.-]+", "-", str(namespace or "")).strip("-.") or "server"


def _extract_run_id(filename: str, safe_name: str) -> str | None:
    """Return the run_id from ``<safe_name>-<run_id>.log``, or ``None`` if not a match."""
    prefix = f"{safe_name}-"
    if not (filename.startswith(prefix) and filename.endswith(".log")):
        return None
    run_id = filename[len(prefix) : -4]
    if not _RUN_ID_RE.fullmatch(run_id):
        return None
    return run_id


def _parse_run_started_at(run_id: str) -> str:
    """Parse the UTC timestamp embedded in ``YYYYMMDD-HHMMSS-<pid>`` to ISO-8601."""
    try:
        dt = datetime.strptime(run_id[:15], "%Y%m%d-%H%M%S").replace(tzinfo=UTC)
        return dt.isoformat()
    except ValueError:
        return ""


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
    """Keep at most ``keep`` per-run logs for ``safe_name``, removing older ones."""
    candidates: list[tuple[tuple[str, int, int], float, Path]] = []
    try:
        for entry in log_dir.iterdir():
            if not entry.is_file():
                continue
            run_id = _extract_run_id(entry.name, safe_name)
            if run_id is None:
                continue
            try:
                mtime = entry.stat().st_mtime
            except OSError:
                mtime = 0.0
            candidates.append((_run_sort_key(run_id), mtime, entry))
    except OSError:
        return
    if len(candidates) <= keep:
        return
    candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
    for _, _, stale in candidates[keep:]:
        with contextlib.suppress(OSError):
            stale.unlink()


def list_stderr_runs(
    namespace: str, *, limit: int = MAX_RUN_FILES_PER_SERVER
) -> list[dict[str, Any]]:
    """List kept stderr log runs for ``namespace`` (newest first, up to ``limit``)."""
    safe = _safe_server_name(namespace)
    log_dir = paths.mcp_logs_dir()
    if not log_dir.is_dir():
        return []
    active_run_id = current_run_id(namespace)
    entries: list[tuple[tuple[str, int, int], float, dict[str, Any]]] = []
    try:
        for entry in log_dir.iterdir():
            if not entry.is_file():
                continue
            run_id = _extract_run_id(entry.name, safe)
            if run_id is None:
                continue
            try:
                st = entry.stat()
            except OSError:
                continue
            entries.append(
                (
                    _run_sort_key(run_id),
                    st.st_mtime,
                    {
                        "run_id": run_id,
                        "bytes": st.st_size,
                        "started_at": _parse_run_started_at(run_id),
                        "modified_at": datetime.fromtimestamp(st.st_mtime, tz=UTC).isoformat(),
                        "current": bool(active_run_id) and run_id == active_run_id,
                    },
                )
            )
    except OSError:
        return []
    entries.sort(key=lambda item: (item[0], item[1]), reverse=True)
    return [row for _, _, row in entries[: max(0, limit)]]


def resolve_stderr_log(namespace: str, run_id: str = "") -> tuple[str, Path] | None:
    """Resolve ``(run_id, path)`` for ``namespace``'s current or requested stderr log.

    Raises :class:`ValueError` when ``run_id`` is syntactically invalid.
    Returns ``None`` when no matching log file exists on disk.
    """
    safe = _safe_server_name(namespace)
    log_dir = paths.mcp_logs_dir()
    if run_id:
        cleaned = run_id.strip()
        if not _RUN_ID_RE.fullmatch(cleaned):
            raise ValueError(f"invalid run_id: {run_id!r}")
        if not log_dir.is_dir():
            return None
        candidate = log_dir / f"{safe}-{cleaned}.log"
        try:
            if candidate.resolve().parent != log_dir.resolve():
                return None
            if not candidate.is_file():
                return None
        except OSError:
            return None
        return cleaned, candidate
    sink = find_sink(namespace)
    if sink is not None and sink.path.is_file():
        return sink.run_id, sink.path
    runs = list_stderr_runs(namespace, limit=1)
    if not runs:
        return None
    latest_id = str(runs[0]["run_id"])
    candidate = log_dir / f"{safe}-{latest_id}.log"
    return (latest_id, candidate) if candidate.is_file() else None


class StderrPipe:
    """One child process's inheritable stderr pipe, drained into one per-launch log file."""

    def __init__(self, sink: MCPLogSink, *, run_id: str, path: Path) -> None:
        self._sink = sink
        self.run_id = run_id
        self.path = path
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
                    self._sink.write_bytes(
                        pending[: newline + 1],
                        target_path=self.path,
                        target_run_id=self.run_id,
                    )
                    pending = pending[newline + 1 :]
                elif len(pending) >= _MAX_UNFLUSHED_LINE_BYTES:
                    self._sink.write_bytes(
                        pending,
                        target_path=self.path,
                        target_run_id=self.run_id,
                    )
                    pending = b""
            if pending:
                self._sink.write_bytes(
                    pending,
                    target_path=self.path,
                    target_run_id=self.run_id,
                )
        finally:
            with contextlib.suppress(OSError):
                os.close(self._r_fd)


class MCPLogSink:
    """Per-server redacted stderr log sink rotating to a fresh run file on every launch."""

    def __init__(
        self,
        namespace: str,
        path: Path,
        *,
        run_id: str = "",
        redaction_spec: Mapping[str, Any] | None = None,
    ) -> None:
        self.namespace = namespace
        self.safe_name = _safe_server_name(namespace)
        self._path = path
        self._run_id = run_id or _extract_run_id(path.name, self.safe_name) or _next_run_id()
        self._redaction_spec: dict[str, Any] = _extract_redaction_spec(redaction_spec)
        self._lock = threading.Lock()
        self._total_bytes = 0
        self._run_start_total = 0
        #: The offset up to which a container's refusal in it was acted on
        #: (:mod:`clio_agent.tools.spawn_diet_transport`).
        self.acted_on = 0
        #: The line that started it, and the declared one, while it runs in a Windows container.
        self.contained: tuple[tuple[str, ...], tuple[str, ...]] | None = None
        self._launched = False

    @property
    def path(self) -> Path:
        return self._path

    @property
    def run_id(self) -> str:
        return self._run_id

    @property
    def launched(self) -> bool:
        return self._launched

    def update_redaction_spec(self, spec: Any) -> None:
        extracted = _extract_redaction_spec(spec)
        if not extracted:
            return
        with self._lock:
            _merge_redaction_spec(self._redaction_spec, extracted)

    def open_pipe(self) -> StderrPipe:
        """Allocate a fresh ``run_id`` and log file for one child spawn and open its pipe."""
        log_dir = self._path.parent
        log_dir.mkdir(parents=True, exist_ok=True)
        run_id = _next_run_id()
        run_path = log_dir / f"{self.safe_name}-{run_id}.log"
        with contextlib.suppress(OSError):
            with run_path.open("ab"):
                pass
        _prune_old_runs(log_dir, self.safe_name)
        with self._lock:
            self._run_id = run_id
            self._path = run_path
            self._run_start_total = self._total_bytes
            self._launched = True
        return StderrPipe(self, run_id=run_id, path=run_path)

    def current_offset(self) -> int:
        """Return a monotonic byte offset across launches for :meth:`read_since`."""
        with self._lock:
            return self._total_bytes

    def write_bytes(
        self,
        raw: bytes,
        *,
        target_path: Path | None = None,
        target_run_id: str | None = None,
    ) -> None:
        """Redact ``raw`` UTF-8 stderr bytes and append the full stream to ``target_path``."""
        if not raw:
            return
        text = raw.decode("utf-8", errors="replace")
        with self._lock:
            dest = target_path if target_path is not None else self._path
            redacted = redact_mcp_text(text, self._redaction_spec)
            encoded = redacted.encode("utf-8", errors="replace")
            dest.parent.mkdir(parents=True, exist_ok=True)
            try:
                with dest.open("ab") as handle:
                    handle.write(encoded)
                    handle.flush()
                if target_run_id is None or target_run_id == self._run_id:
                    self._total_bytes += len(encoded)
                if target_path is None:
                    self._launched = True
            except OSError as exc:
                logger.debug("mcp_stderr_write_failed server=%s error=%r", self.namespace, exc)

    def _read_range_excerpt(self, start_byte: int, max_chars: int) -> tuple[str, bool]:
        """Read ``[start_byte, EOF)`` from :attr:`path` as a head+tail excerpt within ``max_chars``."""
        with self._lock:
            try:
                if not self.path.exists():
                    return "", False
                with self.path.open("rb") as handle:
                    handle.seek(0, os.SEEK_END)
                    size = handle.tell()
                    start = max(0, min(start_byte, size))
                    span = size - start
                    if span <= 0:
                        return "", False
                    # Small enough to read whole and apply exact character-level head+tail bounding.
                    if span <= max_chars * 4:
                        handle.seek(start)
                        text = handle.read(span).decode("utf-8", errors="replace").strip()
                        if len(text) <= max_chars:
                            return text, False
                        return _bound_excerpt(text, max_chars, log_path=self.path), True
                    # Large span (>4x budget): O(1) seek for head and tail without loading the whole file.
                    head_chars = max_chars // 4
                    tail_chars = max(1, max_chars - head_chars - 96)
                    head_read = min(span, max(head_chars * 4, 1024))
                    tail_read = min(span, max(tail_chars * 4, 2048))
                    handle.seek(start)
                    head_raw = handle.read(head_read)
                    handle.seek(max(start, size - tail_read))
                    tail_raw = handle.read(tail_read)
            except OSError:
                return "", False
        head_text = head_raw.decode("utf-8", errors="replace").lstrip()[:head_chars]
        tail_text = tail_raw.decode("utf-8", errors="replace").rstrip()[-tail_chars:]
        omitted_bytes = max(
            0, span - len(head_text.encode("utf-8")) - len(tail_text.encode("utf-8"))
        )
        excerpt = (
            f"{head_text}\n... [{omitted_bytes} bytes omitted; full log at {self.path}] ...\n"
            f"{tail_text}"
        )
        return excerpt, True

    def read_since(self, offset: int, *, max_chars: int = DEFAULT_ERROR_TAIL_CHARS) -> str:
        """Return redacted stderr written since monotonic ``offset``, bounded to ``max_chars``."""
        with self._lock:
            file_start = max(0, offset - self._run_start_total)
        excerpt, _ = self._read_range_excerpt(file_start, max_chars)
        return excerpt

    def read_tail(self, *, max_chars: int = DEFAULT_API_TAIL_CHARS) -> str:
        """Return a bounded head+tail excerpt of the run's redacted stderr."""
        excerpt, _ = self._read_range_excerpt(0, max_chars)
        return excerpt

    def snapshot(self, *, tail_chars: int = DEFAULT_API_TAIL_CHARS) -> dict[str, Any]:
        """Return the API-ready stderr log metadata for server inventory rows."""
        with self._lock:
            path = self._path
            run_id = self._run_id
        try:
            size_bytes = path.stat().st_size if path.exists() else 0
        except OSError:
            size_bytes = 0
        excerpt, excerpted = self._read_range_excerpt(0, tail_chars)
        return {
            "path": str(path),
            "run_id": run_id,
            "tail": excerpt,
            "bytes": size_bytes,
            "truncated": excerpted,
            "runs": list_stderr_runs(self.namespace),
        }


def _bound_excerpt(text: str, max_chars: int, *, log_path: Path | None = None) -> str:
    """Keep head + tail of ``text`` when it exceeds ``max_chars``."""
    if len(text) <= max_chars:
        return text
    head_len = max_chars // 4
    tail_len = max_chars - head_len - 32
    if tail_len <= 0:
        return text[-max_chars:]
    omitted = len(text) - head_len - tail_len
    where = f"; full log at {log_path}" if log_path is not None else ""
    return f"{text[:head_len]}\n... [{omitted} chars omitted{where}] ...\n{text[-tail_len:]}"


def _log_path_for(namespace: str, *, run_id: str) -> Path:
    log_dir = paths.mcp_logs_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    safe = _safe_server_name(namespace)
    _prune_old_runs(log_dir, safe)
    return log_dir / f"{safe}-{run_id}.log"


def get_or_create_sink(namespace: str, *, spec: Any = None) -> MCPLogSink:
    """Return the shared :class:`MCPLogSink` for ``namespace`` (rotates file on each launch)."""
    log_dir = paths.mcp_logs_dir()
    key = (str(log_dir), _safe_server_name(namespace))
    registry_key = f"{key[0]}\0{key[1]}"
    with _REGISTRY_LOCK:
        sink = _SINKS.get(registry_key)
        if sink is None:
            initial_id = _next_run_id()
            sink = MCPLogSink(
                namespace,
                _log_path_for(namespace, run_id=initial_id),
                run_id=initial_id,
                redaction_spec=spec,
            )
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
    """Return the API ``stderr_log`` dict for ``namespace`` when it has a current or kept log."""
    sink = find_sink(namespace)
    if sink is not None and (sink.launched or sink.path.is_file()):
        return sink.snapshot(tail_chars=tail_chars)
    runs = list_stderr_runs(namespace)
    if not runs:
        return None
    latest = runs[0]
    resolved = resolve_stderr_log(namespace, str(latest["run_id"]))
    if resolved is None:
        return None
    run_id, log_path = resolved
    reader = MCPLogSink(namespace, log_path)
    excerpt, excerpted = reader._read_range_excerpt(0, tail_chars)
    return {
        "path": str(log_path),
        "run_id": run_id,
        "tail": excerpt,
        "bytes": int(latest["bytes"]),
        "truncated": excerpted,
        "runs": runs,
    }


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


#: What the note :func:`format_stderr_note` makes starts with. It is CLIO's, not the server's.
STDERR_NOTE = "Server stderr ("


def format_stderr_note(text: str, log_path: Path) -> str:
    """Format verbatim server stderr plus its log path without rewriting the server's words."""
    return f"{STDERR_NOTE}{log_path}):\n{text}"


def fence_failure(namespace: str | None) -> str:
    """Why ``namespace``'s server never ran, when the sandbox around it did not start; else ``""``."""
    from clio_agent.runtime.sandbox_diagnosis import fence_start_failure  # noqa: PLC0415 - cycle

    excerpt = _failure_excerpt(namespace)
    return fence_start_failure(excerpt[0]) if excerpt is not None else ""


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
    if not_started := fence_failure(namespace):
        return not_started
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
    """:func:`append_stderr_to_result`, and what CLIO has to say where the server met something
    that its Windows container cannot do."""
    from clio_agent.tools.container_left import left_during_call  # noqa: PLC0415 - import cycle

    content = getattr(result, "content", None)
    blocks = content if isinstance(content, list) else []
    failed = blocks if getattr(result, "is_error", False) else []
    words = "\n".join(str(getattr(block, "text", "") or "") for block in failed)
    if left := left_during_call(namespace, since_offset, words):
        import mcp_types  # noqa: PLC0415

        result = replace_result_content(
            result, [*blocks, mcp_types.TextContent(type="text", text=left)]
        )
    return append_stderr_to_result(result, namespace, since_offset=since_offset)


def enrich_error_with_stderr(
    error: Exception,
    namespace: str | None,
    *,
    since_offset: int | None = None,
) -> Exception:
    """Attach verbatim server stderr to a propagated call/connect exception."""
    from clio_agent.tools.container_left import left_during_call  # noqa: PLC0415 - import cycle

    plain = str(error) or type(error).__name__
    left = left_during_call(namespace, since_offset, plain)
    original = f"{plain}\n{left}" if left else plain
    enriched = append_stderr_to_reason(
        original, namespace, since_offset=since_offset, fallback_tail=True
    )
    if enriched == plain:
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
    "MAX_RUN_FILES_PER_SERVER",
    "MCPLogSink",
    "StderrPipe",
    "append_stderr_to_reason",
    "append_stderr_to_result",
    "attach_mcp_stderr_sink",
    "current_offset",
    "current_run_id",
    "enrich_error_with_stderr",
    "fence_failure",
    "find_sink",
    "format_stderr_note",
    "get_or_create_sink",
    "list_stderr_runs",
    "raise_with_stderr",
    "resolve_stderr_log",
    "stderr_log_for_server",
    "uncertain_failure_fields",
]
