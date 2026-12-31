"""A sign-in a plugin's request needs and nobody gave yet: the person is asked for it there.

* A data function of a view the person has open: above that view
  (:mod:`clio_agent.gact.views.access`), in a conversation too.
* Any other code, in a conversation: a permission request (the tool :data:`TOOL`).

The request waits, and goes on with the sign-in once it is there. A secret of the plugin's own goes
from the field to ``PUT /v1/plugins/{marketplace}/{plugin}/sign-ins/{name}``, which keeps it in the
vault and answers what waits for it (:func:`given`). The question has the sign-in's name and never
its value, so nothing that keeps the question keeps that.

Without one the request fails with ``sign_in_missing``. "Not now" holds for the rest of the turn, or
while the view is open, so that what asks again and again does not ask the person each time. Where
nobody is there no setting can stand in for a key: it fails at once.
"""

from __future__ import annotations

import logging
import threading
from typing import TYPE_CHECKING, Any

from clio.host import HostError, HostReason
from clio.settings import UnattendedTrust
from clio_agent.plugins.sign_ins import SignInRow, SignInState, sign_in_rows

if TYPE_CHECKING:
    from clio_agent.gact.views.openings import OpenView
    from clio_agent.plugin_host._scope import HostScope
    from clio_agent.plugins.declaration import SignInPart

__all__ = ["TOOL", "ask", "given", "not_given"]

logger = logging.getLogger(__name__)

#: The permission row's tool name.
TOOL = "plugin_sign_in"
_LOCK = threading.Lock()


def _title(scope: HostScope) -> str:
    return (scope.declaration.title if scope.declaration is not None else "") or scope.plugin


def _named(part: SignInPart, row: SignInRow | None = None) -> str:
    """The sign-in for a person: its title, or the service of the connection."""

    service = row.connection_title if row is not None else ""
    return part.title or f"{service or part.connection} sign-in"


def not_given(scope: HostScope, part: SignInPart, why: str = "") -> HostError:
    """The error of a request whose sign-in is not there. A person and the model read it."""

    kind = "key" if part.connection is None else "sign-in"
    said = f"no {kind} was given: {_title(scope)} needs the {_named(part)}"
    return HostError(HostReason.sign_in_missing, f"{said}{why and f', {why}'}")


def ask(scope: HostScope, part: SignInPart, missing: HostError, withdrawn: threading.Event) -> None:
    """Return once the person gave the sign-in ``part``.

    Args:
        scope: The run that needs it.
        part: The sign-in.
        missing: What the request fails with where there is nothing to ask for: a connection that
            is saved and holds nothing a request can carry.
        withdrawn: Takes the question away once it is set.

    Raises:
        HostError: ``sign_in_missing`` when they did not, or could not be asked; ``stopped`` when
            the question went without an answer.
    """

    if _row(scope, part) is None:
        raise missing
    view = scope.opened.view if scope.opened is not None else None
    if not scope.asks or (view is not None and view.loaded is not None):
        raise not_given(scope, part, "and nobody can be asked for it here")
    if scope.opened is not None and view is not None and view.on_screen:
        with scope.opened.waits:
            answer = _above(scope, part, view, withdrawn)
    elif scope.session_id:
        answer = _in_conversation(scope, part, withdrawn)
    else:
        raise not_given(scope, part, "and nobody can be asked for it here")
    if answer is None:
        raise HostError(HostReason.stopped, "the question went without the person's answer")
    if not answer:
        again = "" if view is not None else ". CLIO asks again when it is needed in a later message"
        raise not_given(scope, part, f"and it was not given now{again}")


def _row(scope: HostScope, part: SignInPart) -> SignInRow | None:
    """What the question shows of the sign-in; ``None``: it is there."""

    assert scope.declaration is not None  # it lists ``part``
    rows = sign_in_rows(scope.marketplace, scope.declaration)
    row = next(row for row in rows if row.name == part.name)
    return None if row.state is SignInState.ready else row


