"""The session's tool posture, applied where a react agent's toolset is assembled.

A read-only side session (:mod:`clio_agent.gact.side_sessions`) may only run
tools that declare no side effects. Tool calls that reach the permission gate
are held to that per call (the read-only ACL). Native agent tools do not reach
the gate (spawn and workflow control, parent messaging, scheduling, artifact
publication, alert cards, UI surfaces, skill effects), so for such a session
they are removed from the toolset before the agent ever sees them:

* a gate-routed tool (an MCP-bridged or external-MCP tool, whose callable the
  execution boundary marks observed and which carries no native presenter) is
  kept, and the gate decides each call from its annotations, unless the tool
  catalog (whose tags project those annotations) already says it is not
  read-only: the gate would refuse every call, so it is not offered (an explore
  child was listed ``shell_bash`` and spent up to five calls learning it was
  blocked, prompt1 P4);
* a native tool is kept only when its construction DECLARED ``read_only``
  (:data:`~clio_agent.gact.agents.tool_instrumentation.READ_ONLY_ATTR`);
* anything else (an undeclared native, an unrecognised shape) is removed,
  never guessed.

Every removal is traced with its typed reason so the reduced surface is
visible after the fact. Every other session is returned unchanged.
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import Any

from clio_agent.gact import context as _ctx
from clio_agent.runtime import trace

#: Typed reason on a native tool withheld from a read-only side session.
REASON_NOT_DECLARED_READ_ONLY = "native_tool_not_declared_read_only"
#: Typed reason on a gate-routed tool the catalog says the read-only gate refuses.
REASON_CATALOG_NOT_READ_ONLY = "gate_tool_not_read_only"


def _catalog_refuses(name: str, *, allow_fenced: bool = True) -> bool:
    """Whether the catalog knows ``name`` and the read-only gate would refuse it (a
    fenced shell is allowed in ordinary read-only sessions: ``plan_acl.read_only_fenced_allows``)."""
    from clio_agent.gact.runtime.plan_acl import read_only_fenced_allows  # noqa: PLC0415
    from clio_agent.tools.catalog import get_tool_entry  # noqa: PLC0415

    if allow_fenced and read_only_fenced_allows(name):
        return False
    entry = get_tool_entry(name)
    return entry is not None and not ("read" in entry.tags and "write" not in entry.tags)


def _active_session() -> Any:
    app = _ctx.active_app()
    sid = _ctx.active_session_id()
    if app is None or not sid:
        return None
    return app.state.sessions.get(sid)


def _gate_routed(func: Any) -> bool:
    from clio_agent.gact.agents.tool_instrumentation import (  # noqa: PLC0415
        PRESENTER_ATTR,
        TOOL_OBSERVED_ATTR,
    )

    return bool(getattr(func, TOOL_OBSERVED_ATTR, False)) and (
        getattr(func, PRESENTER_ATTR, None) is None
    )


def restrict_tools_to_session_posture(tools: Iterable[Any]) -> list[Any]:
    """Return the tools the active session's posture allows its agent to see."""

    from clio_agent.gact.agents.tool_instrumentation import READ_ONLY_ATTR  # noqa: PLC0415
    from clio_agent.gact.side_sessions import is_read_only_side_session  # noqa: PLC0415

    listed = list(tools)
    session = _active_session()
    if not is_read_only_side_session(session):
        return listed
    kept: list[Any] = []
    withheld: dict[str, list[str]] = {}
    for tool in listed:
        func = getattr(tool, "func", None)
        name = str(getattr(tool, "name", "") or "<unnamed>")
        if _gate_routed(func):
            if _catalog_refuses(name):
                withheld.setdefault(REASON_CATALOG_NOT_READ_ONLY, []).append(name)
            else:
                kept.append(tool)
        elif bool(getattr(func, READ_ONLY_ATTR, False)):
            kept.append(tool)
        else:
            withheld.setdefault(REASON_NOT_DECLARED_READ_ONLY, []).append(name)
    for reason, names in withheld.items():
        trace.event(
            "SIDE-SESSION",
            "side_session_tools_withheld session=%s reason=%s tools=%s",
            getattr(session, "id", ""),
            reason,
            ",".join(sorted(names)),
        )
    return kept


__all__ = [
    "REASON_CATALOG_NOT_READ_ONLY",
    "REASON_NOT_DECLARED_READ_ONLY",
    "restrict_tools_to_session_posture",
]
