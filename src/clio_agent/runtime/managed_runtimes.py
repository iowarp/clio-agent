"""The programs CLIO installs for plugins' tools: one table, one start, one wait.

They are a Chromium, the document packages with CLIO's documents helper, Tectonic, ripgrep and the GitHub CLI,
by the names a plugin's ``runtimes`` has for them (:class:`clio.Runtime`). They take seconds
to minutes, so they are prepared in the background when an agent that has such a plugin is loaded
(:mod:`clio_agent.gact.agent_runtimes`), whoever started the server. A tool that needs one
waits here until it is ready (:func:`wait`). The download runs in a process that outlives
the server that started it (:mod:`clio_agent.runtime.preparation_workers`): a script that is
over in seconds leaves it running, and the next run finds the program there.

No plugin is named here: each states its own. :data:`RUNTIMES` says how each is prepared. Its
downloads and their failures belong to the runtime's own module.
"""

from __future__ import annotations

import concurrent.futures
import os
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from functools import partial
from typing import Any

from clio.runtime import Runtime
from clio_agent.runtime import preparation_workers, prepare_worker, trace

__all__ = [
    "PROGRAMS",
    "RUNTIMES",
    "ManagedRuntime",
    "Program",
    "download_bytes",
    "named",
    "packages_off",
    "program",
    "runtime_of",
    "wait",
]

Outcome = concurrent.futures.Future[dict[str, Any]]

#: Seconds a call waits before its row says so, and between two reports of a preparation
#: whose progress did not change. The reports also show the turn's no-progress watchdog
#: (``limits.turn_timeout_s``) that the turn is alive.
_SILENT_S = 1.0
_REPORT_S = 15.0
_POLL_S = 0.25


@dataclass(frozen=True)
class ManagedRuntime:
    """One thing CLIO prepares on this machine.

    Attributes:
        id: Its name in the table and in ``GET /v1/health``'s boot steps.
        prepare: Starts the preparation, or joins the one that runs. Its future ends with
            ``status`` ``ready``, or ``failed`` with a typed ``reason`` and a ``message``;
            it never raises and is never cancelled.
        preparing: The typed answer while it runs; ``progress_text`` says how far it is.
        off: Why it is not prepared before its first use (``""``: it is).
        size: Bytes it downloads on this computer; ``None`` when that is not known.
    """

    id: str
    prepare: Callable[[], Outcome]
    preparing: Callable[[], dict[str, Any]]
    off: Callable[[], str]
    size: Callable[[], int | None] = lambda: None


class Program:
    """A runtime that one worker process downloads (:mod:`clio_agent.runtime.prepare_worker`).

    Args:
        id: Its name in the table.
        label: Its name in a message.
        ready: Whether it can be used now; raises when it never can be.
        install: Downloads it, in the worker; it is given what to call with how far it is.
        reasons: What its typed reasons start with, when that is not its name.
    """

    def __init__(
        self,
        id: str,
        label: str,
        ready: Callable[[], bool],
        install: Callable[[Callable[[str], None]], object],
        reasons: str = "",
    ) -> None:
        self.id = id
        self.reasons = reasons or id
        self.label = label
        self.ready = ready
        self.install = install
        self._lock = threading.Lock()
        self._running: Outcome | None = None

    def prepare(self) -> Outcome:
        """Start the worker, or join the one that runs, whichever server started it."""
        with self._lock:
            if self._running is not None and not self._running.done():
                return self._running
            task: Outcome = concurrent.futures.Future()
            try:
                if self.ready():
                    task.set_result({"status": "ready", "reason": f"{self.reasons}_present"})
                    return task
            except Exception as exc:  # noqa: BLE001 - forwards: the typed failure
                task.set_result(self._failed(exc))
                return task
            self._running = task
        threading.Thread(
            target=self._follow, args=(task,), name=f"clio-follow-{self.id}", daemon=True
        ).start()
        return task

    def _failed(self, exc: BaseException) -> dict[str, Any]:
        return {
            "status": "failed",
            "reason": str(getattr(exc, "reason", "") or f"{self.reasons}_install_failed"),
            "message": str(getattr(exc, "message", "") or f"{self.label}: {exc}"),
        }

    def _follow(self, task: Outcome) -> None:
        try:
            outcome = self._outcome()
        except Exception as exc:  # noqa: BLE001 - forwards: the typed failure to every waiter
            outcome = self._failed(exc)
        trace.event(
            "BOOT", "%s prepare status=%s reason=%s", self.id, outcome["status"], outcome["reason"]
        )
        task.set_result(outcome)

    def _outcome(self) -> dict[str, Any]:
        """What the worker's record says once it has ended."""
        from clio_agent.runtime import package_preparation  # noqa: PLC0415

        place = prepare_worker.folder(self.id)
        began = time.time()
        worker = None
        if (package_preparation.current(place) or {}).get("state") != "preparing":
            worker = preparation_workers.start(
                preparation_workers.run_module(preparation_workers.PREPARE_MODULE, self.id),
                LOG_NAME,
            )
        while True:
            running = worker is not None and worker.poll() is None
            record = package_preparation.current(place) or {}
            if not running and record.get("state") != "preparing":
                break
            time.sleep(_POLL_S)
        if self.ready():
            return {"status": "ready", "reason": f"{self.reasons}_prepared"}
        said = record.get("failure") if float(record.get("finished_at") or 0) >= began else None
        return {
            "status": "failed",
            "reason": f"{self.reasons}_install_failed",
            "message": f"{self.label} could not be prepared: its download ended without a "
            f"result. Its log is {LOG_NAME} in CLIO's state folder.",
            **(said or {}),
        }

    def preparing(self) -> dict[str, Any]:
        """The typed answer while it is prepared, with how far the worker says it is."""
        from clio_agent.runtime import package_preparation  # noqa: PLC0415

        record = package_preparation.current(prepare_worker.folder(self.id)) or {}
        found = (record.get("components") or {}).get(self.id) or {}
        text = str(found.get("detail") or f"Downloading {self.label}")
        if record.get("state") != "preparing" or found.get("status") != "preparing":
            text = f"Downloading {self.label}"
        return {
            "status": "preparing",
            "reason": f"{self.reasons}_preparing",
            "progress_text": f"{text} (first use only)",
            "message": (
                f"{text}, for the first use on this computer. Try again when it is finished, "
                "or continue with work that does not need it."
            ),
        }


