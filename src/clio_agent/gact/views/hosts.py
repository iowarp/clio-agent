"""The hosts a plugin may reach, and the question when its page tries another.

A plugin declares its hosts. A page that tries one it did not declare is stopped by the
engine, which reports it; the person is then asked whether to add the host. What they approve
is kept with the plugin's trust and counts as declared from then on, for the plugin's pages
and its worker alike: :func:`reachable_hosts` is the one answer to what a plugin may reach.
"""

from __future__ import annotations

import json
import logging
import socket
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any
from urllib.parse import urlsplit

from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.unattended_trust import TrustAbout, TrustQuestion
from clio_agent.gact.views.capabilities import page_capabilities
from clio_agent.gact.views.contract import (
    VIEW_HOST_REQUESTED,
    VIEW_HOST_SETTLED,
    VIEW_RELOAD,
    ViewHostRequested,
    ViewHostSettled,
    ViewReload,
)
from clio_agent.gact.views.openings import OpenView, view_openings
from clio_agent.gact.views.protocol import PageCapability
from clio_agent.plugin_host.reach import Reach, beyond_kept
from clio_agent.plugins.network_hosts import HostPlace, check_host, place_of, split_host

__all__ = [
    "MAX_WAITING",
    "BlockedHost",
    "HostOutcome",
    "HostQuestions",
    "approve_host",
    "approved_hosts",
    "blocked_hosts",
    "host_questions",
    "is_clio",
    "reachable_hosts",
    "reload_views",
    "withdraw_host",
]

logger = logging.getLogger(__name__)

#: The questions one plugin may have open at once. A host beyond them is asked about when the
#: page tries it again.
MAX_WAITING = 3
_USUAL_PORTS = {"http": 80, "https": 443, "ws": 80, "wss": 443}
#: What a navigation is reported under. A host is never a frame, so there is nothing to add:
#: a page opens an address with ``clio/link``.
_NAVIGATION = frozenset({"frame-src", "child-src", "form-action", "navigate-to"})


# -- what a plugin may reach ------------------------------------------------------------


def _store(app: Any) -> Any:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    return plugin_service(app).store


def approved_hosts(app: Any, marketplace: str, plugin: str) -> tuple[str, ...]:
    """The hosts the person approved for a plugin, apart from those it declares."""
    return tuple(_store(app).approved_hosts(marketplace, plugin))


def approve_host(app: Any, marketplace: str, plugin: str, host: str) -> None:
    """Keep the person's approval of ``host`` for a plugin, until the plugin is removed."""
    _store(app).approve_host(marketplace, plugin, host)


def withdraw_host(app: Any, marketplace: str, plugin: str, host: str) -> bool:
    """Take the person's approval of ``host`` back; ``False``: they had not given it.

    The plugin's open views load again without it.
    """
    if not _store(app).withdraw_host(marketplace, plugin, host):
        return False
    reload_views(app, (marketplace, plugin))
    return True


def reload_views(app: Any, plugin: tuple[str, str]) -> None:
    """Have the plugin's open pages load again, with what their policies allow now."""
    approved = list(approved_hosts(app, *plugin))
    for key in view_openings(app).of_plugin(plugin):
        if (view := view_openings(app).get(app, key)) is None:
            continue
        may = page_capabilities(app, plugin, view.source.capabilities, view.opening.session_id)
        row = ViewReload(
            opening=key, approved=approved, allowed=[PageCapability(one) for one in may]
        )
        _publish(app, VIEW_RELOAD, row.encode())


def reachable_hosts(
    app: Any,
    marketplace: str,
    plugin: str,
    declared: Iterable[str],
    *,
    service: str = "",
    session_id: str = "",
) -> tuple[str, ...]:
    """Every host a plugin may reach: what it declared, and what the person approved.

    This computer and the person's own network are among them like any other host. CLIO's own
    service never is, whoever declared or approved it (:func:`is_clio`).

    Args:
        app: The app.
        marketplace: Where the plugin is from.
        plugin: Its id.
        declared: The ``network`` of the installed and trusted plugin.
        service: For a page, CLIO's address as the app reached it.
        session_id: The conversation. In a script's run it is also what the run accepted with
            nobody there.
    """
    of_run = unattended_trust.accepted(app, session_id, TrustAbout.host, plugin)
    hosts = dict.fromkeys([*declared, *approved_hosts(app, marketplace, plugin), *of_run])
    return tuple(host for host in hosts if not is_clio(host, service))


