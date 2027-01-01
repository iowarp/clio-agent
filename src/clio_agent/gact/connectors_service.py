"""Connectors as the API serves them: state in words, setup, enabling (CN1 to CN10).

A connector's state for the person is one of (CN3):

* ``needs``: a required value or secret is empty, or its sign-in has no account;
  ``state.needs`` names the missing keys. An optional empty need never holds a
  connector here.
* ``starting``: CLIO is checking its server now (a first start can fetch and build it
  for minutes); ``state.reason`` says for how long, and whether the server has stalled
  (no work and no answer for a whole window). A check has no time limit of its own.
* ``unreachable``: CLIO started or called its server and it failed (it exited, or
  answered with an error); ``state.reason`` is that failure, in words.
* ``ready``: nothing is missing and, when enabled, its server listed its tools.

A disabled connector is not started: its state says only what is missing.

Enabling a connector installs and readies it and nothing more (CN10 *Amended*): it
reaches a conversation only when the person adds its plugin there (``plugin_ref``,
:mod:`.connector_follow`).

Changing anything (enable, disable, a value, a secret) is applied at once (CN7):
the saved connection is rewritten, configuration-dependent fleets rebuild for new
turns, the connector's namespace is rebound in the fleets running now
(:mod:`.connector_rebind`), its server is checked again, the open conversations that
have its plugin follow (:mod:`.connector_follow`), and ``connector.changed`` is
published.
"""

from __future__ import annotations

import asyncio
import functools
import hashlib
import json
import re
import time
from collections.abc import Coroutine, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from urllib.parse import urlsplit

from clio_agent.connectors import (
    desktop_availability,
    listing,
    materialize,
    outside_sandbox,
    secrets,
    shared_sandbox,
    state,
)
from clio_agent.connectors import entries as entries_mod
from clio_agent.connectors import refresh as saved_copy
from clio_agent.connectors.entries import Entry, Need
from clio_agent.connectors.overlay import value_problem
from clio_agent.gact.events import Event
from clio_agent.runtime import trace
from clio_agent.runtime.certificates import tls_context


class ConnectorError(ValueError):
    """A typed refusal the routes and the native tool return."""

    def __init__(self, code: str, message: str, status: int = 422) -> None:
        super().__init__(message)
        self.code = code
        self.status = status


def entry(connector_id: str) -> Entry:
    found = state.all_entries().get(connector_id)
    if found is None:
        raise ConnectorError("connector_not_found", f"No connector {connector_id!r}", 404)
    return found


# ------------------------------------------------------------------ needs


def _sign_in_storage(found: Entry, values: Mapping[str, str]) -> Any:
    from clio_agent.tools.mcp_durable_oauth import DurableFileTokenStorage  # noqa: PLC0415

    url = materialize.resolved(found, values).get("url") or ""
    return DurableFileTokenStorage(str(url), connection_id=found.id)


def has_value(found: Entry, choice: state.Choice, need: Need) -> bool:
    if need.kind == "secret":
        return need.key in choice.given or secrets.has(found.id, need.key)
    if need.kind == "sign-in":
        return _sign_in_storage(found, choice.values).has_tokens()
    return bool(materialize.need_value(found, choice.values, need.key))


def missing(found: Entry, choice: state.Choice) -> list[Need]:
    """Required needs with no value, secret or account (optional ones never count)."""

    return [need for need in found.needs if need.required and not has_value(found, choice, need)]


def need_row(found: Entry, choice: state.Choice, need: Need) -> dict[str, Any]:
    value = None
    if need.kind in {"address", "value"}:
        value = choice.values.get(need.key)
    return {
        "key": need.key,
        "kind": need.kind,
        "label": need.label,
        "help": need.help,
        "required": need.required,
        "agent_settable": need.agent_settable,
        "default": need.default,
        "options": list(need.options),
        "group": need.group or None,
        "value": value,
        "has_value": has_value(found, choice, need),
    }


# -------------------------------------------------------------- connection


def saved_connection(connector_id: str) -> dict[str, Any] | None:
    from clio_agent.gact.mcp_user_configuration import get_user_mcp_server  # noqa: PLC0415

    saved = get_user_mcp_server(connector_id)
    return saved if saved and saved.get(materialize.CONNECTOR_KEY) == connector_id else None


