"""One session mailbox over confirmed Core history and recipient-input commitments."""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any
from uuid import uuid4

from clio_agent import conf
from clio_agent.arc.task_types import (
    AssignmentDetails,
    ContextBoundary,
    CoreReference,
    MailItem,
    RecipientInput,
)
from clio_agent.gact.assignment_report import notice_report, reports_work
from clio_agent.gact.child_wait_notice import is_waiting_notice, resolved_wait
from clio_agent.gact.child_yield_notice import is_stale as stale_yield
from clio_agent.gact.native_work import now
from clio_agent.gact.restart_interruptions import note_resumed_turn
from clio_agent.gact.task_access import TaskAccess, TaskAccessDenied, TaskCaller
from clio_agent.gact.task_history import MailboxFull, TaskHistory
from clio_agent.gact.task_publication import task_owner_recipient
from clio_agent.injections import render as render_reminder

Eligibility = Callable[[str, MailItem], bool]
ATOMIC_INPUT_KINDS = frozenset({"human", "composer", "delegation", "question_answer"})
#: Mail kinds whose own text is the turn's input when they trigger it (a written request);
#: any other trigger is admitted with the generic continuation (``Conversations._admit``).
WRITTEN_INPUT_KINDS = frozenset(
    {"human", "composer", "goal", "loop", "schedule", "hook", "approval"}
)


def _framing(source: str, variables: Mapping[str, Any], session_id: str) -> str:
    """CLIO's framing of a notification: the required reminder ``clio.reminder.<source>``
    (``task_result`` heads each one; it can be reworded, never switched off)."""
    return render_reminder(source, variables, session_id=session_id) or ""


def _budget() -> int:
    """Characters of mail one step delivers: the room one result has in the model's
    context window (``tools.result_share``, :mod:`clio_agent.tools.result_room`); the
    rest stays pending for the next step."""
    from clio_agent.tools.result_room import result_room  # noqa: PLC0415

    return result_room().chars


def _format_mail_body(kind: str, value: Any) -> str:
    """Render a mail payload concisely without raw MCP/notify protocol envelopes."""
    if kind in {"human", "composer"} and isinstance(value, dict):
        return str(value.get("text", ""))
    if isinstance(value, str):
        return value
    if not isinstance(value, dict):
        return json.dumps(value, ensure_ascii=False)
    if (
        kind in {"approval", "hook"}
        and isinstance(value.get("text"), str)
        and value["text"].strip()
    ):
        return value["text"]
    if kind == "task_change" and isinstance(value.get("message"), str):
        return value["message"]
    if kind == "attention" and value.get("type") == "clio.code.notify":
        lines: list[str] = []
        for task in value.get("tasks") or ():
            if not isinstance(task, dict):
                continue
            label = str(task.get("label") or task.get("handle") or "task")
            for note in task.get("notifies") or ():
                if not isinstance(note, dict):
                    continue
                msg = str(note.get("message") or "").strip()
                data = note.get("data")
                line = f"{label}: {msg}" if msg else label
                if data is not None:
                    line += f" ({json.dumps(data, ensure_ascii=False, default=str)})"
                lines.append(line)
        if lines:
            return "\n".join(lines)
    if kind == "task_result":
        # Strip MCP protocol envelope fields and extract the actual result content.
        result = value.get("result")
        parts: list[str] = []
        if isinstance(result, dict):
            content = result.get("content")
            if isinstance(content, list):
                for item in content:
                    if isinstance(item, dict) and isinstance(item.get("text"), str):
                        parts.append(item["text"])
            if not parts and result.get("structuredContent") is not None:
                parts.append(
                    json.dumps(result["structuredContent"], ensure_ascii=False, default=str)
                )
        elif isinstance(result, str) and result.strip():
            parts.append(result)
        elif isinstance(value.get("message"), str) and value["message"].strip():
            parts.append(value["message"])
        elif isinstance(value.get("status_message"), str) and value["status_message"].strip():
            parts.append(value["status_message"])
        if value.get("network_refused"):
            parts.append(str(value["network_refused"]))
        if parts:
            return "\n".join(parts)
    return json.dumps(value, ensure_ascii=False)