def is_clio(entry: str, service: str = "") -> bool:
    """Whether an entry is CLIO's own service, by any name it answers to.

    A page that reached it would step around the bridge, so it is closed whatever anyone
    approved. It is told by its port, the one the server listens on and the one the app
    reached it by (they differ behind a forward), together with this computer, the names in
    ``gact.allowed_hosts`` and the machine's own addresses. A name this misses finds the
    server's ``Host`` and ``Origin`` checks (:mod:`clio_agent.gact.origin_guard`).
    """
    from clio_agent.server_port import claimed_port  # noqa: PLC0415

    host, port = split_host(entry)
    address = urlsplit(service)
    own = {claimed_port()}
    if service:
        own.add(address.port or _USUAL_PORTS[address.scheme])
    if own.isdisjoint({port} if port else _USUAL_PORTS.values()):
        return False
    if place_of(host) is HostPlace.this_computer or host == address.hostname:
        return True
    from clio_agent.gact.cors import gact_allowed_hosts  # noqa: PLC0415

    return host in gact_allowed_hosts() or host in _own_names()


def _own_names() -> set[str]:
    """This machine's name and addresses."""
    import psutil  # noqa: PLC0415

    addresses = {row.address for rows in psutil.net_if_addrs().values() for row in rows}
    return {socket.gethostname().lower(), *addresses}


# -- what the engine reported -------------------------------------------------------------


@dataclass(frozen=True)
class BlockedHost:
    """A host a page was kept from, as the person could approve it."""

    host: str
    #: The page asked for it without TLS.
    plain: bool


def blocked_hosts(body: bytes) -> list[BlockedHost]:
    """The hosts a report says a page was kept from.

    A report is the engine's, but a page decides what it is about, so only the host is read.
    What no approval could open is left out: an address on the internet without TLS, IPv6,
    which a content policy cannot name, and what is no host.

    Raises:
        ValueError: It is no report.
    """
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, RecursionError) as exc:
        raise ValueError("not JSON") from exc
    # ``application/csp-report`` is one object, ``application/reports+json`` a list.
    rows = value if isinstance(value, list) else [value]
    found: dict[str, BlockedHost] = {}
    for row in rows[:MAX_WAITING]:
        inner = row.get("csp-report") or row.get("body") if isinstance(row, dict) else None
        if not isinstance(inner, dict):
            raise ValueError("not a content policy report")
        directive = inner.get("effective-directive") or inner.get("effectiveDirective")
        directive = directive or str(inner.get("violated-directive") or "").partition(" ")[0]
        address = inner.get("blocked-uri") or inner.get("blockedURL")
        if directive in _NAVIGATION or not isinstance(address, str):
            continue
        if blocked := _blocked(address):
            found.setdefault(blocked.host, blocked)
    return list(found.values())


def _blocked(address: str) -> BlockedHost | None:
    try:
        parts = urlsplit(address)
        host, port = parts.hostname or "", parts.port
        if parts.scheme not in _USUAL_PORTS or ":" in host:
            return None
        plain = parts.scheme in {"http", "ws"}
        near = place_of(host) is not HostPlace.internet
        if plain and not near:
            return None
        usual = {80, 443} if near else {443}
        return BlockedHost(check_host(host if port in {None, *usual} else f"{host}:{port}"), plain)
    except ValueError:
        return None


# -- the question -------------------------------------------------------------------------


#: What the question adds about where a host is.
_WHERE = {
    HostPlace.internet: "",
    HostPlace.local_network: " on your network",
    HostPlace.this_computer: " on the computer you are using",
}
_NEEDS_HTTPS = (
    " CLIO is open over HTTPS here, so your browser will still block this address until the "
    "service has HTTPS too."
)


class HostOutcome(StrEnum):
    """What became of a host a page was kept from."""

    asked = "asked"
    #: The page was served before the host was added; it needs a reload.
    allowed_already = "allowed_already"
    #: It is CLIO's own service, which stays closed and is not asked about.
    clio_itself = "clio_itself"
    denied_by_rule = "denied_by_rule"
    refused_before = "refused_before"
    asked_already = "asked_already"
    too_many_questions = "too_many_questions"


#: A plugin, and what a question about it is about: a host, a method and a sign-in.
type _Key = tuple[str, str, str, str, str]


@dataclass
class _Question:
    view: OpenView
    #: What it is about; its ``host`` alone for a page, whose requests the engine stops.
    reach: Reach
    needs_https: bool = False
    #: Its page tried, which loads again with the host. A data function goes on by itself.
    page: bool = True
    withdrawn: threading.Event = field(default_factory=threading.Event)
    #: The person's answer, once :attr:`over` is set; ``None``: it was withdrawn.
    allowed: bool | None = None
    over: threading.Event = field(default_factory=threading.Event)

    @property
    def host(self) -> str:
        return self.reach.host

    @property
    def key(self) -> _Key:
        return (*self.view.source.plugin, self.host, self.reach.method, self.reach.sign_in)


