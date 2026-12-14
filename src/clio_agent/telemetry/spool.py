"""Bounded local disk spool for OTLP/HTTP telemetry batches.

Survives collector / Hub outages without blocking agent turns or dropping
operational telemetry. Enforces ``max_mb`` and ``max_age_days`` with
oldest-first eviction.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

logger = logging.getLogger(__name__)

OtelSignalKind = Literal["traces", "metrics", "logs"]


@dataclass(frozen=True)
class SpoolStats:
    """Current OTLP disk spool occupancy and failure counters."""

    queued_bytes: int
    queued_batches: int
    failed_batches: int


class OtelDiskSpool:
    """Bounded FIFO disk spool storing unsent OTLP JSON batches."""

    def __init__(
        self,
        *,
        spool_dir: Path,
        max_mb: int = 128,
        max_age_days: int = 7,
    ) -> None:
        self._dir = spool_dir
        self._max_bytes = max(1, int(max_mb)) * 1024 * 1024
        self._max_age_s = max(1, int(max_age_days)) * 86400
        self._lock = threading.Lock()
        self._drain_lock = threading.Lock()
        self._seq = int(time.time() * 1000)

    @property
    def spool_dir(self) -> Path:
        return self._dir

    def _batch_files(self) -> list[Path]:
        if not self._dir.exists():
            return []
        return sorted(self._dir.glob("batch_*.json"), key=lambda p: p.name)

    def _enforce_bounds_locked(self) -> None:
        now = time.time()
        files = self._batch_files()
        kept: list[tuple[Path, int]] = []
        for path in files:
            try:
                st = path.stat()
            except OSError:
                continue
            if now - st.st_mtime > self._max_age_s:
                path.unlink(missing_ok=True)
                continue
            kept.append((path, st.st_size))
        total = sum(sz for _, sz in kept)
        while total > self._max_bytes and kept:
            oldest, sz = kept.pop(0)
            oldest.unlink(missing_ok=True)
            total -= sz

    def enqueue(self, signal: OtelSignalKind, payload: dict[str, Any]) -> Path:
        """Persist one unsent OTLP JSON batch to disk."""
        with self._lock:
            self._dir.mkdir(parents=True, exist_ok=True)
            self._seq += 1
            path = self._dir / f"batch_{self._seq:016d}_{signal}.json"
            record = {
                "signal": signal,
                "enqueued_at": time.time(),
                "attempts": 0,
                "payload": payload,
            }
            tmp = path.with_suffix(".tmp")
            tmp.write_text(json.dumps(record, separators=(",", ":")), encoding="utf-8")
            tmp.replace(path)
            self._enforce_bounds_locked()
            return path

    def stats(self) -> SpoolStats:
        """Inspect current queued bytes and failed-batch count."""
        with self._lock:
            files = self._batch_files()
            total_bytes = 0
            failed = 0
            for path in files:
                try:
                    total_bytes += path.stat().st_size
                    data = json.loads(path.read_text(encoding="utf-8"))
                    if int(data.get("attempts", 0)) > 0:
                        failed += 1
                except (OSError, ValueError, TypeError):
                    continue
            return SpoolStats(
                queued_bytes=total_bytes,
                queued_batches=len(files),
                failed_batches=failed,
            )

    def drain(
        self,
        send_fn: Callable[[OtelSignalKind, dict[str, Any]], bool],
        *,
        max_batches: int = 100,
    ) -> dict[str, int]:
        """Attempt to deliver queued batches in FIFO order.

        Stops on the first delivery failure so a collector outage doesn't spin
        through all remaining batches.
        """
        sent = 0
        failed = 0
        with self._drain_lock:
            with self._lock:
                self._enforce_bounds_locked()
                files = self._batch_files()[:max_batches]
            for path in files:
                with self._lock:
                    if not path.exists():
                        continue
                    try:
                        record = json.loads(path.read_text(encoding="utf-8"))
                        signal = record.get("signal")
                        payload = record.get("payload")
                        if signal not in {"traces", "metrics", "logs"} or not isinstance(
                            payload, dict
                        ):
                            path.unlink(missing_ok=True)
                            continue
                    except (OSError, ValueError):
                        path.unlink(missing_ok=True)
                        continue

                # Network I/O runs outside self._lock so stats()/enqueue() stay non-blocking.
                ok = False
                try:
                    ok = bool(send_fn(signal, payload))
                except Exception as exc:
                    logger.debug("otel_spool_send_error path=%s error=%s", path.name, exc)
                    ok = False

                with self._lock:
                    if ok:
                        path.unlink(missing_ok=True)
                        sent += 1
                    else:
                        record["attempts"] = int(record.get("attempts", 0)) + 1
                        try:
                            tmp = path.with_suffix(".tmp")
                            tmp.write_text(
                                json.dumps(record, separators=(",", ":")), encoding="utf-8"
                            )
                            tmp.replace(path)
                        except OSError:
                            pass
                        failed += 1
                        break
        return {"sent": sent, "failed": failed}
