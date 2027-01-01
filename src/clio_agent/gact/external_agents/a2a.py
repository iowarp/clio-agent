"""A2A (Agent2Agent) implementation of :class:`ExternalAgent`, on the protocol's own SDK.

:mod:`.a2a_card` reads the agent's card, :mod:`.a2a_wire` calls the interface chosen from it
with the SDK's client, and :mod:`.a2a_reply` puts the reply's text together. This module
keeps the conversation: which task the next message continues, and what is known of a task
whose outcome is not.

Only a peer requesting input or authentication receives the next message with a task ID. A
task whose outcome is unknown stays addressable by ID in ``a2a_uncertain_tasks`` without
becoming a continuation target.

When the card lists the protocol extension ``urn:iowarp:clio:agent-settings:v1`` and is
called over JSON-RPC, CLIO opts in with the ``A2A-Extensions`` header and calls the
extension's own methods, ``settings/list`` and ``settings/set``. The agent announces changed
settings in the ``metadata`` of an ordinary event, under the extension's URI.
"""

from __future__ import annotations

import asyncio
import importlib
import logging
import time
from collections.abc import Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

from clio_agent.gact.external_agents import address
from clio_agent.gact.external_agents.settings import (
    replace_settings_state,
    validate_setting_value,
)
from clio_agent.gact.external_agents.types import (
    A2A_SETTINGS_EXTENSION_URI,
    EventCallback,
    ExternalAgent,
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentSettingsState,
    ExternalAgentTurnOutcome,
    ExternalAgentTurnStatus,
    PermissionCallback,
    SettingsCallback,
    as_mapping,
)
from clio_agent.gact.off_loop import join_cleanup, run_off_loop

if TYPE_CHECKING:
    from a2a.types.a2a_pb2 import StreamResponse, Task

    from clio_agent.gact.external_agents.a2a_wire import Wire

logger = logging.getLogger(__name__)

#: How long a card answers whether the agent is there, before it is read again.
_CARD_FRESH_S = 30.0


def _settings_list(result: Mapping[str, Any]) -> list[Any]:
    """Only an explicit array, including [], can replace the confirmed settings."""
    options = result.get("settings", result.get("configOptions"))
    if not isinstance(options, list):
        raise ExternalAgentError(
            "The connected agent did not return a valid settings list.",
            reason="a2a_settings_invalid",
        )
    return options


#: The states in which an agent is still at work.
_UNFINISHED = frozenset({"", "submitted", "working"})


async def load() -> None:
    """Import the protocol's SDK, before anything here uses it.

    It costs half a second and, in a packaged CLIO, may wait for the packages that are
    unpacked after the first start. So it happens for the first A2A agent, off the event loop,
    and not when the server starts.
    """

    await run_off_loop(importlib.import_module, "clio_agent.gact.external_agents.a2a_wire")


@dataclass
class _A2aSession:
    session_id: str
    context_id: str
    wire: Wire
    supports_settings_ext: bool
    settings: ExternalAgentSettingsState
    settings_pending: bool = False
    active_task_id: str = ""
    uncertain_tasks: dict[str, str] = field(default_factory=dict)
    on_settings: SettingsCallback | None = None
    turn_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    settings_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    cancel_tasks: set[asyncio.Task[Any]] = field(default_factory=set)
    exchange: asyncio.Task[ExternalAgentTurnOutcome] | None = None


