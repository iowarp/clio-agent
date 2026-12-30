"""Which hosts a page may load: granted by the person, asked once per new host.

Every main-frame navigation of a CLIO page is decided here, in one place. A DevTools
``Fetch`` interception on each page pauses its main frame's ``Document`` requests at request
stage, which covers a link the agent clicks, a redirect hop, a form post and a script's own
navigation alike (BR20: Playwright's route handler misses redirect hops). Subframes and
subresources are not gated: they belong to the page the person or the agent chose.

A host is allowed when ``browser.granted_hosts`` or a ``browser_host`` policy row covers it.
The gate governs the agent, not the person: the shared tab is the person's browser too.

1. A navigation during an agent call on that page (a link it clicks, a redirect, a form)
   to a host not allowed asks the person, through the same interactive gate as any tool
   call, with the script the call came from; the call's clock and the script's clock
   pause while the question is open (BR17), and Stop cancels both.
2. A navigation outside any agent call loads: the person's link, URL bar, sign-in chain
   across providers, or the page's own redirect. One the person made (input or URL bar
   within ``browser.person_window_s``) grants its host for the conversation.
3. Before an agent call acts on a page, the page's current host must be allowed; a page
   the person or the page itself took to a new host asks first (:func:`admit_call`).

A denied hop fails with ``Aborted``, which keeps the page on the page it was on (Phase 0).
Only ``http`` and ``https`` navigations reach a host check; ``about:``, ``data:`` and
``blob:`` load; a ``file:`` page loads only inside the session's readable roots
(:mod:`file_pages`, an HTML file opened from Files); every other scheme (``chrome:``) is
refused, so a page can never open the computer's files past CLIO's file policy.
"""

from __future__ import annotations

import asyncio
import fnmatch
import threading
import time
import uuid
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from clio_agent.gact.browser import egress, settings
from clio_agent.gact.browser.settings import BrowserError
from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.runtime.permission_actions import (
    is_over_wide_browser_host_pattern,
    site_domain_for_host,
)
from clio_agent.runtime import net_refusals, trace
from clio_agent.tools.caller_scope import active_caller

if TYPE_CHECKING:
    from clio_agent.gact.browser.service import BrowserService, PageRecord

__all__ = [
    "GRANTOR_PERSON_NAVIGATION",
    "REASON_HOST_GATE_DEFERRED",
    "REASON_HOST_GRANTED",
    "admit_call",
    "allow_blocked",
    "allow_tool_if_covered",
    "attach",
    "decision_for",
    "grant",
    "site_domain_for_host",
    "tool_allowed_reason",
]

#: Typed audit reasons when the browser host gate owns a browser tool call.
REASON_HOST_GRANTED = "browser_host_granted"
REASON_HOST_GATE_DEFERRED = "browser_host_gate_deferred"
_BROWSER_NAV_TOOLS = frozenset({"browser_open", "browser_navigate"})
_BROWSER_PAGE_TOOLS = frozenset({"browser_act", "browser_evaluate", "browser_close"})


#: How a host the person opened in the shared tab is recorded.
GRANTOR_PERSON_NAVIGATION = "user_navigation"
_LOCAL_SCHEMES = frozenset({"about", "data", "blob"})
_WEB_SCHEMES = frozenset({"http", "https"})
#: Refusals no host grant can lift: the scheme, or a local file outside the readable roots.
_NOT_GRANTABLE = frozenset(
    {"browser_scheme_refused", "browser_file_outside_roots", "browser_file_url_invalid"}
)
#: The open question per (conversation, host): pages loading the same new host at once
#: share one question and its answer (W8 asked twice). Touched only on the browser loop.
_questions: dict[tuple[str, str], "asyncio.Future[bool]"] = {}


def _port(parts: Any) -> int | None:
    """The port a URL names or its scheme implies; ``None`` when it names an invalid one."""
    try:
        named = parts.port
    except ValueError:
        return None
    return named or {"https": 443, "http": 80}.get(parts.scheme.lower())


def decision_for(app: Any, session_id: str, host: str, port: int | None = None) -> str:
    """``allow``, ``deny``, ``ask`` (a rule says ask every time) or ``""`` (no rule: ask)
    for ``host`` in this session. A run's own list of hosts narrows what the rules say
    (:func:`clio_agent.gact.run_network.browser_decision`). Where nobody is there, the run's
    setting answers what is left to ask (:func:`_ask`)."""
    from clio_agent.gact.run_network import browser_decision  # noqa: PLC0415

    ruled = _ruled(app, session_id, host)
    return ruled if app is None else browser_decision(app, session_id, host.strip(), ruled, port)


