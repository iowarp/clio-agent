"""``client.policies``: the permission rules of the server's person.

A rule says what happens when an agent calls a tool, writes to a path or reaches a host::

    client.policies.add(tool=shell.tools.shell_bash, action=Action.deny, workspace=ws.id)
    client.policies.add(host="*.example.org", action=Action.allow, workspace="*")

Rules outlive the script and apply to every agent, the app's too. A run that wants its
own limits states them on the agent instead.
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import Any, Literal

from clio_agent.client.api._base import Namespace, Row, given, segment
from clio_agent.client.names import Action, named

RuleAction = Literal["allow", "ask", "deny"]


class Rule(Row):
    """One permission rule."""

    #: The same as long as the rule says the same; :meth:`Policies.remove` takes it.
    id: str = ""
    action: str = ""
    #: ``workspace`` or ``session``, and which one (``*``, or empty, for every one).
    scope: str = ""
    scope_id: str = ""
    #: ``tool``, ``domain``, ``fs_read``, ...; empty when its patterns say it.
    kind: str = ""
    tool_name_pattern: str = ""
    path_pattern: str = ""
    host_pattern: str = ""
    #: The highest that matches a call decides; at the same priority, the strictest.
    priority: int = 0
    #: Why the rule is not in force: a newer CLIO wrote it. Empty for a rule that is.
    not_applied: str = ""


class Policies(Namespace):
    """The permission rules."""

    def list(self, *, workspace: str | None = None, session: str | None = None) -> list[Rule]:
        """Every rule, or those that name this workspace or this session. One with
        ``not_applied`` is stored and not in force."""

        reply = self._get("/v1/policies")
        rows = [Rule.model_validate(row) for row in (*reply["policies"], *reply["not_applied"])]
        if workspace is not None:
            rows = [r for r in rows if r.scope == "workspace" and r.scope_id == workspace]
        if session is not None:
            rows = [r for r in rows if r.scope == "session" and r.scope_id == session]
        return rows

    def add(
        self,
        *,
        action: Action,
        tool: Any = None,
        path: str | None = None,
        host: str | None = None,
        workspace: str | None = None,
        session: str | None = None,
        kind: str | None = None,
        priority: int | None = None,
        modes: Sequence[str] | None = None,
    ) -> Rule:
        """Add one rule, without touching the others.

        Adding a rule never loosens what is in force: a ``deny`` is put above every other
        rule, and an ``allow`` or ``ask`` below every other one. ``priority`` places it
        somewhere else. A rule that is already there is not added twice.

        Args:
            action: What it does with a call it matches (:class:`Action`).
            tool: The tool it is about (``shell.tools.shell_bash``), or a pattern over tool
                names in which ``*`` stands for any text.
            path: The paths those tools are given, with the same ``*``. Alone, it is
                about every tool.
            host: The hosts sandboxed commands and connections may reach, instead of a
                tool: ``example.org``, ``*.example.org`` or ``example.org:443``.
            workspace: The workspace it applies in, by id, or ``"*"`` for every one.
            session: The conversation it applies in, instead of a workspace.
            kind: What the pattern is about, where that is not a tool call or a network
                host, such as ``"browser_host"``.
            priority: Where it stands among the rules: the highest that matches decides.
            modes: Only in these modes, such as ``["plan"]``.

        Raises:
            TypeError: It is about nothing, or it names both or neither of ``workspace``
                and ``session``.
            InvalidRequestError: The server refuses the rule; ``.details`` says why.
        """

        action = named("action", action, Action)
        tool = str(tool) if tool is not None else None
        if (workspace is None) == (session is None):
            raise TypeError(
                "policies.add() needs where the rule applies: workspace=<id>, workspace='*' for "
                "every workspace, or session=<id>"
            )
        if not (tool or path or host):
            raise TypeError("policies.add() needs what the rule is about: tool=, path= or host=")
        if host and (tool or path):
            raise TypeError("a rule is about a host, or about a tool and its path; add two rules")
        rule: dict[str, Any] = given(
            action=action,
            scope="workspace" if workspace is not None else "session",
            scope_id=workspace if workspace is not None else session,
            tool_name_pattern=tool or ("*" if path and not kind else None),
            path_pattern=path,
            host_pattern=host,
            kind=kind,
            priority=priority,
            modes=list(modes) if modes else None,
        )
        return Rule.model_validate(self._send("POST", "/v1/policies", rule)["policy"])

    def remove(self, rule: str | Rule) -> None:
        """Remove one rule, by its id or as :meth:`list` returned it.

        Raises:
            NotFoundError: No rule has this id.
        """

        identity = rule if isinstance(rule, str) else rule.id
        self._send("DELETE", f"/v1/policies/{segment(identity)}")


__all__ = ["Policies", "Rule", "RuleAction"]
