"""Which hosts one run may reach: its own list, and what happens where nobody can be asked.

A session may carry ``sandbox.network`` (:mod:`clio_agent.gact.session_settings`),
``{"allow": ["pypi.org", "github.com:22"]}``: the only hosts its session tree reaches. An
empty list allows none. The list narrows what the workspace allows and never widens it: a
person's rule that denies a host still does, and one that asks about it is a refusal in a
run nobody watches. What it does stand in for is a question no rule asks: a workspace in
deny mode asks about every host without a rule, and a listed one is answered already.

An unattended run (:mod:`clio_agent.gact.unattended`) never waits for an answer: where a
person would be asked, the connection is refused at once.

Every refusal here has the typed reason :data:`EGRESS_NOT_ALLOWED`, which the agent reads
in the tool's result.

What the list covers, by who opens the connection:

* **A program CLIO starts** (a shell command, a ``run_code`` script, an MCP server) reaches
  the network through CLIO's proxy (:mod:`clio_agent.runtime.net_chokepoint`), which asks
  :func:`verdict`. A command and a script have a proxy port of their own. An MCP server
  serves every conversation of its workspace, so a connection of its counts as made for
  each conversation with a call running on it: the strictest list decides. Whether a
  program can go around the proxy depends on the machine's fence (:func:`enforcement`).
* **CLIO's own server** opens the connections of web search and fetch and of the literature
  tools (:func:`refusal`, asked by :mod:`clio_agent.search.http` before each request,
  redirects included), of the browser's pages (:mod:`clio_agent.gact.browser.host_gate`)
  and of MCP servers given by address (:func:`refused_tool`). Tools whose hosts CLIO cannot
  know before they connect (:data:`_DIALS`) are refused to a run with a list.

The model's own traffic is under none of these rules.
"""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

if TYPE_CHECKING:
    from clio_agent.runtime.net_chokepoint import EgressRecord

NETWORK_KEY = "sandbox.network"
#: The typed reason of every refusal made here.
EGRESS_NOT_ALLOWED = "egress_not_allowed"

#: How the machine's fence holds a program to the rule: its connections have no other way
#: out (``proxy``, ``proxy-external``: except to this machine's own ports), only a program
#: that honours the proxy variables obeys (``env-cooperative``), or nothing does (``none``).
ENFORCED = frozenset({"proxy", "proxy-external"})

#: CLIO's own tools that connect from the server without naming their host first, and the
#: hosts where they are known: with none, a run with a list does not get the tool.
_PYPI = ("pypi.org", "files.pythonhosted.org")
_DIALS: dict[str, tuple[str, ...]] = {
    "get_weather_forecast": ("geocoding-api.open-meteo.com", "api.open-meteo.com"),
    "manage_runtime_package": _PYPI,
    "deploy_remote_clio": (),
    "run_remote_clio_turn": (),
    "stop_remote_clio": (),
    "connected_data_search_ndp": (),
    "connected_data_ndp_organizations": (),
    "connected_data_ndp_tiles_covering": (),
    "connected_data_ndp_endpoint_connect": (),
    "connected_data_ndp_endpoint_operations": (),
    "connected_data_ndp_endpoint_request": (),
    "connected_data_ndp_upload_artifact": (),
}
#: The same for one connected source, unless that source is a folder of this machine.
_SOURCE_DIALS = frozenset(
    {
        "connected_data_connect",
        "connected_data_open",
        "connected_data_write",
        "connected_data_index",
        "connected_data_download",
        "knowledge_open",
        "knowledge_create",
        "knowledge_edit",
    }
)
_LOCAL_SOURCES = frozenset({"local", "obsidian"})

_HOST = re.compile(r"[a-z0-9*]([a-z0-9*._-]*[a-z0-9*])?")


# --------------------------------------------------------------------------- #
# the setting
# --------------------------------------------------------------------------- #


