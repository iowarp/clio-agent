"""``host.session``: which conversation this is, its plan, its turn and the status line."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from clio.hooks.words import PromptSource
from clio.host import (
    ConversationInfo,
    ConversationOrigin,
    FlowInfo,
    PlanState,
    PlanStatus,
    PluginSource,
    TurnState,
)
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope, first

#: Where a conversation keeps the line each plugin shows beside the message box, by plugin.
STATUS_KEY = "plugin_status"

#: How a plugin came to a conversation, by what its resolution recorded.
_SOURCES = {
    "agent": PluginSource.agent,
    "pack": PluginSource.agent,
    "required": PluginSource.agent,
    "mode": PluginSource.mode,
    "script": PluginSource.script,
    "core": PluginSource.core,
}
#: What CLIO writes into a reply when the person answered or approved something.
_ANSWERS = ("[CLIO; question_answer;", "[CLIO; approval;")


class HostSession:
    """:class:`clio.host.Session`. Its values are those of the moment the host was made."""

    def __init__(self, scope: HostScope) -> None:
        from clio_agent.gact.agents.resolution import AGENT_REF_KEY  # noqa: PLC0415
        from clio_agent.gact.conversation_origin import saved_fork_origin  # noqa: PLC0415
        from clio_agent.gact.unattended import is_unattended, run_root  # noqa: PLC0415

        self._scope = scope
        session = scope.session() if scope.session_id else None
        metadata: Mapping[str, Any] = getattr(session, "metadata", None) or {}
        top = run_root(scope.app, scope.session_id) if session is not None else None
        branch = session is not None and self._origin(session) in (
            ConversationOrigin.branch,
            ConversationOrigin.fork,
        )
        self.id = scope.session_id
        self.root_id = str(getattr(session if branch else top, "id", ""))
        self.parent_id = "" if branch else str(getattr(session, "parent_session_id", "") or "")
        self.fork_origin = str((saved_fork_origin(metadata) or {}).get("session_id") or "")
        self.workspace_id = scope.workspace_id
        row = scope.state.workspaces.get(scope.workspace_id) if scope.workspace_id else None
        self.workspace = str(getattr(row, "root_path", "") or "")
        self.folder = str(metadata.get("node_folder") or "") or self.workspace
        self.owner = str(
            metadata.get("owner_human_id") or getattr(scope.state, "human_principal", "") or ""
        )
        agent = getattr(session, "agent", None) or {}
        self.agent = str(metadata.get(AGENT_REF_KEY) or agent.get("id") or "")
        self.mode = str(getattr(session, "conversation_mode", "") or "")
        self.is_unattended = session is not None and is_unattended(scope.app, scope.session_id)
        self.plugin_source = self._source()

    def _source(self) -> PluginSource:
        from clio_agent.gact.runtime.tool_permission_layers import _pinned  # noqa: PLC0415

        resolution = _pinned(self._scope.app, self._scope.session_id)
        rows = getattr(resolution, "plugins", None) or ()
        own = first((row for row in rows if str(row.get("id")) == self._scope.plugin), {})
        recorded = str((own.get("provenance") or {}).get("source") or "")
        return _SOURCES.get(recorded, PluginSource.person)

    @staticmethod
    def _origin(session: Any) -> ConversationOrigin:
        from clio_agent.gact.conversation_origin import saved_fork_origin  # noqa: PLC0415
        from clio_agent.gact.session_kind import session_kind  # noqa: PLC0415

        metadata = session.metadata or {}
        origin = saved_fork_origin(metadata)
        if origin is not None and (origin.get("author") or {}).get("kind") == "agent":
            return ConversationOrigin.fork
        if session_kind(session) == "branch":
            return ConversationOrigin.branch
        if metadata.get("workflow_step_of"):
            return ConversationOrigin.step
        if session.parent_session_id:
            return ConversationOrigin.subagent
        return ConversationOrigin.started

    async def status(self, text: str) -> None:
        """:meth:`clio.host.Session.status`."""

        def write() -> None:
            from clio_agent.gact.session_auto_title import (  # noqa: PLC0415
                _publish_session_updated,
            )

            session = self._scope.session()
            lines = dict((session.metadata or {}).get(STATUS_KEY) or {})
            line = " ".join(text.split())
            if lines.pop(self._scope.plugin, "") == line:
                return
            if line:
                lines[self._scope.plugin] = line
            updated = self._scope.state.sessions.update(
                session.id, metadata_patch={STATUS_KEY: lines}
            )
            if updated is not None:
                _publish_session_updated(self._scope.app, session.id, updated)

        await run_off_loop(write)

    async def plan(self) -> PlanState | None:
        """:meth:`clio.host.Session.plan`."""

        def read() -> PlanState | None:
            from clio_agent.gact.plan_checklist import checklist_items  # noqa: PLC0415
            from clio_agent.gact.session_plan import plan_state  # noqa: PLC0415

            for name in dict.fromkeys((self._scope.require_conversation(), self.root_id)):
                plan = plan_state(self._scope.session(name))
                if plan["exists"]:
                    return PlanState(
                        text=plan["text"],
                        status=PlanStatus(plan["status"] or "draft"),
                        checklist=tuple(checklist_items(plan["text"])),
                    )
            return None

        return await run_off_loop(read)

    async def turn(self) -> TurnState | None:
        """:meth:`clio.host.Session.turn`."""

        return await run_off_loop(self._turn)

    def _turn(self) -> TurnState | None:
        from clio_agent.gact.tool_observer import _session_turn_transcript  # noqa: PLC0415

        scope = self._scope
        session = scope.session()
        messages = scope.state.messages.get(session.id, [])
        running = _session_turn_transcript(scope.app, session.id)
        turn = str(running.turn_id if running is not None else "") or first(
            (row.turn_id for row in reversed(messages) if row.turn_id), ""
        )
        if not turn:
            return None
        began = first((row for row in messages if row.id == turn), None)
        started = str(getattr(began, "created_at", "") or "")
        if running is not None:
            started = datetime.fromtimestamp(running.started_at, tz=UTC).isoformat()
        return TurnState(
            id=turn,
            message_id=str(getattr(began, "id", "") or ""),
            source=self._sender(began),
            started_at=started,
            person_at=_person_at(messages),
            planning=session.mode == "plan",
            waiting=self._waits(),
        )

    def _sender(self, message: Any) -> PromptSource:
        from clio_agent.hooks.prompt_source import source_of  # noqa: PLC0415

        if self.parent_id and (message is None or message.role == "user"):
            return PromptSource.parent
        return source_of(self._scope.app, self.id, message)

    def _waits(self) -> bool:
        """An open question or approval, or work of the conversation that still runs."""

        scope = self._scope
        permissions = getattr(scope.state, "permissions", None) or {}
        if any(
            row.get("session_id") == scope.session_id and row.get("status") == "pending"
            for row in list(permissions.values())
        ):
            return True
        history = scope.history
        return any(
            task is not None and task.terminal_at is None and task.kind != "Session"
            for handle in history.tree_handles(scope.session_id, active_only=True)
            if (task := history.task_snapshot(handle)) is not None
            and scope.call_reference(task.invocation_id.partition("~")[0]) != scope.call
        )

    async def rewound_at(self) -> str:
        """:meth:`clio.host.Session.rewound_at`."""

        def read() -> str:
            metadata = self._scope.session().metadata or {}
            last = metadata.get("last_rollback") or {}
            moments = (metadata.get("transcript_cleared_at"), last.get("occurred_at"))
            return max((str(moment) for moment in moments if moment), default="")

        return await run_off_loop(read)

    async def flows(self) -> tuple[FlowInfo, ...]:
        """:meth:`clio.host.Session.flows`."""

        return await run_off_loop(self._flows)

    def _flows(self) -> tuple[FlowInfo, ...]:
        from clio_agent.flows import INTERNAL_FLOWS  # noqa: PLC0415
        from clio_agent.gact.agents.resolution import session_resolution  # noqa: PLC0415

        rows = session_resolution(self._scope.app, self._scope.require_conversation()).flows
        return tuple(
            FlowInfo(
                id=str(row["id"]),
                plugin=str(row.get("plugin") or ""),
                description=str(row.get("description") or ""),
                shape=str(row.get("shape") or ""),
            )
            for row in rows
            if row["id"] not in INTERNAL_FLOWS
        )

    async def about(self, conversation: str) -> ConversationInfo:
        """:meth:`clio.host.Session.about`."""

        return await run_off_loop(self._about, conversation)

    def _about(self, conversation: str) -> ConversationInfo:
        from clio_agent.gact.agents.resolution import AGENT_REF_KEY  # noqa: PLC0415
        from clio_agent.gact.conversation_origin import saved_fork_origin  # noqa: PLC0415
        from clio_agent.plugin_host.tasks import task_state  # noqa: PLC0415

        scope = self._scope
        session = scope.session(scope.reach(conversation))
        metadata = session.metadata or {}
        forked = saved_fork_origin(metadata) or {}
        origin = self._origin(session)
        task = scope.history.latest_assignment(session.id)
        note = str(forked.get("note") or "")
        if not note and task is not None and origin is not ConversationOrigin.started:
            note = str(task.description or "")
        return ConversationInfo(
            id=session.id,
            title=str(metadata.get("subagent_name") or session.title or ""),
            agent=str(metadata.get(AGENT_REF_KEY) or (session.agent or {}).get("id") or ""),
            origin=origin,
            parent=str(forked.get("session_id") or session.parent_session_id or ""),
            note=note,
            step=str((metadata.get("workflow_step_of") or {}).get("step") or ""),
            folder=str(metadata.get("node_folder") or ""),
            task=task.handle if task is not None else "",
            state=task_state(scope.app, task) if task is not None else None,
            created_at=session.created_at,
        )


def _person_at(messages: Any) -> str:
    """When the person last wrote, or answered or approved something."""

    moments = [
        message.created_at
        for message in messages
        if message.role == "user"
        or any(
            part.type == "injection" and str(part.text or "").startswith(_ANSWERS)
            for part in message.parts
        )
    ]
    return max(moments, default="")


__all__ = ["STATUS_KEY", "HostSession"]