def save_connection(found: Entry, choice: state.Choice) -> dict[str, Any]:
    """Write the connector's saved connection (a sign-in's own auth block is kept).

    It is the template (every need a placeholder, CV-D2): each conversation fills it
    with its own values over the defaults when its servers are resolved.
    """

    from clio_agent.gact.mcp_user_configuration import (  # noqa: PLC0415
        get_user_mcp_server,
        set_user_mcp_server,
    )

    declared = materialize.declaration(found)
    previous = get_user_mcp_server(found.id) or {}
    if previous and previous.get(materialize.CONNECTOR_KEY) != found.id:
        raise ConnectorError(
            "connection_name_taken",
            f"A saved connection named {found.id!r} already exists. Remove it first.",
            409,
        )
    if declared.get("auth") and previous.get("auth") and previous.get("url") == declared["url"]:
        declared["auth"] = previous["auth"]
    return set_user_mcp_server(found.id, declared, label=found.name)


# ------------------------------------------------------------------ probes


def _probes(app: Any) -> dict[str, dict[str, Any]]:
    probes = getattr(app.state, "connector_probes", None)
    if probes is None:
        probes = app.state.connector_probes = {}
    return probes


@dataclass
class _Check:
    """A check in flight: never a verdict, it reads as ``starting`` until it ends."""

    task: asyncio.Future[dict[str, Any]] = field(init=False)
    started: float = field(default_factory=time.monotonic)
    #: The same start on the wall clock, so a client counts the time itself.
    started_wall: float = field(default_factory=time.time)
    #: When its server last went a whole window with no work and no answer; cleared
    #: when it works again.
    stalled_at: float | None = None


def _flights(app: Any) -> dict[tuple[str, str], _Check]:
    flights = getattr(app.state, "connector_probe_flights", None)
    if flights is None:
        flights = app.state.connector_probe_flights = {}
    return flights


def _probe_key(found: Entry, choice: state.Choice) -> str:
    declared = materialize.resolved(found, choice.values)
    stored = secrets.values(found.id)
    material = {
        "declaration": declared,
        "secrets": hashlib.sha256(json.dumps(stored, sort_keys=True).encode()).hexdigest(),
        "signed_in": any(n.kind == "sign-in" for n in found.needs)
        and _sign_in_storage(found, choice.values).has_tokens(),
    }
    return hashlib.sha256(json.dumps(material, sort_keys=True).encode()).hexdigest()


_REFUSED = re.compile(r"connect(ion)? ?(error|refused)|all connection attempts failed", re.I)


def unreachable_reason(found: Entry, declared: Mapping[str, Any], detail: str) -> str:
    """Why a server did not answer, in words (AQ4)."""

    where = str(declared.get("url") or declared.get("command") or found.name)
    if declared.get("url"):
        parts = urlsplit(where)
        where = f"{parts.scheme}://{parts.netloc}{parts.path}"
    if _REFUSED.search(detail):
        return f"Nothing answered at {where}: the connection was refused."
    if "name or service not known" in detail.lower() or "nodename" in detail.lower():
        return f"The address {where} could not be found."
    if len(detail) > 800:  # a server's own error ends its output: keep what failed and why
        detail = f"{detail[:240]} … {detail[-560:]}"
    return f"{found.name} could not be started or reached: {detail}"