def _host(raw: Any) -> str:
    """One entry of the list: ``host``, ``*.host`` or ``host:port``, in lower case.

    Raises:
        ValueError: It is a URL, a path or no host at all.
    """

    from clio_agent.gact.runtime.grant_resolver import host_pattern_port  # noqa: PLC0415

    text = raw.strip().lower() if isinstance(raw, str) else ""
    if "/" in text:
        raise ValueError(f"{raw!r} is an address; give the host alone, such as pypi.org")
    host, port = host_pattern_port(text)
    # An IPv6 address is written alone, or in brackets with a port.
    if not (_HOST.fullmatch(host) or re.fullmatch(r"[0-9a-f:.]*:[0-9a-f:.]*", host)):
        raise ValueError(f"{raw!r} is not a host name")
    if port is not None and not 0 < port < 65536:
        raise ValueError(f"{raw!r}: a port is from 1 to 65535")
    return text


def check_network(value: Any, _unattended: bool) -> dict[str, list[str]]:
    """``value`` as the setting to keep: ``{"allow": [host, ...]}``."""

    hosts = value.get("allow") if isinstance(value, Mapping) and set(value) == {"allow"} else None
    if isinstance(hosts, str) or not isinstance(hosts, Sequence):
        raise ValueError('takes {"allow": [host, ...]}; an empty list allows none')
    return {"allow": list(dict.fromkeys(_host(raw) for raw in hosts))}


def allowed_hosts(app: Any, session_id: str) -> list[str] | None:
    """The hosts ``session_id``'s run lists; ``None`` when it has no list."""

    from clio_agent.gact.session_settings import session_value  # noqa: PLC0415

    if app is None or not session_id or app.state.sessions.get(session_id) is None:
        return None
    value = session_value(NETWORK_KEY, session_id=session_id, app=app)
    return None if value is None else list(value["allow"])


def covers(hosts: Sequence[str], host: str, port: int) -> bool:
    """Whether ``hosts`` names ``host`` on ``port`` (an entry without a port: any port)."""

    from clio_agent.gact.runtime.grant_resolver import host_pattern_port  # noqa: PLC0415

    name = host.strip().strip("[]").lower().rstrip(".")
    for entry in hosts:
        pattern, only = host_pattern_port(entry)
        if fnmatch.fnmatchcase(name, pattern.strip("[]")) and only in (None, port):
            return True
    return False


# --------------------------------------------------------------------------- #
# the decision
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class Verdict:
    """What the runs behind a connection say about its host."""

    #: One of them does not allow it.
    refused: bool = False
    #: Every one of them lists it.
    listed: bool = False
    #: One of them has nobody to ask.
    unattended: bool = False
    #: The conversation a refusal is recorded with.
    session_id: str = ""


def _conversations(record: EgressRecord) -> list[str]:
    """The conversations a program's connection counts as made for."""

    from clio_agent.runtime import egress_origin, net_refusals  # noqa: PLC0415

    using = {session for _started, session, _root in net_refusals.callers(record.child_id)}
    origin, _why = egress_origin.caused_by(record.child_id, record.group)
    if origin is not None:
        using.add(origin.session)
    return sorted(using)


def verdict(app: Any, record: EgressRecord) -> Verdict:
    """What the runs behind ``record``'s connection say, before any other rule."""

    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    sessions = _conversations(record)
    unattended = next((sid for sid in sessions if is_unattended(app, sid)), "")
    lists = {sid: allowed_hosts(app, sid) for sid in sessions}
    for sid, hosts in lists.items():
        if hosts is not None and not covers(hosts, record.host, int(record.port or 0)):
            return Verdict(refused=True, unattended=bool(unattended), session_id=sid)
    return Verdict(
        listed=bool(lists) and all(hosts is not None for hosts in lists.values()),
        unattended=bool(unattended),
        session_id=unattended,
    )


def without_asking(app: Any, record: EgressRecord, *, asked_of: str, rule: bool) -> str:
    """The answer to a question about ``record``'s host that no person is asked.

    Args:
        app: The running application.
        record: The connection.
        asked_of: The conversation that would hear the question.
        rule: A person's own rule says to ask about this host.

    Returns:
        ``allow`` for a listed host no rule asks about, ``""`` when a person is to be asked, and
        where nobody is there what the setting says (:func:`answer_alone`).
    """

    says = verdict(app, record)
    if says.listed and not rule:
        return "allow"
    asking = says.session_id if says.unattended else asked_of
    return answer_alone(app, asking, record.host, int(record.port or 0))


