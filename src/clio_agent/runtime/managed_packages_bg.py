"""Non-blocking background preparation of heavy optional managed packages.

LibreOffice with its first-start profile seed and the isolated Python and Node.js document
stack are not needed to start CLIO and chat. Keeping them out of the blocking install path
lets fresh Windows installs finish quickly while the same single-code-path worker prepares
them when an agent that needs them is loaded (:func:`prepare`, through
:mod:`clio_agent.runtime.managed_runtimes`, which prepares Chromium, Tectonic, ripgrep and
the GitHub CLI by themselves).

The worker runs as a detached child process running
``python -m clio_agent.runtime.document_install --background-worker``, so:
- It owns its own ``CLIO_ALLOWED_ROOTS`` without widening the running server's policy.
- It runs beside the server and never holds a request up. A server that stops ends the
  worker it started (:mod:`clio_agent.runtime.own_downloads`), and its next start begins
  the preparation again; one the installer started runs to its end.
- ``package_preparation.current()`` tracks its exact PID and live per-component progress
  for ``/v1/health``, document tools, and PDF renditions.
"""

from __future__ import annotations

import argparse
import concurrent.futures
import json
import os
import subprocess
import sys
import threading
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from clio_agent import paths
from clio_agent.runtime import own_downloads, package_preparation, trace
from clio_agent.runtime.document_install_receipt import reuse_install_receipt
from clio_agent.runtime.document_stack.process import cancellable_pool, is_terminating

# Release-plan capability line (scripts/release_install_plan.py) telling installers that
# this release supports deferring heavy optional packages to a background worker.
INSTALLER_PLAN_CAPABILITY = "defers-optional-packages"

DEFER_ENV = "CLIO_INSTALL_DEFER_OPTIONAL"
LOG_FILENAME = "managed-packages-prepare.log"


def default_workspace() -> Path:
    """Default workspace used by background managed-package preparation."""
    return paths.user_data_dir() / "workspace"


def is_installed(
    workspace: Path | None = None,
    *,
    cache_root: Path | None = None,
) -> bool:
    """Return True when the verified managed-package install receipt is already current."""
    target = workspace or default_workspace()
    try:
        return reuse_install_receipt(target, cache_root=cache_root) is not None
    except OSError:
        return False


def _detached_kwargs() -> dict[str, Any]:
    if sys.platform == "win32":
        flags = (
            getattr(subprocess, "DETACHED_PROCESS", 0)
            | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            | getattr(subprocess, "CREATE_NO_WINDOW", 0)
        )
        return {"creationflags": flags, "close_fds": True}
    return {"start_new_session": True, "close_fds": True}


def spawn_background_preparation(
    workspace: Path | None = None,
    *,
    cache_root: Path | None = None,
    python_executable: str | None = None,
    provider_support: str = "",
    force: bool = False,
) -> dict[str, Any]:
    """Ensure optional managed packages are preparing in a detached background worker.

    Idempotent: returns immediately if packages are already verified or another worker is
    actively preparing them. ``force`` (a person's Retry) skips the verified-receipt
    shortcut, so the worker runs again and records its own outcome over a stale failure.
    """
    target = (workspace or default_workspace()).resolve()
    active = package_preparation.current(cache_root)
    if active is not None and active.get("state") == "preparing":
        return {
            "status": "preparing",
            "reason": package_preparation.REASON_PREPARING,
            "pid": active.get("pid"),
            "already_running": True,
        }
    if own_downloads.is_stopping():
        return {"status": "skipped", "reason": own_downloads.REASON_SERVER_STOPPING}
    if not force and is_installed(target, cache_root=cache_root) and not provider_support.strip():
        return {"status": "ready", "reason": "managed_packages_present"}

    target.mkdir(parents=True, exist_ok=True)
    log_dir = paths.user_state_dir()
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = log_dir / LOG_FILENAME

    env = dict(os.environ)
    # The detached worker performs the actual optional preparation; never re-defer.
    env.pop(DEFER_ENV, None)
    env["PYTHONDONTWRITEBYTECODE"] = "1"

    executable = python_executable or sys.executable
    command = [
        executable,
        "-I",
        "-B",
        "-m",
        "clio_agent.runtime.document_install",
        "--workspace",
        str(target),
        "--skip-store-migrations",
        "--background-worker",
    ]
    if provider_support.strip():
        command.extend(["--provider-support", provider_support.strip()])
    with log_path.open("ab") as log_file:
        process = own_downloads.start(  # the pinned interpreter running a clio_agent module
            command,
            stdin=subprocess.DEVNULL,
            stdout=log_file,
            stderr=log_file,
            env=env,
            low_priority=True,
            **_detached_kwargs(),
        )
    trace.event(
        "PACKAGES",
        "spawned background managed-package preparation pid=%d log=%s",
        process.pid,
        log_path,
    )
    return {
        "status": "preparing",
        "reason": package_preparation.REASON_PREPARING,
        "pid": process.pid,
        "log": str(log_path),
    }


