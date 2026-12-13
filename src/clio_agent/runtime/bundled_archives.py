"""Local background extraction of optional runtime bundles (``<runtime>/optional/*.tar``).

To keep installation and first launch fast across Windows, macOS, and Linux,
heavy optional runtime trees (``copilot-runtime``, ``git``, ``documents``) can
ship as single uncompressed ``.tar`` archives under ``<runtime>/optional/``.
Because the outer runtime archive is already zstd-compressed, uncompressed
inner tars add no download size while collapsing thousands of loose files into
three files during install copy.

After the server binds and the window is up, :func:`extract_all_bundled_archives`
extracts them locally (zero network downloads) with bounded automatic retry and
structured status visible on ``/v1/health``. Any runtime path that needs a
bundle before background extraction finishes calls :func:`ensure_bundled_archive`
and joins the same single in-flight extraction.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import tarfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from filelock import FileLock

logger = logging.getLogger(__name__)

OPTIONAL_DIR = "optional"
EXTRACTED_STAMP = ".clio-bundle-extracted"
# Priority order: copilot-runtime first (first Copilot turn), then site-extras
# (non-chat Python packages), then git, then documents.
KNOWN_BUNDLES: tuple[str, ...] = ("copilot-runtime", "site-extras", "git", "documents")
MAX_EXTRACT_ATTEMPTS = 3
RETRY_BACKOFF_S: tuple[float, ...] = (0.5, 2.0)

_THREAD_LOCKS_GUARD = threading.Lock()
_THREAD_LOCKS: dict[tuple[str, str], threading.Lock] = {}

_STATE_GUARD = threading.Lock()


@dataclass
class _BundleState:
    status: str = "pending"  # pending | extracting | ready | failed
    attempts: int = 0
    elapsed_s: float | None = None
    error: str | None = None
    size_bytes: int = 0


_BUNDLE_STATES: dict[str, _BundleState] = {}
_EXTRACTION_STARTED = False
_EXTRACTION_DONE = False


def runtime_root_for_archives(runtime: Path | None = None) -> Path | None:
    """Resolve the runtime root containing ``optional/``, or ``None``."""
    if runtime is not None:
        return runtime.resolve()
    candidates: list[Path] = []
    try:
        from clio_agent.runtime.execution_environment import bundled_root  # noqa: PLC0415

        detected = bundled_root()
        if detected is not None:
            candidates.append(detected)
    except Exception:  # noqa: BLE001
        pass
    for fallback in (
        Path(sys.executable).resolve().parent.parent,
        Path(sys.prefix).parent,
        Path(sys.prefix),
    ):
        if fallback not in candidates:
            candidates.append(fallback)
    for root in candidates:
        if (root / OPTIONAL_DIR).is_dir():
            return root
    return candidates[0] if candidates else None


def archive_path(name: str, runtime: Path | None = None) -> Path | None:
    """Return ``<runtime>/optional/<name>.tar`` when present, else ``None``."""
    root = runtime_root_for_archives(runtime)
    if root is None:
        return None
    candidate = root / OPTIONAL_DIR / f"{name}.tar"
    return candidate if candidate.is_file() else None


def _thread_lock(root: Path, name: str) -> threading.Lock:
    key = (str(root), name)
    with _THREAD_LOCKS_GUARD:
        lock = _THREAD_LOCKS.get(key)
        if lock is None:
            lock = threading.Lock()
            _THREAD_LOCKS[key] = lock
        return lock


def _is_extracted(target: Path, archive: Path) -> bool:
    stamp = target / EXTRACTED_STAMP
    if not target.is_dir() or not stamp.is_file():
        return False
    try:
        expected = f"{archive.stat().st_size}:{int(archive.stat().st_mtime)}"
        return stamp.read_text(encoding="utf-8").strip() == expected
    except OSError:
        return False


def _write_stamp(target: Path, archive: Path) -> None:
    stamp = target / EXTRACTED_STAMP
    value = f"{archive.stat().st_size}:{int(archive.stat().st_mtime)}\n"
    stamp.write_text(value, encoding="utf-8")


def _safe_extract_tar(archive: Path, dest_dir: Path) -> None:
    """Extract ``archive`` into ``dest_dir`` safely across Python 3.12-3.14."""
    dest_dir.mkdir(parents=True, exist_ok=True)
    with tarfile.open(archive, "r:*") as tf:
        if hasattr(tarfile, "data_filter"):
            tf.extractall(dest_dir, filter="tar")
        else:
            tf.extractall(dest_dir)  # noqa: S202


def _extract_once(root: Path, name: str, archive: Path) -> Path:
    target = root / name
    if _is_extracted(target, archive):
        return target
    staging = root / f".{name}.extracting-{os.getpid()}-{threading.get_ident()}"
    if staging.exists():
        shutil.rmtree(staging, ignore_errors=True)
    try:
        _safe_extract_tar(archive, staging)
        extracted_root = staging / name
        source = extracted_root if extracted_root.is_dir() else staging
        _write_stamp(source, archive)
        if target.exists():
            old = root / f".{name}.old-{os.getpid()}-{threading.get_ident()}"
            if old.exists():
                shutil.rmtree(old, ignore_errors=True)
            backup: Path | None = old
            try:
                target.rename(old)
            except OSError:
                shutil.rmtree(target, ignore_errors=True)
                backup = None
            try:
                source.rename(target)
            except BaseException:
                if backup is not None and backup.exists() and not target.exists():
                    backup.rename(target)
                raise
            finally:
                if backup is not None and backup.exists():
                    shutil.rmtree(backup, ignore_errors=True)
        else:
            source.rename(target)
    finally:
        if staging.exists():
            shutil.rmtree(staging, ignore_errors=True)
    return target


def ensure_bundled_archive(name: str, runtime: Path | None = None) -> Path | None:
    """Ensure ``<runtime>/<name>`` is extracted from ``optional/<name>.tar``.

    Returns the extracted directory path when an archive exists (or when
    ``<runtime>/<name>`` already exists unpacked), or ``None`` when neither
    exists. Concurrent callers join the same extraction lock.
    """
    root = runtime_root_for_archives(runtime)
    if root is None:
        return None
    target = root / name
    archive = root / OPTIONAL_DIR / f"{name}.tar"
    if not archive.is_file():
        return target if target.is_dir() else None
    if _is_extracted(target, archive):
        with _STATE_GUARD:
            st = _BUNDLE_STATES.setdefault(name, _BundleState(size_bytes=archive.stat().st_size))
            st.status = "ready"
        return target

    tlock = _thread_lock(root, name)
    lock_file = root / OPTIONAL_DIR / f".{name}.lock"
    with tlock:
        if _is_extracted(target, archive):
            return target
        with FileLock(str(lock_file), timeout=120):
            if _is_extracted(target, archive):
                return target
            started = time.monotonic()
            size_bytes = archive.stat().st_size
            with _STATE_GUARD:
                st = _BUNDLE_STATES.setdefault(name, _BundleState(size_bytes=size_bytes))
                st.status = "extracting"
                st.size_bytes = size_bytes
                st.error = None

            last_exc: Exception | None = None
            for attempt in range(1, MAX_EXTRACT_ATTEMPTS + 1):
                with _STATE_GUARD:
                    st.attempts = attempt
                try:
                    result = _extract_once(root, name, archive)
                    if name == "site-extras":
                        import importlib  # noqa: PLC0415

                        extras_str = str(result)
                        if extras_str not in sys.path:
                            sys.path.append(extras_str)
                        importlib.invalidate_caches()
                    elapsed = round(time.monotonic() - started, 3)
                    with _STATE_GUARD:
                        st.status = "ready"
                        st.elapsed_s = elapsed
                        st.error = None
                    logger.info(
                        "Extracted bundled archive name=%s elapsed_s=%.3f attempt=%d",
                        name,
                        elapsed,
                        attempt,
                    )
                    return result
                except Exception as exc:  # noqa: BLE001
                    last_exc = exc
                    logger.warning(
                        "Bundled archive extraction failed name=%s attempt=%d/%d error=%r",
                        name,
                        attempt,
                        MAX_EXTRACT_ATTEMPTS,
                        exc,
                    )
                    if attempt < MAX_EXTRACT_ATTEMPTS:
                        delay = RETRY_BACKOFF_S[min(attempt - 1, len(RETRY_BACKOFF_S) - 1)]
                        time.sleep(delay)

            elapsed = round(time.monotonic() - started, 3)
            with _STATE_GUARD:
                st.status = "failed"
                st.elapsed_s = elapsed
                st.error = str(last_exc) if last_exc is not None else "extraction failed"
            raise RuntimeError(
                f"Failed to extract bundled {name} after {MAX_EXTRACT_ATTEMPTS} attempts: "
                f"{last_exc}"
            ) from last_exc


def list_bundled_archives(runtime: Path | None = None) -> list[str]:
    """Return archive names present under ``<runtime>/optional/*.tar`` in priority order."""
    root = runtime_root_for_archives(runtime)
    if root is None:
        return []
    opt_dir = root / OPTIONAL_DIR
    if not opt_dir.is_dir():
        return []
    found = {p.stem for p in opt_dir.glob("*.tar") if p.is_file()}
    ordered = [name for name in KNOWN_BUNDLES if name in found]
    ordered.extend(sorted(found - set(ordered)))
    return ordered


def extract_all_bundled_archives(runtime: Path | None = None) -> dict[str, Any]:
    """Extract all bundled optional archives in priority order (never raises)."""
    global _EXTRACTION_STARTED, _EXTRACTION_DONE
    names = list_bundled_archives(runtime)
    if not names:
        with _STATE_GUARD:
            _EXTRACTION_STARTED = True
            _EXTRACTION_DONE = True
        return bundled_archives_status(runtime)

    with _STATE_GUARD:
        _EXTRACTION_STARTED = True
        _EXTRACTION_DONE = False
        root = runtime_root_for_archives(runtime)
        for name in names:
            if name not in _BUNDLE_STATES:
                size = 0
                if root is not None:
                    p = root / OPTIONAL_DIR / f"{name}.tar"
                    if p.is_file():
                        size = p.stat().st_size
                _BUNDLE_STATES[name] = _BundleState(status="pending", size_bytes=size)

    for name in names:
        try:
            ensure_bundled_archive(name, runtime=runtime)
        except Exception:  # noqa: BLE001 - recorded per bundle in _BUNDLE_STATES
            continue

    with _STATE_GUARD:
        _EXTRACTION_DONE = True
    return bundled_archives_status(runtime)


def bundled_archives_status(runtime: Path | None = None) -> dict[str, Any]:
    """Structured status snapshot for ``/v1/health`` and UI progress indicators."""
    names = list_bundled_archives(runtime)
    root = runtime_root_for_archives(runtime)
    items: dict[str, dict[str, Any]] = {}
    ready_count = 0
    failed_count = 0
    extracting: list[str] = []
    with _STATE_GUARD:
        for name in names:
            st = _BUNDLE_STATES.get(name)
            if st is None and root is not None:
                archive = root / OPTIONAL_DIR / f"{name}.tar"
                target = root / name
                status = "ready" if _is_extracted(target, archive) else "pending"
                size = archive.stat().st_size if archive.is_file() else 0
                items[name] = {
                    "status": status,
                    "attempts": 0,
                    "elapsed_s": None,
                    "error": None,
                    "size_bytes": size,
                }
            elif st is not None:
                items[name] = {
                    "status": st.status,
                    "attempts": st.attempts,
                    "elapsed_s": st.elapsed_s,
                    "error": st.error,
                    "size_bytes": st.size_bytes,
                }
            if items.get(name, {}).get("status") == "ready":
                ready_count += 1
            elif items.get(name, {}).get("status") == "failed":
                failed_count += 1
            elif items.get(name, {}).get("status") == "extracting":
                extracting.append(name)

    if not names:
        overall = "not_applicable"
    elif ready_count == len(names):
        overall = "ready"
    elif failed_count > 0 and not extracting:
        overall = "degraded"
    else:
        overall = "extracting"

    return {
        "status": overall,
        "ready_count": ready_count,
        "total_count": len(names),
        "extracting": extracting,
        "bundles": items,
    }