def answer_alone(app: Any, session_id: str, host: str, port: int) -> str:
    """``allow`` or ``deny`` for a host a person would be asked about where nobody is there
    (:mod:`clio_agent.gact.unattended_trust`), and ``""`` where one is asked.

    CLIO's own service stays closed whatever the setting says."""

    from clio.settings import UnattendedTrust  # noqa: PLC0415
    from clio_agent.gact import unattended_trust  # noqa: PLC0415
    from clio_agent.gact.views.hosts import is_clio  # noqa: PLC0415

    name = host.strip().lower()
    entry = name if not port or port == 443 else f"{name}:{port}"
    if ":" not in name and is_clio(entry) and unattended_trust.nobody_there(app, session_id):
        return "deny"
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.network, entry, f"Connect to {entry}?"
    )
    answer = unattended_trust.answer_alone(app, session_id, about)
    if answer is UnattendedTrust.ask:
        return ""
    return "allow" if answer is UnattendedTrust.accept else "deny"


# --------------------------------------------------------------------------- #
# connections CLIO's own server opens
# --------------------------------------------------------------------------- #


def _channel(app: Any, session_id: str) -> str:
    """The name the server's own connections for ``session_id`` have at the gate."""

    from clio_agent.gact.unattended import run_root  # noqa: PLC0415
    from clio_agent.runtime import egress_origin  # noqa: PLC0415

    channel = f"server_{session_id}"
    root = run_root(app, session_id)
    egress_origin.opened(channel, session_id, root.id if root is not None else session_id)
    return channel


def refusal(app: Any, session_id: str, host: str, port: int) -> str:
    """Why ``session_id`` may not have the server connect to ``host``; ``""`` when it may.

    The same decision as for a program CLIO starts, by the same function, so a person's
    rules, deny mode and the run's list hold here too. It waits when it asks a person, so
    call it off the event loop.
    """

    from datetime import datetime, timezone  # noqa: PLC0415

    from clio_agent.gact.runtime.grants import _egress_gate_decision  # noqa: PLC0415
    from clio_agent.runtime.net_chokepoint import EgressRecord  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    workspace = app.state.workspaces.get(getattr(session, "workspace_id", "") or "")
    record = EgressRecord(
        child_id=_channel(app, session_id),
        host=host,
        port=port,
        resolved_ip="",
        transport="connect",
        mechanism="",
        workspace_root=str(getattr(workspace, "root_path", "") or ""),
        at=datetime.now(timezone.utc).isoformat(),
        # A question ends with the turn whose tool asked it.
        alive=lambda: app.state.turn_runner.busy(session_id),
    )
    decision = _egress_gate_decision(app, record)
    if decision != "deny":
        return ""
    reason = str(getattr(decision, "reason", "") or EGRESS_NOT_ALLOWED)
    return refusal_text(host, reason)


def refusal_text(host: str, reason: str = EGRESS_NOT_ALLOWED) -> str:
    """What the agent reads for a refused ``host``."""

    from clio_agent.runtime.net_refusals import phrase  # noqa: PLC0415

    return f"{reason}: {host}: {phrase(reason)}"


def current_refusal(host: str, port: int) -> str:
    """:func:`refusal` for the conversation in context; ``""`` outside any conversation."""

    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    session_id = context.active_session_id() or context.active_tool_session_id()
    if app is None or not session_id:
        return ""
    return refusal(app, session_id, host, port)


def _port(url: str) -> tuple[str, int]:
    parts = urlsplit(url)
    return parts.hostname or "", parts.port or (80 if parts.scheme == "http" else 443)


def _server_address(app: Any, name: str) -> tuple[str, bool]:
    """The address of the MCP server that serves tool ``name`` (``""``: it is a program CLIO
    starts, or no server's), and whether a person let that program run outside the sandbox."""

    from clio_agent.connectors import outside_sandbox  # noqa: PLC0415
    from clio_agent.gact.connector_rebind import _executors  # noqa: PLC0415
    from clio_agent.tools.gateway import _namespace_of  # noqa: PLC0415

    agent = getattr(app.state, "agent", None)
    namespace = _namespace_of(name)
    for _root, executor in _executors(agent) if agent is not None else ():
        specs = getattr(executor, "_clio_namespace_specs", None)
        spec = specs.get(namespace) if isinstance(specs, dict) else None
        if spec is not None:
            connector = str(getattr(spec, "connector", "") or "")
            outside = bool(connector) and outside_sandbox.allowed(connector)
            return str(getattr(spec, "url", "") or ""), outside
    return "", False


