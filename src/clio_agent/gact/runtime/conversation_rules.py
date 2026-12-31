"""Whose permission rules hold for a session: its own, and its conversation's.

"Approve for this conversation" is kept as a rule of scope ``session``. The agents a conversation
starts work in sessions of their own, and are part of that conversation for the person: a rule for
it holds for them too, and an answer given on the card of one of them is the conversation's. So
for the same tool in the same workspace. An agent that works in another workspace is not covered
by what a rule allows, and is still held to what it denies or asks.

A branch is a conversation of its own, with the rules it was given when it was made.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.session_kind import session_kind

#: Rule actions that hold for an agent in whichever workspace it works.
_NARROWING = frozenset({"ask", "deny"})


def _above(app: Any, session_id: str) -> list[Any]:
    """The sessions an agent works for, the nearest first; empty for a conversation."""

    chain: list[Any] = []
    seen = {session_id}
    current = app.state.sessions.get(session_id) if session_id else None
    while current is not None and session_kind(current) == "agent":
        current = app.state.sessions.get(str(getattr(current, "parent_session_id", "") or ""))
        if current is None or current.id in seen:
            break
        seen.add(current.id)
        chain.append(current)
    return chain


def rules_for(app: Any, session_id: str, rules: list[Any] | None = None) -> list[Any]:
    """The permission rules (``rules``: these alone), with those of the conversation a session's agent works for as its
    own. The order and the priorities are the ones they have."""

    if rules is None:
        rules = getattr(app.state, "permission_policies", None) or []
    above = _above(app, session_id)
    if not above:
        return rules
    workspace = _workspace(app.state.sessions.get(session_id))
    same = {session.id: _workspace(session) == workspace for session in above}

    def held(rule: Any) -> Any:
        if not isinstance(rule, Mapping) or str(rule.get("scope") or "").lower() != "session":
            return rule
        allowed = same.get(str(rule.get("scope_id") or ""))
        if allowed is None:
            return rule
        if not allowed and str(rule.get("action") or "").lower() not in _NARROWING:
            return rule
        return {**rule, "scope_id": session_id}

    return [held(rule) for rule in rules]


def conversation_for(app: Any, session_id: str) -> str:
    """The session an answer "for this conversation" is kept for: the conversation the agent
    works for, as far up as the work is in the same workspace."""

    workspace, found = _workspace(app.state.sessions.get(session_id)), session_id
    for session in _above(app, session_id):
        if _workspace(session) != workspace:
            break
        found = session.id
    return found


def _workspace(session: Any) -> str:
    return str(getattr(session, "workspace_id", "") or "")


__all__ = ["conversation_for", "rules_for"]