def unreachable_error(
    found: Entry,
    declared: Mapping[str, Any],
    detail: str,
    structured: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Structured ``{message, code, detail, exit_code?, stderr?}`` for an unreachable connector."""

    where = str(declared.get("url") or declared.get("command") or found.name)
    if declared.get("url"):
        parts = urlsplit(where)
        where = f"{parts.scheme}://{parts.netloc}{parts.path}"
    code = str((structured or {}).get("code") or "")
    raw_detail = str((structured or {}).get("detail") or detail)
    extras: dict[str, Any] = {}
    if structured:
        if isinstance(structured.get("exit_code"), int):
            extras["exit_code"] = structured["exit_code"]
        stderr_text = str(structured.get("stderr") or "").strip()
        if stderr_text:
            extras["stderr"] = stderr_text
    if _REFUSED.search(detail):
        return {
            "message": f"Nothing answered at {where}: the connection was refused.",
            "code": code or "connection_refused",
            "detail": raw_detail,
            **extras,
        }
    if "name or service not known" in detail.lower() or "nodename" in detail.lower():
        return {
            "message": f"The address {where} could not be found.",
            "code": code or "dns_not_found",
            "detail": raw_detail,
            **extras,
        }
    if structured and str(structured.get("message") or "").strip():
        message = str(structured["message"]).strip()
        from clio_agent.tools import start_failure  # noqa: PLC0415

        if (
            code == start_failure.LAUNCHER_MISSING_CODE
            and found.requires
            and start_failure.names_a_path(raw_detail)
        ):  # DC5: a path that names no file is followed by the entry's own words
            message = f"{message} {found.requires}"
        return {
            "message": message,
            "code": code,
            "detail": raw_detail,
            **extras,
        }
    return {
        "message": unreachable_reason(found, declared, detail),
        "code": code,
        "detail": raw_detail,
        **extras,
    }


def _fleet_tools(owners: list[tuple[Any, Any]], namespace: str) -> list[Any] | None:
    """``namespace``'s tools read over a fleet's own connection to the server it runs
    now (``None`` when no fleet runs one). A server without tasks has no kept-alive task
    connection: its calls reach the proxy's backend (``mcp_plain_server_on_proxy``), and
    this read reaches that same process."""

    from clio_agent.tools import namespace_instances  # noqa: PLC0415

    for executor, proxy in owners:
        inner = getattr(executor, "_async_executor", None)
        prepared = getattr(inner, "is_namespace_prepared", None)
        running = namespace_instances.backend_live(proxy) or (
            callable(prepared) and prepared(namespace)
        )
        if running and callable(getattr(executor, "list_namespace_tools", None)):
            return list(executor.list_namespace_tools(namespace))
    return None


async def _live_tools(
    app: Any, found: Entry, declared: Mapping[str, Any]
) -> list[dict[str, Any]] | None:
    """The tools of the server the conversations run for ``found``'s ``declared``
    connection now, read over that same process (``None`` when none runs), so a check
    never starts a second server beside it: the kept-alive task connection, else the
    fleet's own route to it. Like the check that starts a server, it has no time limit
    of its own: joining a start in flight waits on that start, whose connect reports
    stalls."""

    from clio_agent.gact import tool_host  # noqa: PLC0415
    from clio_agent.gact.connector_rebind import live_owners  # noqa: PLC0415

    app_state = getattr(app, "state", None)
    external = getattr(app_state, "external_tasks", None)
    agent = tool_host.fleet_host(app)
    if external is None or agent is None:
        return None
    # Off the loop: it takes the workspace-fleet lock, which a fleet being built
    # holds while it waits for this same loop to start its servers.
    owners = await asyncio.to_thread(live_owners, agent, found.id, declared)
    if not owners:
        return None

    async def read() -> list[Any] | None:
        client = await external.live_client(found.id, [proxy for _fleet, proxy in owners])
        if client is None:
            return None
        return list(await client.list_tools())

    loop = getattr(app_state, "mcp_app_loop", None)
    if loop is None or asyncio.get_running_loop() is loop:
        tools = await read()
    else:
        tools = await asyncio.wrap_future(asyncio.run_coroutine_threadsafe(read(), loop))
    if tools is None:
        tools = await asyncio.to_thread(_fleet_tools, owners, found.id)
    if tools is None:
        return None
    trace.event("TOOLS", "connector_probe_live_server connector=%s", found.id)
    return [tool.model_dump(mode="json", by_alias=True, exclude_none=True) for tool in tools]


async def probe(app: Any, found: Entry, choice: state.Choice, *, force: bool = False) -> dict:
    """List the connector's tools once (cached until its configuration changes).

    When a conversation's server of this exact connection runs (or is starting), it
    answers: the namespace never has a second server alive beside it (one with a node
    slot or a scene would lose it). Only otherwise is a server started to check it.
    Concurrent checks of one configuration share one check, so they start at most one.
    A check has no time limit; while it runs the connector reads as ``starting``
    (:func:`row`), and only its end is cached. Turning the connector off stops it.
    """

    key = _probe_key(found, choice)
    cached = _probes(app).get(found.id)
    if cached and cached["key"] == key and not force:
        return cached
    task = start_check(app, found, choice, key).task
    try:
        return await asyncio.shield(task)
    except asyncio.CancelledError:
        current = asyncio.current_task()
        if not task.cancelled() or (current is not None and current.cancelling()):
            raise
        return {"key": key, "tool_count": None, "status": "stopped", "reason": None}


def start_check(app: Any, found: Entry, choice: state.Choice, key: str) -> _Check:
    """The check of ``key`` in flight, started now when none is."""

    flights = _flights(app)
    check = flights.get((found.id, key))
    if check is not None:
        trace.event("TOOLS", "connector_probe_joined connector=%s", found.id)
        return check
    check = flights[(found.id, key)] = _Check()
    task = check.task = asyncio.ensure_future(_check(app, found, choice, key, check))

    def ended(done: asyncio.Future[dict[str, Any]]) -> None:
        flights.pop((found.id, key), None)
        if done.cancelled() or done.exception() is None:
            return
        # A check that broke is a verdict too, or every list read would start another.
        _probes(app)[found.id] = {
            "key": key,
            "tool_count": None,
            "status": "unreachable",
            "reason": f"Checking its server failed: {done.exception()}",
        }
        publish_changed(app, found.id, [])

    task.add_done_callback(ended)
    publish_changed(app, found.id, [])
    return check


def _pending(app: Any, found: Entry, key: str) -> dict[str, Any] | None:
    """The ``starting`` state of a check of ``key`` in flight, in words."""

    from clio_agent.tools.mcp_server_progress import mcp_no_progress_s  # noqa: PLC0415

    check = _flights(app).get((found.id, key))
    if check is None:
        return None
    now = time.monotonic()
    elapsed = int(now - check.started)
    window = mcp_no_progress_s()
    stalled = check.stalled_at is not None and now - check.stalled_at < 2 * window
    # The time so far is in ``started_at``/``elapsed_s``, not the words: a client counts
    # it up between ``connector.changed`` events and the reason never goes stale.
    reason = (
        f"Its server has done no work and answered nothing for {window:g} s; "
        "CLIO keeps waiting on it."
        if stalled
        else "Starting its server and listing its tools."
    )
    started_at = datetime.fromtimestamp(check.started_wall, UTC).isoformat()
    return {
        "status": "starting",
        "reason": reason,
        "started_at": started_at,
        "elapsed_s": elapsed,
        "stalled": stalled,
    }


async def _check(app: Any, found: Entry, choice: state.Choice, key: str, check: _Check) -> dict:
    from mcp.shared.exceptions import MCPError  # noqa: PLC0415

    from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415
        _probe_user_mcp_server_result,
    )
    from clio_agent.tools.mcp_server_progress import (  # noqa: PLC0415
        NoProgressTimeout,
        wait_while_server_works,
    )

    declared = materialize.resolved(found, choice.values)
    live, error, structured_error = None, None, None
    for attempt in range(2):
        try:
            live = await _live_tools(app, found, declared)
        except (MCPError, OSError, RuntimeError, ValueError, LookupError) as exc:
            # The running server's own failure is the check's outcome. But a read whose
            # kept-alive connection was retired under it (the server's calls moved to its
            # proxy route) is no answer at all: it reads once more, over the fleet's
            # route to that server (``_fleet_tools``), or starts one when none runs.
            live, error = None, f"{type(exc).__name__}: {exc}"
            structured_error = {
                "message": str(exc) or error,
                "code": type(exc).__name__,
                "detail": error,
            }
            lower_exc = str(exc).lower()
            process_exited = isinstance(exc, FileNotFoundError) or any(
                token in lower_exc
                for token in (
                    "connection closed",
                    "exited",
                    "broken pipe",
                    "eof",
                    "not on path",
                    "no such file",
                    "cannot find the file",
                    "file not found",
                )
            )
            if attempt == 0 and not process_exited:
                trace.event("TOOLS", "connector_probe_live_retry connector=%s", found.id)
                continue
        else:
            error = None
            structured_error = None
        break
    if live is not None:
        tools: list[Any] = live
    elif error is not None:
        tools = []
    else:

        def stalled(waited: float, _roots: tuple[int, ...]) -> None:
            check.stalled_at = time.monotonic()
            trace.event(
                "TOOLS", "connector_check_stalled connector=%s waited_s=%.0f", found.id, waited
            )
            publish_changed(app, found.id, [])

        def working(_waited: float) -> None:
            if check.stalled_at is not None:
                check.stalled_at = None
                publish_changed(app, found.id, [])

        try:
            tools, error, structured_error = await wait_while_server_works(
                _probe_user_mcp_server_result(declared, details=True),
                op_name="connector check",
                on_stall=stalled,
                on_work=working,
            )
        except NoProgressTimeout as exc:  # no process of it is alive: it never started
            tools, error = [], str(exc)
            structured_error = {
                "message": str(exc),
                "code": "mcp_no_progress_timeout",
                "detail": str(exc),
            }
    result: dict[str, Any] = {
        "key": key,
        "tool_count": None,
        "status": "ready",
        "reason": None,
        "error": None,
    }
    if error is None:
        result["tool_count"] = len(listing.offered(found.id, list(tools)))
        listing.remember(found.id, [tool for tool in tools if isinstance(tool, dict)])
    elif error.startswith("mcp_auth_required"):
        result["status"] = "needs_sign_in"
    else:
        result["status"] = "unreachable"
        result["reason"] = unreachable_reason(found, declared, error)
        result["error"] = unreachable_error(found, declared, error, structured_error)
        trace.event("TOOLS", "connector_unreachable connector=%s", found.id)
    _probes(app)[found.id] = result
    publish_changed(app, found.id, [])  # a list read while it ran showed ``starting``
    return result


# --------------------------------------------------------------------- rows


def _records(app: Any) -> list[Any]:
    service = getattr(app.state, "plugin_service", None)
    if service is None:
        return []
    from clio_agent.plugins.store import StoreError  # noqa: PLC0415

    try:
        return list(service.store.records())
    except StoreError as exc:  # an unreadable plugin state: the row shows the entry's own plugin
        trace.event("PLUGINS", "connector_row_records_unavailable (%s)", exc.args[0])
        return []


def _plugin(records: list[Any], found: Entry) -> str | None:
    following = sorted(r.id for r in records if r.follows == found.id)
    return following[0] if following else (found.plugin or None)


def row(app: Any, found: Entry, choice: state.Choice | None = None) -> dict[str, Any]:
    """The connector's wire row (``mcp-apps-contracts.md``, Connectors)."""

    choice = choice or state.choice(found.id)
    absent = missing(found, choice)
    key = _probe_key(found, choice)
    cached = _probes(app).get(found.id) if choice.enabled else None
    if cached and cached["key"] != key:
        cached = None  # checked under another configuration (a sign-in since, a new value)
    pending = _pending(app, found, key) if choice.enabled else None
    status, needs, reason, error_info = "ready", [need.key for need in absent], None, None
    extra: dict[str, Any] = {}
    if absent and not any(need.kind == "sign-in" for need in absent):
        status = "needs"
    elif pending:
        status, reason = pending.pop("status"), pending.pop("reason")
        extra, cached = pending, None
    elif cached and cached["status"] == "unreachable":
        status, reason, error_info = "unreachable", cached["reason"], cached.get("error")
    elif absent:
        status = "needs"
    elif cached and cached["status"] == "needs_sign_in":
        sign_in = [need.key for need in found.needs if need.kind == "sign-in"]
        if sign_in:
            status, needs = "needs", sign_in
        else:
            status, reason = "unreachable", "The server asks for a sign-in."
            error_info = {
                "message": reason,
                "code": "mcp_auth_required",
                "detail": reason,
            }
    from clio_agent.connectors.follow import plugin_refs  # noqa: PLC0415

    records = _records(app)
    why = desktop_availability.unavailable(found)
    return {
        "id": found.id,
        "name": found.name,
        "description": found.description,
        **found.logo_urls(),
        "source": found.source,
        # Discover's domain (LZ-D9) and the clio-kit server it runs, whose tools are
        # downloaded when it is first enabled (LZ-D1).
        "group": found.group or None,
        "kit": found.kit or None,
        # What must already be on this machine, in words (LZ-O4, SL-D8).
        "requires": found.requires or None,
        # What its server starts outside the sandbox, and the person's decision on it.
        "outside_sandbox": outside_sandbox.wire(found.id),
        # The desktop sessions it works on, and why it cannot be used on this computer (HS2).
        "desktop": list(found.desktop) or None,
        "unavailable": why.to_dict() if why else None,
        "enabled": choice.enabled,
        "plugin": _plugin(records, found),
        # What a conversation's plugin picker adds for this connector (CN9 *Amended*).
        "plugin_ref": plugin_refs(found.id, records)[0],
        "tool_count": cached.get("tool_count") if cached and status == "ready" else None,
        "state": {
            "status": status,
            "needs": needs if status == "needs" else [],
            "reason": reason,
            "error": error_info,
            **extra,
        },
        "needs": [need_row(found, choice, need) for need in found.needs],
    }


def check_soon(app: Any, found: Entry, choice: state.Choice, *, force: bool = False) -> None:
    """Start checking an enabled connector not yet checked under ``choice``; never wait.

    Its row reads ``starting`` until the check ends and publishes ``connector.changed``.
    """

    if not choice.enabled or any(n.kind != "sign-in" for n in missing(found, choice)):
        return
    if desktop_availability.unavailable(found):  # its row says why; no server is started
        return
    key = _probe_key(found, choice)
    cached = _probes(app).get(found.id)
    if force or not cached or cached["key"] != key:
        start_check(app, found, choice, key)


async def rows(app: Any, *, refresh: bool = False) -> list[dict[str, Any]]:
    found_all = state.all_entries()
    choices = state.choices()
    for connector_id, found in found_all.items():
        choice = choices.get(connector_id, state.Choice())
        if choice.enabled:  # the saved copy follows an entry a release changed
            saved = saved_connection(connector_id)
            saved_copy.refresh(found, saved, functools.partial(save_connection, found, choice))
        check_soon(app, found, choice, force=refresh)
    return [row(app, found, choices.get(cid, state.Choice())) for cid, found in found_all.items()]


# ------------------------------------------------------------------ changes


def publish_changed(app: Any, connector_id: str, sessions: list[str]) -> None:
    bus = getattr(app.state, "bus", None)
    if bus is not None:
        bus.publish(
            Event(
                type="connector.changed",
                session_id="",
                payload={"connector_id": connector_id, "sessions": sessions},
            )
        )


def forget_check(app: Any, connector_id: str) -> None:
    """Have the connector checked again when it is next shown."""
    _probes(app).pop(connector_id, None)


async def apply(
    app: Any,
    found: Entry,
    *,
    keep_if_unchanged: bool = False,
    wait_for_probe: bool = True,
) -> dict[str, Any]:
    """Apply the connector's current choices everywhere (CN7) and return its row.

    ``keep_if_unchanged``: the connector was on already, so when its saved connection is
    unchanged the running servers keep running (see below).
    ``wait_for_probe``: when ``False`` (used by ``create_custom``), start the background
    probe without blocking the HTTP response so the row returns immediately as ``starting``
    and delivers the verdict via ``connector.changed``.
    """

    from clio_agent.gact.connector_follow import follow_in_open_sessions  # noqa: PLC0415
    from clio_agent.gact.connector_rebind import (  # noqa: PLC0415
        install_rebound_namespace,
        relist_rebound_namespace,
    )
    from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415
        _refresh_agent_tool_gateway,
    )

    choice = state.choice(found.id)
    if choice.enabled:
        before = await asyncio.to_thread(saved_connection, found.id)
        saved = await asyncio.to_thread(save_connection, found, choice)
        # Reloading the saved configuration rebuilds every workspace's servers at their
        # next idle point, which drops each conversation's server state (an open scene,
        # a notebook kernel). Enabling a connector that is on already (its setup card
        # answered again) reloads it only when its saved connection changed; the rebind
        # below gives running servers any new values in place.
        declaration_changed = not (
            keep_if_unchanged
            and before is not None
            and before == await asyncio.to_thread(saved_connection, found.id)
        )
        if declaration_changed:
            await _refresh_agent_tool_gateway(app)
        else:
            trace.event("TOOLS", "connector_apply_unchanged connector=%s", found.id)
        cached = _probes(app).get(found.id)
        checked = (
            not declaration_changed
            and cached is not None
            and cached.get("status") == "ready"
            and cached.get("key") == _probe_key(found, choice)
        )
        from clio_agent.gact import tool_host  # noqa: PLC0415

        agent = tool_host.fleet_host(app)
        steps: list[Coroutine[Any, Any, Any]] = []
        relist_failed: dict[str, str] = {}
        if agent is not None:
            rebound = await asyncio.to_thread(install_rebound_namespace, agent, found.id, saved)
            if rebound:
                steps.append(
                    asyncio.to_thread(relist_rebound_namespace, found.id, rebound, relist_failed)
                )
        # A server already checked under these exact choices is not started again to check it.
        needs_probe = not checked and not any(
            need.kind != "sign-in" for need in missing(found, choice)
        )
        if needs_probe:
            if wait_for_probe:
                steps.append(probe(app, found, choice, force=True))
            else:
                task = start_check(app, found, choice, _probe_key(found, choice)).task

                async def _probe_briefly(
                    t: asyncio.Future[dict[str, Any]] = task,
                ) -> None:
                    if not t.done():
                        await asyncio.wait({t}, timeout=0.4)

                steps.append(_probe_briefly())
        # The running servers' rebind and the probe are separate processes: run them
        # together, so a value change costs one server start, not two in a row.
        if steps:
            await asyncio.gather(*steps)
        if relist_failed:
            _relist_failed(app, found, choice, saved, relist_failed)
    sessions = await asyncio.to_thread(follow_in_open_sessions, app)
    publish_changed(app, found.id, sessions)
    return row(app, found, state.choice(found.id))


