"""What a plugin's request needs a yes for, and getting it.

A plugin reaches the hosts its card has, and code that only reads sends ``GET`` and ``HEAD``. A
host, a method or a sign-in beyond that is a question to the person, one for the whole request:

* in a conversation, a permission request (the tool :data:`TOOL`), which the app also shows above
  the view that caused it;
* for a view opened outside one, a question above the view (:mod:`clio_agent.gact.views.hosts`);
* where nobody is there, the setting of :mod:`clio_agent.gact.unattended_trust` answers.

A yes is kept with the plugin's trust, and in a script's run while the run accepts. A no holds
for that plugin in that conversation or workspace while the server runs. What tries the same
while the question waits has the same answer.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from dataclasses import dataclass, replace
from enum import StrEnum
from typing import TYPE_CHECKING, Any

from clio.host import HostError, HostReason
from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.unattended_trust import TrustAbout, TrustQuestion
from clio_agent.plugins.store import Approved

if TYPE_CHECKING:
    from clio_agent.plugin_host._scope import HostScope

__all__ = ["READS", "TOOL", "Reach", "ask", "beyond", "beyond_kept"]

#: The permission row's tool name.
TOOL = "plugin_view_host"
#: What code that only reads may send without a question.
READS = frozenset({"GET", "HEAD"})
#: The methods whose request is a body to send, as a person would say it.
_SENDS = frozenset({"POST", "PUT", "PATCH"})
_ASKING_LOCK = threading.Lock()


@dataclass(frozen=True)
class Reach:
    """What of one request the plugin may not do yet.

    Attributes:
        host: Where it goes, as ``network`` writes a host.
        new_host: The plugin may not reach that host.
        method: The method, when its code only reads and nobody allowed it there.
        sign_in: The sign-in's connection, when the person did not connect that endpoint.
    """

    host: str
    new_host: bool = False
    method: str = ""
    sign_in: str = ""

    def __bool__(self) -> bool:
        return bool(self.new_host or self.method or self.sign_in)

    @property
    def parts(self) -> list[tuple[TrustAbout, Approved, str]]:
        """What a yes allows: what it is about, and the entry it is kept as."""

        found: list[tuple[TrustAbout, Approved, str]] = []
        if self.new_host:
            found.append((TrustAbout.host, Approved.host, self.host))
        if self.method:
            found.append((TrustAbout.method, Approved.method, f"{self.method} {self.host}"))
        if self.sign_in:
            found.append((TrustAbout.sign_in, Approved.sign_in, f"{self.sign_in} {self.host}"))
        return found

    def does(self, *, whose: str = "your") -> str:
        """What the plugin would do, as a person would say it, after "let the plugin"."""

        if self.sign_in:
            return f"use {whose} {self.sign_in} sign-in at {self.host}"
        if self.method in _SENDS:
            return f"send data to {self.host}"
        if self.method == "DELETE":
            return f"delete data at {self.host}"
        if self.method:
            return f"send {self.method} requests to {self.host}"
        return f"connect to {self.host}"

    def title(self, plugin: str) -> str:
        """The question, as the card's title."""

        return f"Let {plugin} {self.does()}"

    def summary(self, plugin: str) -> str:
        """The question with what a yes means."""

        said = [f"{plugin} wants to connect to {self.host}"]
        said[0] += ", which the plugin does not list." if self.new_host else "."
        if self.method:
            said.append(
                f"It wants to send a {self.method} request, which can change something there. "
                "This part of it only reads by itself."
            )
        if self.sign_in:
            said.append(
                f"It wants to send your {self.sign_in} sign-in, and you have not connected "
                "this address in CLIO."
            )
        said.append(f"Allowing lets {plugin} do this from now on.")
        return " ".join(said)


def _title(scope: HostScope) -> str:
    return (scope.declaration.title if scope.declaration is not None else "") or scope.plugin


def beyond(scope: HostScope, wanted: Reach) -> Reach:
    """``wanted`` without what the person, or a run with nobody there, has allowed by now."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    store = plugin_service(scope.app).store

    def allowed(about: TrustAbout, kind: Approved, entry: str) -> bool:
        return entry in store.approved(scope.marketplace, scope.plugin, kind) or (
            entry in unattended_trust.accepted(scope.app, scope.session_id, about, scope.plugin)
        )

    return _without(wanted, allowed)


def beyond_kept(app: Any, plugin: tuple[str, str], wanted: Reach) -> Reach:
    """``wanted`` without what the person allowed the plugin for good."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    store = plugin_service(app).store
    return _without(wanted, lambda _about, kind, entry: entry in store.approved(*plugin, kind))


def _without(wanted: Reach, allowed: Callable[[TrustAbout, Approved, str], bool]) -> Reach:
    left = {about for about, kind, entry in wanted.parts if not allowed(about, kind, entry)}
    return replace(
        wanted,
        new_host=TrustAbout.host in left,
        method=wanted.method if TrustAbout.method in left else "",
        sign_in=wanted.sign_in if TrustAbout.sign_in in left else "",
    )


