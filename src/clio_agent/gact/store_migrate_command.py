"""``clio-agent migrate``: run every owed store migration once, offline (R2).

The installers (``install/install.sh``, ``install/install.ps1``) and the desktop's
install-time prepare step (:mod:`clio_agent.runtime.document_install`) run this after
installing or upgrading, so the server's boot only checks the markers
(:mod:`clio_agent.gact.store_migrations`).

It opens the same store the server opens (the agent home's clio-core store and session
registry) without serving anything: no restart reconciliation, no agent, no obligations.
Each migration prints one typed line as it starts and one as it ends; ``--json`` prints
the whole result as one object instead. A second run is a no-op (every line reads
``already_done``).

Exit status: 0 when nothing is owed afterwards (or the platform runs without clio-core),
1 when a migration failed, 3 when the store is in use by a running CLIO
(``store_in_use``: stop it, or start it and its boot runs the owed migrations once),
4 when clio-core could not be opened (``store_unavailable``), 5 when the store was
written by CLIO 0.9.5.1 or older (``arc_store_format_old``: nothing is migrated; move it
aside with ``clio-agent reset-store``, :mod:`clio_agent.gact.store_reset_command`).
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from clio_agent.arc.init_degradation import ArcStoreUnavailableError
from clio_agent.arc.store_format import ArcStoreFormatOldError
from clio_agent.errors import ClioError
from clio_agent.gact import store_migrations
from clio_agent.gact.store_migrations import (
    MigrationResult,
    is_owed,
    owes_app_build,
    run_migration,
)

EXIT_OK, EXIT_FAILED, EXIT_IN_USE, EXIT_UNAVAILABLE, EXIT_OLD_STORE = 0, 1, 3, 4, 5
#: Failures a migration reports typed (``migration_failed``); anything else is a bug and
#: propagates with its traceback (the store is still released).
MIGRATION_ERRORS = (ClioError, OSError, RuntimeError, ValueError, TimeoutError)


def _other_store_clients() -> list[int]:
    """Live processes attached to this home's clio-core runtime, other than this one."""
    from clio_agent.arc import storage  # noqa: PLC0415

    return [pid for pid in storage._live_client_pids() if pid != os.getpid()]


def _open_core() -> Any:
    """Attach clio-core and the task history only: enough to read every marker.

    Building the app imports the whole server (tens of seconds); a re-run with nothing
    owed (every install, upgrade and desktop install-time prepare) needs only this.
    """
    from types import SimpleNamespace  # noqa: PLC0415

    from clio_agent import paths  # noqa: PLC0415
    from clio_agent.arc.memory import ARCMemory  # noqa: PLC0415
    from clio_agent.arc.storage import make_arc_store  # noqa: PLC0415
    from clio_agent.gact.task_history import TaskHistory  # noqa: PLC0415
    from clio_agent.gact.transcript_file import resolve_transcript_file  # noqa: PLC0415

    data_dir = str(paths.arc_data_dir())
    store = make_arc_store(data_dir=data_dir)
    _refuse_old_store(store)  # before any migration reads (or writes) a record
    arc = ARCMemory(data_dir=data_dir, cache_capacity=1000, store=store)
    # No restore: a fresh TaskHistory holds no cached trees, the task-event lane must be
    # copied before any tree loads, and without the task-index marker restore IS the
    # build's full replay, which the task_index_build migration runs (and times).
    state = SimpleNamespace(
        arc=arc, task_history=TaskHistory(arc), transcript_file=resolve_transcript_file()
    )
    return SimpleNamespace(state=state)


def _refuse_old_store(store: Any) -> None:
    """Raise :class:`ArcStoreFormatOldError` for a store CLIO 0.9.5.1 or older wrote."""
    from clio_agent.arc.store_format import inspect_store  # noqa: PLC0415
    from clio_agent.gact.store_aside import locate  # noqa: PLC0415
    from clio_agent.gact.store_format_boot import old_store_message  # noqa: PLC0415

    verdict = inspect_store(store)
    if verdict.verdict == "old":
        summary, next_action = old_store_message(locate())
        raise ArcStoreFormatOldError(f"{summary} {next_action}", verdict.as_dict())