def denied(app: Any, session_id: str, host: str, *, page: str = "") -> BrowserError:
    """The error for a host :func:`decision_for` denies: a person's rule, or the run's."""
    from clio_agent.gact.run_network import EGRESS_NOT_ALLOWED  # noqa: PLC0415

    where = {"host": host, **({"page": page} if page else {})}
    from clio_agent.gact import unattended_trust  # noqa: PLC0415

    ruled = _ruled(app, session_id, host)
    if ruled != "deny" and decision_for(app, session_id, host) != "deny":
        if unattended_trust.nobody_there(app, session_id):
            message = unattended_trust.refused_message(f"the page's host {host}")
            return BrowserError(unattended_trust.REASON_REFUSED, message, **where)
    if ruled == "deny" or decision_for(app, session_id, host) != "deny":
        return BrowserError(
            "browser_host_denied", f"the person did not allow the agent to use {host}", **where
        )
    return BrowserError(
        EGRESS_NOT_ALLOWED, f"{host}: {net_refusals.phrase(EGRESS_NOT_ALLOWED)}", **where
    )


def _refuse_open_browser(service: "BrowserService", record: "PageRecord") -> None:
    """Refuse a run with a network list a browser started without one.

    A page's own requests are held to the list by the proxy its browser was started with,
    and conversations share a browser.

    Raises:
        BrowserError: ``egress_not_allowed``.
    """
    from clio_agent.gact.run_network import EGRESS_NOT_ALLOWED, allowed_hosts  # noqa: PLC0415

    profile = service.profiles.get(record.profile)
    if profile is None or profile.egress_channel:
        return
    if allowed_hosts(service.app, record.session_id) is not None:
        raise BrowserError(
            EGRESS_NOT_ALLOWED,
            "this run may reach only the hosts it lists, and the browser was already running "
            "for another conversation without that limit",
            page=record.id,
        )


def _ruled(app: Any, session_id: str, host: str) -> str:
    """What the configured hosts and the person's rules say of ``host``."""
    host = host.strip().lower()
    if any(fnmatch.fnmatchcase(host, pattern) for pattern in settings.granted_hosts()):
        return "allow"
    if app is None:
        return ""
    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST, resolve  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_actions import POLICY_ALLOWING  # noqa: PLC0415

    session = app.state.sessions.get(session_id)
    action = resolve(
        KIND_BROWSER_HOST,
        host,
        policies=getattr(app.state, "permission_policies", None),
        session_id=session_id,
        workspace_id=str(getattr(session, "workspace_id", "") or ""),
    )
    if action in POLICY_ALLOWING:
        return "allow"
    return action if action in {"deny", "ask"} else ""


def tool_allowed_reason(
    app: Any, session_id: str, tool_name: str, args: dict[str, Any] | Any
) -> tuple[str, str] | None:
    """Return ``(reason, summary)`` when ``host_gate`` already covers a browser tool call.

    ``browser_open`` and ``browser_navigate`` are gated by ``host_gate`` on the target
    host (so asking at the tool-name layer too would double-ask for the same navigation).
    ``browser_act``, ``browser_evaluate`` and ``browser_close`` on a page whose current
    host is already allowed are covered by that host grant.
    """
    if tool_name not in _BROWSER_NAV_TOOLS and tool_name not in _BROWSER_PAGE_TOOLS:
        return None
    mapping = args if isinstance(args, dict) else {}
    if tool_name in _BROWSER_NAV_TOOLS:
        url = str(mapping.get("url") or "").strip()
        if url:
            parts = urlsplit(url)
            scheme = parts.scheme.lower()
            host = (parts.hostname or "").strip().lower()
            if scheme in _WEB_SCHEMES and host:
                decision = decision_for(app, session_id, host, _port(parts))
                if decision == "deny":
                    return None
                if decision == "allow":
                    return (
                        REASON_HOST_GRANTED,
                        f"browser tool {tool_name!r} allowed by host grant for {host!r}",
                    )
                return (
                    REASON_HOST_GATE_DEFERRED,
                    f"browser tool {tool_name!r} deferred to browser host gate for {host!r}",
                )
        elif tool_name == "browser_open":
            return (
                REASON_HOST_GATE_DEFERRED,
                "blank browser page deferred to browser host gate on navigation",
            )
    page_id = str(mapping.get("page") or "").strip()
    if not page_id:
        return None
    from clio_agent.gact.browser.service import service  # noqa: PLC0415

    record = service().pages.get(page_id)
    if record is None or record.closed or record.session_id != session_id:
        return None
    host = record.host()
    if host and decision_for(app, session_id, host, _port(urlsplit(record.url()))) == "allow":
        return (
            REASON_HOST_GRANTED,
            f"browser tool {tool_name!r} allowed by host grant for {host!r}",
        )
    return None


