"""One ask for the destinations of one UDP association that wait for the person together.

A hole punch or an ICE check sends to several candidate addresses at once (a peer's private
addresses, then its public one), and each private one needs the person's consent. Asking about
each would put a burst of near-identical questions in front of the person, one after another.
The chokepoint names the association a destination belongs to (``EgressRecord.group``), and
the destinations of one association that wait at the same time share one ``network_egress``
ask: the first opens it, and each one that arrives while it is still open is added to the list
the person sees. The answer covers every listed destination (held answers and an "Allow for
this workspace" policy cover each host). A destination that arrives after the answer gets a new
ask. Nothing here decides: each destination still reaches the person unless a policy or a held
answer already covers it, exactly as a single one would.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from clio_agent.gact.runtime.permission_actions import allows

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.runtime.net_chokepoint import EgressRecord

#: Destinations one ask lists. Beyond it a further destination is refused with a typed reason
#: rather than covered by an answer the person never saw it in.
MAX_LISTED = 64
ADDED, LISTED, FULL = "added", "listed", "full"


def prompt_key(
    workspace_id: str, host: str, rec: "EgressRecord", session: str = ""
) -> tuple[str, str]:
    """The key concurrent asks coalesce on: the association, else the host as asked in
    ``session``, so one conversation never waits on an ask shown in another."""
    group = str(getattr(rec, "group", "") or "")
    return (workspace_id, f"udp:{group}") if group else (workspace_id, f"{session}|{host}")


def reusable(prompt: Mapping[str, Any] | None, rec: "EgressRecord") -> bool:
    """Whether a destination may join ``prompt``: an association's answered ask is closed, so
    a later destination is asked about anew rather than covered by an answer given without it."""
    if prompt is None:
        return False
    return not getattr(rec, "group", "") or prompt["row"].get("status") == "pending"


def join(row: dict[str, Any], rec: "EgressRecord", host: str) -> str:
    """List ``rec``'s destination on an association's ask (:data:`ADDED`), or report it is
    already listed (:data:`LISTED`) or the ask lists no more (:data:`FULL`).

    The list is replaced, never mutated, so a reader serializing the row sees either version.
    """
    args = row["tool_call"]["input"]
    listed = list(args.get("destinations") or [])
    entry = {"host": host, "port": int(rec.port or 0), "network": rec.network}
    if entry in listed:
        return LISTED
    if len(listed) >= MAX_LISTED:
        return FULL
    listed.append(entry)
    args["destinations"] = listed
    first, more = listed[0], len(listed) - 1
    on_port = "" if first["port"] in (80, 443) else f" on port {first['port']}"
    also = f" and {more} more address{'es' if more > 1 else ''}" if more else ""
    row["title"] = f"Connect to {first['host']}{on_port}{also}"
    row["summary"] = "UDP egress to " + ", ".join(_described(d) for d in listed) + " requested"
    return ADDED


def _described(destination: Mapping[str, Any]) -> str:
    kind = f" ({destination['network']} address)" if destination.get("network") else ""
    return f"{destination['host']}:{destination['port']}{kind}"


def listed_hosts(args: Mapping[str, Any]) -> list[str]:
    """Every host an ask covers: its own ``host`` and each listed destination's, in order."""
    hosts: list[str] = []
    for value in [args.get("host"), *(d.get("host") for d in args.get("destinations") or [])]:
        host = value.strip().lower() if isinstance(value, str) else ""
        if host and host not in hosts:
            hosts.append(host)
    return hosts


def hold_answer(
    app: "FastAPI", workspace_id: str, row: Mapping[str, Any], host: str, port: int, write: bool
) -> None:
    """Hold the person's answer (:mod:`egress_holds`) for every destination the ask covered."""
    from clio_agent.gact.runtime import egress_holds  # noqa: PLC0415

    action = str(row.get("action") or "deny")
    session_id = str(row.get("session_id") or "")
    args = row.get("tool_call", {}).get("input") or {}
    covered = [(d["host"], int(d["port"])) for d in args.get("destinations") or []]
    for dest_host, dest_port in covered or [(host, port)]:
        if action in {"allow", "allow_session"}:
            egress_holds.hold_allow(
                app,
                workspace_id,
                dest_host,
                dest_port,
                write,
                session_id,
                for_session=action == "allow_session",
            )
        elif not allows(action):
            egress_holds.hold_denial(app, workspace_id, dest_host, write, session_id)


__all__ = ["ADDED", "FULL", "LISTED", "MAX_LISTED", "hold_answer", "join", "listed_hosts"]
