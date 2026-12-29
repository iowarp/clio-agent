"""Non-blocking background preparation of heavy optional managed packages.

Heavy optional tools (LibreOffice and its first-start profile seed, the isolated Python
and Node.js document stack, ``gh``, ``rg``, ``tectonic``, and Chromium) are not needed to
start CLIO and chat. Keeping them out of the blocking install path lets fresh Windows
installs finish quickly while the same single-code-path worker prepares them in parallel
right after install or on the first launch of a person's server. A server a script started
begins it when a document tool is first used (:func:`prepare_for_use`), and leaves Chromium
to the first browser use.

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

from clio_agent import launch_settings, paths
from clio_agent.runtime import own_downloads, package_preparation, trace
from clio_agent.runtime.document_install_receipt import reuse_install_receipt
from clio_agent.runtime.document_stack.process import cancellable_pool, is_terminating

# Release-plan capability line (scripts/release_install_plan.py) telling installers that
# this release supports deferring heavy optional packages to a background worker.
INSTALLER_PLAN_CAPABILITY = "defers-optional-packages"

SKIP_ENV = "CLIO_SKIP_BACKGROUND_PACKAGE_PREP"
DEFER_ENV = "CLIO_INSTALL_DEFER_OPTIONAL"
#: Seconds a document tool waits for the packages before it answers that they are being
#: prepared; the preparation carries on.
USE_WAIT_S = 15.0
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


def _browser_at_start() -> bool:
    """Whether this server prepares Chromium before an agent opens a page."""
    from clio_agent.gact.browser import settings  # noqa: PLC0415

    return settings.prepare_at_start() and not launch_settings.started_by_script()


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
    The worker leaves Chromium out when this server does not prepare it at start.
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
        *([] if _browser_at_start() else ["--without-browser"]),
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


def prepare_at_start(
    workspace: Path | None = None,
) -> concurrent.futures.Future[dict[str, Any]]:
    """Kick off detached managed-package preparation at server boot if not already ready.

    Never blocks server startup or shutdown: the lightweight receipt check and detached
    spawn run on a daemon thread and resolve to a typed status dict. A server a script
    started begins nothing here (:func:`prepare_for_use`).
    """
    outcome: concurrent.futures.Future[dict[str, Any]] = concurrent.futures.Future()
    started = time.monotonic()

    def finish(payload: dict[str, Any]) -> None:
        result = {**payload, "seconds": round(time.monotonic() - started, 1)}
        trace.event(
            "PACKAGES",
            "prepare at start status=%s reason=%s seconds=%s",
            result.get("status"),
            result.get("reason"),
            result.get("seconds"),
        )
        if not outcome.cancelled():
            outcome.set_result(result)

    if launch_settings.started_by_script():
        finish({"status": "skipped", "reason": launch_settings.REASON_PREPARED_ON_FIRST_USE})
        return outcome
    if os.environ.get(SKIP_ENV, "").strip() == "1":
        finish({"status": "skipped", "reason": "managed_packages_prepare_at_start_off"})
        return outcome

    def run() -> None:
        try:
            finish(spawn_background_preparation(workspace))
        except OSError as exc:
            finish(
                {
                    "status": "failed",
                    "reason": "managed_packages_spawn_failed",
                    "error": str(exc),
                }
            )

    threading.Thread(
        target=run,
        name="clio-managed-packages-boot",
        daemon=True,
    ).start()
    return outcome


def prepare_for_use(
    *,
    wait_s: float | None = None,
    report: Callable[[str], object] = lambda _message: None,
    cancelled: Callable[[], bool] = lambda: False,
) -> dict[str, Any] | None:
    """Make the document packages ready for a tool that needs them now.

    Starts the background preparation when none finished for this release, and waits up to
    ``wait_s`` seconds (:data:`USE_WAIT_S`) for one that runs. ``report`` is told what the wait is for as the
    preparation proceeds.

    Returns:
        ``None`` when nothing is being prepared any more: the caller goes on. Otherwise the
        typed ``managed_packages_preparing`` answer; the preparation carries on without
        the caller, and a later call finds it done.
    """
    state = package_preparation.document_runtime_state()
    interrupted = (state.record or {}).get("state") == "interrupted"
    started: dict[str, Any] | None = None
    if state.state in {"missing", "needs_repair"} or interrupted:
        try:
            started = spawn_background_preparation()
        except OSError as exc:  # the caller's own preparation runs, and says what is wrong
            trace.event("PACKAGES", "first use could not start the worker error=%s", exc)
            return None
        if started.get("status") != "preparing":
            return None
    worker = int((started or {}).get("pid") or 0)
    deadline = time.monotonic() + (USE_WAIT_S if wait_s is None else wait_s)
    said = ""
    while True:
        busy = package_preparation.preparing_result()
        if busy is None and worker and own_downloads.is_running(worker):
            busy = package_preparation.starting_result()  # its record is not written yet
        if busy is None or cancelled():
            return busy
        if (message := str(busy.get("phase") or busy["message"])) != said:
            said = message
            report(f"{message} (first use only; {package_preparation.EXPECTED_WAIT})")
        if time.monotonic() >= deadline:
            return busy
        time.sleep(0.5)


def prepare_browser(
    reuse_installed: bool, emit: Callable[[str], None], *, wanted: bool = True
) -> dict[str, Any]:
    """The browser's Node.js driver and Chromium, fetched during an install, reported typed.

    ``wanted`` is false for a worker whose server leaves them to the first browser use.
    """
    if not wanted:
        return {"status": "skipped", "reason": "browser_prepared_on_first_use"}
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
    """Run deferred optional packages (Office, document stack, CLI tools, Chromium).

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
        browser = bg.submit(
            prepare_browser, args.reuse_installed, emit, wanted=not args.without_browser
        )
        providers = bg.submit(di._prepare_provider_support, args, emit)
        result = di._timed(installation_timings, "seconds", _install_with_retry)
        browser_result = browser.result()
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
        "browser": browser_result,
        "provider_support": providers_result,
        **maintenance,
    }
    print(json.dumps(summary), flush=True)