class A2aExternalAgent(ExternalAgent):
    """External agent speaking A2A over HTTP(S), through the protocol's SDK."""

    protocol = "a2a"

    def __init__(self, declaration: ExternalAgentDeclaration) -> None:
        super().__init__(declaration)
        self._sessions: dict[str, _A2aSession] = {}
        self._closing_sessions: dict[int, tuple[_A2aSession, int]] = {}
        self._cached: Wire | None = None
        self._read_at = 0.0

    async def _discover(self, *, fresh_s: float | None = None) -> Wire:
        """How to call the agent, from its card. The card is read again when it is older than
        ``fresh_s`` seconds.

        Raises:
            ExternalAgentError: It cannot be read, CLIO cannot call the agent, or it lacks a
                required skill.
        """

        if self.declaration.binding_error:
            raise ExternalAgentError(self.declaration.binding_error, reason="a2a_auth_unavailable")
        if self._cached is not None and (
            fresh_s is None or time.monotonic() - self._read_at < fresh_s
        ):
            return self._cached
        if not self.declaration.url.strip():
            raise ExternalAgentError(
                f"A2A agent {self.declaration.id!r} has no configured URL",
                reason="a2a_url_missing",
            )
        await load()
        from clio_agent.gact.external_agents import a2a_card, a2a_wire  # noqa: PLC0415 - load()

        card = await a2a_card.read(self.declaration.url, self.declaration.headers)
        for problem in card.problems:
            raise ExternalAgentError(problem["message"], reason=problem["code"])
        missing = set(self.declaration.skills) - {skill.id for skill in card.card.skills}
        if missing:
            raise ExternalAgentError(
                f"Missing required skills: {', '.join(sorted(missing))}",
                reason="a2a_skills_missing",
            )
        self._cached, self._read_at = (
            a2a_wire.Wire(card, self.declaration.headers),
            time.monotonic(),
        )
        return self._cached

    async def check_availability(self) -> ExternalAgentAvailability:
        if not self.declaration.url.strip():
            return ExternalAgentAvailability(
                available=False,
                reason="a2a_url_missing",
                message=address.unset(self.declaration.setting),
                route="unavailable",
            )
        try:
            wire = await self._discover(fresh_s=_CARD_FRESH_S)
        except ExternalAgentError as exc:
            return ExternalAgentAvailability(
                available=False,
                reason=exc.reason,
                message=str(exc),
                route="unavailable",
            )
        summary = wire.card.summary()
        return ExternalAgentAvailability(
            available=True,
            route="remote",
            details={
                "name": summary["name"],
                "url": summary["url"],
                "protocol": summary["protocol"],
                "settings_extension": wire.settings,
            },
        )

    async def start_session(
        self,
        session_id: str,
        *,
        cwd: str,
        instance_home: str,
        proxy_url: str | None = None,
        proxy_token: str | None = None,
        proxy_token_env: str = "CLIO_MODEL_PROXY_TOKEN",
        model_id: str = "",
        model_protocol: str = "openai-chat-completions",
        model_metadata: Mapping[str, Any] | None = None,
        mcp_servers: Sequence[Mapping[str, Any]] = (),
        resume_remote_id: str = "",
        metadata: Mapping[str, Any] | None = None,
        on_settings: SettingsCallback | None = None,
        require_settings: bool = False,
    ) -> ExternalAgentSettingsState:
        existing = self._sessions.get(session_id)
        if existing is not None:
            if on_settings is not None:
                existing.on_settings = on_settings
            return existing.settings

        wire = await self._discover()
        context_id = str(
            as_mapping(metadata).get("a2a_context_id") or resume_remote_id or f"ctx_{session_id}"
        )
        supports_ext = wire.settings

        raw_options: Any = ()
        settings_pending = False
        if supports_ext:
            try:
                res = await wire.call_settings("settings/list", {"contextId": context_id})
                raw_options = _settings_list(res)
            except ExternalAgentError as exc:
                if require_settings:
                    raise
                settings_pending = True
                logger.warning(
                    "a2a_settings_list_failed agent=%s session=%s reason=%s",
                    self.declaration.id,
                    session_id,
                    exc.reason,
                )
            else:
                self._check_settings_context(res, context_id)

        settings_state = replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=session_id,
            raw_options=raw_options,
            agent_card=wire.card.summary(),
            editable=supports_ext,
            extension_uri=A2A_SETTINGS_EXTENSION_URI if supports_ext else "",
        )
        saved = as_mapping(metadata)
        uncertain = saved.get("a2a_uncertain_tasks", {})
        if not isinstance(uncertain, Mapping) or not all(
            isinstance(key, str) and key and isinstance(value, str) and value
            for key, value in uncertain.items()
        ):
            raise ExternalAgentError("Invalid saved A2A task identities", reason="a2a_invalid_task")
        rec = _A2aSession(
            session_id=session_id,
            context_id=context_id,
            wire=wire,
            supports_settings_ext=supports_ext,
            settings=settings_state,
            settings_pending=settings_pending,
            on_settings=on_settings,
            active_task_id=str(saved.get("a2a_active_task_id") or "").strip(),
            uncertain_tasks=dict(uncertain),
        )
        if rec.active_task_id and saved.get("a2a_task_waiting") is not True:
            # An in-flight snapshot or older binding may refer to a working task.
            await self._verify_saved_task(rec)
        self._sessions[session_id] = rec
        if on_settings is not None and (not settings_pending or "settings" not in saved):
            on_settings(settings_state)
        return settings_state

    async def _verify_saved_task(self, rec: _A2aSession) -> None:
        """Only a matching remote pause authorizes continuation of an unmarked binding."""
        from clio_agent.gact.external_agents import a2a_reply  # noqa: PLC0415 - load()

        try:
            task = await rec.wire.get_task(rec.active_task_id)
            self._retain_task(rec, task.id, task.context_id)
        except ExternalAgentError as exc:
            logger.warning(
                "a2a_task_state_unconfirmed session=%s reason=%s", rec.session_id, exc.reason
            )
            self._mark_uncertain(rec)
            return
        self._settle_task(rec, a2a_reply.state_word(task.status.state))

    def has_live_session(self, session_id: str) -> bool:
        return session_id in self._sessions

    def settings_pending(self, session_id: str) -> bool:
        """An optional startup probe failed, so no settings snapshot is confirmed yet."""
        return self._require_session(session_id).settings_pending

    def remote_session_id(self, session_id: str) -> str:
        rec = self._sessions.get(session_id)
        return rec.context_id if rec is not None else ""

    def session_metadata(self, session_id: str) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {}
        return {
            "a2a_context_id": rec.context_id,
            "remote_session_id": rec.context_id,
            "a2a_active_task_id": rec.active_task_id,
            "a2a_task_waiting": bool(rec.active_task_id) and rec.exchange is None,
            "a2a_uncertain_tasks": dict(rec.uncertain_tasks),
        }

    def _require_session(self, session_id: str) -> _A2aSession:
        rec = self._sessions.get(session_id)
        if rec is None:
            raise ExternalAgentError(
                f"A2A session {session_id!r} is not started",
                reason="session_not_running",
                session_id=session_id,
            )
        return rec

    def _check_settings_context(
        self, result: Mapping[str, Any] | None, requested: str, rec: _A2aSession | None = None
    ) -> None:
        """An omitted context echoes the request, not a later turn's context."""
        if rec is not None:
            self._check_session(rec)
        if (result is not None and result.get("contextId", requested) != requested) or (
            rec is not None and rec.context_id != requested
        ):
            raise ExternalAgentError(
                "A2A settings response does not match the active context.",
                reason="a2a_settings_context_invalid",
            )

    def _apply_settings_update(
        self,
        rec: _A2aSession,
        raw_options: list[Any],
        on_settings: SettingsCallback | None,
        *,
        skip_unchanged: bool = False,
        context_id: str = "",
    ) -> None:
        if not rec.supports_settings_ext:
            logger.debug(
                "a2a_settings_update_ignored_no_opt_in agent=%s session=%s",
                self.declaration.id,
                rec.session_id,
            )
            return
        if not context_id or context_id != rec.context_id:
            logger.warning(
                "a2a_settings_update_context_invalid agent=%s session=%s expected=%s got=%s",
                self.declaration.id,
                rec.session_id,
                rec.context_id,
                context_id,
            )
            return
        new_state = replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=rec.session_id,
            raw_options=raw_options,
            agent_card=rec.wire.card.summary(),
            editable=rec.supports_settings_ext,
            extension_uri=A2A_SETTINGS_EXTENSION_URI if rec.supports_settings_ext else "",
        )
        if skip_unchanged and rec.settings.settings == new_state.settings:
            return
        rec.settings_pending = False
        rec.settings = new_state
        cb = on_settings or rec.on_settings
        if cb is not None:
            cb(new_state)

    def _apply_settings_notification(
        self,
        rec: _A2aSession,
        update: Mapping[str, Any],
        on_settings: SettingsCallback | None,
        *,
        context_id: str,
    ) -> None:
        """An invalid optional notification must not interrupt the conversation."""
        try:
            options = _settings_list(update)
        except ExternalAgentError as exc:
            logger.warning(
                "a2a_settings_update_ignored agent=%s session=%s reason=%s",
                self.declaration.id,
                rec.session_id,
                exc.reason,
            )
            return
        self._apply_settings_update(rec, options, on_settings, context_id=context_id)

    def _settle_task(self, rec: _A2aSession, state: str) -> tuple[ExternalAgentTurnStatus, str]:
        """Keep a continuation only for an explicit pause, not for loss of visibility."""
        if state == "input-required":
            return "waiting", "input_required"
        if state == "auth-required":
            return "waiting", "auth_required"
        if state == "completed":
            rec.active_task_id = ""
            return "completed", "end_turn"
        if state == "canceled":
            rec.active_task_id = ""
            return "cancelled", "cancelled"
        if state in ("failed", "rejected"):
            rec.active_task_id = ""
            return "failed", state
        self._mark_uncertain(rec)
        return "failed", f"incomplete_{state}"

    @staticmethod
    def _mark_uncertain(rec: _A2aSession) -> None:
        if rec.active_task_id:
            rec.uncertain_tasks[rec.active_task_id] = rec.context_id
            rec.active_task_id = ""

    async def run_turn(
        self,
        session_id: str,
        prompt: str,
        *,
        turn_id: str,
        on_event: EventCallback | None = None,
        on_settings: SettingsCallback | None = None,
        on_permission: PermissionCallback | None = None,
    ) -> ExternalAgentTurnOutcome:
        del on_permission
        rec = self._require_session(session_id)

        async def exchange() -> ExternalAgentTurnOutcome:
            return await self._exchange(
                rec, prompt, turn_id=turn_id, on_event=on_event, on_settings=on_settings
            )

        async with rec.turn_lock:
            self._check_session(rec)
            # Retirement owns the HTTP exchange, not the caller settling the assignment.
            rec.exchange = asyncio.create_task(exchange())
            outcome = None
            try:
                outcome = await rec.exchange
            except asyncio.CancelledError:
                self._check_session(rec)
                try:
                    await self.cancel(session_id)
                except asyncio.CancelledError:
                    self._check_session(rec)
                    raise
                self._check_session(rec)
                outcome = ExternalAgentTurnOutcome(status="cancelled", stop_reason="cancelled")
            finally:
                rec.exchange = None
                if outcome is None:
                    self._mark_uncertain(rec)
            self._check_session(rec)
            # Transport failures and unconfirmed Stop leave remote work addressable,
            # but are not a request for the next message.
            if outcome.status != "waiting" and rec.active_task_id:
                if outcome.error is not None:
                    outcome.error.setdefault("details", {}).update(
                        a2a_task_id=rec.active_task_id,
                        a2a_context_id=rec.context_id,
                        remote_state="unknown",
                    )
                self._mark_uncertain(rec)
            return outcome

    def _check_session(self, rec: _A2aSession) -> None:
        if self._sessions.get(rec.session_id) is not rec:
            raise ExternalAgentError(
                "The A2A session was retired during the request.",
                reason="external_agent_plugin_changed",
            )

    @staticmethod
    def _retain_task(rec: _A2aSession, task: str, context: str) -> None:
        """Only the initial reply can assign a new remote task and context."""
        if (
            not task
            or not context
            or task in rec.uncertain_tasks
            or (rec.active_task_id and (rec.active_task_id, rec.context_id) != (task, context))
        ):
            raise ExternalAgentError(
                "Missing or changed A2A task identity", reason="a2a_invalid_task"
            )
        rec.active_task_id, rec.context_id = task, context

    async def _exchange(
        self,
        rec: _A2aSession,
        prompt: str,
        *,
        turn_id: str,
        on_event: EventCallback | None,
        on_settings: SettingsCallback | None,
    ) -> ExternalAgentTurnOutcome:
        """Send one message and follow the agent's work to an answer, a pause or its end."""

        from a2a.types.a2a_pb2 import StreamResponse  # noqa: PLC0415 - load()
        from google.protobuf.json_format import MessageToDict  # noqa: PLC0415

        from clio_agent.gact.external_agents import a2a_reply  # noqa: PLC0415

        reply = a2a_reply.Reply()
        streaming = rec.wire.streaming
        last: StreamResponse | None = None
        state = ""

        def show(texts: Sequence[str], **how: bool) -> None:
            for text in texts:
                if on_event is not None:
                    on_event({"type": "text_delta", "turn_id": turn_id, "text": text, **how})

        sent = rec.wire.send(
            prompt,
            message_id=turn_id,
            context_id=rec.context_id,
            # Continue a paused input-required / auth-required task in place.
            task_id=rec.active_task_id,
        )
        try:
            async with aclosing(sent) as events:
                async for event in events:
                    last = event
                    if task := a2a_reply.identity(event):
                        self._retain_task(rec, *task)
                        now = a2a_reply.state(event)
                        state = state if now is None else a2a_reply.state_word(now)
                    else:
                        rec.context_id = event.message.context_id or rec.context_id
                        state = "completed"  # a message is the whole answer: there is no task
                    self._take_settings(rec, event, on_settings)
                    if streaming or state not in _UNFINISHED:
                        show(reply.take(event))
            if last is not None and state in _UNFINISHED:
                # The agent answered before it was done, or its stream ended early.
                finished = await self._wait_for_task(rec)
                if finished is None:
                    return ExternalAgentTurnOutcome(status="cancelled", stop_reason="cancelled")
                last, state = (
                    StreamResponse(task=finished),
                    a2a_reply.state_word(finished.status.state),
                )
                self._take_settings(rec, last, on_settings)
                show(reply.take(last))
        except ExternalAgentError as exc:
            return ExternalAgentTurnOutcome(
                status="failed",
                stop_reason=exc.reason,
                reply_text=reply.text,
                error=exc.to_error_dict(),
            )
        show(reply.finish())
        show(reply.replaced(), new_part=True)
        text = reply.text
        if last is None:
            return ExternalAgentTurnOutcome(
                status="failed",
                stop_reason="a2a_empty_stream",
                error={
                    "error": "a2a_empty_stream",
                    "message": "A2A stream closed without delivering a result event",
                    "recoverable": True,
                },
            )
        status, stop_reason = self._settle_task(rec, state)
        error = (
            {
                "error": f"a2a_{stop_reason}",
                "message": text or f"A2A task ended in state {state!r}",
                "recoverable": True,
            }
            if status == "failed"
            else None
        )
        return ExternalAgentTurnOutcome(
            status=status,
            stop_reason=stop_reason,
            reply_text=text,
            parts=({"type": "text", "text": text},) if text else (),
            error=error,
            raw=MessageToDict(last),
        )

    async def _wait_for_task(self, rec: _A2aSession) -> Task | None:
        """The session's task once it is done or waits; ``None`` when it was cancelled."""

        from clio_agent.gact.external_agents import a2a_reply, a2a_wire  # noqa: PLC0415 - load()

        deadline = asyncio.get_running_loop().time() + a2a_wire.WORK_TIMEOUT_S
        while asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(1)
            if not rec.active_task_id:
                return None
            task = await rec.wire.get_task(rec.active_task_id)
            if not rec.active_task_id:
                return None
            self._retain_task(rec, task.id, task.context_id)
            if a2a_reply.state_word(task.status.state) not in _UNFINISHED:
                return task
        raise ExternalAgentError("Timed out waiting for the remote task", reason="a2a_task_timeout")

    def _take_settings(
        self, rec: _A2aSession, event: StreamResponse, on_settings: SettingsCallback | None
    ) -> None:
        """Take the settings an event announces under the extension's URI."""

        from clio_agent.gact.external_agents import a2a_reply  # noqa: PLC0415 - load()

        said = a2a_reply.metadata(event, A2A_SETTINGS_EXTENSION_URI)
        if "settings" in said or "configOptions" in said:
            self._apply_settings_notification(
                rec, said, on_settings, context_id=str(said.get("contextId") or rec.context_id)
            )

    async def steer(self, session_id: str, text: str) -> dict[str, Any]:
        del session_id, text
        return {"accepted": False, "reason": "a2a_steer_unsupported"}

    async def cancel(self, session_id: str, *, task_id: str | None = None) -> dict[str, Any]:
        rec = self._sessions.get(session_id)
        if rec is None:
            return {"cancelled": False, "reason": "no_active_task"}
        from clio_agent.gact.external_agents import a2a_reply  # noqa: PLC0415 - load()

        if task_id is not None:
            if task_id not in rec.uncertain_tasks:
                return {"cancelled": False, "reason": "a2a_unknown_task"}
            context_id = rec.uncertain_tasks[task_id]
        elif rec.active_task_id:
            task_id, context_id = rec.active_task_id, rec.context_id
        else:
            return {"cancelled": False, "reason": "no_active_task"}
        rpc_task = asyncio.create_task(rec.wire.cancel_task(task_id))
        rec.cancel_tasks.add(rpc_task)
        try:
            task = await rpc_task
            if (task.id, task.context_id) != (
                task_id,
                context_id,
            ) or a2a_reply.state_word(task.status.state) != "canceled":
                return {"cancelled": False, "reason": "a2a_cancellation_unconfirmed"}
            if (rec.active_task_id, rec.context_id) == (task_id, context_id):
                rec.active_task_id = ""
            if rec.uncertain_tasks.get(task_id) == context_id:
                del rec.uncertain_tasks[task_id]
            return {"cancelled": True, "task_id": task_id}
        except asyncio.CancelledError:
            if self._sessions.get(session_id) is not rec:
                return {"cancelled": False, "reason": "external_agent_plugin_changed"}
            raise
        except ExternalAgentError as exc:
            return {"cancelled": False, "reason": exc.reason, "message": str(exc)}
        finally:
            rec.cancel_tasks.discard(rpc_task)

    async def list_settings(self, session_id: str) -> ExternalAgentSettingsState:
        rec = self._sessions.get(session_id)
        if rec is not None:
            if rec.supports_settings_ext:
                context_id, before = rec.context_id, rec.settings
                res = await rec.wire.call_settings("settings/list", {"contextId": context_id})
                self._check_settings_context(res, context_id, rec)
                # An edit or peer notification can supersede this in-flight read.
                if rec.settings is before:
                    self._apply_settings_update(
                        rec,
                        _settings_list(res),
                        None,
                        context_id=context_id,
                        skip_unchanged=not rec.settings_pending,
                    )
            return rec.settings
        wire = await self._discover()
        supports_ext = wire.settings
        return replace_settings_state(
            protocol="a2a",
            agent_id=self.declaration.id,
            session_id=session_id,
            raw_options=(),
            agent_card=wire.card.summary(),
            editable=bool(supports_ext and session_id),
            extension_uri=A2A_SETTINGS_EXTENSION_URI if supports_ext else "",
        )

    async def set_setting(
        self, session_id: str, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        rec = self._require_session(session_id)
        if not rec.supports_settings_ext:
            raise ExternalAgentError(
                f"A2A agent {self.declaration.id!r} does not advertise {A2A_SETTINGS_EXTENSION_URI}",
                reason="a2a_settings_unsupported",
            )
        context_id = rec.context_id
        # Replies replace the entire list, even when edits target different options.
        async with rec.settings_lock:
            self._check_settings_context(None, context_id, rec)
            return await self._set_setting(rec, config_id, value)

    async def _set_setting(
        self, rec: _A2aSession, config_id: str, value: str | bool
    ) -> ExternalAgentSettingsState:
        _setting, clean_value = validate_setting_value(rec.settings, config_id, value)
        context_id = rec.context_id
        res = await rec.wire.call_settings(
            "settings/set",
            {"contextId": context_id, "configId": config_id, "value": clean_value},
        )
        self._check_settings_context(res, context_id, rec)
        if "settings" in res or "configOptions" in res:
            raw_options = _settings_list(res)
        else:
            raw_options = [
                {**item.to_dict(), "currentValue": clean_value}
                if item.id == config_id
                else item.to_dict()
                for item in rec.settings.settings
            ]
        self._apply_settings_update(rec, raw_options, None, context_id=context_id)
        return rec.settings

    async def close_session(
        self,
        session_id: str,
        *,
        cleanup_home: bool = True,
        instance_home: str = "",
        metadata: Mapping[str, Any] | None = None,
    ) -> None:
        del cleanup_home, instance_home, metadata
        rec = self._sessions.pop(session_id, None)
        if rec is not None:
            await join_cleanup(self._stop_exchanges([rec]))

    async def aclose(self) -> None:
        sessions_by_id: dict[int, _A2aSession] = {id(rec): rec for rec in self._sessions.values()}
        self._sessions.clear()
        for key, (rec, _) in list(self._closing_sessions.items()):
            sessions_by_id.setdefault(key, rec)
        if sessions_by_id:
            await join_cleanup(self._stop_exchanges(list(sessions_by_id.values())))

    async def _stop_exchanges(self, sessions: Sequence[_A2aSession]) -> None:
        for rec in sessions:
            key = id(rec)
            _, count = self._closing_sessions.get(key, (rec, 0))
            self._closing_sessions[key] = (rec, count + 1)
        try:
            tasks = [
                task
                for rec in sessions
                for task in (rec.exchange, *list(rec.cancel_tasks))
                if task is not None and not task.done()
            ]
            for task in tasks:
                task.cancel()
            if tasks:
                await asyncio.wait(tasks)  # callers own each result or exception
        finally:
            for rec in sessions:
                key = id(rec)
                current = self._closing_sessions.get(key)
                if current is not None:
                    if current[1] <= 1:
                        self._closing_sessions.pop(key, None)
                    else:
                        self._closing_sessions[key] = (current[0], current[1] - 1)