async def take_back_outside_sandbox(app: Any, connector_id: str) -> dict[str, Any]:
    """Forget the person's decisions on where the server runs: it is fenced again, or does not
    start where it would share its key, and both are asked anew."""

    from clio_agent.gact.connector_outside import restart_servers  # noqa: PLC0415

    if connector_id.startswith(shared_sandbox.WRITTEN):  # a server of ``mcp.yaml``
        await asyncio.to_thread(shared_sandbox.forget, connector_id)
        await asyncio.to_thread(restart_servers, app, connector_id, "shares_sandbox_taken_back")
        return {"id": connector_id, "decision": None}
    found = entry(connector_id)
    shares = shared_sandbox.decision(found.id)
    if not found.outside_sandbox and shares is None:
        raise ConnectorError(
            "connector_not_outside_sandbox", "This connector's server runs only in the sandbox"
        )
    was_allowed = outside_sandbox.allowed(found.id) or shares == "allow"
    await asyncio.to_thread(outside_sandbox.forget, found.id)
    await asyncio.to_thread(shared_sandbox.forget, found.id)
    if was_allowed:
        await asyncio.to_thread(restart_servers, app, found.id, "outside_sandbox_taken_back")
    publish_changed(app, found.id, [])
    return row(app, found, state.choice(found.id))