def _approve(app: Any, plugin: tuple[str, str], reach: Reach) -> None:
    """Keep the person's yes with their trust of the plugin."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    store = plugin_service(app).store
    for _about, kind, entry in reach.parts:
        store.approve(*plugin, kind, entry)


class _Why(StrEnum):
    """Why a request may not be sent."""

    #: The person said no.
    refused = "refused"
    #: The question went without an answer.
    unanswered = "unanswered"
    #: Nobody was asked: a rule of the person's, or nobody can be.
    unasked = "unasked"


def _refusal(scope: HostScope, reach: Reach, why: _Why, message: str = "") -> HostError:
    """The error of a request that may not be sent. The person reads it on the plugin's page, or
    the model as what a tool said."""

    viewed, title = scope.opened is not None, _title(scope)
    does = reach.does(whose="your" if viewed else "the person's")
    if why is _Why.refused:
        said = f"{'You' if viewed else 'The person'} did not allow {title} to {does}"
    elif why is _Why.unanswered:
        said = f"Nobody answered whether {title} may {does}"
    else:
        said = f"{title} is not allowed to {does}"
    only_method = not (reach.new_host or reach.sign_in)
    if only_method and not viewed:
        said += ". A tool marked read-only sends GET and HEAD by itself"
    if why is _Why.unanswered:
        return HostError(HostReason.stopped, said)
    reason = HostReason.method_not_allowed if only_method else HostReason.host_not_allowed
    return HostError(reason, message or said)


def ask(scope: HostScope, wanted: Reach, port: int, withdrawn: threading.Event) -> None:
    """Return once the request may be sent. ``withdrawn`` takes the question away once it is
    set: the process that waits for it is gone.

    Raises:
        HostError: ``host_not_allowed`` or ``method_not_allowed`` after a no, ``stopped`` when
            the question went without an answer.
    """

    where = scope.session_id or scope.workspace_id
    waits = scope.opened.waits if scope.opened is not None else None
    lock = _lock_of(scope.app, (scope.plugin, wanted.host, where))
    if waits is not None:
        with waits, lock:
            _answered(scope, wanted, port, where, withdrawn)
        return
    with lock:
        _answered(scope, wanted, port, where, withdrawn)


def _answered(
    scope: HostScope, wanted: Reach, port: int, where: str, withdrawn: threading.Event
) -> None:
    from clio_agent.gact.runtime.grants import _host_action_for  # noqa: PLC0415
    from clio_agent.plugins.network_hosts import split_host  # noqa: PLC0415

    reach = beyond(scope, wanted)  # another request may have had its yes while this waited
    if not reach:
        return
    refused = _refused(scope.app)
    keys = {(scope.marketplace, scope.plugin, entry, where) for _, _, entry in reach.parts}
    host = split_host(reach.host)[0]
    rule = _host_action_for(scope.app, workspace_id=scope.workspace_id, host=host, port=port)
    if keys & refused:
        raise _refusal(scope, reach, _Why.refused)
    if not scope.asks or rule == "deny":
        raise _refusal(scope, reach, _Why.unasked)
    alone = UnattendedTrust.ask
    for about, _kind, entry in reach.parts:
        question = TrustQuestion(about, entry, f"{reach.title(_title(scope))}?", scope.plugin)
        alone = unattended_trust.answer_alone(scope.app, scope.session_id, question)
    if alone is UnattendedTrust.refuse:
        message = unattended_trust.refused_message(f"{reach.method} {reach.host}".strip())
        raise _refusal(scope, reach, _Why.unasked, message)
    if alone is UnattendedTrust.accept:
        from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

        if not is_unattended(scope.app, scope.session_id):  # a script's ends with its run
            _approve(scope.app, (scope.marketplace, scope.plugin), reach)
        return
    if scope.session_id:
        allowed = _in_conversation(scope, reach, withdrawn)
    elif scope.opened is not None:
        from clio_agent.gact.views.hosts import host_questions  # noqa: PLC0415

        allowed = host_questions(scope.app).ask_above(
            scope.app, scope.opened.view, reach, withdrawn
        )
    else:
        raise _refusal(scope, reach, _Why.unasked)
    if allowed is None:
        raise _refusal(scope, reach, _Why.unanswered)
    if not allowed:
        refused |= keys
        raise _refusal(scope, reach, _Why.refused)
    _approve(scope.app, (scope.marketplace, scope.plugin), reach)


def _in_conversation(scope: HostScope, reach: Reach, withdrawn: threading.Event) -> bool | None:
    """The person's answer to a permission request; ``None``: the turn was stopped."""

    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415
    from clio_agent.plugins.network_hosts import place_of  # noqa: PLC0415

    title, sid = _title(scope), scope.session_id
    named = {"method": reach.method, "sign_in": reach.sign_in}
    named = {key: value for key, value in named.items() if value}
    card = {
        "kind": "native",
        "permission_title": reach.title(title),
        "summary": reach.summary(title),
        "answers": ["allow", "deny"],
        "consent": {
            **{"scope": "plugin_host", "plugin": title, "host": reach.host, "lasting": True},
            **named,
        },
        "trust_question": True,
        **({"asked_by": scope.opened.view.page.wire()} if scope.opened is not None else {}),
    }
    view = scope.opened.view.opening.title if scope.opened is not None else ""
    place = place_of(reach.host).value
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        scope.app,
        sid,
        TOOL,
        {
            "host": reach.host,
            "place": place,
            "plugin": scope.plugin,
            "plugin_title": title,
            "view": view,
            **named,
        },
        card,
        reach.host,
        gate.script_grants.approval_mode(scope.state.sessions.get(sid)),
        "ask",
        withdrawn,
    )
    if getattr(answer, "outcome", "") == "cancelled":
        return None
    return answer == "allow"


def _lock_of(app: Any, key: tuple[str, str, str]) -> threading.Lock:
    """One question at a time about a host, for a plugin in a conversation or workspace."""

    with _ASKING_LOCK:
        locks = getattr(app.state, "plugin_host_questions", None)
        if locks is None:
            locks = app.state.plugin_host_questions = {}
        return locks.setdefault(key, threading.Lock())  # type: ignore[no-any-return]


def _refused(app: Any) -> set[tuple[str, str, str, str]]:
    found = getattr(app.state, "plugin_refused_hosts", None)
    if found is None:
        found = app.state.plugin_refused_hosts = set()
    return found  # type: ignore[no-any-return]