#: Where the workers' output goes, in CLIO's state folder.
LOG_NAME = "prepare-runtimes.log"


def _tectonic_ready() -> bool:
    from clio_agent.runtime.tectonic import installed_tectonic  # noqa: PLC0415

    return bool(os.environ.get("CLIO_DOCUMENT_TECTONIC")) or installed_tectonic() is not None


def _tectonic(_report: Callable[[str], None]) -> object:
    from clio_agent.runtime.tectonic import ensure_tectonic  # noqa: PLC0415

    return ensure_tectonic()


def _ripgrep_ready() -> bool:
    from clio_agent.runtime.ripgrep import installed_ripgrep  # noqa: PLC0415

    return installed_ripgrep() is not None or shutil.which("rg") is not None


def _ripgrep(_report: Callable[[str], None]) -> object:
    from clio_agent.runtime.ripgrep import ensure_ripgrep  # noqa: PLC0415

    return ensure_ripgrep()


def _github_cli_ready() -> bool:
    from clio_agent.runtime.github_cli import installed_github_cli  # noqa: PLC0415

    return installed_github_cli() is not None


def _github_cli(_report: Callable[[str], None]) -> object:
    from clio_agent.runtime.github_cli import ensure_github_cli  # noqa: PLC0415

    return ensure_github_cli()


def _chromium_ready() -> bool:
    from clio_agent.gact.browser import install  # noqa: PLC0415

    return install.ready()


def _chromium(report: Callable[[str], None]) -> object:
    from clio_agent.gact.browser import install  # noqa: PLC0415

    return install.install(report)


def _chromium_off() -> str:
    from clio_agent.gact.browser import settings  # noqa: PLC0415

    return "" if settings.prepare_at_start() else "browser_prepare_at_start_off"


def _documents() -> Outcome:
    from clio_agent.runtime import managed_packages_bg  # noqa: PLC0415

    return managed_packages_bg.prepare()


def _documents_preparing() -> dict[str, Any]:
    from clio_agent.runtime import package_preparation  # noqa: PLC0415

    answer = package_preparation.preparing_result() or package_preparation.starting_result()
    return {**answer, "progress_text": answer.get("phase") or package_preparation.STARTING_PHASE}


#: Set to ``1``: nothing but the browser is prepared before its first use (its own switch is
#: ``browser.prepare_at_start``).
SKIP_ENV = "CLIO_SKIP_BACKGROUND_PACKAGE_PREP"


def packages_off() -> str:
    """Why packages are not prepared before their first use (``""``: they are)."""

    skipped = os.environ.get(SKIP_ENV, "").strip() == "1"
    return "managed_packages_prepare_at_start_off" if skipped else ""


