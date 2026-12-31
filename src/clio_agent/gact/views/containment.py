"""How well each browser engine keeps a plugin's page in.

The one table the server answers from. A row is there because the containment proof passed on
that engine (gact-tui ``web/e2e/view-containment.spec.ts`` and
``desktop/tests/view-containment.test.mjs``), and its version is the lowest one it passed on.
An engine without a row, an older version and an unknown one are ``requests_only``. Add a row
only with a passing run; ``docs/design/sdk/plugin-platform/briefs/containment.md`` says how
to make one.
"""

from __future__ import annotations

from clio_agent.gact.views.contract import Containment, EngineName, ViewEngine

__all__ = ["PROVEN", "containment_of"]

#: The lowest version of each engine the proof passed on.
PROVEN: dict[EngineName, tuple[int, ...]] = {
    # Honours ``Connection-Allowlist`` without a flag.
    EngineName.chromium: (158,),
    # Has no peer connections; the desktop app turns off LinkPreconnect and LinkDNSPrefetch.
    EngineName.webkitgtk: (2, 50, 4),
}


def containment_of(engine: ViewEngine) -> Containment:
    """What ``engine`` keeps a page from doing."""
    floor = PROVEN.get(engine.name)
    if floor is None or not engine.version:
        return Containment.requests_only
    version = tuple(int(part) for part in engine.version.split("."))
    return Containment.contained if version >= floor else Containment.requests_only
