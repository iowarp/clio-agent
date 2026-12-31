"""Whether the managed packages (the document tools) are being prepared right now.

A desktop installed from a .deb/.rpm/.dmg has no per-user install step, so its first
launch installs the managed packages (~36 s) while the agent is already starting (B4:
the agent never waits for it). The installer step
(:mod:`clio_agent.runtime.document_install`) records its progress here, and the agent
reads it: a turn that needs documents while they are still being prepared
gets a typed ``managed_packages_preparing`` answer instead of a failure or a second,
racing install, and ``/v1/health`` shows the ``managed_packages`` row.

The record is one small JSON file beside the install receipts. A ``preparing`` record
whose process is gone (a killed installer) reads as ``interrupted``, never as forever
preparing.
"""

from __future__ import annotations

import json
import os
import threading
import time
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

from clio_agent import paths
from clio_agent.runtime import trace

STATE_FILE = "preparation.json"
REASON_PREPARING = "managed_packages_preparing"
REASON_FAILED = "managed_packages_install_failed"
REASON_INTERRUPTED = "managed_packages_preparation_interrupted"
REASON_NOT_PREPARED = "managed_packages_not_prepared"
REASON_PYTHON_MISSING = "managed_packages_python_missing"
REASON_NPM_DEPENDS_ON_PYTHON = "managed_packages_npm_depends_on_python"
REASON_NPM_MISSING = "managed_packages_npm_missing"
#: What a first use is told about the wait: the document tools are downloads.
STARTING_PHASE = "Getting document tools ready..."
EXPECTED_WAIT = "usually one to a few minutes, depending on the connection"

_DONE_STATES = frozenset({"ready", "skipped"})
_ACTIVE_PREPARATIONS_LOCK = threading.Lock()
_ACTIVE_PREPARATIONS: dict[Path, int] = {}
_ACTIVE_RUNTIME_OPS_LOCK = threading.Lock()
_ACTIVE_RUNTIME_OPS: int = 0


def begin_runtime_operation() -> None:
    """Record an active in-process runtime-packages operation rebuilding the document runtime."""
    global _ACTIVE_RUNTIME_OPS
    with _ACTIVE_RUNTIME_OPS_LOCK:
        _ACTIVE_RUNTIME_OPS += 1


def end_runtime_operation() -> None:
    """Release an in-process runtime-packages operation marker."""
    global _ACTIVE_RUNTIME_OPS
    with _ACTIVE_RUNTIME_OPS_LOCK:
        _ACTIVE_RUNTIME_OPS = max(0, _ACTIVE_RUNTIME_OPS - 1)


def _is_runtime_operation_active() -> bool:
    with _ACTIVE_RUNTIME_OPS_LOCK:
        return _ACTIVE_RUNTIME_OPS > 0


def _is_actively_preparing_in_process(path: Path) -> bool:
    key = path.resolve()
    with _ACTIVE_PREPARATIONS_LOCK:
        return _ACTIVE_PREPARATIONS.get(key, 0) > 0


def document_runtime_cache_root(cache_root: Path | None = None) -> Path:
    """Short cache root for the managed document runtime (keeps Windows paths well under 260)."""
    return cache_root or paths.user_cache_dir() / "dr"


def state_path(cache_root: Path | None = None) -> Path:
    """The preparation record beside the document-runtime install receipts."""
    return document_runtime_cache_root(cache_root) / STATE_FILE


def _write(path: Path, payload: dict[str, Any]) -> None:
    """Replace the record in a folder that is there: only the start of one makes it."""
    temporary = path.with_suffix(f".{os.getpid()}.{threading.get_ident()}.tmp")
    temporary.write_text(json.dumps(payload), encoding="utf-8")
    temporary.replace(path)


def _settle(path: Path, payload: dict[str, Any]) -> None:
    """Write how a preparation ended, unless its folder was removed meanwhile with CLIO's home."""
    try:
        _write(path, payload)
    except FileNotFoundError:
        if path.parent.is_dir():
            raise
        trace.event("PACKAGES", "outcome not recorded path=%s reason=home_removed", path)


def _process_started(pid: int) -> float | None:
    import psutil  # noqa: PLC0415 - only needed to judge a recorded installer

    try:
        return float(psutil.Process(pid).create_time())
    except (psutil.Error, ValueError):
        return None