def _relist_failed(
    app: Any,
    found: Entry,
    choice: state.Choice,
    saved: Mapping[str, Any],
    failed: Mapping[str, str],
) -> None:
    """The open conversations' servers did not list again after a change: the row says so.

    Their fleets keep their last tools; the
    connector's state reads unreachable with the server's error until it is checked again.
    """

    detail = "; ".join(sorted(set(failed.values())))
    trace.event("TOOLS", "connector_relist_failed connector=%s roots=%d", found.id, len(failed))
    _probes(app)[found.id] = {
        "key": _probe_key(found, choice),
        "tool_count": None,
        "status": "unreachable",
        "reason": unreachable_reason(found, saved, detail),
    }


def check_values(
    found: Entry, values: Mapping[str, Any], *, by_agent: bool
) -> tuple[dict[str, str | None], dict[str, str | None]]:
    """Split ``values`` into (plain, secret) changes, refusing what is not allowed (CN6)."""

    plain: dict[str, str | None] = {}
    secret: dict[str, str | None] = {}
    for key, raw in values.items():
        need = found.need(str(key))
        if need is None:
            raise ConnectorError("connector_need_unknown", f"{found.name} has no need {key!r}")
        if need.kind == "sign-in":
            raise ConnectorError(
                "connector_sign_in_not_a_value",
                f"{need.label} is a sign-in: the person signs in from the setup card.",
            )
        if by_agent and need.kind == "secret":
            raise ConnectorError(
                "connector_secret_not_agent_settable",
                f"{need.label} is a secret: only the person can type it, in the setup card.",
            )
        if by_agent and not need.agent_settable:
            raise ConnectorError(
                "connector_need_not_agent_settable",
                f"{need.label} of {found.name} is set by the person, not the agent.",
            )
        value = None if raw is None else str(raw).strip()
        problem = value_problem(need, value) if value else None
        if problem:
            raise ConnectorError("connector_value_invalid", f"{need.label}: {problem}")
        (secret if need.kind == "secret" else plain)[need.key] = value or None
    return plain, secret


