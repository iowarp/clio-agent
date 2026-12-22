"""Segment rotation, zstd compression, and retention sweep for native JSONL journals.

Active only when ``provenance.agentic.store == "native"``. Active session files
``<session>.semantic.jsonl`` rotate at ``max_segment_mb`` (default 50 MB) into
``<session>.<seq>.semantic.jsonl.zst``. Background sweeps enforce
``retention_days`` (default 30) and ``max_total_mb`` (default 1024 MB) by
evicting the oldest closed ``.zst`` segments first without truncating open
session journals mid-turn.
"""

from __future__ import annotations

import logging
import os
import re
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from clio_agent import conf
from clio_agent.platform_paths import win_extended_path

logger = logging.getLogger(__name__)

_ROTATED_RE = re.compile(r"^(?P<session>.+)\.(?P<seq>\d+)\.semantic\.jsonl\.zst$")
_SWEEP_INTERVAL_S = 6 * 60 * 60  # 6 hours

_SWEEP_LOCK = threading.Lock()
_SWEEP_ROOTS: set[Path] = set()
_SWEEP_THREAD: threading.Thread | None = None


def native_rotation_settings() -> tuple[float, float, int]:
    """Return ``(max_segment_mb, max_total_mb, retention_days)`` from config."""
    max_segment_mb = conf.resolve(
        "provenance.agentic.native.max_segment_mb",
        env="CLIO_PROVENANCE_NATIVE_MAX_SEGMENT_MB",
        default=50.0,
        cast=conf.as_float,
    )
    max_total_mb = conf.resolve(
        "provenance.agentic.native.max_total_mb",
        env="CLIO_PROVENANCE_NATIVE_MAX_TOTAL_MB",
        default=1024.0,
        cast=conf.as_float,
    )
    retention_days = conf.resolve(
        "provenance.agentic.native.retention_days",
        env="CLIO_PROVENANCE_NATIVE_RETENTION_DAYS",
        default=30,
        cast=conf.as_int,
    )
    return max(0.01, max_segment_mb), max(1.0, max_total_mb), max(1, retention_days)


def _compress_to_zst(src: Path, dst: Path) -> None:
    """Compress ``src`` into ``dst`` using zstandard (stdlib 3.14 or zstandard pkg)."""
    tmp_dst = dst.with_suffix(dst.suffix + ".tmp")
    src_ext = Path(win_extended_path(os.path.abspath(src)))
    tmp_ext = Path(win_extended_path(os.path.abspath(tmp_dst)))
    dst_ext = Path(win_extended_path(os.path.abspath(dst)))
    try:
        try:
            import zstandard as zstd  # noqa: PLC0415

            cctx = zstd.ZstdCompressor(level=3)
            with src_ext.open("rb") as fin, tmp_ext.open("wb") as fout:
                cctx.copy_stream(fin, fout)
        except ImportError:
            from compression import zstd as std_zstd  # type: ignore[import-not-found]  # noqa: PLC0415

            with src_ext.open("rb") as fin, tmp_ext.open("wb") as fout:
                fout.write(std_zstd.compress(fin.read(), level=3))
        os.replace(tmp_ext, dst_ext)
    except Exception:
        try:
            tmp_ext.unlink(missing_ok=True)
        except OSError:
            pass
        raise


def _next_segment_seq(root: Path, session_stem: str) -> int:
    highest = 0
    prefix = f"{session_stem}."
    try:
        for entry in root.iterdir():
            name = entry.name
            if not name.startswith(prefix) or not name.endswith(".semantic.jsonl.zst"):
                continue
            match = _ROTATED_RE.match(name)
            if match and match.group("session") == session_stem:
                highest = max(highest, int(match.group("seq")))
    except OSError:
        pass
    return highest + 1


def rotate_if_needed(
    path: Path,
    *,
    max_segment_mb: float | None = None,
    release_handle: Callable[[Path], None] | None = None,
) -> Path | None:
    """Rotate ``path`` into ``<session>.<seq>.semantic.jsonl.zst`` when over limit."""
    if not path.name.endswith(".semantic.jsonl"):
        return None
    limit_mb = max_segment_mb if max_segment_mb is not None else native_rotation_settings()[0]
    limit_bytes = int(limit_mb * 1024 * 1024)
    if limit_bytes <= 0:
        return None
    ext_path = Path(win_extended_path(os.path.abspath(path)))
    try:
        size = ext_path.stat().st_size
    except OSError:
        return None
    if size < limit_bytes:
        return None

    if release_handle is not None:
        release_handle(path)

    session_stem = path.name[: -len(".semantic.jsonl")]
    seq = _next_segment_seq(path.parent, session_stem)
    staging = path.parent / f".{session_stem}.{seq}.rotating.jsonl"
    staging_ext = Path(win_extended_path(os.path.abspath(staging)))
    target = path.parent / f"{session_stem}.{seq}.semantic.jsonl.zst"
    try:
        os.replace(ext_path, staging_ext)
    except OSError as exc:
        logger.warning("native journal rotate rename failed path=%s error=%r", path, exc)
        return None

    try:
        _compress_to_zst(staging, target)
    except Exception as exc:  # noqa: BLE001 - restore staging on compression failure
        logger.warning("native journal zstd compression failed path=%s error=%r", target, exc)
        try:
            if not ext_path.exists():
                os.replace(staging_ext, ext_path)
        except OSError:
            pass
        return None

    try:
        staging_ext.unlink(missing_ok=True)
    except OSError:
        pass
    return target


