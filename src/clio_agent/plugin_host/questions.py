"""``host.questions``: a question to the person, on the path of the agent's own questions.

It is a Question task of the conversation, so it shows, is answered and is kept like any other,
also when no turn runs: the conversation's last assignment owns it, or a settled one made for
it before the first turn.
"""

from __future__ import annotations

import asyncio
import hashlib
from collections.abc import Sequence
from typing import Any
from uuid import uuid4

from clio._host_rules import yes_options
from clio.hooks.words import Unattended
from clio.host import Answer, AnsweredBy, HostError, HostReason
from clio_agent.plugin_host._scope import HostScope, on_app_loop

#: ``QuestionDefinition.source`` of a plugin's question. Its metadata has ``plugin`` and
#: ``about``, the records it is about.
SOURCE = "plugin"


class HostQuestions:
    """:class:`clio.host.Questions` over the Question tasks."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def ask(
        self,
        question: str,
        *,
        options: Sequence[str] = (),
        approves: Sequence[str] = (),
        always: bool = False,
        unattended: Unattended | None = None,
        about: Sequence[str] = (),
        key: str = "",
    ) -> Answer:
        """:meth:`clio.host.Questions.ask`."""

        from clio.settings import UnattendedTrust  # noqa: PLC0415
        from clio_agent.gact import unattended_trust  # noqa: PLC0415
        from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415

        if not question.strip():
            raise HostError(HostReason.invalid, "a question needs its text")
        yes = yes_options(options, approves)
        session = await asyncio.to_thread(self._scope.session)
        if yes:
            about_it = unattended_trust.TrustQuestion(
                unattended_trust.TrustAbout.hook,
                subject=self._scope.part or self._scope.plugin,
                question=question,
                plugin=self._scope.plugin,
                always=always,
                unattended=unattended,
            )
            alone = await asyncio.to_thread(
                unattended_trust.answer_alone, self._scope.app, session.id, about_it
            )
            if alone is not UnattendedTrust.ask:
                accepted = alone is UnattendedTrust.accept
                return Answer(
                    choice=yes[0] if accepted else "",
                    answered_by=AnsweredBy.policy,
                    approved=accepted,
                )
        elif await asyncio.to_thread(is_unattended, self._scope.app, session.id):
            return Answer(answered_by=AnsweredBy.policy)  # a choice CLIO does not make
        name = f"{self._scope.plugin}\0{key}" if key else uuid4().hex
        handle = "task_" + hashlib.sha256(f"{session.id}\0plugin\0{name}".encode()).hexdigest()
        offered = tuple(options) or ("Yes", "No")
        return await on_app_loop(
            self._scope.app,
            lambda: self._answered(question, offered, yes, tuple(about), handle, keep=bool(key)),
        )

    async def _answered(
        self,
        question: str,
        offered: tuple[str, ...],
        yes: tuple[str, ...],
        about: tuple[str, ...],
        handle: str,
        *,
        keep: bool,
    ) -> Answer:
        from clio_agent.gact.turn_settle_status import (  # noqa: PLC0415 - app layer
            turn_has_answer,
            turn_waits_for_person,
        )

        app, history, sid = self._scope.app, self._scope.history, self._scope.session_id
        caller = await history.io.run(self._scope.state.conversations.caller, sid)
        answered = await history.io.run(self._post, caller, question, offered, about, handle)
        if answered or not self._scope.turn:  # no turn waits for it
            return await self._answer(handle, yes, keep=keep)
        try:
            await history.io.run(turn_waits_for_person, app, sid, handle)
            return await self._answer(handle, yes, keep=keep)
        finally:
            await asyncio.shield(history.io.run(turn_has_answer, app, sid, handle))

    async def _answer(self, handle: str, yes: tuple[str, ...], *, keep: bool) -> Answer:
        """Wait for the answer of a question that was posted."""

        history = self._scope.history
        sid = self._scope.session_id
        waiter = await history.io.run(self._scope.waiter)
        try:
            waited = await self._scope.state.task_operations.wait(waiter, handle, "all")
        except asyncio.CancelledError:
            if not keep:
                await asyncio.shield(history.io.run(self._withdraw, handle))
            raise
        if waited.get("unfinished"):
            if not keep:
                await history.io.run(self._withdraw, handle)
            raise HostError(HostReason.stopped, "the turn was stopped before the question's answer")
        return await history.io.run(self._read, sid, handle, yes)

    def _post(
        self,
        caller: Any,
        question: str,
        offered: tuple[str, ...],
        about: tuple[str, ...],
        handle: str,
    ) -> bool:
        """Post the question if it is not there yet; whether it is answered already."""

        from clio_agent.arc.task_types import QuestionDefinition, TaskOwner  # noqa: PLC0415
        from clio_agent.gact.assignment_anchor import anchor_assignment  # noqa: PLC0415

        if (known := self._scope.history.task_snapshot(handle)) is not None:
            return known.terminal_at is not None
        sid = self._scope.session_id
        owner = anchor_assignment(self._scope.app, sid, question)
        call = self._scope.call.rpartition("/")[2]
        definition = QuestionDefinition.model_validate(
            {
                "prompt": question,
                "kind": "choice",
                "options": [{"label": option, "value": option} for option in offered],
                "allow_freeform": False,
                "source": SOURCE,
                "metadata": {
                    "plugin": self._scope.plugin,
                    "about": list(about),
                    **({"call_id": call} if call else {}),
                },
            }
        )
        posted = self._scope.state.questions.create(
            TaskOwner(
                human_id=caller.human_id,
                session_id=sid,
                assignment_id=owner.handle,
                parent_handle=owner.handle,
            ),
            definition,
            invocation_id=f"plugin-question:{handle}",
            handle=handle,
        )
        return posted.terminal_at is not None

    def _withdraw(self, handle: str) -> None:
        """Take a question back that nobody waits on any more."""

        self._scope.state.questions.cancel(handle)
        self._collect(handle)

    def _collect(self, handle: str) -> None:
        """The plugin has the answer: its notice must not also start the agent."""

        history, sid = self._scope.history, self._scope.session_id
        with history.serialized():
            for item in history.pending_mail(sid):
                if item.handle == handle and item.kind in ("question_answer", "task_result"):
                    history.withdraw_mail(sid, item.id)

    def _read(self, sid: str, handle: str, yes: tuple[str, ...]) -> Answer:
        from clio_agent.arc.task_types import QuestionReply  # noqa: PLC0415
        from clio_agent.gact.unattended import UNATTENDED_KEY  # noqa: PLC0415

        self._collect(handle)
        task = self._scope.history.task_snapshot(handle)
        if task is None or task.raw_status != "answered" or task.result is None:
            return Answer()  # the person put it away without choosing
        reply = QuestionReply.model_validate(self._scope.history.read_content(task.result))
        choice = (reply.selected_options or (reply.answer,))[0] if reply.action == "accept" else ""
        by = AnsweredBy.parent if reply.responder_session else AnsweredBy.person
        if reply.metadata.get(UNATTENDED_KEY):
            by = AnsweredBy.policy
        return Answer(
            choice=choice,
            comment=reply.comment or (reply.answer if reply.selected_options else ""),
            answered_by=by,
            responder=str(reply.responder_session or reply.responder_human or task.owner.human_id),
            approved=choice in yes,
        )


__all__ = ["SOURCE", "HostQuestions"]