def _attach_app(core: Any) -> Any:
    """Build the app state the migrations read around the attached store, without booting."""
    from clio_agent.gact.app import build_app  # noqa: PLC0415
    from clio_agent.gact.lazy_routes import ensure_group_mounted  # noqa: PLC0415
    from clio_agent.gact.runtime.globals import _set_app_arc  # noqa: PLC0415
    from clio_agent.gact.workspaces import (  # noqa: PLC0415
        _default_store_path as workspaces_store_path,
    )

    workspaces_file = workspaces_store_path()
    seeded_here = not workspaces_file.exists()
    app = build_app()
    if seeded_here:
        # Not a server start: a fresh ``ws_default`` is seeded from the server's working
        # directory at its first start, never from wherever the installer ran.
        workspaces_file.unlink(missing_ok=True)
    # Not a server start: the restart reconciliation and metrics seed the boot attaches
    # to the ARC do not run here; only the migrations touch the store.
    app.state.transcript_boot_ready.set()
    _set_app_arc(app, core.state.arc)
    app.state.task_history = core.state.task_history
    # Connected storage is a lazily mounted route group; the storage migrations and
    # the human principal read its service.
    ensure_group_mounted(app, "connected_storage")
    app.state.human_principal = "human:" + str(app.state.connected_storage.store.clio_id)
    return app


def _close_store(app: Any) -> None:
    """Retire the Core writer and release clio-core (stopped if this was its last client)."""
    from clio_agent.arc.storage import ClioCoreStore, release_runtime_client  # noqa: PLC0415

    history = getattr(app.state, "task_history", None)
    if history is not None:
        asyncio.run(history.io.close())
    close_trace = getattr(getattr(app.state, "semantic_trace_backend", None), "close", None)
    if callable(close_trace):
        close_trace()
    if hasattr(app.state, "artifact_provenance_backend"):  # only a built app has one
        from clio_agent.gact import provenance_wiring  # noqa: PLC0415

        provenance_wiring.close_artifact_backend(app)
    release_runtime_client()
    ClioCoreStore.drop_native_handles()  # released: nothing native outlives the command


def _has_entries(directory: Path) -> bool:
    try:
        return directory.is_dir() and any(directory.iterdir())
    except OSError:
        return False


def _is_fresh_empty_home() -> bool:
    """True when the home has no clio-core store and no legacy session data to migrate.

    On a brand-new home, opening and closing clio-core during install only records empty
    markers that first boot already records in ~0.15s with ``store_migrations`` status
    ``ready`` (see :mod:`clio_agent.gact.store_migrations`).
    """
    from clio_agent import conf, paths  # noqa: PLC0415
    from clio_agent.arc.clio_core_config import _default_cte_dir  # noqa: PLC0415

    explicit_store_cfg = conf.resolve(
        "arc.store_config", env="CLIO_ARC_STORE_CONFIG", default="", cast=conf.as_str
    ).strip()
    if explicit_store_cfg:
        return False
    if (paths.workspace_core_dir() / "cte.yaml").is_file():
        return False
    if _has_entries(_default_cte_dir()) or _has_entries(paths.user_data_dir() / "cte"):
        return False
    arc_dir = paths.arc_data_dir()
    if _has_entries(arc_dir / "cte") or (arc_dir / "arc.db").is_file():
        return False
    if arc_dir.is_dir():
        try:
            if any(arc_dir.glob("clio_bdev*")):
                return False
        except OSError:
            return False
    for root in (paths.user_config_dir(), paths.user_data_dir()):
        if (root / "sessions.json").is_file() or (root / "workspaces.json").is_file():
            return False
        if _has_entries(root / "messages"):
            return False
    return True