class MailText(str):
    """A context injection carrying stable Core notification identities."""

    notification_ids: tuple[str, ...]

    def __new__(cls, value: str, identities: tuple[str, ...]) -> MailText:
        instance = super().__new__(cls, value)
        instance.notification_ids = identities
        return instance


@dataclass(frozen=True)
class StagedInput:
    """Unacknowledged selection; interruption or veto leaves every item Core-pending."""

    items: tuple[MailItem, ...]
    injections: tuple[tuple[str, MailText], ...]
    collected: tuple[str, ...] = ()

    def select(self, items: tuple[MailItem, ...]) -> StagedInput:
        """Keep the selected mail and its corresponding injection text together."""
        included = {item.id for item in items}
        return StagedInput(
            items,
            tuple(
                (source, text)
                for source, text in self.injections
                if included.issuperset(text.notification_ids)
            ),
            self.collected,
        )


class SessionMail:
    """Compose bounded model input without a lossy inbox or competing delivery guard."""

    def __init__(
        self,
        history: TaskHistory,
        eligible: Eligibility,
        committed: Callable[[StagedInput], None] | None = None,
        *,
        app: Any = None,
    ) -> None:
        self.history, self.eligible = history, eligible
        self.committed = committed
        self.app = app

    def stage(self, caller: TaskCaller, *, collected: tuple[str, ...] = ()) -> StagedInput:
        """Read eligible arrivals in accepted order; no query/staging operation consumes them."""
        from clio_agent.gact.session_input import apply_retry_supersession, coalesce_pending_inputs

        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            coalesce_pending_inputs(self.history, caller.session_id)
            from clio_agent.gact.session_export_active import TaskRollbackFilter

            rollback_filter = (
                TaskRollbackFilter(self.app, self.history) if self.app is not None else None
            )
            for item in self.history.pending_mail(caller.session_id):
                if rollback_filter is not None and rollback_filter.is_mail_discarded(item):
                    continue
                if resolved_wait(self.history, item):
                    self.history.withdraw_mail(caller.session_id, item.id)
                    continue
                if item.delivery == "eligible" and self.eligible(caller.session_id, item):
                    apply_retry_supersession(self.history, item)
            items: list[MailItem] = []
            injections: list[tuple[str, MailText]] = []
            budget = _budget()
            used = 0
            for item in self.history.pending_mail(caller.session_id):
                if rollback_filter is not None and rollback_filter.is_mail_discarded(item):
                    continue
                if item.delivery != "eligible" or not self.eligible(caller.session_id, item):
                    continue
                if not self._authorized(item, access):
                    continue
                if item.kind == "delegation" and item.handle and rollback_filter is not None:
                    from clio_agent.gact.assignment_evidence import delegation_evidence_discarded

                    raw_payload = self.history.read_content(item.content)
                    if delegation_evidence_discarded(
                        self.history,
                        item.handle,
                        raw_payload if isinstance(raw_payload, dict) else None,
                        rollback_filter,
                    ):
                        continue
                task = None
                if item.handle is not None and item.kind in {
                    "task_result",
                    "task_progress",
                    "task_change",
                    "attention",
                    "question_answer",
                }:
                    task = self.history.task_snapshot(item.handle)
                    if task is None or "read" not in access.rights(task):
                        continue
                if item.id in collected:
                    items.append(item)
                    continue
                value = self.history.read_content(item.content)
                if item.kind == "task_result" and task is not None and reports_work(task):
                    value = notice_report(self.app, self.history, task, item, value)
                rendered = _format_mail_body(item.kind, value)
                sender = (
                    f"Human {item.sender_human}"
                    if item.sender_human
                    else f"Agent session {item.sender_session}"
                    if item.sender_session
                    else "CLIO"
                )
                task_label = ""
                if task is not None:
                    task_label = f"; {task.kind} {task.handle}: {task.status}"
                    if task.status in {"failed", "task_state_uncertain"} and task.progress.message:
                        task_label += f" ({task.progress.message})"
                if item.kind == "control" and item.sender_human is not None:
                    target = self.history.task_snapshot(item.handle) if item.handle else None
                    target_session = (
                        target.owner.session_id if target is not None else "not recorded"
                    )
                    task_label = (
                        f"; target {item.handle or 'not recorded'}; target session {target_session}"
                        f"; recipient session {caller.session_id}"
                    )
                    notice = _framing("task_result_control", {}, caller.session_id)
                    rendered = f"{notice}\n{rendered}"
                head = {"sender": sender, "kind": item.kind, "task": task_label}
                header = _framing(
                    "task_result", {**head, "notification": item.id}, caller.session_id
                )
                text = f"{header}\n{rendered}"
                if used + len(text) > budget:
                    if injections:
                        break
                    if item.kind not in ATOMIC_INPUT_KINDS:
                        retained = {"scope": item.content.scope, "task": item.handle or ""}
                        reference = "\n" + _framing(
                            "task_result_truncated", retained, caller.session_id
                        )
                        text = text[: max(0, budget - len(reference))] + reference
                source = "steer" if item.kind in {"human", "composer"} else item.kind
                injections.append((source, MailText(text, (item.id,))))
                items.append(item)
                used += len(text)
            return StagedInput(tuple(items), tuple(injections), collected)

    def interrupting_input(self, caller: TaskCaller) -> tuple[str, ...]:
        """Inspect authorized, eligible coordination/input without consuming any mail.

        Selected-task completion notices do not interrupt an all-wait. Actual
        messages and question answers can require the waiting model's attention, and so
        does a child that has started waiting on the person (``child_wait_notice``);
        their existing recipient-input commitment remains the delivery owner.
        """
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            return tuple(
                item.id
                for item in self.history.pending_mail(caller.session_id)
                if (
                    item.kind in {"peer", "human", "composer", "question_answer"}
                    or (
                        is_waiting_notice(item.kind, item.episode)
                        and not resolved_wait(self.history, item)
                    )
                )
                and item.delivery == "eligible"
                and self.eligible(caller.session_id, item)
                and self._authorized(item, access)
            )

    def bound_rendered(
        self, staged: StagedInput, rendered: Mapping[str, dict[str, Any]]
    ) -> StagedInput:
        """Bound actual text/media before commitment; keep overflow Core-pending.

        One indivisible human or delegation input may exceed this batch budget,
        alone. Provider attachment and request/context limits still apply.
        Explicit collections already recorded as tool observations remain
        independent of newly rendered mailbox input.
        """
        budget = _budget()
        items: list[MailItem] = []
        used, rendered_count, full = 0, 0, False
        for item in staged.items:
            value = rendered.get(item.id)
            if value is None:
                if item.id not in staged.collected:
                    raise ValueError("Staged notification has no rendered input")
                items.append(item)
                continue
            if full:
                continue
            cost = len(str(value.get("text", ""))) + sum(
                len(str(media.get("data", ""))) for media in value.get("media", ())
            )
            if used + cost > budget:
                if rendered_count or item.kind not in ATOMIC_INPUT_KINDS:
                    full = True
                    continue
                full = True  # sole original input, never clip assignment text or native media
            items.append(item)
            used += cost
            rendered_count += 1
        return staged.select(tuple(items))

    def _rollback_filter(self, app: Any | None = None) -> Any | None:
        target_app = app if app is not None else self.app
        if target_app is None:
            return None
        from clio_agent.gact.session_export_active import TaskRollbackFilter

        return TaskRollbackFilter(target_app, self.history)

    def commit(
        self,
        caller: TaskCaller,
        staged: StagedInput,
        *,
        assignment_id: str,
        iteration_id: str,
        boundary: ContextBoundary,
        tool_observation: CoreReference | None = None,
        rendered_content: tuple[CoreReference, ...] = (),
        turn_id: str = "",
    ) -> RecipientInput:
        """Recheck permission/eligibility, then confirm the sole delivery acknowledgement."""
        with self.history.serialized():
            from clio_agent.gact.context import scope_epoch

            owner = self.history.task_snapshot(assignment_id)
            if owner is not None and owner.details is not None:
                details = AssignmentDetails.model_validate(self.history.read_content(owner.details))
                if scope_epoch(boundary.scope) != details.context_epoch:
                    raise ValueError("Model context changed; retain inputs for the admitted epoch")
            access = TaskAccess(self.history, caller)
            rollback_filter = self._rollback_filter()
            if tool_observation is not None:
                observed = self.history.read_content(tool_observation)
                reads = observed.get("task_read_handles", ()) if isinstance(observed, dict) else ()
                if not isinstance(reads, (list, tuple)):
                    raise ValueError("Collected observation read identities are malformed")
                for handle in reads:
                    if not isinstance(handle, str):
                        raise ValueError("Collected observation read identities are malformed")
                    access.require(handle, "read")
                    if rollback_filter is not None and rollback_filter.is_handle_discarded(handle):
                        raise TaskAccessDenied("Collected task belongs to rewound history")
                observations = (
                    observed.get("task_observe_handles", ()) if isinstance(observed, dict) else ()
                )
                if not isinstance(observations, (list, tuple)):
                    raise ValueError("Observed task identities are malformed")
                for handle in observations:
                    if not isinstance(handle, str):
                        raise ValueError("Observed task identities are malformed")
                    access.require(handle, "observe")
                    if rollback_filter is not None and rollback_filter.is_handle_discarded(handle):
                        raise TaskAccessDenied("Observed task belongs to rewound history")
                # Every disclosed result must still be readable, including a result
                # whose automatic delivery won the collection race already.
                notices = observed.get("notification_ids", ()) if isinstance(observed, dict) else ()
                if not isinstance(notices, (list, tuple)):
                    raise ValueError("Collected observation notification identities are malformed")
                result_notices = []
                for identity in notices:
                    if not isinstance(identity, str):
                        raise ValueError(
                            "Collected observation notification identities are malformed"
                        )
                    result_notices.append(identity)
                self.collection(caller, tuple(result_notices))
            # While rendering outside the writer lock, a question can close or a child
            # can resume or stop. Drop only the obsolete notice, not the turn's other mail.
            retired = {
                item.id
                for item in staged.items
                if resolved_wait(self.history, item)
                or (self.app is not None and stale_yield(self.app, item))
            }
            if retired:
                if rendered_content:
                    rendered_content = tuple(
                        ref
                        for item, ref in zip(staged.items, rendered_content, strict=True)
                        if item.id not in retired
                    )
                staged = staged.select(
                    tuple(item for item in staged.items if item.id not in retired)
                )
            pending = {item.id: item for item in self.history.pending_mail(caller.session_id)}
            for idx, item in enumerate(staged.items):
                if rollback_filter is not None and rollback_filter.is_mail_discarded(item):
                    raise TaskAccessDenied("Staged input belongs to rewound history")
                if pending.get(item.id) != item:
                    raise ValueError("Staged input changed; restage before model execution")
                explicit_collection = (
                    tool_observation is not None
                    and item.id in staged.collected
                    and item.kind in {"task_result", "question_answer"}
                )
                delegation_payload: dict[str, Any] | None = None
                if item.kind == "delegation" and item.handle:
                    from clio_agent.gact.assignment_evidence import validate_delegation_evidence

                    raw_payload = self.history.read_content(item.content)
                    delegation_payload = raw_payload if isinstance(raw_payload, dict) else None
                    validate_delegation_evidence(
                        self.history, item.handle, delegation_payload, app=self.app
                    )
                if not explicit_collection and (
                    item.delivery != "eligible" or not self.eligible(caller.session_id, item)
                ):
                    raise ValueError("Staged input is gated; retain it pending")
                if not explicit_collection and not self._authorized(item, access):
                    raise ValueError("Staged input authorization changed; retain it pending")
                if (
                    item.kind == "delegation"
                    and item.handle
                    and self.app is not None
                    and rendered_content
                    and idx < len(rendered_content)
                ):
                    from clio_agent.gact.assignment_evidence import (
                        delegation_rendered_input_stale,
                    )

                    raw_rendered = self.history.read_content(rendered_content[idx])
                    raw_text = raw_rendered.get("text") if isinstance(raw_rendered, dict) else None
                    rendered_text = raw_text if isinstance(raw_text, str) else ""
                    if rendered_text and delegation_rendered_input_stale(
                        self.history,
                        item.handle,
                        delegation_payload,
                        rendered_text,
                        app=self.app,
                    ):
                        raise ValueError(
                            "Delegated evidence changed; restage before model execution"
                        )
                if item.handle is not None and item.kind in {
                    "task_result",
                    "task_progress",
                    "task_change",
                    "attention",
                    "question_answer",
                }:
                    access.require(item.handle, "read")
            record = RecipientInput(
                id=assignment_id + ":" + iteration_id,
                session_id=caller.session_id,
                assignment_id=assignment_id,
                iteration_id=iteration_id,
                boundary=boundary,
                notification_ids=tuple(item.id for item in staged.items),
                content=tuple(item.content for item in staged.items),
                committed_at=now(),
                tool_observation=tool_observation,
                rendered_content=rendered_content,
                turn_id=turn_id,
                human_input=any(item.kind in {"human", "composer"} for item in staged.items),
            )
            confirmed = self.history.record_input(record)
        if turn_id:  # a restart's recovery delivered into this turn continues another
            note_resumed_turn(self.history, staged.items, turn_id)
        if self.committed is not None:
            self.committed(staged)
        return confirmed

    def commit_collection(
        self,
        app: Any,
        caller: TaskCaller,
        observation: CoreReference,
        notifications: tuple[str, ...],
        *,
        assignment_id: str,
        iteration_id: str,
        boundary: ContextBoundary,
        turn_id: str = "",
    ) -> RecipientInput:
        """Render and confirm a stored observation through the sole recipient-input boundary."""
        from clio_agent.gact.question_surface import render_collected_answers

        with self.history.serialized():
            content = self.history.read_content(observation)
            if not isinstance(content, dict):
                raise ValueError("Stored collection observation must be an object")
            identities = content.get("notification_ids", ())
            if not isinstance(identities, (tuple, list)) or tuple(identities) != notifications:
                raise ValueError("Stored collection identities differ from the observation")
            staged = self.collection(caller, notifications)
            raw_handles = content.get("task_read_handles", ())
            if not isinstance(raw_handles, (tuple, list)) or any(
                not isinstance(handle, str) for handle in raw_handles
            ):
                raise ValueError("Collected task read identities are malformed")
            read_handles: tuple[str, ...] = tuple(
                handle for handle in raw_handles if isinstance(handle, str)
            )
            raw_obs_handles = content.get("task_observe_handles", ())
            if not isinstance(raw_obs_handles, (tuple, list)) or any(
                not isinstance(handle, str) for handle in raw_obs_handles
            ):
                raise ValueError("Observed task identities are malformed")
            obs_handles: tuple[str, ...] = tuple(
                handle for handle in raw_obs_handles if isinstance(handle, str)
            )
            handles: tuple[str, ...] = tuple(
                dict.fromkeys(
                    (
                        *read_handles,
                        *(
                            item.handle
                            for item in staged.items
                            if item.kind == "question_answer" and item.handle
                        ),
                    )
                )
            )
            rollback_filter = self._rollback_filter(app)
            if rollback_filter is not None:
                for identity in dict.fromkeys(notifications):
                    item = self.history.mail_item(caller.session_id, identity)
                    if item is not None and rollback_filter.is_mail_discarded(item):
                        raise TaskAccessDenied("Collected result belongs to rewound history")
                for handle in (*handles, *obs_handles):
                    if rollback_filter.is_handle_discarded(handle):
                        raise TaskAccessDenied("Collected task belongs to rewound history")
            rendered = (
                tuple(
                    self.history.write_content(caller.session_id, value)
                    for value in render_collected_answers(app, caller, handles)
                )
                if content.get("task_collection", True)
                else ()
            )
            return self.commit(
                caller,
                staged,
                assignment_id=assignment_id,
                iteration_id=iteration_id,
                boundary=boundary,
                tool_observation=observation,
                rendered_content=rendered,
                turn_id=turn_id,
            )

    def collection(self, caller: TaskCaller, identities: tuple[str, ...]) -> StagedInput:
        """Select only notices represented by a persisted explicit tool observation."""
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            rollback_filter = self._rollback_filter()
            acknowledged = self.history.acknowledged_notifications(caller.session_id)
            items = []
            for identity in dict.fromkeys(identities):
                item = self.history.mail_item(caller.session_id, identity)
                if (
                    item is None
                    or item.kind not in {"task_result", "question_answer"}
                    or item.handle is None
                ):
                    raise ValueError("Collected result has no accepted recipient notification")
                access.require(item.handle, "read")
                if rollback_filter is not None and rollback_filter.is_mail_discarded(item):
                    raise TaskAccessDenied("Collected result belongs to rewound history")
                if self.history.mail_withdrawn(caller.session_id, identity):
                    # Unsubscribing withdraws automatic mail, not an authorized
                    # explicit read already retained in the tool observation.
                    continue
                if identity not in acknowledged:
                    items.append(item)
            return StagedInput(tuple(items), (), identities)

    def _authorized(self, item: MailItem, recipient: TaskAccess) -> bool:
        if item.kind == "peer":
            if item.sender_session is None:
                return False
            assignment = self.history.latest_assignment(item.sender_session)
            sender = TaskAccess(
                self.history,
                TaskCaller(
                    item.sender_session, assignment.owner.human_id if assignment is not None else ""
                ),
            )
            if item.handle is None:
                return sender.session_message_right(item.recipient_session)
            task = self.history.task_snapshot(item.handle)
            return (
                task is not None
                and "message" in sender.rights(task)
                and (task.terminal_at is None or sender.stable_message_right(task))
            )
        if item.kind == "task_progress" and item.handle is not None:
            task = self.history.task_snapshot(item.handle)
            return task is not None and {"read", "observe"} <= recipient.rights(task)
        if item.kind == "task_change" and item.handle is not None:
            task = self.history.task_snapshot(item.handle)
            return (
                task is not None
                and {"read", "observe"} <= recipient.rights(task)
                and any(
                    subscription.enabled
                    and subscription.recipient_session == item.recipient_session
                    for subscription in self.history.subscriptions(task.handle)
                )
            )
        if item.kind in {"task_result", "attention", "question_answer"} and item.handle is not None:
            task = self.history.task_snapshot(item.handle)
            if task is None or "read" not in recipient.rights(task):
                return False
            if task_owner_recipient(self.history, task) == item.recipient_session:
                return True
            if "observe" not in recipient.rights(task):
                return False
            return any(
                subscription.enabled and subscription.recipient_session == item.recipient_session
                for subscription in self.history.subscriptions(task.handle)
            )
        return True

    def peer(
        self,
        caller: TaskCaller,
        target: str,
        message: str,
        *,
        invocation_id: str = "",
        reply_to: str | None = None,
    ) -> MailItem:
        """Accept an attributed message to an exact authorized stable session."""
        if not message.strip():
            raise ValueError("Peer message cannot be empty")
        with self.history.serialized():
            access = TaskAccess(self.history, caller)
            resolved = self.history.resolve_handle(target)
            if resolved is not None:
                task = access.require(resolved, "message")
                if task.terminal_at is not None and not access.stable_message_right(task):
                    raise ValueError(
                        "Historical assignment grant cannot address a successor session"
                    )
                recipient, handle = task.owner.session_id, task.handle
            else:
                if not access.session_message_right(target):
                    raise ValueError("Session is unavailable for messaging")
                recipient, handle = target, None
            value = {"text": message, "reply_to": reply_to}
            identity = (
                "mail_"
                + hashlib.sha256((caller.session_id + "\0" + invocation_id).encode()).hexdigest()
                if invocation_id
                else "mail_" + uuid4().hex
            )
            previous = self.history.mail_item(recipient, identity)
            if previous is not None:
                if (
                    previous.sender_session != caller.session_id
                    or previous.handle != handle
                    or self.history.read_content(previous.content) != value
                ):
                    raise ValueError(
                        "Message invocation identity was reused with different content"
                    )
                return previous
            if reply_to is not None:
                original = self.history.mail_item(
                    caller.session_id, reply_to
                ) or self.history.mail_item(recipient, reply_to)
                if original is None or {original.sender_session, original.recipient_session} != {
                    caller.session_id,
                    recipient,
                }:
                    raise ValueError("Reply target is unavailable for these sessions")
            limit = conf.resolve(
                "gact.mailbox.max_pending_messages",
                env="CLIO_MAILBOX_MAX_PENDING_MESSAGES",
                default=0,
                cast=conf.as_int,
            )
            if (
                limit > 0
                and sum(item.kind == "peer" for item in self.history.pending_mail(recipient))
                >= limit
            ):
                raise MailboxFull("Undelivered peer-message capacity reached; retry later")
            content = self.history.write_content(recipient, value)
            return self.history.record_mail(
                MailItem(
                    id=identity,
                    recipient_session=recipient,
                    sender_session=caller.session_id,
                    kind="peer",
                    content=content,
                    created_at=now(),
                    handle=handle,
                ),
                max_pending_messages=limit,
            )
