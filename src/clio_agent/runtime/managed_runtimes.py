"""What each plugin needs on this machine: one table, one start, one wait.

CLIO downloads the programs some plugins' tools run on: a Chromium, the document packages
with Office, Tectonic, ripgrep, the GitHub CLI. They take seconds to minutes, so they are
prepared in the background when an agent that has such a plugin is loaded
(:mod:`clio_agent.gact.agent_runtimes`), whoever started the server. A tool that needs one
waits here until it is ready (:func:`wait`).

:data:`PLUGIN_RUNTIMES` is the only place that says which plugin needs what; nothing else
names a plugin for this. :data:`RUNTIMES` says how each is prepared. Its downloads and their
failures belong to the runtime's own module.
"""

from __future__ import annotations

import concurrent.futures
import os
import threading
import time
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from clio_agent.runtime import own_downloads

__all__ = [
    "CHROMIUM",
    "DOCUMENTS",
    "GITHUB_CLI",
    "PLUGIN_RUNTIMES",
    "RIPGREP",
    "RUNTIMES",
    "TECTONIC",
    "Runtime",
    "needed_by",
    "wait",
]

Outcome = concurrent.futures.Future[dict[str, Any]]

CHROMIUM = "browser_runtime"
DOCUMENTS = "managed_packages"
TECTONIC = "tectonic"
RIPGREP = "ripgrep"
GITHUB_CLI = "github_cli"

#: Plugin id -> the runtimes its tools need. A plugin that requires another one (``pdf``
#: requires ``document-runtime``) is loaded with it, so only the plugin whose own tools use
#: the runtime is listed.
PLUGIN_RUNTIMES: Mapping[str, tuple[str, ...]] = {
    "browser": (CHROMIUM,),
    "document-runtime": (DOCUMENTS,),
    "latex": (TECTONIC,),
    "workspace": (RIPGREP,),
    "shell": (GITHUB_CLI,),
}

#: Seconds a call waits before its row says so, and between two reports of a preparation
#: whose progress did not change. The reports also show the turn's no-progress watchdog
#: (``limits.turn_timeout_s``) that the turn is alive.
_SILENT_S = 1.0
_REPORT_S = 15.0
_POLL_S = 0.25


@dataclass(frozen=True)
class Runtime:
    """One thing CLIO prepares on this machine.

    Attributes:
        id: Its name in the table and in ``GET /v1/health``'s boot steps.
        prepare: Starts the preparation, or joins the one that runs. Its future ends with
            ``status`` ``ready``, or ``failed`` with a typed ``reason`` and a ``message``;
            it never raises and is never cancelled.
        preparing: The typed answer while it runs; ``progress_text`` says how far it is.
        off: Why it is not prepared before its first use (``""``: it is).
        check: What an agent's load runs in place of ``prepare``: it also verifies files
            that ``prepare`` takes as recorded.
    """

    id: str
    prepare: Callable[[], Outcome]
    preparing: Callable[[], dict[str, Any]]
    off: Callable[[], str]
    check: Callable[[], Outcome] | None = None


class _Program:
    """A single program, downloaded by its own module in a thread of this server.

    Found once, it is not looked for again here: the caller's own lookup checks it.
    """

    def __init__(self, label: str, reason: str, install: Callable[[], object]) -> None:
        self.label = label
        self.reason = reason
        self.install = install
        self._lock = threading.Lock()
        self._running: Outcome | None = None

    def prepare(self) -> Outcome:
        with self._lock:
            running = self._running
            if running is not None and (
                not running.done() or running.result()["status"] == "ready"
            ):
                return running
            task: Outcome = concurrent.futures.Future()
            self._running = task
        threading.Thread(
            target=self._run, args=(task,), name=f"clio-install-{self.reason}", daemon=True
        ).start()
        return task

    def _run(self, task: Outcome) -> None:
        try:
            if own_downloads.is_stopping():
                raise OSError(f"CLIO is stopping reason={own_downloads.REASON_SERVER_STOPPING}")
            self.install()
        except Exception as exc:  # noqa: BLE001 - forwards: the typed failure to every waiter
            task.set_result(
                {
                    "status": "failed",
                    "reason": f"{self.reason}_install_failed",
                    "message": f"{self.label} could not be installed: {exc}",
                }
            )
        else:
            task.set_result({"status": "ready", "reason": f"{self.reason}_ready"})

    def preparing(self) -> dict[str, Any]:
        text = f"Downloading {self.label}, first use only"
        return {
            "status": "preparing",
            "reason": f"{self.reason}_preparing",
            "progress_text": text,
            "message": f"{text}. Try again when it is finished.",
        }