async def set_values(
    app: Any, connector_id: str, values: Mapping[str, Any], *, by_agent: bool = False
) -> dict[str, Any]:
    found = entry(connector_id)
    plain, secret = check_values(found, values, by_agent=by_agent)
    if secret:
        await asyncio.to_thread(secrets.save, found.id, secret)
    if plain:
        await asyncio.to_thread(state.update, found.id, values=plain)
    return await apply(app, found, keep_if_unchanged=True)


async def enable(app: Any, connector_id: str, *, wait_for_probe: bool = True) -> dict[str, Any]:
    """Install and ready the connector; it joins no conversation by itself (CN10)."""

    found = entry(connector_id)
    why = await asyncio.to_thread(desktop_availability.unavailable, found)
    if why is not None:
        trace.event(
            "TOOLS", "connector_enable_refused connector=%s reason=%s", found.id, why.reason
        )
        raise ConnectorError(why.reason, why.message, 409)
    if saved_connection(found.id) is None:
        from clio_agent.gact.mcp_user_configuration import get_user_mcp_server  # noqa: PLC0415

        if get_user_mcp_server(found.id):
            raise ConnectorError(
                "connection_name_taken",
                f"A saved connection named {found.id!r} already exists. Remove it first.",
                409,
            )
    was_enabled = state.choice(found.id).enabled
    await asyncio.to_thread(state.update, found.id, enabled=True)
    return await apply(app, found, keep_if_unchanged=was_enabled, wait_for_probe=wait_for_probe)