def _remote_source(args: Mapping[str, Any]) -> bool:
    """Whether a connected-data call is about a source off this machine."""

    from clio_agent.runtime.storage_access import source_providers  # noqa: PLC0415

    provider = str(args.get("provider") or "")
    known = provider or source_providers().get(str(args.get("source_id") or ""), "")
    return known not in _LOCAL_SOURCES


def refused_tool(app: Any, session_id: str, name: str, args: Mapping[str, Any]) -> str:
    """Why ``session_id`` may not call tool ``name``, for the network it would use.

    ``""`` for a tool that uses none, or whose connections are decided as they are opened.
    """

    hosts: tuple[tuple[str, int], ...] = ()
    unknown = False
    if name in _DIALS:
        hosts = tuple((host, 443) for host in _DIALS[name])
        unknown = not hosts
    elif name in _SOURCE_DIALS:
        unknown = _remote_source(args)
    else:
        address, outside = _server_address(app, name)
        if address:
            hosts = (_port(address),)
        elif outside and allowed_hosts(app, session_id) is not None:
            return (
                f"{EGRESS_NOT_ALLOWED}: {name} is served by a program that runs outside CLIO's "
                "sandbox, so this run's network list cannot be applied to it. Go on without it."
            )
    if unknown and allowed_hosts(app, session_id) is not None:
        return (
            f"{EGRESS_NOT_ALLOWED}: {name} connects to hosts CLIO does not know beforehand, and "
            "this run may reach only the hosts it lists. Go on without it."
        )
    for host, port in hosts:
        if refused := refusal(app, session_id, host, port):
            return refused
    return ""


def browser_decision(
    app: Any, session_id: str, host: str, decision: str, port: int | None = None
) -> str:
    """A page's host for ``session_id``, given what the person's rules say of it.

    ``port`` is the page's own port: an entry of the run's list that names a port
    (``127.0.0.1:9321``) covers that port only. Without it, the web's two ports are tried.

    ``decision`` is ``allow``, ``deny``, ``ask`` or ``""`` (no rule: ask). The answer is the same
    unless the run has a list, or nobody is there: a host any program of the run may reach is
    then allowed. What is left to ask gets :func:`answer_alone` first.
    """

    from clio_agent.gact.runtime.grants import workspace_deny_mode  # noqa: PLC0415
    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    hosts = allowed_hosts(app, session_id)
    ports = (port,) if port else (443, 80)
    if hosts is not None and not any(covers(hosts, host, each) for each in ports):
        return "deny"
    if decision == "" and hosts is not None:
        return "allow"
    if decision or not is_unattended(app, session_id):
        return decision
    from clio_agent.gact.browser.failures import private_address  # noqa: PLC0415

    workspace_id = str(getattr(app.state.sessions.get(session_id), "workspace_id", "") or "")
    open_ = not workspace_deny_mode(app, workspace_id) and not private_address(host)
    return "allow" if open_ else decision


# --------------------------------------------------------------------------- #
# what this machine does about it
# --------------------------------------------------------------------------- #


def enforcement() -> dict[str, Any]:
    """Whether a program CLIO starts can go around the network rules here.

    Returns:
        ``{"enforced": bool, "mechanism": "proxy" | "proxy-external" | "env-cooperative" |
        "none"}``. CLIO's own tools obey the rules whatever it says.
    """

    from clio_agent.runtime import sandbox  # noqa: PLC0415

    state = sandbox.current_state()
    active = state is not None and state.active
    mechanism = str(state.details.get("net_enforcement") or "none") if state and active else "none"
    return {"enforced": mechanism in ENFORCED, "mechanism": mechanism}


__all__ = [
    "EGRESS_NOT_ALLOWED",
    "NETWORK_KEY",
    "Verdict",
    "allowed_hosts",
    "answer_alone",
    "browser_decision",
    "check_network",
    "covers",
    "current_refusal",
    "enforcement",
    "refusal",
    "refusal_text",
    "refused_tool",
    "verdict",
    "without_asking",
]
