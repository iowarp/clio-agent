"""The hosts a plugin may reach, and the question when its page tries another.

A plugin declares its hosts. A page that tries one it did not declare is stopped by the
engine, which reports it; the person is then asked whether to add the host. What they approve
is kept with the plugin's trust and counts as declared from then on, for the plugin's pages
and its worker alike: :func:`reachable_hosts` is the one answer to what a plugin may reach.
"""

from __future__ import annotations

import json
import logging
import threading
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from pydantic import TypeAdapter, ValidationError

from clio_agent.gact.events import GLOBAL_EVENT_STREAM, Event
from clio_agent.gact.views.contract import (
    VIEW_HOST_REQUESTED,
    VIEW_HOST_SETTLED,
    VIEW_RELOAD,
    ApprovedHost,
    ViewHostRequested,
    ViewHostSettled,
    ViewReload,
)
from clio_agent.gact.views.openings import OpenView, view_openings

__all__ = [
    "MAX_WAITING",
    "HostQuestions",
    "approve_host",
    "approved_hosts",
    "blocked_hosts",
    "host_questions",
    "reachable_hosts",
]

logger = logging.getLogger(__name__)

#: The questions one plugin may have open at once. A host beyond them is asked about when the
#: page tries it again.
MAX_WAITING = 3
#: Where an approval is kept in the plugin store's record of a marketplace, by plugin.
_KEY = "approved_hosts"
#: What a navigation is reported under. A host is never a frame, so there is nothing to add:
#: a page opens an address with ``clio/link``.
_NAVIGATION = frozenset({"frame-src", "child-src", "form-action", "navigate-to"})
_APPROVED: TypeAdapter[str] = TypeAdapter(ApprovedHost)


# -- what a plugin may reach ------------------------------------------------------------


def _store(app: Any) -> Any:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    return plugin_service(app).store


def _holder(state: dict[str, Any], marketplace: str) -> dict[str, Any]:
    """What holds a marketplace's approvals. CLIO's own plugins have no marketplace record
    and cannot be removed, so theirs are beside them."""
    from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE  # noqa: PLC0415

    if marketplace == BUILTIN_MARKETPLACE:
        return state
    return state["marketplaces"].get(marketplace) or {}


def approved_hosts(app: Any, marketplace: str, plugin: str) -> tuple[str, ...]:
    """The hosts the person approved for a plugin, apart from those it declares."""
    state = _store(app)._view().state
    return tuple((_holder(state, marketplace).get(_KEY) or {}).get(plugin) or ())


def approve_host(app: Any, marketplace: str, plugin: str, host: str) -> None:
    """Keep the person's approval of ``host`` for a plugin, until the plugin is removed."""
    store = _store(app)
    with store.lock:
        state = store.read_state()
        holder = _holder(state, marketplace)
        kept = holder.setdefault(_KEY, {}).setdefault(plugin, [])
        if host not in kept:
            kept.append(host)
            store._write_state(state)


def reachable_hosts(
    app: Any, marketplace: str, plugin: str, declared: Iterable[str]
) -> tuple[str, ...]:
    """Every host a plugin may reach: what it declared, and what the person approved."""
    return tuple(dict.fromkeys([*declared, *approved_hosts(app, marketplace, plugin)]))


# -- what the engine reported -------------------------------------------------------------


def blocked_hosts(body: bytes) -> list[str]:
    """The hosts a report says a page was kept from, as the person could approve them.

    A report is the engine's, but a page decides what it is about, so only the host is read.
    This computer, an address without TLS, and what is no host are left out, as the manifest
    refuses them.

    Raises:
        ValueError: It is no report.
    """
    try:
        value = json.loads(body)
    except (UnicodeDecodeError, RecursionError) as exc:
        raise ValueError("not JSON") from exc
    # ``application/csp-report`` is one object, ``application/reports+json`` a list.
    rows = value if isinstance(value, list) else [value]
    found: list[str] = []
    for row in rows[:MAX_WAITING]:
        inner = row.get("csp-report") or row.get("body") if isinstance(row, dict) else None
        if not isinstance(inner, dict):
            raise ValueError("not a content policy report")
        directive = inner.get("effective-directive") or inner.get("effectiveDirective")
        directive = directive or str(inner.get("violated-directive") or "").partition(" ")[0]
        address = inner.get("blocked-uri") or inner.get("blockedURL")
        if directive in _NAVIGATION or not isinstance(address, str):
            continue
        try:
            parts = urlsplit(address)
            port = parts.port
        except ValueError:
            continue
        if parts.scheme not in {"https", "wss"}:
            continue
        host = (parts.hostname or "") + (f":{port}" if port not in (None, 443) else "")
        try:
            found.append(_APPROVED.validate_python(host))
        except ValidationError:
            continue
    return list(dict.fromkeys(found))


# -- the question -------------------------------------------------------------------------


@dataclass
class _Question:
    view: OpenView
    host: str
    withdrawn: threading.Event = field(default_factory=threading.Event)


