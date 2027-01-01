"""Whether clio-core, CLIO's context engine, can run on this computer (owner module).

CLIO keeps every conversation, context and memory in clio-core and has no other store,
so without the clio-core Python binding (``iowarp_core`` and ``clio_cte_core_ext``) it
does not start. The binding is a dependency of CLIO, so only a damaged install or a native
library that will not load lacks it. Two commands say so, with one reason and message:

* ``clio-agent serve``, which exits with it before it starts anything;
* ``clio-agent doctor``.

A clio-core that stops while CLIO runs is a different matter, with its own typed reasons
(:mod:`clio_agent.arc.init_degradation`, :mod:`clio_agent.arc.clio_core_liveness`).
"""

from __future__ import annotations

import importlib
import importlib.util
import socket
from collections.abc import Callable

from clio_agent.start_refusal import refusal_line

#: The binding's modules, in the order they must be imported (library preload first).
BINDING_MODULES = ("iowarp_core", "clio_cte_core_ext")
#: The typed reason when the binding is not installed or cannot be imported.
BINDING_ABSENT = "clio_core_binding_absent"
#: The step that fixes it.
INSTALL_BINDING = "Install a build of iowarp-core for this platform, then start CLIO again."


def _installed(name: str) -> bool:
    return importlib.util.find_spec(name) is not None


def missing_binding(installed: Callable[[str], bool] = _installed) -> str:
    """What of the binding is not installed, ``""`` when it all is (nothing is imported)."""
    missing = [name for name in BINDING_MODULES if not installed(name)]
    return f"not installed: {', '.join(missing)}" if missing else ""


def import_failure() -> str:
    """Import the binding and return why it cannot be, ``""`` when it can.

    A failure other than an import error is left to the attach, which reports it with
    its own typed reason.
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


def cannot_start(detail: str) -> str:
    """The last line of a server that cannot start: the typed reason and the message."""
    return refusal_line(BINDING_ABSENT, absent_message(detail))
