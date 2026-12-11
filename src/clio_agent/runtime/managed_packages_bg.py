"""Non-blocking background preparation of heavy optional managed packages.

Heavy optional tools (LibreOffice and its first-start profile seed, the isolated Python
and Node.js document stack, ``gh``, ``rg``, ``tectonic``, and Chromium) are not needed to
start CLIO and chat. Keeping them out of the blocking install path lets fresh Windows
installs finish quickly while the same single-code-path worker prepares them in parallel
right after install or on first server launch.

The worker runs as a detached child process running
``python -m clio_agent.runtime.document_install --background-worker``, so:
- It owns its own ``CLIO_ALLOWED_ROOTS`` without widening the running server's policy.
- It survives server restarts instead of leaving an interrupted cache.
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
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from clio_agent import paths
from clio_agent.runtime import package_preparation, trace
from clio_agent.runtime.document_install_receipt import reuse_install_receipt

# Release-plan capability line (scripts/release_install_plan.py) telling installers that
# this release supports deferring heavy optional packages to a background worker.
INSTALLER_PLAN_CAPABILITY = "defers-optional-packages"

SKIP_ENV = "CLIO_SKIP_BACKGROUND_PACKAGE_PREP"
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
) -> dict[str, Any]:
    """Ensure optional managed packages are preparing in a detached background worker.

    Idempotent: returns immediately if packages are already verified or another worker is
    actively preparing them.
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
    if is_installed(target, cache_root=cache_root) and not provider_support.strip():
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
        process = subprocess.Popen(  # noqa: S603 - pinned interpreter invoking clio_agent module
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
    spawn run on a daemon thread and resolve to a typed status dict.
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


def run_deferred_essentials(
    args: argparse.Namespace,
    emit: Callable[[str], None],
) -> None:
    """Run startup essentials synchronously (including parallel runtime prewarm).

    Heavy optional packages (Office, document stack, Chromium, deferred provider SDKs)
    are NOT spawned during install so they never compete with first-launch boot; the
    server starts them right after ``task_runtime_ready`` via ``server_boot.start_after_ready``.
    """
    from clio_agent.runtime import document_install as di  # noqa: PLC0415

    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="clio-essentials") as essentials:
        protection_job = essentials.submit(
            di.prepare_protected_execution,
            progress=emit,
            setup_protected_execution=args.setup_protected_execution,
        )
        marketplace = essentials.submit(di._prepare_default_marketplace, args, emit)
        prewarm = essentials.submit(di._prewarm_runtime_files, args)
        migrations = di._run_store_migrations(args, emit)
        protection_result = protection_job.result()
        marketplace_result = marketplace.result()
        prewarm_result = prewarm.result()
    maintenance: dict[str, Any] = {
        "mcp_cache": {"status": "deferred"},
        "marketplace_snapshots": {"status": "deferred"},
    }
    provider_support_arg = (getattr(args, "provider_support", "") or "").strip()
    if provider_support_arg:
        pending_file = paths.user_cache_dir() / "pending_provider_support.txt"
        try:
            pending_file.parent.mkdir(parents=True, exist_ok=True)
            pending_file.write_text(provider_support_arg, encoding="utf-8")
        except OSError:
            pass
    emit(
        "CLIO is ready to start; optional document tools, Office and browser support "
        "will finish in the background once CLIO is open."
    )
    summary = {
        "status": "ready",
        "runtime_id": "deferred",
        "office": {"status": "deferred"},
        "optional_packages": {"status": "deferred", "reason": "starts_after_first_launch_ready"},
        "store_migrations": migrations,
        "browser": {"status": "deferred"},
        "marketplace": marketplace_result,
        "tool_servers": {"status": "skipped", "reason": "not_requested"},
        "server_python": {"status": "skipped", "reason": "not_requested"},
        "provider_support": (
            {"status": "deferred", "requested": provider_support_arg}
            if provider_support_arg
            else {"status": "skipped", "reason": "none_requested"}
        ),
        "prewarm": prewarm_result,
        **protection_result,
        **maintenance,
    }
    print(json.dumps(summary), flush=True)


def run_background_worker(
    args: argparse.Namespace,
    emit: Callable[[str], None],
) -> None:
    """Run only the deferred optional packages (Office, document stack, CLI tools, Chromium, providers)."""
    from clio_agent.runtime import document_install as di  # noqa: PLC0415

    if not (getattr(args, "provider_support", "") or "").strip():
        pending_file = paths.user_cache_dir() / "pending_provider_support.txt"
        try:
            if pending_file.is_file():
                args.provider_support = pending_file.read_text(encoding="utf-8").strip()
                pending_file.unlink(missing_ok=True)
        except OSError:
            pass

    installation_timings: dict[str, float] = {}
    with ThreadPoolExecutor(max_workers=3, thread_name_prefix="clio-bg-packages") as bg:
        browser = bg.submit(prepare_browser, args.reuse_installed, emit)
        providers = bg.submit(di._prepare_provider_support, args, emit)
        result = di._timed(
            installation_timings,
            "seconds",
            lambda: di.install_document_runtime(
                args.workspace,
                progress=emit,
                setup_protected_execution=False,
                reuse_installed=True,
                reuse_prepared=args.reuse_prepared,
                timings=installation_timings,
            ),
        )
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
