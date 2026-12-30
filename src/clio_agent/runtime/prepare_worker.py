"""Prepare one managed runtime in a process of its own.

:mod:`clio_agent.runtime.managed_runtimes` starts it with the runtime's name;
:mod:`clio_agent.runtime.preparation_workers` says how long it lives. It records its progress and
its outcome in ``<cache>/prepare/<NAME>``. A second worker for the same runtime waits for
the first and then finds the runtime ready.
"""

from __future__ import annotations

import sys
from pathlib import Path

from filelock import FileLock

from clio_agent import paths

__all__ = ["folder", "main"]


def folder(name: str) -> Path:
    """Where the preparation of ``name`` keeps its lock and record."""

    return paths.user_cache_dir() / "prepare" / name


def main() -> None:
    """Prepare the runtime ``sys.argv[1]`` names; exits 1 when it could not be prepared."""

    from clio_agent.runtime import managed_runtimes, package_preparation  # noqa: PLC0415
    from clio_agent.runtime.document_stack.process import end_on_termination  # noqa: PLC0415
    from clio_agent.runtime.preparation_workers import (  # noqa: PLC0415
        end_with_home,
        watched_exit,
    )

    end_on_termination()
    name = sys.argv[1]
    program = managed_runtimes.PROGRAMS[name]
    place = folder(name)
    place.mkdir(parents=True, exist_ok=True)
    end_with_home(place)
    try:
        with FileLock(str(place / "worker.lock")):
            if program.ready():
                return
            with package_preparation.preparing(place, components={name: program.label}) as record:
                program.install(lambda text: record.update(name, "preparing", detail=text))
    except SystemExit as exc:  # asked to end: a desktop that quits, or the system
        watched_exit(exc.code if isinstance(exc.code, int) else 143)
    except Exception as exc:  # noqa: BLE001 - forwards: the record holds it, for whoever waits
        print(f"{name} could not be prepared: {exc!r}", file=sys.stderr, flush=True)
        raise SystemExit(1) from exc
