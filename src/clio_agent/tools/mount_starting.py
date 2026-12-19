"""A conversation's MCP servers that are still starting, for the agent's tool search.

Servers are prepared in the background so a turn never waits for them
(:mod:`clio_agent.gact.mcp_background_prepare`). While one is still being provisioned,
launched or connected, its tools are in the deferred catalog only when their definitions
were known beforehand (a cached listing, a connector's last listing, a shipped contract or
a plugin's ``tools.json``). A search made in that window would otherwise answer from a
catalog that is not yet whole, and the agent would read "no such tool" where the truth is
"not started yet".

:func:`starting` reports those servers from the recorded preparation state, and
:func:`note` words it. Nothing here decides for the agent: it states what is starting,
whether its tools can be searched yet, and that a call to a tool of such a server waits
for it.
"""

from __future__ import annotations

from collections.abc import Callable, Iterable, Sequence
from typing import Any

__all__ = ["note", "starting", "unlisted", "wait_for_unlisted"]


def starting(
    servers: Iterable[str],
    has_definitions: Callable[[str], bool],
    *,
    state: Callable[[str], dict[str, Any] | None] | None = None,
) -> list[dict[str, Any]]:
    """Each of ``servers`` whose preparation is in progress, with its phase.

    ``has_definitions(server)`` says whether the server's tools are already known to this
    conversation, which is what makes them searchable before it is up.
    """

    if state is None:
        from clio_agent.tools.mcp_prepare import preparation_state  # noqa: PLC0415

        state = preparation_state
    from clio_agent.tools.mcp_prepare import PREPARING  # noqa: PLC0415

    rows: list[dict[str, Any]] = []
    for server in sorted(set(servers)):
        row = state(server) or {}
        if row.get("state") != PREPARING:
            continue
        rows.append(
            {
                "server": server,
                "phase": str(row.get("phase") or ""),
                "elapsed_s": row.get("elapsed_s"),
                "tools_searchable": bool(has_definitions(server)),
            }
        )
    return rows


def unlisted(rows: Sequence[dict[str, Any]]) -> list[str]:
    """The starting servers whose tools cannot be searched yet."""

    return [str(row["server"]) for row in rows if not row.get("tools_searchable")]


def wait_for_unlisted(rows: Sequence[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """Wait for the starting servers that have no known tool list; their state afterwards.

    A search cannot read tools that nothing has listed, so it waits for the servers that
    could hold a match, for as long as a provision is allowed to take
    (:func:`clio_agent.tools.mcp_prepare.provision_max_wait_s`). It ends as soon as none
    of them is still preparing.
    """

    names = unlisted(rows)
    if not names:
        return {}
    from clio_agent.tools import mcp_prepare  # noqa: PLC0415

    return mcp_prepare.wait_for_namespaces(names, mcp_prepare.provision_max_wait_s())


def note(rows: Sequence[dict[str, Any]]) -> str:
    """What the agent reads about servers still starting; empty when there are none."""

    if not rows:
        return ""
    waiting = unlisted(rows)
    known = [str(row["server"]) for row in rows if row.get("tools_searchable")]
    parts: list[str] = []
    if waiting:
        phases = ", ".join(
            f"{row['server']} ({row['phase'] or 'starting'})"
            for row in rows
            if not row.get("tools_searchable")
        )
        parts.append(
            f"Still starting in this conversation, with tools that are not listed yet: "
            f"{phases}. This result does not cover them: a tool you expected from one of "
            "them is not missing, it is not searchable yet. Search again when it has started."
        )
    if known:
        parts.append(
            f"Still starting, with tools already listed: {', '.join(known)}. A call to one "
            "of their tools waits until the server is up."
        )
    return " ".join(parts)