class PreparationProgress:
    """Thread-safe progress writer for a running managed-package preparation."""

    def __init__(
        self,
        path: Path,
        *,
        pid: int,
        process_started: float | None,
        started_at: float,
        components: Mapping[str, str] | None = None,
    ) -> None:
        self._path = path
        self._pid = pid
        self._process_started = process_started
        self._started_at = started_at
        self._lock = threading.Lock()
        self._components: dict[str, dict[str, Any]] = {}
        if components:
            for key, label in components.items():
                self._components[key] = {
                    "status": "pending",
                    "label": label,
                    "detail": "Waiting...",
                    "updated_at": started_at,
                }
        self._phase = "Getting document tools ready..."

    def _build_payload(self, *, now: float) -> dict[str, Any]:
        payload: dict[str, Any] = {
            "state": "preparing",
            "reason": REASON_PREPARING,
            "pid": self._pid,
            "process_started": self._process_started,
            "started_at": self._started_at,
            "updated_at": now,
            "phase": self._phase,
        }
        if self._components:
            total = len(self._components)
            completed = sum(
                1 for item in self._components.values() if item.get("status") in _DONE_STATES
            )
            payload["components"] = {k: dict(v) for k, v in self._components.items()}
            payload["completed_count"] = completed
            payload["total_count"] = total
        return payload

    def _derive_phase(self) -> str:
        active = [item for item in self._components.values() if item.get("status") == "preparing"]
        if active:
            first = active[0]
            detail = str(first.get("detail") or "").strip()
            label = str(first.get("label") or "").strip()
            if detail and detail.lower() not in {"preparing...", "starting...", "setting up..."}:
                return detail
            return f"Setting up {label}..." if label else "Getting document tools ready..."
        pending = [item for item in self._components.values() if item.get("status") == "pending"]
        if pending:
            label = str(pending[0].get("label") or "").strip()
            return f"Setting up {label}..." if label else "Getting document tools ready..."
        return "Finishing document tools..."

    def flush(self) -> None:
        """Write the current progress snapshot atomically."""
        with self._lock:
            _write(self._path, self._build_payload(now=time.time()))

    def update(
        self,
        component: str,
        status: str,
        *,
        detail: str | None = None,
        label: str | None = None,
    ) -> None:
        """Update one component's status and persist the refreshed snapshot."""
        now = time.time()
        with self._lock:
            entry: dict[str, Any] | None = self._components.get(component)
            if entry is None:
                entry = {"label": label or component}
                self._components[component] = entry
            elif label:
                entry["label"] = label
            entry["status"] = status
            if detail is not None:
                entry["detail"] = detail
            elif status == "ready":
                entry["detail"] = "Ready"
            entry["updated_at"] = now
            self._phase = self._derive_phase()
            try:
                _write(self._path, self._build_payload(now=now))
            except OSError:
                pass


def _typed(error: BaseException) -> dict[str, Any]:
    """The reason and message an error carries, for a process that reads the record."""
    reason = getattr(error, "reason", None)
    if not isinstance(reason, str) or not reason:
        return {}
    message = str(getattr(error, "message", "") or error)
    return {"failure": {"reason": reason, "message": message[-2000:]}}


