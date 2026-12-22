"""Bounded, non-queryable write-ahead spool for the Flowcept provenance store.

Active ONLY when ``provenance.agentic.store == "flowcept"``. This is NOT a
second queryable store — it holds serialized pending events under
``<state>/provenance/flowcept-spool/`` until Flowcept's persistence database
confirms every ``task_id`` via ``Flowcept.db.task_query``. Confirmed segments
are deleted immediately and advance the per-session ARC confirmation watermark.

If Flowcept's DB is unavailable or ``task_query`` fails, segments are retained
(up to ``spool_max_mb``), the watermark does not advance, and status reports
``flowcept_confirmation_unavailable`` with no silent fallback.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from clio_agent import conf, paths
from clio_agent.platform_paths import win_extended_path
from clio_agent.provenance_config import (
    record_flowcept_confirmed,
    record_flowcept_pending,
)

logger = logging.getLogger(__name__)

_SEGMENT_PREFIX = "pending-"
_SEGMENT_SUFFIX = ".jsonl"
_MAX_SEGMENT_EVENTS = 100
_MAX_SEGMENT_BYTES = 1024 * 1024


def configured_flowcept_spool_dir() -> Path:
    """Return the non-queryable Flowcept write-ahead spool directory."""
    return paths.user_data_dir() / "provenance" / "flowcept-spool"


def configured_flowcept_spool_max_mb() -> int:
    """Return ``provenance.agentic.flowcept.spool_max_mb`` (default 256 MiB)."""
    value = conf.resolve(
        "provenance.agentic.flowcept.spool_max_mb",
        env="CLIO_PROVENANCE_FLOWCEPT_SPOOL_MAX_MB",
        default=256,
        cast=conf.as_int,
    )
    return max(1, value)


@dataclass(frozen=True, slots=True)
class SpoolRecord:
    """One serialized event awaiting Flowcept DB persistence confirmation."""

    task_id: str
    session_id: str
    event_id: str
    event_type: str
    occurred_at: str
    payload: dict[str, Any]

    def to_line(self) -> str:
        return json.dumps(
            {
                "task_id": self.task_id,
                "session_id": self.session_id,
                "event_id": self.event_id,
                "event_type": self.event_type,
                "occurred_at": self.occurred_at,
                "payload": self.payload,
            },
            sort_keys=True,
        )

    @classmethod
    def from_line(cls, line: str) -> SpoolRecord | None:
        try:
            raw = json.loads(line)
        except ValueError:
            return None
        if not isinstance(raw, dict) or not raw.get("task_id"):
            return None
        raw_payload = raw.get("payload")
        payload_dict: dict[str, Any] = dict(raw_payload) if isinstance(raw_payload, dict) else {}
        return cls(
            task_id=str(raw["task_id"]),
            session_id=str(raw.get("session_id") or ""),
            event_id=str(raw.get("event_id") or ""),
            event_type=str(raw.get("event_type") or ""),
            occurred_at=str(raw.get("occurred_at") or ""),
            payload=payload_dict,
        )


class FlowceptWriteAheadSpool:
    """Bounded write-ahead spool with Flowcept DB confirmation and segment deletion."""

    def __init__(
        self,
        spool_dir: Path | None = None,
        *,
        max_mb: int | None = None,
        confirm_fn: Callable[[list[str]], set[str] | None] | None = None,
        resend_fn: Callable[[SpoolRecord], bool] | None = None,
    ) -> None:
        self._dir = spool_dir or configured_flowcept_spool_dir()
        self._dir.mkdir(parents=True, exist_ok=True)
        self._max_bytes = (
            (max_mb if max_mb is not None else configured_flowcept_spool_max_mb()) * 1024 * 1024
        )
        self._confirm_fn = confirm_fn
        self._resend_fn = resend_fn
        self._lock = threading.Lock()
        self._seq = self._discover_next_seq()
        self._active_path: Path | None = None
        self._active_count = 0
        self._confirmation_status: str = "pending"
        self._status_note: str = ""
        self._confirmed_total = 0
        self._last_confirmed_at: float | None = None
        self._dropped_overflow = 0
        self._rehydrate_pending_sessions()

    def _discover_next_seq(self) -> int:
        highest = 0
        for entry in self._segment_files():
            stem = entry.name[len(_SEGMENT_PREFIX) : -len(_SEGMENT_SUFFIX)]
            if stem.isdigit():
                highest = max(highest, int(stem))
        return highest + 1

    def _segment_files(self) -> list[Path]:
        if not self._dir.is_dir():
            return []
        files = [
            entry
            for entry in self._dir.iterdir()
            if entry.name.startswith(_SEGMENT_PREFIX) and entry.name.endswith(_SEGMENT_SUFFIX)
        ]
        files.sort(key=lambda p: p.name)
        return files

    def _rehydrate_pending_sessions(self) -> None:
        for seg in self._segment_files():
            for rec in self._read_segment(seg):
                if rec.session_id:
                    record_flowcept_pending(rec.session_id, rec.task_id)

    def _read_segment(self, path: Path) -> list[SpoolRecord]:
        ext = Path(win_extended_path(os.path.abspath(path)))
        if not ext.exists():
            return []
        records: list[SpoolRecord] = []
        try:
            with ext.open("r", encoding="utf-8") as fh:
                for line in fh:
                    rec = SpoolRecord.from_line(line)
                    if rec is not None:
                        records.append(rec)
        except OSError:
            return []
        return records

    def _total_bytes(self) -> int:
        total = 0
        for seg in self._segment_files():
            try:
                total += Path(win_extended_path(os.path.abspath(seg))).stat().st_size
            except OSError:
                continue
        return total

    def _evict_if_over_cap(self) -> None:
        total = self._total_bytes()
        if total <= self._max_bytes:
            return
        for seg in self._segment_files():
            if seg == self._active_path:
                continue
            ext = Path(win_extended_path(os.path.abspath(seg)))
            try:
                size = ext.stat().st_size
                ext.unlink()
                total -= size
                self._dropped_overflow += 1
            except OSError:
                continue
            if total <= self._max_bytes:
                break

    def append(self, record: SpoolRecord) -> None:
        """Append one pending event record to the write-ahead spool before/with send."""
        line = record.to_line() + "\n"
        with self._lock:
            self._evict_if_over_cap()
            if (
                self._active_path is None
                or self._active_count >= _MAX_SEGMENT_EVENTS
                or (
                    self._active_path.exists()
                    and Path(win_extended_path(os.path.abspath(self._active_path))).stat().st_size
                    >= _MAX_SEGMENT_BYTES
                )
            ):
                self._active_path = self._dir / f"{_SEGMENT_PREFIX}{self._seq:08d}{_SEGMENT_SUFFIX}"
                self._seq += 1
                self._active_count = 0
            ext = Path(win_extended_path(os.path.abspath(self._active_path)))
            with ext.open("a", encoding="utf-8") as fh:
                fh.write(line)
                fh.flush()
                os.fsync(fh.fileno())
            self._active_count += 1
            if record.session_id:
                record_flowcept_pending(record.session_id, record.task_id)
            if self._confirmation_status == "confirmed":
                self._confirmation_status = "pending"

    def reconcile_once(self) -> dict[str, Any]:
        """Confirm queued segments against Flowcept DB and delete confirmed segments.

        Returns a summary dict with ``confirmed_segments``, ``confirmed_tasks``,
        and ``confirmation_status``.
        """
        with self._lock:
            segments = self._segment_files()
        if not segments:
            with self._lock:
                self._confirmation_status = "confirmed"
                self._status_note = ""
            return {
                "confirmed_segments": 0,
                "confirmed_tasks": 0,
                "confirmation_status": "confirmed",
            }
        if self._confirm_fn is None:
            with self._lock:
                self._confirmation_status = "flowcept_confirmation_unavailable"
                self._status_note = "Flowcept DB confirmation query is unavailable"
            return {
                "confirmed_segments": 0,
                "confirmed_tasks": 0,
                "confirmation_status": "flowcept_confirmation_unavailable",
            }

        confirmed_segments = 0
        confirmed_tasks = 0
        for seg in segments:
            records = self._read_segment(seg)
            if not records:
                try:
                    Path(win_extended_path(os.path.abspath(seg))).unlink(missing_ok=True)
                except OSError:
                    pass
                continue
            task_ids = [rec.task_id for rec in records]
            try:
                confirmed_ids = self._confirm_fn(task_ids)
            except Exception as exc:  # noqa: BLE001 - honest degradation, never drop spool
                with self._lock:
                    self._confirmation_status = "flowcept_confirmation_unavailable"
                    self._status_note = f"Flowcept DB confirmation failed: {exc}"
                return {
                    "confirmed_segments": confirmed_segments,
                    "confirmed_tasks": confirmed_tasks,
                    "confirmation_status": "flowcept_confirmation_unavailable",
                }
            if confirmed_ids is None:
                with self._lock:
                    self._confirmation_status = "flowcept_confirmation_unavailable"
                    self._status_note = "Flowcept DB task_query returned None"
                return {
                    "confirmed_segments": confirmed_segments,
                    "confirmed_tasks": confirmed_tasks,
                    "confirmation_status": "flowcept_confirmation_unavailable",
                }

            missing = [rec for rec in records if rec.task_id not in confirmed_ids]
            if not missing:
                with self._lock:
                    if seg == self._active_path:
                        self._active_path = None
                        self._active_count = 0
                    try:
                        Path(win_extended_path(os.path.abspath(seg))).unlink(missing_ok=True)
                    except OSError:
                        continue
                    for rec in records:
                        if rec.session_id:
                            record_flowcept_confirmed(rec.session_id, rec.task_id)
                    confirmed_segments += 1
                    confirmed_tasks += len(records)
                    self._confirmed_total += len(records)
                    self._last_confirmed_at = time.time()
            elif self._resend_fn is not None:
                for rec in missing:
                    try:
                        self._resend_fn(rec)
                    except Exception:  # noqa: BLE001 - retry on next reconcile tick
                        break

        with self._lock:
            remaining = self._segment_files()
            if not remaining:
                self._confirmation_status = "confirmed"
                self._status_note = ""
            else:
                self._confirmation_status = "pending"
                self._status_note = (
                    f"{len(remaining)} spool segment(s) awaiting Flowcept DB confirmation"
                )
            status = self._confirmation_status
        return {
            "confirmed_segments": confirmed_segments,
            "confirmed_tasks": confirmed_tasks,
            "confirmation_status": status,
        }

    def health(self) -> dict[str, Any]:
        """Return bounded write-ahead spool health metrics."""
        with self._lock:
            segments = self._segment_files()
            total_bytes = self._total_bytes()
            return {
                "spool_dir": str(self._dir),
                "spool_bytes": total_bytes,
                "spool_segments": len(segments),
                "spool_max_mb": self._max_bytes // (1024 * 1024),
                "confirmation_status": self._confirmation_status,
                "status_note": self._status_note,
                "confirmed_total": self._confirmed_total,
                "dropped_overflow_segments": self._dropped_overflow,
            }


__all__ = [
    "FlowceptWriteAheadSpool",
    "SpoolRecord",
    "configured_flowcept_spool_dir",
    "configured_flowcept_spool_max_mb",
]