def allow_tool_if_covered(
    app: Any,
    session_id: str,
    tool_name: str,
    args: Any,
    *,
    record_resolved: Any,
) -> bool:
    """Record and allow a browser tool call when ``host_gate`` owns or covers its host."""
    covered = tool_allowed_reason(app, session_id, tool_name, args)
    if covered is None:
        return False
    reason, summary = covered
    record_resolved(
        app,
        session_id=session_id,
        tool_name=tool_name,
        args=args,
        status="auto_approved",
        action="allow",
        summary=summary,
        reason=reason,
    )
    return True


def _allowed_in_call(record: "PageRecord", host: str, decision: str) -> bool:
    """Whether the person already allowed ``host`` (or its site domain) once during the
    agent call running on the page: the rest of that call loads it unasked, unless a rule
    asks every time."""
    from clio_agent.gact.code_mode import grants as script_grants  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST  # noqa: PLC0415

    inflight = record.inflight
    if inflight is None or decision in {"ask", "deny"}:
        return False
    site = site_domain_for_host(host)
    if host in inflight.allowed_hosts or site in inflight.allowed_hosts:
        return True
    grant = script_grants.grant_in(inflight.context)
    if not grant:
        return False
    return script_grants.allowed_once(KIND_BROWSER_HOST, host, grant) or (
        site != host and script_grants.allowed_once(KIND_BROWSER_HOST, site, grant)
    )


def _remember(record: "PageRecord", host: str) -> None:
    from clio_agent.gact.code_mode import grants as script_grants  # noqa: PLC0415
    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST  # noqa: PLC0415

    inflight = record.inflight
    if inflight is None:
        return
    site = site_domain_for_host(host)
    inflight.allowed_hosts.add(site)
    grant = script_grants.grant_in(inflight.context)
    if grant is not None:
        script_grants.allow_once(KIND_BROWSER_HOST, site, grant)


def grant(app: Any, session_id: str, host: str, *, grantor: str) -> None:
    """Grant ``host`` (scoped to its registrable site domain) to this conversation."""
    from clio_agent.gact.runtime.grant_resolver import KIND_BROWSER_HOST  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        _appended,
        _flush_permission_policies,
    )

    site = site_domain_for_host(host)
    if is_over_wide_browser_host_pattern(site):
        trace.event(
            "BROWSER",
            "host grant skipped reason=browser_grant_public_suffix_skipped host=%s site=%s session=%s",
            host,
            site,
            session_id,
        )
        return
    _appended(
        app,
        {
            "kind": KIND_BROWSER_HOST,
            "scope": "session",
            "scope_id": session_id,
            "host_pattern": site,
            "action": "allow",
            "grantor": grantor,
        },
    )
    _flush_permission_policies(app)
    trace.event(
        "BROWSER", "host granted host=%s site=%s session=%s by=%s", host, site, session_id, grantor
    )


def _page_shown(record: "PageRecord", url: str) -> str:
    """The card's "Page" fact: the page the request comes from, by its title or address.

    The record's ``label`` names the tab (by default the conversation's title), not the page.
    A blank tab, or one already at ``url``, has nothing to add to the card's address.
    """

    if title := record.title.strip():
        return title
    current = record.url()
    return current if urlsplit(current).scheme.lower() in _WEB_SCHEMES and current != url else ""


