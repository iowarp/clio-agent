"""Asks once about a plugin accepted before its card said that a part shares its sign-in.

:mod:`clio_agent.plugins.shared_sign_ins` says what that means and keeps the answer. The question
comes in the conversation, before the agent of a message has its tools, since the part starts
with them. A no leaves that part out, and the conversation does not ask again. A connector that
was turned on with no conversation is asked about here too, and a server the person wrote into
``mcp.yaml``, in the words of their own question
(:func:`clio_agent.gact.connector_outside.ask_to_share`)."""

from __future__ import annotations

from collections.abc import Collection
from typing import TYPE_CHECKING, Any

from clio.settings import UnattendedTrust
from clio_agent.connectors import shared_sandbox
from clio_agent.gact import connector_outside, unattended, unattended_trust
from clio_agent.gact.session_fleet import session_workspace_root
from clio_agent.gact.shared_question import Asking, ask_once
from clio_agent.plugins import shared_sign_ins
from clio_agent.plugins.personal_state import holder_of

if TYPE_CHECKING:
    from clio_agent.plugins.records import PluginRecord
    from clio_agent.plugins.store import PluginStore

__all__ = ["TOOL", "ask"]

#: The permission row's tool name, and the scope of its consent.
TOOL = "plugin_shared_sign_in"


def ask(app: Any, session_id: str, plugins: set[str], connectors: Collection[str] = ()) -> None:
    """Ask about each installed plugin of ``plugins``, each of the saved ``connectors``, and each
    server of the person's ``mcp.yaml``, that needs it, one after the other."""
    from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415

    if app is None or not session_id or not _may_need():
        return
    store = plugin_service(app).store
    for record in store.every_installed_record():
        if record.id in plugins and store.trusted(record):
            _ask_about(app, session_id, store, record)
    for server in (*sorted(connectors), *_written(app, session_id)):
        connector_outside.ask_to_share(app, session_id, server)


def _ask_about(app: Any, session_id: str, store: PluginStore, record: PluginRecord) -> None:
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle
    from clio_agent.plugin_host._declared import declaration_of  # noqa: PLC0415

    key = (session_id, record.id)
    if key in _refused(app) or not shared_sign_ins.missing(store, record):
        return
    parts = shared_sign_ins.missing(store, record)
    title, named = declaration_of(record).title or record.id, ", ".join(sorted(parts))
    about = unattended_trust.TrustQuestion(
        unattended_trust.TrustAbout.own_access,
        subject=record.id,
        question=f"Let {title} share what {named} signs in with?",
        plugin=record.id,
    )
    alone = unattended_trust.answer_alone(app, session_id, about)
    if alone is UnattendedTrust.accept:
        shared_sign_ins.allow_for_now(record, parts)
        return
    if alone is UnattendedTrust.refuse:
        _refused(app).add(key)
        return
    by_itself = session_id if unattended.is_unattended(app, session_id) else ""
    answer = ask_once(
        app,
        (TOOL, record.id, by_itself),
        gate.question_cancel_token(app, session_id),
        settled=lambda: None if shared_sign_ins.missing(store, record) else True,
        put=lambda asking: _put(app, session_id, record, title, named, asking),
        keep=lambda yes: _keep(store, record, parts) if yes else None,
    )
    if answer is False:
        _refused(app).add(key)


def _keep(store: PluginStore, record: PluginRecord, parts: set[str]) -> None:
    with store.changing() as state:
        if (entry := holder_of(state, record.marketplace)) is not None:
            kept = entry.setdefault(shared_sign_ins.KEY, {}).get(record.id, ())
            entry[shared_sign_ins.KEY][record.id] = sorted({*kept, *parts})


def _written(app: Any, session_id: str) -> list[str]:
    """The servers of the person's ``mcp.yaml`` and the workspace's that this conversation has, and
    those that waited for an answer when something else started them."""
    from clio_agent.tools.mcp_config import load_mcp_servers  # noqa: PLC0415 - heavy

    specs = load_mcp_servers(cwd=session_workspace_root(app, session_id) or None)
    found = {name for spec in specs.values() if (name := shared_sandbox.served(spec))}
    return sorted(found | shared_sandbox.waiting())


def _may_need() -> bool:
    """Whether programs run in containers here; nowhere else does a part share a sandbox."""
    from clio_agent.runtime import sandbox, windows_containers  # noqa: PLC0415 - heavy

    state = sandbox.current_state()
    return state is not None and windows_containers.usable(state.details)


def _refused(app: Any) -> set[tuple[str, str]]:
    found = getattr(app.state, "shared_sign_ins_refused", None)
    if found is None:
        found = app.state.shared_sign_ins_refused = set()
    return found  # type: ignore[no-any-return]


def _put(
    app: Any, session_id: str, record: PluginRecord, title: str, named: str, asking: Asking
) -> bool | None:
    """Show the card; ``None``: it ended first, and nobody said anything here."""
    from clio_agent.gact import permission_gate as gate  # noqa: PLC0415 - import cycle

    card = {
        "kind": "native",
        "permission_title": f"Let {title} share a sign-in with the agent's commands",
        "summary": (
            f"{named} does not run in a container of its own on this computer. What it signs "
            "in with can be read by the agent's commands, and by other plugins' programs "
            "that run there, while it runs."
        ),
        "answers": ["allow", "deny"],
        "consent": {"scope": TOOL, "plugin": title, "part": named, "lasting": True},
        "trust_question": True,
    }
    answer = gate._ask_person(  # noqa: SLF001 - CLIO's one way to ask a person
        app,
        session_id,
        TOOL,
        {"plugin": record.id, "plugin_title": title, "part": named},
        asking.card(card),
        record.id,
        gate.script_grants.approval_mode(app.state.sessions.get(session_id)),
        "ask",
        asking,
    )
    if answer == "allow":
        return True
    return None if getattr(answer, "outcome", "") == "cancelled" else False