_RUN_LOCK = threading.Lock()
#: The preparation this server follows, while it runs.
_run: concurrent.futures.Future[dict[str, Any]] | None = None


def prepare(*, verify: bool = False) -> concurrent.futures.Future[dict[str, Any]]:
    """Make the document packages and Office ready, or join the preparation that runs.

    A detached worker does the work; the future ends when it has, also when another CLIO of
    this home started it. ``verify`` compares every installed file with the install receipt
    first; without it packages recorded as ready are taken as they are.

    The future ends with ``status`` ``ready`` or ``failed``, and its ``reason``.
    """
    global _run
    task: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
    if not verify and package_preparation.document_runtime_state().state == "ready":
        task.set_result({"status": "ready", "reason": "managed_packages_present"})
        return task
    with _RUN_LOCK:
        if _run is not None and not _run.done():
            return _run
        _run = task
    threading.Thread(
        target=_follow, args=(task,), name="clio-managed-packages", daemon=True
    ).start()
    return task


def _follow(task: concurrent.futures.Future[dict[str, Any]]) -> None:
    started = time.time()
    try:
        answer = spawn_background_preparation()
        if answer["status"] == "preparing":
            answer = _ended(int(answer.get("pid") or 0), started)
        if answer["status"] == "skipped":  # the server is stopping
            answer = {**answer, "status": "failed"}
    except Exception as exc:  # noqa: BLE001 - forwards: the typed failure to every waiter
        answer = {"status": "failed", "reason": "managed_packages_spawn_failed", "error": str(exc)}
    answer.setdefault("message", str(answer.get("issue") or answer.get("error") or ""))
    trace.event("PACKAGES", "prepare status=%s reason=%s", answer["status"], answer["reason"])
    task.set_result(answer)


def _ended(worker: int, started: float) -> dict[str, Any]:
    """The outcome of the preparation that process ``worker`` runs, once it has one.

    Between two attempts its record says ``failed`` while the worker still runs: only its
    end makes that final.
    """
    while True:
        running = own_downloads.is_running(worker)
        record = package_preparation.current() or {}
        state = record.get("state")
        if state == "ready" and (not running or float(record.get("finished_at") or 0) >= started):
            return {"status": "ready", "reason": "managed_packages_prepared"}
        if state != "preparing" and not running:
            if own_downloads.is_stopping():
                return {"status": "failed", "reason": own_downloads.REASON_SERVER_STOPPING}
            return package_preparation.broken_runtime_notice() or {
                "status": "failed",
                "reason": package_preparation.REASON_INTERRUPTED,
                "error": f"the preparation ended without a result; its log is {LOG_FILENAME}",
            }
        time.sleep(0.5)


def prepare_browser(reuse_installed: bool, emit: Callable[[str], None]) -> dict[str, Any]:
    """The browser's Node.js driver and Chromium, fetched during an install, reported typed."""
    if reuse_installed:
        return {"status": "skipped", "reason": "reuse_installed"}
    from clio_agent.gact.browser.install import prepare_at_install  # noqa: PLC0415

    emit("Downloading the browser for web pages (Chromium)...")
    started = time.monotonic()
    outcome = prepare_at_install()
    outcome["seconds"] = round(time.monotonic() - started, 1)
    if outcome["status"] == "ready":
        emit("The browser is ready.")
    elif outcome["status"] == "failed":
        emit(f"The browser download failed; its first use will retry: {outcome['error']}")
    return outcome


def should_defer_optional(args: argparse.Namespace) -> bool:
    """Return True when the CLI invocation should defer heavy optional packages."""
    return (
        (bool(args.defer_optional) or os.environ.get(DEFER_ENV, "").strip() == "1")
        and not bool(args.background_worker)
        and not bool(args.reuse_installed)
        and not bool(args.prepare_tool_servers)
    )


def retry_background_preparation(
    workspace: Path | None = None,
    *,
    cache_root: Path | None = None,
    python_executable: str | None = None,
) -> dict[str, Any]:
    """Retry a failed or interrupted background managed-package preparation."""
    active = package_preparation.current(cache_root)
    if active is not None and active.get("state") == "preparing":
        return {
            "status": "preparing",
            "reason": package_preparation.REASON_PREPARING,
            "pid": active.get("pid"),
            "already_running": True,
        }
    return spawn_background_preparation(
        workspace,
        cache_root=cache_root,
        python_executable=python_executable,
        force=True,
    )