def _ask(app: Any, record: "PageRecord", host: str, url: str) -> bool:
    """Ask the person whether this page may load ``host``; runs in the agent call's context.

    Where nobody is there the run's setting answers (:mod:`clio_agent.gact.unattended_trust`)."""
    from clio_agent.gact import run_network  # noqa: PLC0415

    if alone := run_network.answer_alone(app, record.session_id, host, _port(urlsplit(url)) or 0):
        return alone == "allow"
    from clio_agent.gact import permission_timeout  # noqa: PLC0415
    from clio_agent.gact.code_mode import grants as script_grants  # noqa: PLC0415
    from clio_agent.gact.permission_delivery import publish_permission_event  # noqa: PLC0415
    from clio_agent.gact.permission_evidence import permission_identity  # noqa: PLC0415
    from clio_agent.gact.runtime.permission_actions import (  # noqa: PLC0415
        STANDARD_ANSWERS,
        allows,
    )
    from clio_agent.gact.runtime.permission_policies import (  # noqa: PLC0415
        BROWSER_HOST_REQUEST_KIND,
    )
    from clio_agent.gact.runtime.retention import enforce_dict_bound  # noqa: PLC0415

    sid = record.session_id
    pid = f"perm_{uuid.uuid4().hex[:12]}"
    event = threading.Event()
    row: dict[str, Any] = {
        "id": pid,
        "session_id": sid,
        **permission_identity(app, sid),
        "kind": BROWSER_HOST_REQUEST_KIND,
        "tool_call": {
            "tool_name": BROWSER_HOST_REQUEST_KIND,
            "input": {
                "host": host,
                "url": url,
                "page": record.id,
                "label": _page_shown(record, url),
            },
        },
        "summary": f"Let the browser load {host}",
        "created_at": datetime.now(timezone.utc).isoformat(),
        "status": "pending",
    }
    with script_grants.question():
        fields = script_grants.row_fields(list(STANDARD_ANSWERS))
        if fields:  # the script is shown; "rest of this script" does not grant a host
            fields["actions"] = [a for a in fields["actions"] if a != script_grants.ALLOW_SCRIPT]
            row.update(fields)
        app.state.permission_events[pid] = event
        app.state.permissions[pid] = row
        enforce_dict_bound(app, app.state.permissions, "permissions", session_id=sid)
        publish_permission_event(app, "permission.requested", owner_session_id=sid, payload=row)
        refused = permission_timeout.wait_for_permission(
            app,
            pid,
            row,
            event,
            tool_name=BROWSER_HOST_REQUEST_KIND,
            cancelled=question_cancel_token(app, sid),
        )
    return refused is None and allows(str(row.get("action") or "deny"))


async def _decide(service: "BrowserService", record: "PageRecord", url: str) -> bool:
    parts = urlsplit(url)
    scheme = parts.scheme.lower()
    if scheme in _LOCAL_SCHEMES:
        return True
    if scheme == "file":
        return await _decide_file(service, record, url)
    if scheme not in _WEB_SCHEMES:
        trace.event("BROWSER", "browser_scheme_refused url=%s page=%s", url[:200], record.id)
        _blocked(service, record, scheme + ":", url, reason="browser_scheme_refused")
        return False
    host = (parts.hostname or "").lower()
    record.admitted_host = ""  # a new document: admitted only by the answer below
    inflight = record.inflight
    if inflight is not None:
        inflight.navigated = True
    decision = decision_for(service.app, record.session_id, host, _port(parts))
    if decision == "allow":
        return True
    if inflight is None:  # the person's browsing, or the page's own: it loads
        person = time.monotonic() - record.last_person_input < settings.person_window_s()
        if person and decision != "deny":
            await asyncio.get_running_loop().run_in_executor(
                None,
                lambda: grant(
                    service.app, record.session_id, host, grantor=GRANTOR_PERSON_NAVIGATION
                ),
            )
        return True
    if decision == "deny":
        inflight.denied_host = host
        return False
    if _allowed_in_call(record, host, decision):
        record.admitted_host = host
        return True
    allowed = await _ask_for_call(service, record, host, url)
    if not allowed:
        inflight.denied_host = host
    elif not decision:  # a rule that asks every time asks for every call too
        record.admitted_host = host
    return allowed


async def _decide_file(service: "BrowserService", record: "PageRecord", url: str) -> bool:
    """A ``file:`` page loads when it lies inside the session's readable roots."""
    from clio_agent.gact.browser import file_pages  # noqa: PLC0415

    reason = await asyncio.get_running_loop().run_in_executor(
        None, lambda: file_pages.refusal(service.app, record.session_id, url)
    )
    if not reason:
        return True
    trace.event("BROWSER", "%s url=%s page=%s", reason, url[:200], record.id)
    _blocked(service, record, "file:", url, reason=reason)
    return False


async def admit_call(
    service: "BrowserService", record: "PageRecord", *, navigates: bool = False
) -> None:
    """Before an agent call acts on the page: its host must be one the agent may use.

    The person, or the page, may have taken the page to a host the agent was never
    allowed; the agent asks before reading or acting on it, as for a navigation. A page
    still on the document the person let the agent load is not asked about again: the
    answer was for that load, and later calls only use what it loaded. Its
    certificate must be one this conversation trusts (:func:`certificates.check_call`).
    """
    profile = service.profiles.get(record.profile)
    if record.inflight is not None and profile is not None and profile.egress_channel:
        # The browser's refused egress (a fenced subresource host) reaches this call's result.
        # The profile's pages share it with other calls.
        record.inflight.context.run(net_refusals.join, profile.egress_channel, label="the browser")
        # Its egress after this call (a page's later loads) is this conversation's.
        egress.drives(
            service.app,
            profile.egress_channel,
            record.session_id,
            record.inflight.context.run(active_caller),
        )
    _refuse_open_browser(service, record)
    parts = urlsplit(record.url())
    if parts.scheme.lower() not in _WEB_SCHEMES:
        return
    from clio_agent.gact.browser import certificates  # noqa: PLC0415

    certificates.check_call(service, record, navigates=navigates)
    host = (parts.hostname or "").lower()
    decision = decision_for(service.app, record.session_id, host, _port(parts))
    if decision == "allow" or _allowed_in_call(record, host, decision):
        return
    if (
        not decision
        and record.admitted_host
        and (site_domain_for_host(host) == site_domain_for_host(record.admitted_host))
    ):
        return
    if decision != "deny" and await _ask_for_call(service, record, host, record.url()):
        return
    raise denied(service.app, record.session_id, host, page=record.id)