async def disable(app: Any, connector_id: str) -> dict[str, Any]:
    """Turn the connector off. Its saved connection stays; a conversation that has its
    plugin drops it with the typed reason ``connector_off`` (``connectors.follow``)."""

    found = entry(connector_id)
    await asyncio.to_thread(state.update, found.id, enabled=False)
    _probes(app).pop(found.id, None)
    for (cid, _key), check in list(_flights(app).items()):
        if cid == found.id:
            check.task.cancel()
    return await apply(app, found)


async def remove_custom(app: Any, connector_id: str, *, remove_saved: bool = True) -> None:
    """Remove a custom connector and its saved MCP server together (S3)."""

    from clio_agent.gact.mcp_user_configuration import remove_user_mcp_server  # noqa: PLC0415
    from clio_agent.gact.routes.mcp_configuration import (  # noqa: PLC0415
        _forget_ephemeral_duplicates,
        _refresh_agent_tool_gateway,
    )

    await disable(app, connector_id)
    await asyncio.to_thread(state.forget, connector_id)
    await asyncio.to_thread(secrets.forget, connector_id)
    if remove_saved:
        await asyncio.to_thread(remove_user_mcp_server, connector_id)
        _forget_ephemeral_duplicates(app, connector_id)
        await _refresh_agent_tool_gateway(app)
    publish_changed(app, connector_id, [])