def _tectonic() -> object:
    from clio_agent.runtime.tectonic import tectonic_executable  # noqa: PLC0415

    return tectonic_executable()


def _ripgrep() -> object:
    from clio_agent.runtime.ripgrep import ripgrep_executable  # noqa: PLC0415

    return ripgrep_executable()


def _github_cli() -> object:
    from clio_agent.runtime.github_cli import ensure_github_cli  # noqa: PLC0415

    return ensure_github_cli()


def _chromium() -> Outcome:
    from clio_agent.gact.browser import install  # noqa: PLC0415

    return install.prepare()


def _chromium_preparing() -> dict[str, Any]:
    from clio_agent.gact.browser import install  # noqa: PLC0415

    return install.preparing()


def _chromium_off() -> str:
    from clio_agent.gact.browser import settings  # noqa: PLC0415

    return "" if settings.prepare_at_start() else "browser_prepare_at_start_off"


def _documents() -> Outcome:
    from clio_agent.runtime import managed_packages_bg  # noqa: PLC0415

    return managed_packages_bg.prepare()


def _documents_checked() -> Outcome:
    from clio_agent.runtime import managed_packages_bg  # noqa: PLC0415

    return managed_packages_bg.prepare(verify=True)


def _documents_preparing() -> dict[str, Any]:
    from clio_agent.runtime import package_preparation  # noqa: PLC0415

    answer = package_preparation.preparing_result() or package_preparation.starting_result()
    return {**answer, "progress_text": answer.get("phase") or package_preparation.STARTING_PHASE}


#: Set to ``1``: nothing but the browser is prepared before its first use (its own switch is
#: ``browser.prepare_at_start``).
SKIP_ENV = "CLIO_SKIP_BACKGROUND_PACKAGE_PREP"


def _packages_off() -> str:
    skipped = os.environ.get(SKIP_ENV, "").strip() == "1"
    return "managed_packages_prepare_at_start_off" if skipped else ""


def _program(id_: str, label: str, install: Callable[[], object]) -> Runtime:
    program = _Program(label, id_, install)
    return Runtime(id_, program.prepare, program.preparing, _packages_off)


RUNTIMES: Mapping[str, Runtime] = {
    runtime.id: runtime
    for runtime in (
        Runtime(CHROMIUM, _chromium, _chromium_preparing, _chromium_off),
        Runtime(DOCUMENTS, _documents, _documents_preparing, _packages_off, _documents_checked),
        _program(TECTONIC, "Tectonic (LaTeX)", _tectonic),
        _program(RIPGREP, "ripgrep (file search)", _ripgrep),
        _program(GITHUB_CLI, "the GitHub CLI", _github_cli),
    )
}


def needed_by(plugins: Iterable[str]) -> list[Runtime]:
    """The runtimes the tools of ``plugins`` need, in the table's order."""

    loaded = set(plugins)
    wanted = [
        name for plugin, names in PLUGIN_RUNTIMES.items() if plugin in loaded for name in names
    ]
    return [RUNTIMES[name] for name in dict.fromkeys(wanted)]


def _report(message: str) -> object:
    from clio_agent.gact.agents.tool_progress import report_tool_progress  # noqa: PLC0415

    return report_tool_progress(message)


def wait(name: str, *, limit_s: float | None = None) -> dict[str, Any] | None:
    """Block until the runtime ``name`` is ready, preparing it when nothing does yet.

    The wait has no time limit of its own. The running tool's row shows how far the
    preparation is.

    Args:
        name: A key of :data:`RUNTIMES`.
        limit_s: The caller's own limit, in seconds.

    Returns:
        ``None`` when it is ready. Otherwise a typed answer with ``status``, ``reason`` and
        ``message``: ``failed`` when the preparation failed, ``preparing`` when the turn was
        stopped or ``limit_s`` passed. A preparation goes on without its waiter.
    """

    from clio_agent.runtime.cancellation import cancellation_requested  # noqa: PLC0415

    runtime = RUNTIMES[name]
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