@contextmanager
def preparing(
    cache_root: Path | None = None,
    *,
    components: Mapping[str, str] | None = None,
) -> Iterator[PreparationProgress]:
    """Record a full package preparation from start to its outcome."""
    path = state_path(cache_root)
    key = path.resolve()
    started = time.time()
    tracker = PreparationProgress(
        path,
        pid=os.getpid(),
        process_started=_process_started(os.getpid()),
        started_at=started,
        components=components,
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    with _ACTIVE_PREPARATIONS_LOCK:
        _ACTIVE_PREPARATIONS[key] = _ACTIVE_PREPARATIONS.get(key, 0) + 1
    tracker.flush()
    try:
        try:
            yield tracker
        except BaseException as error:
            if isinstance(error, (SystemExit, KeyboardInterrupt)):
                try:
                    _settle(
                        path,
                        {
                            "state": "interrupted",
                            "reason": REASON_INTERRUPTED,
                            "started_at": started,
                            "finished_at": time.time(),
                        },
                    )
                except OSError:
                    pass
                raise
            _settle(
                path,
                {
                    "state": "failed",
                    "reason": REASON_FAILED,
                    "error": f"{type(error).__name__}: {error}"[-2000:],
                    **_typed(error),
                    "started_at": started,
                    "finished_at": time.time(),
                },
            )
            raise
        _settle(path, {"state": "ready", "started_at": started, "finished_at": time.time()})
    finally:
        with _ACTIVE_PREPARATIONS_LOCK:
            remaining = _ACTIVE_PREPARATIONS.get(key, 1) - 1
            if remaining <= 0:
                _ACTIVE_PREPARATIONS.pop(key, None)
            else:
                _ACTIVE_PREPARATIONS[key] = remaining


@contextmanager
def ensure_recorded(
    cache_root: Path | None = None,
    *,
    force: bool = False,
) -> Iterator[None]:
    """Shared preparation-record guard used by every document-runtime prep path.

    - If an outer :func:`preparing` scope is already active in this process (for example
      ``document_install.prepare_managed_packages``), yields without overwriting its
      multi-component progress or writing ``ready`` prematurely.
    - Otherwise, when ``force`` is True or no ``ready`` record exists yet, runs inside
      :func:`preparing` so ``cache/dr/preparation.json`` transitions ``preparing`` -> ``ready``
      (or ``failed`` on error).
    - When a ``ready`` record already exists and ``force`` is False, yields without
      flashing ``preparing``.
    """
    path = state_path(cache_root)
    if _is_actively_preparing_in_process(path):
        yield
        return
    record = current(cache_root)
    if force or record is None or record.get("state") != "ready":
        with preparing(cache_root):
            yield
        return
    yield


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


def starting_result() -> dict[str, Any]:
    """The typed "still preparing" answer of a preparation that has not recorded itself yet."""
    return {
        "status": "preparing",
        "reason": REASON_PREPARING,
        "elapsed_seconds": 0.0,
        "phase": STARTING_PHASE,
        "message": (
            "Document tools are getting ready in the background "
            f"(first use only; {EXPECTED_WAIT}). Try again in a moment, "
            "or continue with work that does not need them."
        ),
    }


def preparing_result(cache_root: Path | None = None) -> dict[str, Any] | None:
    """A typed "still preparing" tool answer while an install is running, else ``None``."""
    record = current(cache_root)
    if record is None or record.get("state") != "preparing":
        return None
    elapsed = max(0.0, time.time() - float(record.get("started_at") or time.time()))
    phase = str(record.get("phase") or "").strip()
    total = record.get("total_count")
    completed = record.get("completed_count")
    progress_bits: list[str] = []
    if isinstance(completed, int) and isinstance(total, int) and total > 0:
        progress_bits.append(f"{completed} of {total} ready")
    if phase:
        progress_bits.append(phase)
    started_bit = (
        f"started {elapsed:.0f} s ago"
        if "first time only" in phase.lower()
        else f"started {elapsed:.0f} s ago; first time only"
    )
    progress_bits.append(started_bit)
    result: dict[str, Any] = {
        "status": "preparing",
        "reason": REASON_PREPARING,
        "elapsed_seconds": round(elapsed, 1),
        "message": (
            "Document tools are still getting ready in the background "
            f"({'; '.join(progress_bits)}; {EXPECTED_WAIT}). Try again in a moment, "
            "or continue with work that does not need them."
        ),
    }
    if phase:
        result["phase"] = phase
    if isinstance(completed, int) and isinstance(total, int):
        result["completed_count"] = completed
        result["total_count"] = total
    if isinstance(record.get("components"), dict):
        result["components"] = record["components"]
    return result


#: The next step after a failed preparation, shown beside a Retry button: the document
#: viewer's (which provisions the renderer again on use) and the ``managed_packages``
#: health row's (which posts :data:`PREPARE_ENDPOINT`).
REPAIR_ACTION = (
    "Select Retry to try again. If it keeps failing, restart CLIO. "
    "Other CLIO features keep working without it."
)
#: Each person-facing next step has a stable message key (the health ``health.next.*``
#: scheme) beside its English, so a client translates by key, never by matching text.
REPAIR_ACTION_KEY = "health.next.documents_select_retry"
#: HTTP endpoint that starts the background preparation again after it failed or was
#: interrupted; the failed ``managed_packages`` health row names it for its Retry action.
PREPARE_ENDPOINT = "/v1/runtime/managed-packages/prepare"
#: The next step when document tools were previously prepared but the managed Python env is gone.
HEALTH_PYTHON_MISSING_REPAIR_ACTION = (
    "Repair document tools from Runtime packages, or restart CLIO."
)
HEALTH_PYTHON_MISSING_REPAIR_ACTION_KEY = "health.next.documents_repair"
#: HTTP endpoint for repairing the managed Python document runtime.
HEALTH_PYTHON_MISSING_REPAIR_ENDPOINT = "/v1/runtime/packages/python/repair"
#: The one next step while the first-launch install is still running.
PREPARING_ACTION = "Wait for the installation to finish, then try again; other work is unaffected."
PREPARING_ACTION_KEY = "health.next.documents_wait"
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


DocumentRuntimeStateValue = Literal["ready", "preparing", "failed", "missing", "needs_repair"]


@dataclass(frozen=True)
class DocumentRuntimeState:
    """Single source of truth for managed document runtime state.

    Shared by ``/v1/health`` (:func:`probe_managed_packages`) and ``/v1/runtime/packages``
    (:mod:`clio_agent.runtime.runtime_packages.inspect`) so both endpoints always agree.
    """

    state: DocumentRuntimeStateValue
    reason: str | None
    python_present: bool
    record: dict[str, Any] | None
    error: str | None = None


def document_runtime_state(cache_root: Path | None = None) -> DocumentRuntimeState:
    """Classify the managed document runtime from its preparation record and live Python env."""
    from clio_agent.runtime.runtime_packages.layout import (  # noqa: PLC0415
        document_python_env,
        document_python_executable,
    )

    record = current(cache_root)
    python_present = document_python_executable(document_python_env()).is_file()

    if (record is not None and record.get("state") == "preparing") or (
        cache_root is None and _is_runtime_operation_active()
    ):
        return DocumentRuntimeState(
            state="preparing",
            reason=REASON_PREPARING,
            python_present=python_present,
            record=record,
        )
    if record is not None and record.get("state") != "ready":
        return DocumentRuntimeState(
            state="failed",
            reason=str(record.get("reason") or REASON_FAILED),
            python_present=python_present,
            record=record,
            error=_error_summary(record) or None,
        )
    if python_present:
        return DocumentRuntimeState(
            state="ready",
            reason=None,
            python_present=True,
            record=record,
        )
    if record is not None and record.get("state") == "ready":
        return DocumentRuntimeState(
            state="needs_repair",
            reason=REASON_PYTHON_MISSING,
            python_present=False,
            record=record,
        )
    return DocumentRuntimeState(
        state="missing",
        reason=REASON_NOT_PREPARED,
        python_present=False,
        record=record,
    )


def probe_managed_packages() -> Any:
    """The ``managed_packages`` doctor row (not required: the agent runs without it)."""
    from clio_agent.runtime.status import IntegrationState, IntegrationStatus  # noqa: PLC0415

    runtime_state = document_runtime_state()
    record = runtime_state.record
    details = dict(record or {})
    details["python_env_present"] = runtime_state.python_present
    from clio_agent.runtime.bundled_archives import bundled_archives_status  # noqa: PLC0415

    archives = bundled_archives_status()
    if archives.get("total_count", 0) > 0:
        details["bundled_archives"] = archives
    endpoint: str | None = None

    if runtime_state.state == "preparing":
        state = IntegrationState.DEGRADED
        phase = str((record or {}).get("phase") or "").strip()
        completed = (record or {}).get("completed_count")
        total = (record or {}).get("total_count")
        if isinstance(completed, int) and isinstance(total, int) and total > 0:
            prefix = f"Getting document tools ready ({completed} of {total} ready)"
            summary = f"{prefix}: {phase}" if phase else f"{prefix}."
        elif phase:
            summary = f"Getting document tools ready: {phase}"
        else:
            summary = "Document tools are getting ready in the background."
        next_action = PREPARING_ACTION
    elif runtime_state.state == "failed":
        notice = broken_runtime_notice()
        state = IntegrationState.DEGRADED
        issue = notice["issue"] if notice is not None else "Document runtime setup did not finish."
        # The summary is the row's folded technical text; the command lives only there.
        summary = repair_technical(issue)
        next_action = REPAIR_ACTION
        details["repair_command"] = REPAIR_COMMAND
        endpoint = PREPARE_ENDPOINT
    elif runtime_state.state == "ready":
        state, summary, next_action = (
            IntegrationState.READY,
            "Document tools are installed.",
            "None.",
        )
    elif runtime_state.state == "needs_repair":
        state = IntegrationState.DEGRADED
        summary = "Document tools need repair: the managed Python environment is missing."
        next_action = HEALTH_PYTHON_MISSING_REPAIR_ACTION
        details["reason"] = REASON_PYTHON_MISSING
        details["repair_command"] = REPAIR_COMMAND
        endpoint = HEALTH_PYTHON_MISSING_REPAIR_ENDPOINT
    else:
        state = IntegrationState.SKIPPED
        summary = "Document tools have not been prepared yet."
        next_action = "No action required."
        details["reason"] = REASON_NOT_PREPARED
    return IntegrationStatus(
        name="managed_packages",
        state=state,
        summary=summary,
        config_source="runtime:document_install",
        next_action=next_action,
        endpoint=endpoint,
        details=details,
        required=False,
    )
