"""``host.file.linked``: a file that the open one names, for a data function of a viewer.

A format may keep its data in other files: an HDF5 file links to an object of another one, or
draws a dataset from several. Which of them a viewer may read:

* one of the workspace, or of the folder the open file is in, at once;
* CLIO's own files and the person's keys never, and no question is asked;
* any other after the person said so, once for each file: with a permission request in a
  conversation, above the view outside one, and with the setting of
  :mod:`clio_agent.gact.unattended_trust` where nobody is there. The answer holds for that plugin
  in that conversation or workspace while the server runs.

Where the plugin reads only what is listed for it (``sandbox.strict_reads``) that is the
workspace, and nothing beyond it is asked about.
"""

from __future__ import annotations

import threading
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.host import HostError, HostReason
from clio.settings import UnattendedTrust
from clio_agent.gact import unattended_trust
from clio_agent.gact.unattended_trust import TrustAbout, TrustQuestion

if TYPE_CHECKING:
    from clio_agent.plugin_host._scope import HostScope

__all__ = ["TOOL", "linked_file"]

#: The permission row's tool name.
TOOL = "plugin_view_file"
_LOCK = threading.Lock()


def _own_folder(scope: HostScope) -> Path | None:
    """The folder the open file is in, when it is the person's and not a store of CLIO's."""

    from clio_agent.gact.views.contract import WorkspaceFileSource  # noqa: PLC0415

    if scope.file is None:
        return None
    if scope.opened is not None and not isinstance(scope.opened.view.file, WorkspaceFileSource):
        return None
    return next(iter(scope.file.files.values())).resolve().parent


def _answers(app: Any) -> dict[tuple[str, str, str, str], bool]:
    """What the person said, by plugin, file, and conversation or workspace."""

    found = getattr(app.state, "plugin_linked_files", None)
    if found is None:
        found = app.state.plugin_linked_files = {}
    return found  # type: ignore[no-any-return]


def _one_at_a_time(app: Any, plugin: str, where: str) -> threading.Lock:
    """The lock of a plugin's questions in a conversation or workspace."""

    with _LOCK:
        locks = getattr(app.state, "plugin_linked_file_questions", None)
        if locks is None:
            locks = app.state.plugin_linked_file_questions = {}
        return locks.setdefault((plugin, where), threading.Lock())  # type: ignore[no-any-return]


def linked_file(
    scope: HostScope, target: str, beside: Path | None, ask: bool, withdrawn: threading.Event
) -> Path:
    """:meth:`clio.host.OpenFile.linked`. It may wait for a person: not for an event loop.

    ``withdrawn`` takes the question away once it is set.
    """

    from clio_agent.runtime.read_profiles import (  # noqa: PLC0415
        protected_paths,
        strict_for_plugin,
    )

    if scope.file is None or not scope.file.files:
        raise HostError(HostReason.file_unavailable, "no file is open")
    opened = next(iter(scope.file.files.values())).resolve()
    strict = strict_for_plugin(scope.plugin)
    own = None if strict else _own_folder(scope)
    roots = [scope.workspace.resolve(), *([own] if own is not None else [])]
    where = scope.session_id or scope.workspace_id
    answers = _answers(scope.app)

    def key(path: Path) -> tuple[str, str, str, str]:
        return (scope.marketplace, scope.plugin, str(path), where)

    def given(path: Path) -> bool:
        return any(path.is_relative_to(root) for root in roots) or answers.get(key(path), False)

    holder = beside.resolve() if beside is not None else opened
    if holder != opened and not given(holder):
        raise HostError(HostReason.path_outside, f"{beside} is no file of this view")
    found = (holder.parent / target).resolve()
    shown = f"{holder.name} names {found}"
    if given(found):
        if not found.is_file():
            raise HostError(HostReason.file_unavailable, f"{shown}, which is not there")
        return found
    if any(found == path or found.is_relative_to(path) for path in protected_paths()):
        raise HostError(
            HostReason.path_outside, f"{shown}, which CLIO keeps closed to every plugin"
        )
    if strict:
        raise HostError(
            HostReason.path_outside,
            f"{shown}, and a setting of this CLIO lets plugins read only the workspace",
        )
    if not found.is_file():
        raise HostError(HostReason.file_unavailable, f"{shown}, which is not there")
    refused = HostError(
        HostReason.path_outside, f"{shown}, outside the workspace, and nobody allowed reading it"
    )
    if not ask or not scope.asks:
        raise refused
    waits = scope.opened.waits if scope.opened is not None else None
    if waits is None:
        raise refused
    with waits, _one_at_a_time(scope.app, scope.plugin, where):
        if key(found) not in answers:  # another request may have had its answer meanwhile
            allowed = _answer(scope, holder.name, found, withdrawn, lambda: given(found))
            if allowed is None:
                raise HostError(HostReason.stopped, "the question went without the person's answer")
            answers[key(found)] = allowed
    if not answers[key(found)]:
        raise refused
    return found


def _answer(
    scope: HostScope,
    holder: str,
    found: Path,
    withdrawn: threading.Event,
    allowed: Callable[[], bool],
) -> bool | None:
    """Whether the plugin may read ``found``; ``None``: nobody said."""

    title = (scope.declaration.title if scope.declaration is not None else "") or scope.plugin
    about = TrustQuestion(TrustAbout.file, str(found), f"Let {title} read {found}?", scope.plugin)
    alone = unattended_trust.answer_alone(scope.app, scope.session_id, about)
    if alone is not UnattendedTrust.ask:
        return alone is UnattendedTrust.accept
    assert scope.opened is not None
    view = scope.opened.view
    if not scope.session_id:
        from clio_agent.gact.views.access import access_questions  # noqa: PLC0415

        return access_questions(scope.app).ask(scope.app, view, allowed=allowed, file=str(found))
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415

    card = {
        "kind": "native",
        "permission_title": f"Let {title} read {found}",
        "summary": (
            f"{holder} names {found}, which is outside this workspace. {title} needs it to show "
            "you what is there. Your answer holds for this file, in this conversation."
        ),
        "answers": ["allow", "deny"],
        # Kept beyond the call: the card says Allow, and not once.
        "consent": {"scope": "plugin_file", "plugin": title, "path": str(found), "lasting": True},
        "trust_question": True,
        "asked_by": view.page.wire(),
    }
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        scope.app,
        scope.session_id,
        TOOL,
        {"path": str(found), "named_by": holder, "plugin": title, "view": view.opening.title},
        card,
        str(found),
        gate.script_grants.approval_mode(scope.state.sessions.get(scope.session_id)),
        "ask",
        withdrawn,
    )
    if getattr(answer, "outcome", "") == "cancelled":
        return None
    return answer == "allow"
