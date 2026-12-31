"""Whether clio-core, CLIO's context engine, can run on this computer (owner module).

CLIO keeps every conversation, context and memory in clio-core and has no other store,
so without the clio-core Python binding (``iowarp_core`` and ``clio_cte_core_ext``) it
does not start. Every place that says so uses this module's one reason and one message:

* ``GET /v1/health`` (``readiness: failed`` with ``failure``, and the ``arc`` and
  ``clio_core`` rows), which the Desktop and Web start screens read;
* the server's own output and ``clio-agent doctor``;
* the ``clio`` launcher, which asks ``python -I -m clio_agent.core_binding`` before it
  starts a server: exit :data:`EXIT_ABSENT` with the message when CLIO cannot start.

A clio-core that stops while CLIO runs is a different matter, with its own typed reasons
(:mod:`clio_agent.arc.init_degradation`, :mod:`clio_agent.arc.clio_core_liveness`).

This module stays import-light: the launcher runs it before every start.
"""

from __future__ import annotations

import importlib
import importlib.util
import socket
import sys
from collections.abc import Callable

#: The binding's modules, in the order they must be imported (library preload first).
BINDING_MODULES = ("iowarp_core", "clio_cte_core_ext")
#: The typed reason when the binding is not installed or cannot be imported.
BINDING_ABSENT = "clio_core_binding_absent"
#: The step that fixes it.
INSTALL_BINDING = "Install a build of iowarp-core for this platform, then start CLIO again."
#: The launcher check's exit status when the binding is missing (any other: not checked).
EXIT_ABSENT = 3


def _installed(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def missing_binding(installed: Callable[[str], bool] = _installed) -> str:
    """What of the binding is not installed, ``""`` when it all is (nothing is imported)."""
    missing = [name for name in BINDING_MODULES if not installed(name)]
    return f"not installed: {', '.join(missing)}" if missing else ""


def import_failure() -> str:
    """Import the binding and return why it cannot be, ``""`` when it can.

    Only for a short-lived process (the launcher's check, the doctor): it loads the
    native library. A failure other than an import error is left to the server, which
    reports it with its own typed reason.
    """
    detail = missing_binding()
    if detail:
        return detail
    socket.socket().close()  # Windows: Winsock must be up before the binding loads
    try:
        for name in BINDING_MODULES:
            importlib.import_module(name)
    except ImportError as exc:
        return f"cannot be loaded: {exc}"
    return ""


def absent_message(detail: str) -> str:
    """Why CLIO cannot start without the binding, in plain words, with the fix."""
    return (
        "clio-core, the context engine that keeps CLIO's conversations, is not available "
        f"on the computer that runs CLIO ({detail}). {INSTALL_BINDING}"
    )


def main() -> int:
    """Print why CLIO cannot start on this computer, or nothing when it can."""
    detail = import_failure()
    if not detail:
        return 0
    print(f"CLIO cannot start ({BINDING_ABSENT}): {absent_message(detail)}")
    return EXIT_ABSENT


if __name__ == "__main__":
    sys.exit(main())