async def _ask_for_call(
    service: "BrowserService", record: "PageRecord", host: str, url: str
) -> bool:
    inflight = record.inflight
    assert inflight is not None
    inflight.waiting = True
    started = time.monotonic()
    key = (record.session_id, site_domain_for_host(host))
    try:
        pending = _questions.get(key)
        if pending is not None:  # another page of this conversation is asking already
            allowed = await asyncio.shield(pending)
        else:
            context = inflight.context.copy()
            question = asyncio.get_running_loop().run_in_executor(
                None, lambda: context.run(_ask, service.app, record, host, url)
            )
            _questions[key] = question
            try:
                allowed = await asyncio.shield(question)
            finally:
                if _questions.get(key) is question:
                    del _questions[key]
        if allowed:  # the same host, for the rest of this call: one answer, one question
            _remember(record, host)
        return allowed
    finally:
        inflight.paused_s += time.monotonic() - started
        inflight.waiting = False


def _blocked(
    service: "BrowserService",
    record: "PageRecord",
    host: str,
    url: str,
    *,
    reason: str,
    detail: str = "",
) -> None:
    from clio_agent.gact.browser.service import PAGE_UPDATED  # noqa: PLC0415

    record.navigation_blocked = {
        "host": host,
        "url": url,
        "reason": reason,
        "at": datetime.now(timezone.utc).isoformat(),
        **({"detail": detail[:300]} if detail else {}),
    }
    record.blocked_reported = False
    trace.event("BROWSER", "%s host=%s page=%s", reason, host, record.id)
    service.publish(PAGE_UPDATED, record)


async def attach(service: "BrowserService", record: "PageRecord") -> None:
    """Gate every main-frame navigation of ``record``'s page."""
    page = record.page
    cdp = await page.context.new_cdp_session(page)
    tree = await cdp.send("Page.getFrameTree")
    main_frame = tree["frameTree"]["frame"]["id"]

    async def paused(event: dict[str, Any]) -> None:
        request_id = event["requestId"]
        allowed = True
        try:
            if event.get("frameId") == main_frame:
                record.loading = True
                allowed = await _decide(service, record, str(event["request"]["url"]))
        except Exception as exc:  # noqa: BLE001 - forwards: refused, as a typed block
            allowed = False  # a gate failure refuses, never allows
            url = str(event.get("request", {}).get("url") or "")
            _blocked(service, record, "", url, reason="browser_host_gate_error", detail=str(exc))
        try:
            if allowed:
                await cdp.send("Fetch.continueRequest", {"requestId": request_id})
            else:
                record.loading = False
                await cdp.send(
                    "Fetch.failRequest", {"requestId": request_id, "errorReason": "Aborted"}
                )
        except settings.page_errors() as exc:  # the page closed meanwhile
            trace.event("BROWSER", "browser gate reply skipped page=%s error=%s", record.id, exc)

    from clio_agent.gact.browser import certificates  # noqa: PLC0415

    await certificates.attach(record, cdp, main_frame)
    cdp.on("Fetch.requestPaused", lambda event: asyncio.ensure_future(paused(event)))
    await cdp.send(
        "Fetch.enable", {"patterns": [{"resourceType": "Document", "requestStage": "Request"}]}
    )


def allow_blocked(service: "BrowserService", record: "PageRecord") -> str:
    """The person allows the host a page was blocked from, and the page loads it."""
    blocked = record.navigation_blocked
    if not blocked or blocked.get("reason") in _NOT_GRANTABLE:
        return ""
    host, url = str(blocked["host"]), str(blocked["url"])
    if not host:
        # A gate error names no host (BR42): there is nothing the person could allow.
        return ""
    grant(service.app, record.session_id, host, grantor="user")
    record.navigation_blocked = None
    record.last_person_input = time.monotonic()
    service.submit(record.page.goto(url))
    return host