def run_migrations(emit: Callable[[str], None] = print) -> tuple[int, dict[str, Any]]:
    """Run every owed migration in order; return the exit status and the typed result."""
    from clio_agent.arc import history_mode  # noqa: PLC0415

    started = time.monotonic()
    mode = history_mode.resolve()
    if mode.is_history:
        emit(f"migrate status=skipped reason=history_mode detail={mode.reason}")
        return EXIT_OK, {"status": "skipped", "reason": "history_mode", "migrations": []}
    if _is_fresh_empty_home():
        emit("migrate status=skipped reason=fresh_empty_home")
        return EXIT_OK, {
            "status": "skipped",
            "reason": "fresh_empty_home",
            "seconds": round(time.monotonic() - started, 3),
            "migrations": [],
        }
    others = _other_store_clients()
    if others:
        emit(
            f"migrate status=refused reason=store_in_use pids={others}: stop CLIO (`clio stop`) "
            "and run `clio-agent migrate` again, or start CLIO: its boot runs owed migrations once"
        )
        return EXIT_IN_USE, {"status": "refused", "reason": "store_in_use", "pids": others}
    emit("migrate step=open_store status=running")
    try:
        app = _open_core()
    except ArcStoreUnavailableError as exc:  # typed store_unavailable outcome
        emit(f"migrate step=open_store status=failed reason=store_unavailable error={exc!r}")
        return EXIT_UNAVAILABLE, {
            "status": "failed",
            "reason": "store_unavailable",
            "error": repr(exc),
        }
    except ArcStoreFormatOldError as exc:  # typed: nothing here can be migrated
        from types import SimpleNamespace  # noqa: PLC0415

        _close_store(SimpleNamespace(state=SimpleNamespace()))  # release clio-core
        emit(f"migrate status=refused reason={exc.error_type}: {exc.message}")
        return EXIT_OLD_STORE, {"status": "refused", "reason": exc.error_type}
    emit(f"migrate step=open_store status=done seconds={time.monotonic() - started:.3f}")
    results: list[MigrationResult] = []
    try:
        history = app.state.task_history
        owed = [
            item
            for item in store_migrations.MIGRATIONS
            if history.io.submit(is_owed, app, item).result()
        ]
        # Only a migration with something to convert that reads the app builds it: a new
        # store (no conversation yet) is recorded done from the store alone.
        convert = [
            item.name for item in owed if history.io.submit(owes_app_build, app, item).result()
        ]
        if convert:
            emit(f"migrate step=prepare status=running owed={','.join(convert)}")
            app = _attach_app(app)
            emit(f"migrate step=prepare status=done seconds={time.monotonic() - started:.3f}")
        for item in store_migrations.MIGRATIONS:
            emit(f"migrate step={item.name} status=checking summary={item.summary!r}")
            try:
                result = history.io.submit(run_migration, app, item).result()
            except MIGRATION_ERRORS as exc:  # typed migration_failed; later steps wait
                result = MigrationResult(item.name, "failed", reason="migration_failed")
                result.details = {"error": repr(exc)}
            results.append(result)
            detail = " ".join(f"{key}={value}" for key, value in result.details.items())
            emit(
                f"migrate step={item.name} status={result.status} seconds={result.seconds:.3f}"
                + (f" reason={result.reason}" if result.reason else "")
                + (f" {detail}" if detail else "")
            )
            if result.status == "failed":
                break  # later migrations may read what this one writes
    finally:
        _close_store(app)
    failed = any(result.status == "failed" for result in results)
    seconds = round(time.monotonic() - started, 3)
    status = "failed" if failed else "done"
    ran = sum(result.status == "done" for result in results)
    emit(f"migrate status={status} ran={ran} seconds={seconds:.3f}")
    payload = {
        "status": status,
        "seconds": seconds,
        "migrations": [result.as_dict() for result in results],
    }
    return (EXIT_FAILED if failed else EXIT_OK), payload


def main(arguments: Sequence[str] = ()) -> int:
    """Entry point of ``clio-agent migrate``."""
    parser = argparse.ArgumentParser(
        prog="clio-agent migrate",
        description="Run every owed store migration once (installs and upgrades run this).",
    )
    parser.add_argument("--json", action="store_true", help="Print one JSON result object.")
    args = parser.parse_args(list(arguments))
    from clio_agent.env_file import load_project_env_file  # noqa: PLC0415

    load_project_env_file()
    stream = sys.stderr if args.json else sys.stdout  # --json: progress on stderr
    emit = lambda line: print(line, file=stream, flush=True)  # noqa: E731
    code, payload = run_migrations(emit)
    if args.json:
        print(json.dumps(payload), flush=True)
    return code


def exit_released(code: int) -> None:
    """Exit once the store is released: run the exit handlers, skip the teardown.

    Every resource is already closed and released (:func:`_close_store`) and the exit
    handlers run here. What ``sys.exit`` would add is the interpreter's module teardown,
    a garbage collection over everything imported, measured at 6-9 s once the app was
    built (the installers run this command on every install).
    """
    import atexit  # noqa: PLC0415

    atexit._run_exitfuncs()
    sys.stdout.flush()
    sys.stderr.flush()
    os._exit(code)


if __name__ == "__main__":
    exit_released(main(sys.argv[1:]))