def _program_bytes(name: str) -> int | None:
    """The pinned download's size; it is in the module that pins it."""

    if name == Runtime.chromium:
        from clio_agent.gact.browser import install  # noqa: PLC0415

        return install.download_bytes()
    from clio_agent.runtime import github_cli, release_assets, ripgrep, tectonic  # noqa: PLC0415

    pinned = {
        Runtime.tectonic: tectonic.ASSETS,
        Runtime.ripgrep: ripgrep.ASSETS,
        Runtime.github_cli: github_cli.ASSETS,
    }
    return release_assets.size(pinned[Runtime(name)])


#: The runtimes a worker downloads. The document packages have a worker of their own kind
#: (:mod:`clio_agent.runtime.managed_packages_bg`).
PROGRAMS: Mapping[str, Program] = {
    program.id: program
    for program in (
        # The app and the browser's tools know its problems by these reasons.
        Program(Runtime.chromium, "the browser", _chromium_ready, _chromium, "browser_runtime"),
        Program(Runtime.tectonic, "Tectonic (LaTeX)", _tectonic_ready, _tectonic),
        Program(Runtime.ripgrep, "ripgrep (file search)", _ripgrep_ready, _ripgrep),
        Program(Runtime.github_cli, "the GitHub CLI", _github_cli_ready, _github_cli),
    )
}

RUNTIMES: Mapping[str, ManagedRuntime] = {
    **{
        name: ManagedRuntime(
            name,
            program.prepare,
            program.preparing,
            _chromium_off if name == Runtime.chromium else packages_off,
            partial(_program_bytes, name),
        )
        for name, program in PROGRAMS.items()
    },
    Runtime.documents: ManagedRuntime(
        Runtime.documents, _documents, _documents_preparing, packages_off
    ),
}


def program(name: str) -> Program:
    """The program called ``name``: one of :data:`PROGRAMS`, or a plugin's packages.

    Raises:
        KeyError: Nothing has that name.
    """

    if name in PROGRAMS:
        return PROGRAMS[name]
    from clio_agent.plugins import installations  # noqa: PLC0415 - it uses this module

    return installations.program(name)


def runtime_of(name: str) -> ManagedRuntime:
    """What :data:`RUNTIMES` has as ``name``, or a plugin's packages.

    Raises:
        KeyError: Nothing has that name.
    """

    if name in RUNTIMES:
        return RUNTIMES[name]
    packages = program(name)
    return ManagedRuntime(name, packages.prepare, packages.preparing, packages_off)


def named(names: Iterable[str]) -> list[ManagedRuntime]:
    """The runtimes called ``names``, in the table's order.

    A name that is not there is one a newer CLIO knew, in a conversation it left.
    """

    wanted = set(names)
    if unknown := sorted(wanted - set(RUNTIMES)):
        trace.event("BOOT", "not prepared runtimes=%s reason=runtime_unknown", ",".join(unknown))
    return [runtime for name, runtime in RUNTIMES.items() if name in wanted]


def download_bytes() -> dict[Runtime, int]:
    """About how much each runtime downloads on this computer, where that is known.

    The documents are not here: most of theirs is Python and Node.js packages, whose size is
    known once they are downloaded.
    """

    sizes = {Runtime(name): runtime.size() for name, runtime in RUNTIMES.items()}
    return {name: size for name, size in sizes.items() if size is not None}


def _report(message: str) -> object:
    from clio_agent.gact.agents.tool_progress import report_tool_progress  # noqa: PLC0415

    return report_tool_progress(message)


def wait(name: str, *, limit_s: float | None = None) -> dict[str, Any] | None:
    """Block until the runtime ``name`` is ready, preparing it when nothing does yet.

    The wait has no time limit of its own. The running tool's row shows how far the
    preparation is.

    Args:
        name: A key of :data:`RUNTIMES`, or of a plugin's packages (:func:`runtime_of`).
        limit_s: The caller's own limit, in seconds.

    Returns:
        ``None`` when it is ready. Otherwise a typed answer with ``status``, ``reason`` and
        ``message``: ``failed`` when the preparation failed, ``preparing`` when the turn was
        stopped or ``limit_s`` passed. A preparation goes on without its waiter.
    """

    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    runtime = runtime_of(name)
    task = runtime.prepare()
    started = time.monotonic()
    reported, said = started, ""
    while True:
        now = time.monotonic()
        left = _POLL_S if limit_s is None else min(_POLL_S, started + limit_s - now)
        try:
            outcome = task.result(timeout=max(0.0, left))
            return None if outcome["status"] == "ready" else outcome
        except concurrent.futures.TimeoutError:
            pass
        if left <= 0 or cancellation_requested():
            return runtime.preparing()
        if now - started < _SILENT_S:
            continue
        text = str(runtime.preparing()["progress_text"])
        if text != said or now - reported >= _REPORT_S:
            said, reported = text, now
            _report(f"{text} ({now - started:.0f} s)")
