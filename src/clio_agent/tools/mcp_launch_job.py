"""A server's launch job lets a process it starts on purpose outlive the launch (Windows).

The ``mcp`` SDK runs each stdio server in a Job Object of its own with
``KILL_ON_JOB_CLOSE``, and closing the launch closes that job, which kills every
process still in it. That is right for the server's ordinary children. A server can
also start a process that must outlive its launch: relay's desktop forward for a live
service, which a view of that service is connected through. CLIO retires a launch
whenever its fleet is superseded, idle or restarted, and the forward died with it,
taking the person's live view down. The server cannot leave the job itself: the SDK's
job lets no process break away, and a fenced server's AppContainer denies the WMI
service it could otherwise start one through.

So every launch job also gets ``JOB_OBJECT_LIMIT_BREAKAWAY_OK``. A child started as
before stays in the job and still ends with the launch. Only a child started with
``CREATE_BREAKAWAY_FROM_JOB`` leaves it. That is the same rule as the backend's own
job (:data:`clio_agent.runtime.process_tree.WINDOWS_JOB_LIMIT_FLAGS`), which already lets
the shared clio-core daemon leave. A process that breaks away stays in its fence
(the AppContainer is on its token), so fence ownership still finds its listener.
"""

from __future__ import annotations

import logging
import sys
from typing import Any

logger = logging.getLogger(__name__)

_INSTALLED = False


def allow_breakaway(job: Any) -> bool:
    """Add ``JOB_OBJECT_LIMIT_BREAKAWAY_OK`` to the SDK's launch ``job``; ``False`` if it can't."""

    try:
        import win32job  # noqa: PLC0415  # pyright: ignore[reportMissingModuleSource]
    except ImportError:
        return False
    try:
        info = win32job.QueryInformationJobObject(job, win32job.JobObjectExtendedLimitInformation)
        info["BasicLimitInformation"]["LimitFlags"] |= win32job.JOB_OBJECT_LIMIT_BREAKAWAY_OK
        win32job.SetInformationJobObject(job, win32job.JobObjectExtendedLimitInformation, info)
    except (win32job.error, OSError, LookupError, TypeError) as exc:  # the launch still works
        logger.warning(
            "mcp launch job breakaway not allowed reason=set_limits_failed error=%r", exc
        )
        return False
    return True


def install_launch_breakaway() -> None:
    """Make every stdio server's launch job allow an explicit breakaway. Idempotent.

    Wraps ``mcp.os.win32.utilities._create_job_object``, which ``create_windows_process``
    looks up at each spawn, so the limit is set before the server is assigned to the job.
    """

    global _INSTALLED
    if _INSTALLED or sys.platform != "win32":
        return
    try:
        from mcp.os.win32 import utilities  # noqa: PLC0415
    except ImportError:
        return
    create = utilities._create_job_object  # pyright: ignore[reportPrivateUsage]

    def _create_job_object() -> object | None:
        job = create()
        if job is not None:
            allow_breakaway(job)
        return job

    utilities._create_job_object = _create_job_object  # pyright: ignore[reportPrivateUsage]
    _INSTALLED = True


__all__ = ["allow_breakaway", "install_launch_breakaway"]