def _above(
    scope: HostScope, part: SignInPart, view: OpenView, withdrawn: threading.Event
) -> bool | None:
    from clio_agent.gact.views.access import access_questions  # noqa: PLC0415

    return access_questions(scope.app).ask(
        scope.app,
        view,
        allowed=lambda: _row(scope, part) is None,
        sign_in=_row(scope, part),
        withdrawn=withdrawn,
    )


def _in_conversation(scope: HostScope, part: SignInPart, withdrawn: threading.Event) -> bool | None:
    """The person's answer to a permission request; ``None``: the turn was stopped."""

    from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415
    from clio_agent.gact.unattended_trust import what_now  # noqa: PLC0415

    # On bypass the person may well be there, and nothing but they can answer this.
    alone = is_unattended(scope.app, scope.session_id)
    if alone and what_now(scope.app, scope.session_id) is not UnattendedTrust.ask:
        logger.warning(
            "plugin sign-in not given reason=nobody_there plugin=%s sign_in=%s session=%s",
            *(scope.plugin, part.name, scope.session_id),
        )
        raise not_given(scope, part, "and nobody is there to give it")
    with _LOCK:
        kept = _kept(scope.app)
        turn, lock, refused = kept.get(scope.session_id, ("", None, None))
        if lock is None or refused is None or turn != scope.turn:
            lock, refused = threading.Lock(), set()
            kept[scope.session_id] = (scope.turn, lock, refused)
    key = (scope.marketplace, scope.plugin, part.name)
    with lock:
        row = _row(scope, part)  # another call may have had the answer while this waited
        if row is None:
            return True
        if key in refused:
            return False
        answer = _put(scope, part, row, withdrawn)
        if answer is False and scope.turn:
            refused.add(key)
        return answer


def _put(
    scope: HostScope, part: SignInPart, row: SignInRow, withdrawn: threading.Event
) -> bool | None:
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

    title, what = _title(scope), _named(part, row)
    view = scope.opened.view.opening.title if scope.opened is not None else ""
    card = {
        "kind": "native",
        "permission_title": f"Give {title} your {what}",
        "summary": (
            f"{title} needs your {what} for {', '.join(row.hosts)}. It is kept in CLIO's vault "
            "and added when a request is sent. The plugin's code never sees it."
        ),
        "answers": ["allow", "deny"],
        "consent": {"scope": "plugin_sign_in", "plugin": title, "lasting": True},
        "trust_question": True,
    }
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        scope.app,
        scope.session_id,
        TOOL,
        {
            "marketplace": scope.marketplace,
            "plugin": scope.plugin,
            "plugin_title": title,
            "view": view,
            "sign_in": row.model_dump(mode="json"),
        },
        card,
        part.name,
        gate.script_grants.approval_mode(scope.state.sessions.get(scope.session_id)),
        "ask",
        withdrawn,
    )
    if getattr(answer, "outcome", "") == "cancelled":
        return None
    return answer == "allow" and _row(scope, part) is None


def given(app: Any, marketplace: str, plugin: str, name: str) -> None:
    """The person gave a plugin its secret ``name``, wherever they did: answer what waits for it."""

    from clio_agent.gact.permission_gate import resolve_permission  # noqa: PLC0415
    from clio_agent.gact.views.access import access_questions  # noqa: PLC0415

    access_questions(app).given((marketplace, plugin), name)
    for pid, row in list(app.state.permissions.items()):
        call = row.get("tool_call") or {}
        if row.get("status") != "pending" or call.get("tool_name") != TOOL:
            continue
        asked = call["input"]
        about = (asked["marketplace"], asked["plugin"], asked["sign_in"]["name"])
        if about == (marketplace, plugin, name):
            resolve_permission(app, pid, "allow")


def _kept(
    app: Any,
) -> dict[str, tuple[str, threading.Lock, set[tuple[str, str, str]]]]:
    """By conversation: its turn, the lock of its questions, and what was refused in that turn."""

    found = getattr(app.state, "plugin_keys_refused", None)
    if found is None:
        found = app.state.plugin_keys_refused = {}
    return found  # type: ignore[no-any-return]