def forget_rotated_segments(root: Path, session_id: str) -> int:
    """Delete all rotated ``.semantic.jsonl.zst`` segments belonging to ``session_id``."""
    if not root.is_dir():
        return 0
    removed = 0
    prefix = f"{session_id}."
    for entry in list(root.iterdir()):
        if not entry.name.startswith(prefix) or not entry.name.endswith(".semantic.jsonl.zst"):
            continue
        match = _ROTATED_RE.match(entry.name)
        if not match or match.group("session") != session_id:
            continue
        try:
            Path(win_extended_path(os.path.abspath(entry))).unlink()
            removed += 1
        except FileNotFoundError:
            continue
        except OSError as exc:
            logger.warning("failed removing rotated segment %s: %r", entry, exc)
    return removed


def journal_storage_stats(root: Path) -> dict[str, Any]:
    """Return current disk usage for active and rotated native journals."""
    active_files = 0
    active_bytes = 0
    zst_files = 0
    zst_bytes = 0
    if root.is_dir():
        for entry in root.iterdir():
            name = entry.name
            try:
                size = Path(win_extended_path(os.path.abspath(entry))).stat().st_size
            except OSError:
                continue
            if name.endswith(".semantic.jsonl"):
                active_files += 1
                active_bytes += size
            elif name.endswith(".semantic.jsonl.zst"):
                zst_files += 1
                zst_bytes += size
    return {
        "root": str(root),
        "active_journals": active_files,
        "active_bytes": active_bytes,
        "zst_segments": zst_files,
        "zst_bytes": zst_bytes,
        "total_bytes": active_bytes + zst_bytes,
    }


def prune_native_journals(
    root: Path,
    *,
    max_total_mb: float | None = None,
    retention_days: int | None = None,
) -> dict[str, Any]:
    """Enforce retention age and total size caps by evicting oldest closed ``.zst`` segments."""
    cfg_seg_mb, cfg_total_mb, cfg_days = native_rotation_settings()
    del cfg_seg_mb
    cap_mb = max_total_mb if max_total_mb is not None else cfg_total_mb
    days = retention_days if retention_days is not None else cfg_days
    cap_bytes = int(cap_mb * 1024 * 1024)
    cutoff_ts = time.time() - (days * 86400)

    deleted_files = 0
    reclaimed_bytes = 0
    if not root.is_dir():
        return {
            "root": str(root),
            "deleted_files": 0,
            "reclaimed_bytes": 0,
            "remaining_bytes": 0,
            "zst_segments": 0,
            "active_journals": 0,
        }

    zst_entries: list[tuple[float, int, Path]] = []
    active_bytes = 0
    active_files = 0
    for entry in root.iterdir():
        name = entry.name
        ext = Path(win_extended_path(os.path.abspath(entry)))
        try:
            st = ext.stat()
        except OSError:
            continue
        if name.endswith(".semantic.jsonl"):
            active_files += 1
            active_bytes += st.st_size
        elif name.endswith(".semantic.jsonl.zst"):
            zst_entries.append((st.st_mtime, st.st_size, entry))

    zst_entries.sort(key=lambda item: item[0])
    kept: list[tuple[float, int, Path]] = []
    for mtime, size, entry in zst_entries:
        if mtime < cutoff_ts:
            try:
                Path(win_extended_path(os.path.abspath(entry))).unlink()
                deleted_files += 1
                reclaimed_bytes += size
            except OSError:
                kept.append((mtime, size, entry))
        else:
            kept.append((mtime, size, entry))

    total_bytes = active_bytes + sum(size for _m, size, _p in kept)
    remaining_kept: list[tuple[float, int, Path]] = []
    for mtime, size, entry in kept:
        if total_bytes > cap_bytes:
            try:
                Path(win_extended_path(os.path.abspath(entry))).unlink()
                deleted_files += 1
                reclaimed_bytes += size
                total_bytes -= size
            except OSError:
                remaining_kept.append((mtime, size, entry))
        else:
            remaining_kept.append((mtime, size, entry))

    return {
        "root": str(root),
        "deleted_files": deleted_files,
        "reclaimed_bytes": reclaimed_bytes,
        "remaining_bytes": total_bytes,
        "zst_segments": len(remaining_kept),
        "active_journals": active_files,
        "max_total_mb": cap_mb,
        "retention_days": days,
    }


def _sweep_loop() -> None:
    while True:
        with _SWEEP_LOCK:
            roots = list(_SWEEP_ROOTS)
        for root in roots:
            try:
                prune_native_journals(root)
            except Exception as exc:  # noqa: BLE001 - background hygiene must not die
                logger.warning("native journal retention sweep failed root=%s error=%r", root, exc)
        time.sleep(_SWEEP_INTERVAL_S)


def register_retention_root(root: Path) -> None:
    """Register ``root`` for startup + 6-hourly retention sweeps."""
    global _SWEEP_THREAD  # noqa: PLW0603
    if not root.is_dir():
        return
    with _SWEEP_LOCK:
        _SWEEP_ROOTS.add(root)
        if _SWEEP_THREAD is None:
            thread = threading.Thread(
                target=_sweep_loop, name="NativeJournalRetentionSweep", daemon=True
            )
            thread.start()
            _SWEEP_THREAD = thread


__all__ = [
    "forget_rotated_segments",
    "journal_storage_stats",
    "native_rotation_settings",
    "prune_native_journals",
    "register_retention_root",
    "rotate_if_needed",
]
