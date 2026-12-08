"""Tell a session when other callers used a shared server's state-changing tools.

One connector server serves every session of a workspace folder (MI1,
:mod:`clio_agent.tools.namespace_instances`): a parent and its subagents, and two
conversations, act on one app. CLIO orders nothing between them and blocks nothing;
the app orders its own commands. What a session cannot see is that someone else acted
on the app after it last looked, so what it read may be stale.

This module records, per server instance (its MI1 key, which a superseded server and
its successor share), each call to a tool not declared read-only
(:func:`clio_agent.tools.catalog.annotations_are_read_only`: a tool without hints
counts), and gives a session's next direct call a note naming the other callers' calls
since its previous direct call there (typed :data:`MCP_SERVER_CHANGED_BY_OTHER_SESSION`).
A session's first call sets where it starts; a ``run_code`` script's calls are recorded
but not noted (the script reads values, the model reads what it prints), so the model's
next direct call there gets the note. The model decides what the note means.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from typing import Any

from clio_agent.runtime import trace

__all__ = ["MCP_SERVER_CHANGED_BY_OTHER_SESSION", "Watch", "begin", "note"]

#: Typed reason on the note and its trace event.
MCP_SERVER_CHANGED_BY_OTHER_SESSION = "mcp_server_changed_by_other_session"
#: State-changing calls kept per server; older ones are counted, not named.
_KEPT = 256
#: Sessions whose place is kept per server.
_SESSIONS = 1024

_LOCK = threading.Lock()


@dataclass(frozen=True)
class _Call:
    seq: int
    session: str
    root: str
    tool: str
    at: float


class _Server:
    def __init__(self) -> None:
        self.seq = 0
        self.calls: deque[_Call] = deque(maxlen=_KEPT)
        #: Each session's place: the last call it has been told about.
        self.seen: OrderedDict[str, int] = OrderedDict()


_SERVERS: dict[tuple[str, ...], _Server] = {}


@dataclass(frozen=True)
class Watch:
    """One call's place in its server's record, from :func:`begin`."""

    key: tuple[str, ...]
    session: str
    root: str
    direct: bool


def _annotations(tool: Any) -> Any:
    annotations = getattr(tool, "annotations", None)
    if annotations is None and isinstance(tool, dict):
        annotations = tool.get("annotations")
    if annotations is not None and hasattr(annotations, "model_dump"):
        annotations = annotations.model_dump(by_alias=True, exclude_none=True)
    return annotations


def begin(proxy: Any, name: str, tool: Any) -> Watch | None:
    """Record a call through ``proxy`` (a connector's server) before it is sent.

    ``tool`` is the listed tool, whose annotations say whether the call can change the
    server's state. ``None`` when ``proxy`` is not a tracked connector server.
    """
    from clio_agent.tools.caller_scope import CALLER_META_KEY, caller_meta  # noqa: PLC0415
    from clio_agent.tools.catalog import annotations_are_read_only  # noqa: PLC0415

    key = getattr(proxy, "_clio_instance_key", None) if proxy is not None else None
    if not isinstance(key, tuple):
        return None
    caller = (caller_meta() or {}).get(CALLER_META_KEY) or {}
    session, root = str(caller.get("session") or ""), str(caller.get("root") or "")
    watch = Watch(key, session, root, caller.get("via") == "direct")
    with _LOCK:
        server = _SERVERS.setdefault(key, _Server())
        if session and session not in server.seen:
            server.seen[session] = server.seq
            while len(server.seen) > _SESSIONS:
                server.seen.popitem(last=False)
        if not annotations_are_read_only(_annotations(tool)):
            server.seq += 1
            server.calls.append(_Call(server.seq, session, root, name, time.monotonic()))
    return watch


def _who(call: _Call, watch: Watch) -> str:
    if not call.session:
        return "a caller outside any turn (an app view)"
    if call.root and call.root == watch.root:
        return f"session {call.session} (your task tree)"
    return f"session {call.session} (another conversation)"


def note(watch: Watch | None, namespace: str) -> str:
    """The note to put before ``watch``'s direct call result ("" when there is none)."""
    if watch is None or not watch.session or not watch.direct:
        return ""
    with _LOCK:
        server = _SERVERS.get(watch.key)
        if server is None:
            return ""
        since = server.seen.get(watch.session, server.seq)
        server.seen[watch.session] = server.seq
        server.seen.move_to_end(watch.session)
        others = [c for c in server.calls if c.seq > since and c.session != watch.session]
        unkept = max(0, (server.calls[0].seq - since - 1) if server.calls else 0)
    if not others:
        return ""
    by_caller: dict[str, dict[str, int]] = {}
    for call in others:
        tools = by_caller.setdefault(_who(call, watch), {})
        tools[call.tool] = tools.get(call.tool, 0) + 1
    parts = [
        f"{who}: "
        + ", ".join(f"{tool} x{count}" if count > 1 else tool for tool, count in tools.items())
        for who, tools in by_caller.items()
    ]
    ago = time.monotonic() - others[-1].at
    older = f" and {unkept} older calls" if unkept else ""
    trace.event(
        "TOOLS",
        "%s namespace=%s session=%s calls=%d callers=%d",
        MCP_SERVER_CHANGED_BY_OTHER_SESSION,
        namespace,
        watch.session,
        len(others) + unkept,
        len(by_caller),
    )
    return (
        f"({MCP_SERVER_CHANGED_BY_OTHER_SESSION}) Since your previous {namespace} call, "
        f"other callers used {namespace} tools that can change its state: "
        f"{'; '.join(parts)}{older} (latest {ago:.0f} s ago). Its state may differ from "
        "what you last read.\n\n"
    )
