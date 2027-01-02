"""What a plugin's pages may use beyond playing sound and video, which every page may.

The capabilities of :data:`clio.host.FOR_PAGES` are stated on
the plugin's class, beside its hosts, and the person reads them on its card. A page that needs one
its plugin does not list is not refused: the person is asked, as for a host it does not list. What
they allow is kept with the plugin's trust. A no holds for that plugin in that conversation or
workspace while the server runs, and where nobody is there the setting of
:mod:`clio_agent.gact.unattended_trust` answers.

A live connection is stated for one reason: it reaches beyond the hosts on the card, and no
browser can hold it to them. A page has its policy from when it was loaded, so a yes to it loads
the plugin's open pages again. CLIO opens the microphone and the camera itself and passes on what
they give, so those begin at once.
"""

from __future__ import annotations

import threading
from typing import TYPE_CHECKING, Any

from clio.host import FOR_PAGES, Capability
from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.unattended_trust import TrustAbout, TrustQuestion
from clio_agent.plugins.store import Approved

if TYPE_CHECKING:
    from collections.abc import Iterable

    from clio_agent.gact.views.openings import OpenView

__all__ = ["TOOL", "allow_for_page", "page_capabilities", "withdraw_capability"]

#: The permission row's tool name.
TOOL = "plugin_view_capability"

#: What each lets a page do, after "Let <plugin>", and what the person should know of it.
_WORDS = {
    Capability.live_connections: (
        "open live audio and video connections",
        "CLIO cannot limit where it goes, so what the page shows and hears can be sent to any "
        "computer.",
    ),
    Capability.microphone: (
        "use your microphone",
        "CLIO opens it, shows while it is on, and lets you turn it off.",
    ),
    Capability.camera: (
        "use your camera",
        "CLIO opens it, shows while it is on, and lets you turn it off.",
    ),
    Capability.answer: (
        "read the agent's answers as they are written",
        "The page can pass them on to the hosts its plugin may reach.",
    ),
    Capability.thinking: (
        "read the agent's visible thinking as it is written",
        "The page can pass it on to the hosts its plugin may reach.",
    ),
    Capability.send_messages: (
        "send what you say as your message",
        "Without it, what CLIO heard waits in the message box until you send it.",
    ),
    Capability.save_changes: (
        "save what you change in it without pressing Save",
        "Each save keeps the version before it. Without it, CLIO asks you to save the changes.",
    ),
}


def _store(app: Any) -> Any:
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    return plugin_service(app).store


def page_capabilities(
    app: Any, plugin: tuple[str, str], declared: Iterable[Capability], session_id: str | None
) -> list[Capability]:
    """What the pages of ``plugin`` may use now: what its class lists, what the person allowed,
    and what a script's run accepted with nobody there."""

    approved = _store(app).approved(*plugin, Approved.capability)
    of_run = unattended_trust.accepted(app, session_id or "", TrustAbout.capability, plugin[1])
    may = {*declared, *approved, *of_run}
    return [one for one in Capability if one in FOR_PAGES and one in may]


def allow_for_page(
    app: Any, view: OpenView, capability: Capability, withdrawn: threading.Event
) -> bool:
    """Whether the page of ``view`` may use ``capability``, after asking when nobody said. It may
    wait for a person: not for an event loop. ``withdrawn`` takes the question away once set."""

    from clio_agent.gact.views.access import access_questions  # noqa: PLC0415

    opening, plugin = view.opening, view.source.plugin

    def allowed() -> bool:
        return capability in page_capabilities(
            app, plugin, view.source.capabilities, opening.session_id
        )

    if allowed():
        return True
    does, means = _WORDS[capability]
    title = f"Let {opening.plugin_title} {does}"
    question = TrustQuestion(TrustAbout.capability, capability, f"{title}?", plugin[1])
    alone = unattended_trust.answer_alone(app, opening.session_id or "", question)
    if alone is not UnattendedTrust.ask:
        if alone is UnattendedTrust.accept:
            _keep(app, view, capability, of_run=_is_script(app, opening.session_id))
        return alone is UnattendedTrust.accept

    def in_conversation() -> bool | None:
        summary = f"The {opening.title} view of {opening.plugin_title} wants to {does}. {means}"
        return _in_conversation(app, view, capability, title, summary, withdrawn)

    answer = access_questions(app).ask(
        app,
        view,
        allowed=allowed,
        capability=capability,
        withdrawn=withdrawn,
        put=in_conversation if opening.session_id else None,
    )
    if answer and not allowed():
        _keep(app, view, capability)
    return bool(answer)


def withdraw_capability(app: Any, marketplace: str, plugin: str, capability: str) -> bool:
    """Take the person's yes back; ``False``: they had not given it. The plugin's open pages load
    again without it."""

    from clio_agent.gact.views.hosts import reload_views  # noqa: PLC0415

    if not _store(app).withdraw(marketplace, plugin, Approved.capability, capability):
        return False
    reload_views(app, (marketplace, plugin))
    return True


def _is_script(app: Any, session_id: str | None) -> bool:
    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

    return is_unattended(app, session_id or "")


def _keep(app: Any, view: OpenView, capability: Capability, *, of_run: bool = False) -> None:
    """Keep a yes; what a script's run accepted is in the run's own record already."""

    from clio_agent.gact.views.hosts import reload_views  # noqa: PLC0415

    if not of_run:
        _store(app).approve(*view.source.plugin, Approved.capability, capability.value)
    if capability is Capability.live_connections:
        reload_views(app, view.source.plugin)


def _in_conversation(
    app: Any,
    view: OpenView,
    capability: Capability,
    title: str,
    summary: str,
    withdrawn: threading.Event,
) -> bool | None:
    """The person's answer to a permission request; ``None``: it went without one."""

    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

    opening = view.opening
    session_id = str(opening.session_id)
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        app,
        session_id,
        TOOL,
        {
            "capability": capability.value,
            "plugin": opening.plugin_title or view.source.plugin[1],
            "view": opening.title,
        },
        {
            "kind": "native",
            "permission_title": title,
            "summary": summary,
            "answers": ["allow", "deny"],
            "consent": {
                **{"scope": "plugin_capability", "plugin": opening.plugin_title},
                **{"capability": capability.value, "lasting": True},
            },
            "trust_question": True,
            "asked_by": view.page.wire(),
        },
        capability.value,
        gate.script_grants.approval_mode(app.state.sessions.get(session_id)),
        "ask",
        withdrawn,
    )
    if getattr(answer, "outcome", "") == "cancelled":
        return None
    return bool(answer == "allow")
