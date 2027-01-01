"""Plugins that run with the person's own access, where no fence can hold their process.

A plugin's process is held to what its card says by the fence of this computer
(:func:`can_confine`). Where there is none, or one that cannot keep a process from reading or
from going online, nothing is refused for it: the plugin's card says so when the person is
asked to trust it, and their trust covers it (:func:`cover`). A plugin trusted on a computer
that lost its fence since is asked about once more, before its process starts
(:func:`allow_start`). ``sandbox.unconfined_plugins`` turned off forbids it for everyone; an
organization locks it in a managed policy.

What the person accepted is kept in the plugin store's record of the marketplace, by plugin.
"""

from __future__ import annotations

import logging
import threading
from collections.abc import Iterable, Sequence
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Literal

from clio_agent import conf
from clio_agent.plugins.personal_state import holder_of
from clio_agent.plugins.records import PRODUCT_MARKETPLACES
from clio_agent.runtime import sandbox, trace, windows_own_memory

if TYPE_CHECKING:
    from clio_agent.plugin_host._scope import HostScope

logger = logging.getLogger(__name__)

__all__ = [
    "NotAllowedError",
    "OwnAccess",
    "allow_start",
    "can_confine",
    "cover",
    "forbidden",
    "outside_containers",
]

#: Where it is kept in the plugin store's record of a marketplace, by plugin.
_KEY = "own_access"
_LOCK = threading.Lock()
_PROVEN: dict[int, bool] = {}


class OwnAccess(StrEnum):
    """Why a plugin's process was not started where nothing can confine it."""

    #: ``sandbox.unconfined_plugins`` is off.
    plugin_unconfined_forbidden = "plugin_unconfined_forbidden"
    #: The person said no, or nobody could be asked.
    plugin_unconfined_refused = "plugin_unconfined_refused"
    #: The turn was stopped while the question waited.
    plugin_unconfined_unanswered = "plugin_unconfined_unanswered"


class NotAllowedError(PermissionError):
    """A plugin's process may not start here; ``reason`` says why."""

    def __init__(self, reason: OwnAccess, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def can_confine() -> bool:
    """Whether this computer holds a plugin's process to its card: what it reads, what it
    writes and where it goes online. It is ``CardSetting.can_confine``.

    For the network that is a fence whose child leaves the computer only through CLIO's proxy
    (:data:`~clio_agent.runtime.sandbox.NET_NO_WAY_AROUND` says where each guarantee comes from).
    A fence whose programs can read CLIO's own memory holds nothing: the keys are there.
    """

    state = sandbox.current_state() or sandbox.install_sandbox()
    if not state.active or windows_own_memory.is_open(state.details):
        return False
    with _LOCK:
        if id(state) not in _PROVEN:
            _PROVEN.clear()
            _PROVEN[id(state)] = all(_holds(state))
        return _PROVEN[id(state)]


def outside_containers(argv: Sequence[str]) -> bool:
    """Whether a plugin's program ``argv`` runs in the sandbox of the agent's commands, where its
    other programs have a Windows container each: there it reads what they read, and can carry
    something out in the computer names it looks up."""
    from clio_agent.runtime import windows_containers  # noqa: PLC0415 - heavy
    from clio_agent.tools.prepared_launch import starts_from_environment  # noqa: PLC0415

    state = sandbox.current_state()
    return (
        state is not None
        and windows_containers.usable(state.details)
        and not windows_containers.fits(argv)
        and (
            not starts_from_environment(argv[0], argv[1:]) or windows_containers.known_outside(argv)
        )
    )


def _holds(state: sandbox.SandboxResult) -> tuple[bool, bool]:
    """Whether a plugin's process is held to its read rules, and to CLIO's proxy, from
    composing one. On Windows its container says it, not the sandbox around the commands."""

    import sys  # noqa: PLC0415

    from clio_agent.plugins.service import plugin_store_root  # noqa: PLC0415
    from clio_agent.runtime.read_profiles import plugin_worker_profile  # noqa: PLC0415

    own = plugin_store_root() / "data"
    own.mkdir(parents=True, exist_ok=True)
    try:
        composed = sandbox.wrap_confined(
            sys.executable,
            [],
            write_roots=(own,),
            profile=sandbox.PROFILE_SHELL,
            state=state,
            read_profile=plugin_worker_profile(own, None, own),
        )
    except sandbox.SandboxCompositionError as exc:
        logger.warning("plugin fence not proven reason=composition_failed: %s", exc)
        return False, False
    try:
        return composed.reads_enforced, sandbox.no_way_around_proxy(composed.result)
    finally:
        composed.release()


def forbidden() -> bool:
    """Whether plugins nothing can confine may not run at all."""

    return not conf.resolve(
        "sandbox.unconfined_plugins",
        env="CLIO_SANDBOX_UNCONFINED_PLUGINS",
        default=True,
        cast=conf.as_bool,
    )


def cover(entry: dict[str, Any], plugins: Iterable[str]) -> None:
    """Note in a marketplace's stored ``entry`` that the person trusted ``plugins`` on a card
    that said they run with their own access. For the trust step, under the store's lock, where
    :func:`can_confine` said no."""

    entry.setdefault(_KEY, {}).update(dict.fromkeys(plugins, True))


def _covered(store: Any, marketplace: str, plugin: str) -> bool:
    entry = holder_of(store.view(), marketplace) or {}
    return plugin in (entry.get(_KEY) or {})


def allow_start(scope: HostScope) -> None:
    """Return when the process of ``scope``'s plugin may start; ask first where it must be.

    CLIO's own plugins run in the server with the same access, so nothing is asked for one.

    Raises:
        NotAllowedError: It may not.
    """

    from clio.settings import UnattendedTrust  # noqa: PLC0415
    from clio_agent.gact import unattended_trust  # noqa: PLC0415
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    if can_confine():
        return
    title = (scope.declaration.title if scope.declaration is not None else "") or scope.plugin
    state = sandbox.current_state()
    trace.event(
        "PLUGIN-WORKER",
        "plugin_unconfined plugin=%s session=%s mechanism=%s reason=%s",
        *(scope.plugin, scope.session_id, state and state.mechanism, state and state.reason),
    )
    if scope.marketplace in PRODUCT_MARKETPLACES:
        return
    if forbidden():
        raise NotAllowedError(
            OwnAccess.plugin_unconfined_forbidden,
            f"{title} cannot run on this computer: nothing here can confine it, and the setting "
            "sandbox.unconfined_plugins does not let a plugin run without that.",
        )
    store = plugin_service(scope.app).store
    if _covered(store, scope.marketplace, scope.plugin):
        return
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.own_access,
        subject=scope.plugin,
        question=f"Run {title} with your own access?",
        plugin=scope.plugin,
    )
    alone = unattended_trust.answer_alone(scope.app, scope.session_id, about)
    if alone is UnattendedTrust.refuse:
        raise NotAllowedError(
            OwnAccess.plugin_unconfined_refused,
            unattended_trust.refused_message(f"running {title} where nothing can confine it"),
        )
    if alone is UnattendedTrust.accept:
        return  # nobody saw a card, so it is not kept: the next start is recorded too
    _ask(scope, title)
    with store.changing() as kept:
        if (entry := holder_of(kept, scope.marketplace)) is not None:
            entry.setdefault(_KEY, {})[scope.plugin] = True