class HostQuestions:
    """The questions about hosts that wait for a person, and what was refused.

    Both live with the server: a host a person refused is not asked about again for that
    plugin in that conversation, or, without one, in that workspace.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[_Key, _Question] = {}
        self._refused: set[tuple[_Key, str]] = set()

    def report(
        self, app: Any, view: OpenView, hosts: Iterable[BlockedHost], *, service: str
    ) -> None:
        """Ask about each host a page was kept from, unless that was asked or answered."""
        for blocked in hosts:
            outcome = self._ask(app, view, blocked, service)
            logger.info(
                "view host blocked view=%s host=%s outcome=%s",
                *(view.opening.view, blocked.host, outcome),
            )

    def ask_above(
        self, app: Any, view: OpenView, reach: Reach, withdrawn: threading.Event
    ) -> bool | None:
        """Ask above a view that has no conversation what one of its data functions tried, and
        wait for the answer.

        Returns:
            Whether the person allowed it, for the caller to keep; ``None``: the view was
            closed, or ``withdrawn`` was set, before they answered.
        """
        question = _Question(view, reach, page=False)
        while (outcome := self._add(app, question)) is not HostOutcome.asked:
            if outcome is HostOutcome.refused_before:
                return False
            if withdrawn.wait(0.2) or view_openings(app).get(app, view.opening.id) is None:
                return None  # the same is asked for a page, or three others wait
            if not beyond_kept(app, view.source.plugin, reach):
                return True
        self._put_above(app, question)
        while not question.over.wait(0.2):
            if withdrawn.is_set() or view_openings(app).get(app, view.opening.id) is None:
                self._forget(app, question)
        return question.allowed

    def answer(self, app: Any, opening: str, reach: Reach, *, allow: bool) -> bool:
        """The person's answer to a question the app put. ``False``: nothing was asked."""
        question = self._question(opening, reach)
        if question is None:
            return False
        self._settle(app, question, allow=allow)
        return True

    def close(self, app: Any, opening: str) -> None:
        """Withdraw what a closed view asked."""
        with self._lock:
            asked = [row for row in self._waiting.values() if row.view.opening.id == opening]
        for question in asked:
            question.withdrawn.set()
            self._forget(app, question)

    def _close_ended(self, app: Any) -> None:
        """Withdraw what views asked that have ended since, so they hold up no new question."""
        with self._lock:
            asked = {row.view.opening.id for row in self._waiting.values()}
        for opening in asked:
            if view_openings(app).get(app, opening) is None:
                self.close(app, opening)

    def _question(self, opening: str, reach: Reach) -> _Question | None:
        about = (reach.host, reach.method, reach.sign_in)
        with self._lock:
            return next(
                (
                    row
                    for row in self._waiting.values()
                    if row.view.opening.id == opening and row.key[2:] == about
                ),
                None,
            )

    def _ask(self, app: Any, view: OpenView, blocked: BlockedHost, service: str) -> HostOutcome:
        from clio_agent.gact.runtime.grants import _host_action_for  # noqa: PLC0415

        opening, host = view.opening, blocked.host
        name, port = split_host(host)
        plugin = view.source.plugin
        if is_clio(host, service):
            return HostOutcome.clio_itself
        if host in reachable_hosts(app, *plugin, view.source.network):
            return HostOutcome.allowed_already
        rule = _host_action_for(
            app,
            workspace_id=opening.workspace_id,
            host=name,
            port=port or (80 if blocked.plain else 443),
        )
        if rule == "deny":
            return HostOutcome.denied_by_rule
        # A browser allows this computer from a page served over HTTPS, and nothing else.
        needs_https = (
            blocked.plain
            and service.startswith("https:")
            and place_of(host) is HostPlace.local_network
        )
        question = _Question(view, Reach(host, new_host=True), needs_https)
        outcome = self._add(app, question)
        if outcome is not HostOutcome.asked:
            return outcome
        if opening.session_id is None:
            self._put_above(app, question)
        else:
            # The question waits as long as the person does, so it has a thread of its own.
            threading.Thread(
                target=self._ask_in_conversation, args=(app, question), daemon=True
            ).start()
        return HostOutcome.asked

    def _add(self, app: Any, question: _Question) -> HostOutcome:
        """Have a question wait, or say why it is not put."""
        self._close_ended(app)
        plugin = question.view.source.plugin
        with self._lock:
            if self._refusal(question) in self._refused:
                return HostOutcome.refused_before
            if question.key in self._waiting:
                return HostOutcome.asked_already
            if sum(key[:2] == plugin for key in self._waiting) >= MAX_WAITING:
                return HostOutcome.too_many_questions
            self._waiting[question.key] = question
        return HostOutcome.asked

    def _put_above(self, app: Any, question: _Question) -> None:
        """Have the app ask above the view."""
        opening, reach = question.view.opening, question.reach
        row = ViewHostRequested(
            opening=opening.id,
            plugin=question.view.source.plugin[1],
            plugin_title=opening.plugin_title,
            title=opening.title,
            host=reach.host,
            place=place_of(reach.host),
            needs_https=question.needs_https,
            method=reach.method,
            sign_in=reach.sign_in,
        )
        _publish(app, VIEW_HOST_REQUESTED, row.encode())

    def _ask_in_conversation(self, app: Any, question: _Question) -> None:
        """Ask as CLIO asks for any permission. Only a person answers it, never the reviewer."""
        from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

        opening, host = question.view.opening, question.host
        session_id = str(opening.session_id)
        title = opening.plugin_title
        place = place_of(host)
        args = {
            "host": host,
            "place": place.value,
            "plugin": question.view.source.plugin[1],
            "plugin_title": title,
            "view": opening.title,
            "needs_https": question.needs_https,
        }
        card = {
            "kind": "native",
            "permission_title": f"Let {title} connect to {host}",
            "summary": (
                f"The {opening.title} view of {title} wants to connect to {host}"
                f"{_WHERE[place]}, which the plugin does not list. Allowing adds it to what "
                f"{title} may reach.{_NEEDS_HTTPS if question.needs_https else ''}"
            ),
            "answers": ["allow", "deny"],
            # Kept for the plugin, not used once: the card words it so.
            "consent": {"scope": "plugin_host", "plugin": title, "host": host, "lasting": True},
            "trust_question": True,
            "asked_by": question.view.page.wire(),
        }
        try:
            asked = f"Let {title} connect to {host}?"
            plugin = question.view.source.plugin[1]
            about = TrustQuestion(TrustAbout.host, host, asked, plugin)
            alone = unattended_trust.answer_alone(app, session_id, about)
            if alone is not UnattendedTrust.ask:
                self._answered_alone(app, question, alone)
                return
            answer = gate._ask_person(
                app,
                session_id,
                "plugin_view_host",
                args,
                card,
                host,
                gate.script_grants.approval_mode(app.state.sessions.get(session_id)),
                "ask",
                question.withdrawn,
            )
        except Exception:
            logger.exception("view host question failed view=%s host=%s", opening.view, host)
            self._forget(app, question)
            return
        if getattr(answer, "outcome", "") == "cancelled":
            self._forget(app, question)
        else:
            self._settle(app, question, allow=answer == "allow")

    def _answered_alone(self, app: Any, question: _Question, answer: UnattendedTrust) -> None:
        """Do what the setting says where nobody is there. In a script's run a yes is in the
        run's record alone, and the page loads again with it."""
        from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

        accepts = answer is UnattendedTrust.accept
        if accepts and is_unattended(app, str(question.view.opening.session_id)):
            self._forget(app, question)
            reload_views(app, question.view.source.plugin)
        elif accepts:
            self._settle(app, question, allow=True)
        else:
            self._forget(app, question)  # the setting may change, so the no is not kept

    def _settle(self, app: Any, question: _Question, *, allow: bool) -> None:
        plugin = question.view.source.plugin
        question.allowed = allow
        if allow and question.page:
            approve_host(app, *plugin, question.host)
        elif not allow:
            with self._lock:
                self._refused.add(self._refusal(question))
        self._forget(app, question)
        if allow and question.page:
            reload_views(app, plugin)

    def _forget(self, app: Any, question: _Question) -> None:
        opening = question.view.opening
        with self._lock:
            if self._waiting.get(question.key) is not question:
                return  # Withdrawn already, and perhaps asked again since.
            del self._waiting[question.key]
        question.over.set()
        if opening.session_id is None:
            row = ViewHostSettled(
                opening=opening.id,
                host=question.host,
                method=question.reach.method,
                sign_in=question.reach.sign_in,
            )
            _publish(app, VIEW_HOST_SETTLED, row.encode())

    @staticmethod
    def _refusal(question: _Question) -> tuple[_Key, str]:
        opening = question.view.opening
        return question.key, opening.session_id or opening.workspace_id


def _publish(app: Any, kind: str, payload: dict[str, Any]) -> None:
    app.state.bus.publish(Event(type=kind, session_id=GLOBAL_EVENT_STREAM, payload=payload))


def host_questions(app: Any) -> HostQuestions:
    """The app's questions, made on first use."""
    questions = getattr(app.state, "view_host_questions", None)
    if questions is None:
        questions = app.state.view_host_questions = HostQuestions()
    return questions