class HostQuestions:
    """The questions about hosts that wait for a person, and what was refused.

    Both live with the server: a host a person refused is not asked about again for that
    plugin in that conversation, or, without one, in that workspace.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._waiting: dict[tuple[str, str, str], _Question] = {}
        self._refused: set[tuple[str, str, str, str]] = set()

    def report(self, app: Any, view: OpenView, hosts: Iterable[str]) -> None:
        """Ask about each host a page was kept from, unless that was asked or answered."""
        for host in hosts:
            why = self._ask(app, view, host)
            logger.info("view host blocked view=%s host=%s %s", view.opening.view, host, why)

    def answer(self, app: Any, opening: str, host: str, *, allow: bool) -> bool:
        """The person's answer to a question the app put. ``False``: nothing was asked."""
        question = self._question(opening, host)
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

    def _question(self, opening: str, host: str) -> _Question | None:
        with self._lock:
            return next(
                (
                    row
                    for row in self._waiting.values()
                    if row.view.opening.id == opening and row.host == host
                ),
                None,
            )

    def _ask(self, app: Any, view: OpenView, host: str) -> str:
        from clio_agent.gact.runtime.grants import _host_action_for  # noqa: PLC0415

        opening = view.opening
        name, _, port = host.partition(":")
        plugin = view.source.plugin
        if host in reachable_hosts(app, *plugin, view.source.network):
            return "outcome=allowed_already"
        rule = _host_action_for(
            app, workspace_id=opening.workspace_id, host=name, port=int(port or 443)
        )
        if rule == "deny":
            return "outcome=denied_by_rule"
        self._close_ended(app)
        question = _Question(view, host)
        with self._lock:
            if self._refusal(question) in self._refused:
                return "outcome=refused_before"
            if (*plugin, host) in self._waiting:
                return "outcome=asked_already"
            if sum(key[:2] == plugin for key in self._waiting) >= MAX_WAITING:
                return "outcome=too_many_questions"
            self._waiting[*plugin, host] = question
        if opening.session_id is None:
            row = ViewHostRequested(
                opening=opening.id,
                plugin=plugin[1],
                plugin_title=opening.plugin_title,
                title=opening.title,
                host=host,
            )
            _publish(app, VIEW_HOST_REQUESTED, row.encode())
        else:
            # The question waits as long as the person does, so it has a thread of its own.
            threading.Thread(
                target=self._ask_in_conversation, args=(app, question), daemon=True
            ).start()
        return "outcome=asked"

    def _ask_in_conversation(self, app: Any, question: _Question) -> None:
        """Ask as CLIO asks for any permission. Only a person answers it, never the reviewer."""
        from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

        opening, host = question.view.opening, question.host
        session_id = str(opening.session_id)
        title = opening.plugin_title
        args = {"host": host, "plugin": question.view.source.plugin[1], "view": opening.title}
        card = {
            "kind": "native",
            "permission_title": f"Let {title} connect to {host}",
            "summary": (
                f"The {opening.title} view of {title} wants to connect to {host}, which the "
                f"plugin does not list. Allowing adds it to the sites {title} may reach."
            ),
            "answers": ["allow", "deny"],
            # Kept for the plugin, not used once: the card words it so.
            "consent": {"scope": "plugin_host", "plugin": title, "host": host, "lasting": True},
        }
        try:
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

    def _settle(self, app: Any, question: _Question, *, allow: bool) -> None:
        plugin = question.view.source.plugin
        if allow:
            approve_host(app, *plugin, question.host)
        else:
            with self._lock:
                self._refused.add(self._refusal(question))
        self._forget(app, question)
        if allow:
            approved = list(approved_hosts(app, *plugin))
            for opening in view_openings(app).of_plugin(plugin):
                _publish(app, VIEW_RELOAD, ViewReload(opening=opening, approved=approved).encode())

    def _forget(self, app: Any, question: _Question) -> None:
        opening = question.view.opening
        key = (*question.view.source.plugin, question.host)
        with self._lock:
            if self._waiting.get(key) is not question:
                return  # Withdrawn already, and perhaps asked again since.
            del self._waiting[key]
        if opening.session_id is None:
            row = ViewHostSettled(opening=opening.id, host=question.host)
            _publish(app, VIEW_HOST_SETTLED, row.encode())

    @staticmethod
    def _refusal(question: _Question) -> tuple[str, str, str, str]:
        opening = question.view.opening
        return (
            *question.view.source.plugin,
            question.host,
            opening.session_id or opening.workspace_id,
        )


def _publish(app: Any, kind: str, payload: dict[str, Any]) -> None:
    app.state.bus.publish(Event(type=kind, session_id=GLOBAL_EVENT_STREAM, payload=payload))


def host_questions(app: Any) -> HostQuestions:
    """The app's questions, made on first use."""
    questions = getattr(app.state, "view_host_questions", None)
    if questions is None:
        questions = app.state.view_host_questions = HostQuestions()
    return questions
