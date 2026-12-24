"""High-resolution UTC wall-clock helpers for ARC and semantic events.

On Windows CPython < 3.13, ``time.time()`` and ``datetime.now(timezone.utc)``
read ``GetSystemTimeAsFileTime()``, which steps at the system timer interrupt
interval (~15.6 ms default, ~1-2 ms when another process raises timer resolution).
CPython 3.13+ switched Windows wall clocks to ``GetSystemTimePreciseAsFileTime()``
(100 ns precision, available since Windows 8 / Server 2012).

This module bridges that gap for supported Python 3.12 on Windows while
delegating directly to ``time.time()`` and ``datetime.now(timezone.utc)`` on
Python >= 3.13 and non-Windows platforms. True UTC wall-clock semantics,
ISO-8601 formatting, and genuine simultaneous ties are preserved.
"""

from __future__ import annotations

import logging
import sys
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import Any

logger = logging.getLogger(__name__)

# 100-nanosecond FILETIME intervals between 1601-01-01T00:00:00Z and 1970-01-01T00:00:00Z.
_WINDOWS_EPOCH_100NS = 116_444_736_000_000_000
_TICKS_PER_SECOND = 10_000_000


def _stdlib_utcnow() -> datetime:
    return datetime.now(timezone.utc)


CLOCK_SOURCE: str = "stdlib"
_wall_time_fn: Callable[[], float] = time.time
_utcnow_fn: Callable[[], datetime] = _stdlib_utcnow

if sys.platform == "win32" and sys.version_info < (3, 13):
    import ctypes

    class _FILETIME(ctypes.Structure):
        _fields_ = [
            ("dwLowDateTime", ctypes.c_uint32),
            ("dwHighDateTime", ctypes.c_uint32),
        ]

    _kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    _precise_fn: Any = getattr(_kernel32, "GetSystemTimePreciseAsFileTime", None)
    if _precise_fn is not None:
        _precise_fn.argtypes = [ctypes.POINTER(_FILETIME)]
        _precise_fn.restype = None

        def _make_win32_clock(
            fn: Callable[[Any], None],
        ) -> tuple[Callable[[], float], Callable[[], datetime]]:
            def _epoch_100ns() -> int:
                ft = _FILETIME()
                fn(ctypes.byref(ft))
                return ((ft.dwHighDateTime << 32) | ft.dwLowDateTime) - _WINDOWS_EPOCH_100NS

            def _win32_wall_time() -> float:
                return _epoch_100ns() / _TICKS_PER_SECOND

            def _win32_utcnow() -> datetime:
                sec, rem_100ns = divmod(_epoch_100ns(), _TICKS_PER_SECOND)
                return datetime.fromtimestamp(sec, tz=timezone.utc).replace(
                    microsecond=rem_100ns // 10
                )

            return _win32_wall_time, _win32_utcnow

        CLOCK_SOURCE = "win32.GetSystemTimePreciseAsFileTime"
        _wall_time_fn, _utcnow_fn = _make_win32_clock(_precise_fn)
    else:
        CLOCK_SOURCE = "stdlib (fallback: GetSystemTimePreciseAsFileTime unavailable)"
        logger.warning(
            "arc.clock: GetSystemTimePreciseAsFileTime unavailable on Windows Python %s; "
            "falling back to coarse stdlib wall clock",
            sys.version.split()[0],
        )


def wall_time() -> float:
    """Return the current UTC wall-clock time as Unix epoch seconds."""
    return _wall_time_fn()


def utcnow() -> datetime:
    """Return the current timezone-aware UTC wall-clock datetime."""
    return _utcnow_fn()


def utcnow_iso() -> str:
    """Return the current UTC wall-clock time as an ISO-8601 string."""
    return _utcnow_fn().isoformat()