def run_deferred_essentials(
    args: argparse.Namespace,
    emit: Callable[[str], None],
) -> None:
    """Run only setup work required before first launch; defer everything else to the app.

    Under ``--defer-optional``, setup only records any requested ``--provider-support``
    kinds (so the server claims them as ``support_restoring`` from its first catalog read
    and installs them after ``task_runtime_ready``) and runs store migrations (which
    fast-skip on a fresh home). Protected execution, default marketplace sync, Office,
    document tools, Chromium, and runtime prewarm run inside the installed app without
    blocking setup or first chat.
    """
    from clio_agent.providers import support_record  # noqa: PLC0415
    from clio_agent.runtime import document_install as di  # noqa: PLC0415

    migrations = di._run_store_migrations(args, emit)
    provider_support_arg = (getattr(args, "provider_support", "") or "").strip()
    recorded_providers: list[str] = []
    if provider_support_arg:
        for raw_kind in provider_support_arg.split(","):
            kind = raw_kind.strip()
            if not kind:
                continue
            try:
                support_record.record_support(kind)
                recorded_providers.append(kind)
            except (OSError, ValueError) as exc:
                trace.event(
                    "PACKAGES", "record_provider_support failed kind=%s error=%s", kind, exc
                )
    emit(
        "CLIO is ready to start; optional document tools, Office, browser and provider "
        "support will finish in the background once CLIO is open."
    )
    summary = {
        "status": "ready",
        "runtime_id": "deferred",
        "office": {"status": "deferred"},
        "optional_packages": {"status": "deferred", "reason": "starts_after_first_launch_ready"},
        "store_migrations": migrations,
        "browser": {"status": "deferred"},
        "marketplace": {"status": "deferred", "reason": "starts_at_server_boot"},
        "tool_servers": {"status": "skipped", "reason": "not_requested"},
        "server_python": {"status": "skipped", "reason": "not_requested"},
        "provider_support": (
            {
                "status": "deferred",
                "requested": provider_support_arg,
                "recorded": recorded_providers,
            }
            if provider_support_arg
            else {"status": "skipped", "reason": "none_requested"}
        ),
        "prewarm": {"status": "deferred", "reason": "skipped_for_fast_launch"},
        "protected_execution": {"status": "deferred", "reason": "starts_at_server_boot"},
        "mcp_cache": {"status": "deferred"},
        "marketplace_snapshots": {"status": "deferred"},
    }
    print(json.dumps(summary), flush=True)


_BACKGROUND_RETRY_DELAYS_S = (5.0, 15.0)


def run_background_worker(
    args: argparse.Namespace,
    emit: Callable[[str], None],
) -> None:
    """Run deferred optional packages: Office, the document stack and its ``gh``.

    Retries transient download/install failures with bounded backoff before settling to
    ``failed``, so brief network blips recover automatically without blocking first use.
    """
    from clio_agent.runtime import document_install as di  # noqa: PLC0415
    from clio_agent.runtime.document_runtime import DocumentRuntimeError  # noqa: PLC0415

    installation_timings: dict[str, float] = {}
    max_attempts = 1 + len(_BACKGROUND_RETRY_DELAYS_S)

    def _install_with_retry() -> dict[str, Any]:
        last_exc: Exception | None = None
        for attempt in range(1, max_attempts + 1):
            try:
                return di.install_document_runtime(
                    args.workspace,
                    progress=emit,
                    setup_protected_execution=False,
                    reuse_installed=True,
                    reuse_prepared=args.reuse_prepared,
                    timings=installation_timings,
                    tools=("gh",),  # the others are other plugins' (managed_runtimes.py)
                )
            except (DocumentRuntimeError, OSError) as exc:
                if is_terminating():
                    raise
                last_exc = exc
                if attempt >= max_attempts:
                    raise
                delay = _BACKGROUND_RETRY_DELAYS_S[attempt - 1]
                msg = (
                    f"Retrying Office and document tools setup "
                    f"(attempt {attempt + 1} of {max_attempts})..."
                )
                emit(msg)
                trace.event(
                    "PACKAGES",
                    "background managed-package attempt=%d failed error=%s; retrying in %.0fs",
                    attempt,
                    exc,
                    delay,
                )
                time.sleep(delay)
        assert last_exc is not None  # pragma: no cover
        raise last_exc

    with cancellable_pool(max_workers=3, thread_name_prefix="clio-bg-packages") as bg:
        providers = bg.submit(di._prepare_provider_support, args, emit)
        result = di._timed(installation_timings, "seconds", _install_with_retry)
        providers_result = providers.result()
    maintenance: dict[str, Any] = {
        "mcp_cache": di.prune_after_install(),
        "marketplace_snapshots": di.collect_snapshots_after_install(),
    }
    summary = {
        "status": result["status"],
        "runtime_id": result["runtime_id"],
        "office": result["native_tools"]["soffice"],
        "installation": installation_timings,
        "provider_support": providers_result,
        **maintenance,
    }
    print(json.dumps(summary), flush=True)
