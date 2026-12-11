"""Whether the managed packages (document tools, Office) are being prepared right now.

A desktop installed from a .deb/.rpm/.dmg has no per-user install step, so its first
launch installs the managed packages (~36 s) while the agent is already starting (B4:
the agent never waits for it). The installer step
(:mod:`clio_agent.runtime.document_install`) records its progress here, and the agent
reads it: a turn that needs documents or Office while they are still being prepared
gets a typed ``managed_packages_preparing`` answer instead of a failure or a second,
racing install, and ``/v1/health`` shows the ``managed_packages`` row.

The record is one small JSON file beside the install receipts. A ``preparing`` record
whose process is gone (a killed installer) reads as ``interrupted``, never as forever
preparing.
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from clio_agent import paths

STATE_FILE = "preparation.json"
REASON_PREPARING = "managed_packages_preparing"
REASON_FAILED = "managed_packages_install_failed"
REASON_INTERRUPTED = "managed_packages_preparation_interrupted"


def document_runtime_cache_root(cache_root: Path | None = None) -> Path:
    """Short cache root for the managed document runtime (keeps Windows paths well under 260)."""
    return cache_root or paths.user_cache_dir() / "dr"


def state_path(cache_root: Path | None = None) -> Path:
    """The preparation record beside the document-runtime install receipts."""
    return document_runtime_cache_root(cache_root) / STATE_FILE


def _write(path: Path, payload: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(f".{os.getpid()}.tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(path)


def _process_started(pid: int) -> float | None:
    import psutil  # noqa: PLC0415 - only needed to judge a recorded installer

    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.Error, ValueError):
        return None


@contextmanager
def preparing(cache_root: Path | None = None) -> Iterator[None]:
    """Record a full package preparation from start to its outcome."""
    path = state_path(cache_root)
    started = time.time()
    _write(
        path,
        {
            "state": "preparing",
            "reason": REASON_PREPARING,
            "pid": os.getpid(),
            "process_started": _process_started(os.getpid()),
            "started_at": started,
        },
    )
    try:
        yield
    except BaseException as error:
        _write(
            path,
            {
                "state": "failed",
                "reason": REASON_FAILED,
                "error": f"{type(error).__name__}: {error}"[-2000:],
                "started_at": started,
                "finished_at": time.time(),
            },
        )
        raise
    _write(path, {"state": "ready", "started_at": started, "finished_at": time.time()})


def current(cache_root: Path | None = None) -> dict[str, Any] | None:
    """The last recorded preparation, or ``None`` when none was recorded."""
    try:
        record = json.loads(state_path(cache_root).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return {"state": "unreadable", "reason": "managed_packages_state_unreadable"}
    if not isinstance(record, dict):
        return {"state": "unreadable", "reason": "managed_packages_state_unreadable"}
    if record.get("state") == "preparing":
        started = _process_started(int(record.get("pid") or 0))
        recorded = record.get("process_started")
        if started is None or (recorded is not None and abs(started - float(recorded)) > 1.0):
            return {**record, "state": "interrupted", "reason": REASON_INTERRUPTED}
    return record


def preparing_result(cache_root: Path | None = None) -> dict[str, Any] | None:
    """A typed "still preparing" tool answer while an install is running, else ``None``."""
    record = current(cache_root)
    if record is None or record.get("state") != "preparing":
        return None
    elapsed = max(0.0, time.time() - float(record.get("started_at") or time.time()))
    return {
        "status": "preparing",
        "reason": REASON_PREPARING,
        "elapsed_seconds": round(elapsed, 1),
        "message": (
            "Document tools and Office are still being installed for this computer "
            f"(started {elapsed:.0f} s ago; first launch only). Try again in a minute, "
            "or continue with work that does not need them."
        ),
    }


#: The next step in a preview failure answer, shown in the document viewer beside its
#: Retry button: Retry provisions the renderer again on use.
REPAIR_ACTION = (
    "Select Retry to try again. If it keeps failing, restart CLIO. "
    "Other CLIO features keep working without it."
)
#: The next step on the ``managed_packages`` health row, which has no Retry button:
#: the retry happens in the document viewer.
HEALTH_REPAIR_ACTION = (
    "Open the document again and select Retry. If it keeps failing, restart CLIO. "
    "Other CLIO features keep working without it."
)
#: The one next step while the first-launch install is still running.
PREPARING_ACTION = "Wait for the installation to finish, then try again; other work is unaffected."
#: The terminal repair: technical details only, never the primary instruction.
REPAIR_COMMAND = "python -m clio_agent.runtime.document_install"
REPAIR_TECHNICAL = f"To repair from a terminal, re-run the installer or run '{REPAIR_COMMAND}'."
#: The repair in agent tool answers: the agent can run the command, so it stays whole.
AGENT_REPAIR_ACTION = (
    f"Restart CLIO, re-run the installer, or run '{REPAIR_COMMAND}' "
    "to repair the document runtime. Other CLIO features continue to work without it."
)


def repair_technical(error: str) -> str:
    """The folded-away technical text for a broken document runtime: cause, then command."""
    cause = " ".join(str(error).split())
    if cause and cause[-1] not in ".!?…":
        cause += "."
    return f"{cause} {REPAIR_TECHNICAL}" if cause else REPAIR_TECHNICAL


def _error_summary(record: dict[str, Any], *, limit: int = 240) -> str:
    raw = str(record.get("error") or "").strip()
    if not raw:
        return ""
    first_line = " ".join(raw.splitlines()[0].split())
    if len(first_line) <= limit:
        return first_line
    return first_line[: limit - 1].rstrip() + "…"


def broken_runtime_notice(cache_root: Path | None = None) -> dict[str, Any] | None:
    """Plain-words notice when the last document-runtime setup failed or was interrupted."""
    record = current(cache_root)
    if record is None or record.get("state") in {"ready", "preparing"}:
        return None
    state = str(record.get("state") or "failed")
    error = _error_summary(record)
    if state == "failed":
        summary = (
            f"Document runtime setup failed: {error}"
            if error
            else "Document runtime setup failed before finishing."
        )
    elif state == "interrupted":
        summary = "Document runtime setup was interrupted before finishing."
    else:
        summary = "Document runtime status could not be read."
    return {
        "status": "failed",
        "state": state,
        "reason": str(record.get("reason") or REASON_FAILED),
        "error": str(record.get("error") or ""),
        "issue": summary,
        "repair": AGENT_REPAIR_ACTION,
        "repair_command": REPAIR_COMMAND,
    }


def record_javascript_failure(inventory: dict[str, Any], error: str) -> None:
    """Annotate a partial document-runtime inventory with a plain-words JS failure notice."""
    inventory["javascript"] = {"status": "failed", "error": error}
    inventory["status"] = "partial"
    inventory["issue"] = (
        f"Document runtime Node.js/npm setup is broken ({error}). "
        "Python document tools are still available, but JavaScript-based document "
        "tools (Word/PowerPoint/image helpers) cannot run until repaired."
    )
    inventory["repair"] = AGENT_REPAIR_ACTION
    inventory["repair_command"] = REPAIR_COMMAND


def probe_managed_packages() -> Any:
    """The ``managed_packages`` doctor row (not required: the agent runs without it)."""
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415

    record = current()
    state, summary = IntegrationState.SKIPPED, "No package preparation recorded on this computer."
    next_action = "Document tools and Office are prepared on first use or at install."
    details = dict(record or {})
    if record is not None and record.get("state") == "ready":
        state, summary, next_action = (
            IntegrationState.READY,
            "Document tools and Office were installed.",
            "None.",
        )
    elif record is not None and record.get("state") == "preparing":
        state, summary = IntegrationState.DEGRADED, "Document tools and Office are being installed."
        next_action = PREPARING_ACTION
    elif record is not None:
        notice = broken_runtime_notice()
        state = IntegrationState.DEGRADED
        issue = notice["issue"] if notice is not None else "Document runtime setup did not finish."
        # The summary is the row's folded technical text; the command lives only there.
        summary = repair_technical(issue)
        next_action = HEALTH_REPAIR_ACTION
        details["repair_command"] = REPAIR_COMMAND
    return IntegrationStatus(
        name="managed_packages",
        state=state,
        summary=summary,
        config_source="runtime:document_install",
        next_action=next_action,
        details=details,
        required=False,
    )