# ------------------------------------------------------------------- custom


def _custom_id(text: str) -> str:
    stem = re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "connector"
    taken = set(state.all_entries())
    candidate, number = stem, 2
    while candidate in taken:
        candidate, number = f"{stem}-{number}", number + 1
    return candidate


async def _asks_for_sign_in(url: str) -> bool:
    """Whether the server's own metadata asks for a sign-in (401 + resource metadata)."""

    import httpx  # noqa: PLC0415

    headers = {"Accept": "application/json, text/event-stream"}
    ping = {"jsonrpc": "2.0", "id": "clio-connector", "method": "ping"}
    try:
        async with httpx.AsyncClient(
            timeout=10, follow_redirects=False, verify=tls_context()
        ) as client:
            response = await client.post(url, headers=headers, json=ping)
            if response.status_code != 401:
                return False
            challenge = response.headers.get("www-authenticate", "")
            if "resource_metadata" in challenge:
                return True
            parts = urlsplit(url)
            well_known = f"{parts.scheme}://{parts.netloc}/.well-known/oauth-protected-resource"
            metadata = await client.get(well_known + parts.path)
            if metadata.status_code != 200:
                metadata = await client.get(well_known)
            return metadata.status_code == 200 and bool(
                metadata.json().get("authorization_servers")
            )
    except (httpx.HTTPError, ValueError):
        return False


async def create_custom(app: Any, body: Mapping[str, Any]) -> dict[str, Any]:
    """A connector for a server with no entry (AQ11): the address is what was typed."""

    url = str(body.get("url") or "").strip()
    command = str(body.get("command") or "").strip()
    name = str(body.get("name") or "").strip()
    if bool(url) == bool(command):
        raise ConnectorError("invalid_request", "Give a URL or a command")
    if url:
        parts = urlsplit(url)
        if parts.scheme not in {"http", "https"} or not parts.netloc or parts.username:
            raise ConnectorError("invalid_request", "Use an HTTP or HTTPS address")
        connector_id = _custom_id(name or (parts.hostname or "server"))
        needs: list[dict[str, Any]] = [
            {"key": "address", "kind": "address", "label": "Address", "required": True}
        ]
        if await _asks_for_sign_in(url):
            needs.append({"key": "account", "kind": "sign-in", "label": "Account"})
        raw = {
            "id": connector_id,
            "name": name or parts.hostname or connector_id,
            "description": f"Added by address: {parts.netloc}",
            "server": {"url": "${need.address}"},
            "needs": needs,
        }
        values = {"address": url}
    else:
        args = body.get("args") or []
        if not isinstance(args, list) or not all(isinstance(a, str) for a in args):
            raise ConnectorError("invalid_request", "args must be a list of strings")
        if "${" in command or any("${" in arg for arg in args):
            raise ConnectorError("invalid_request", "A command cannot contain ${...}")
        connector_id = _custom_id(name or command.rsplit("/", 1)[-1])
        raw = {
            "id": connector_id,
            "name": name or connector_id,
            "description": f"Added by command: {command}",
            "server": {"command": command, "args": list(args)},
            "needs": [],
        }
        values = {}
    errors = entries_mod.placement_errors(raw)
    if errors:
        raise ConnectorError("invalid_request", "; ".join(errors))
    await asyncio.to_thread(state.save_custom, raw)
    if values:
        await asyncio.to_thread(state.update, connector_id, values=values)
    return await enable(app, connector_id, wait_for_probe=False)