def _ask_above(scope: HostScope, title: str, refused: NotAllowedError) -> None:
    """Ask above the view that needs the plugin, where there is no conversation."""

    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
    from clio_agent.gact.views.access import access_questions  # noqa: PLC0415

    if scope.opened is None:
        raise refused
    store = plugin_service(scope.app).store
    with scope.opened.waits:
        answer = access_questions(scope.app).ask(
            scope.app,
            scope.opened.view,
            allowed=lambda: _covered(store, scope.marketplace, scope.plugin),
            lacks=lacks(),
        )
    if answer is None:
        raise NotAllowedError(
            OwnAccess.plugin_unconfined_unanswered,
            f"the view was closed before the person said whether {title} may run",
        )
    if not answer:
        raise refused


#: What a computer cannot hold a plugin to its card with: it has no sandbox that keeps the plugin
#: from the person's files, or has one that cannot keep it off the network.
type Lacks = Literal["sandbox", "network"]


def lacks() -> Lacks:
    """What is missing here, where :func:`can_confine` says no."""

    state = sandbox.current_state()
    held = state is not None and state.active and _holds(state)[0]
    return "network" if held else "sandbox"


def _what_is_missing(title: str, missing: Lacks) -> str:
    if missing == "network":
        return (
            f"The sandbox on this computer keeps {title} from your keys and CLIO's records, but "
            "not off the network: its code can go online anywhere, past CLIO."
        )
    return f"This computer has no sandbox that can confine {title} now."


def _ask(scope: HostScope, title: str) -> None:
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

    refused = NotAllowedError(
        OwnAccess.plugin_unconfined_refused,
        f"{title} was not started: nothing on this computer can confine it, and nobody allowed "
        "it to run with your own access. Set up the sandbox (`clio sandbox setup`), or allow it.",
    )
    if not scope.asks:
        raise refused
    if not scope.session_id:
        _ask_above(scope, title, refused)
        return
    missing = lacks()
    card = {
        "kind": "native",
        "permission_title": f"Run {title} with your own access",
        "summary": (
            f"{_what_is_missing(title, missing)} If you allow it, its code may run without a sandbox too: "
            "it can then read and change anything you can, your keys and CLIO's own files "
            "included, and go online anywhere."
        ),
        "answers": ["allow", "deny"],
        "consent": {
            **{"scope": "plugin_own_access", "plugin": title, "lasting": True},
            "lacks": missing,
        },
        "trust_question": True,
        **({"asked_by": scope.opened.view.page.wire()} if scope.opened is not None else {}),
    }
    session = scope.state.sessions.get(scope.session_id)
    answer = gate._ask_person(
        scope.app,
        scope.session_id,
        "plugin_own_access",
        {"plugin": scope.plugin, "plugin_title": title},
        card,
        scope.plugin,
        gate.script_grants.approval_mode(session),
        "ask",
        threading.Event(),
    )
    if answer == "allow":
        return
    if getattr(answer, "outcome", "") == "cancelled":
        raise NotAllowedError(
            OwnAccess.plugin_unconfined_unanswered,
            f"the turn was stopped before the person said whether {title} may run",
        )
    raise refused
