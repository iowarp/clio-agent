"""Durable producer inputs; admission is exclusively the conversation runner's decision."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any
from uuid import uuid4

from clio_agent.arc.task_types import MailAdmission, MailItem, MailKind
from clio_agent.errors import ClioError
from clio_agent.gact.native_work import now
from clio_agent.gact.task_history import TaskHistory

#: Held: the person's Stop landed before the model read this input.
HELD_BY_STOP = "stopped_before_input_commit"
#: Held: a restart cut off the subagent this input was sent to, before its model read it.
HELD_BY_RESTART = "restarted_before_input_commit"

#: Held: a hook asks the person about it, or answered it, so it does not join a turn that runs.
HELD_FOR_OWN_TURN = "waits_for_own_turn"

#: Inputs that ask for work in words of their own. A Stop cancels such a request.
_REQUEST_KINDS = frozenset({"human", "composer", "goal", "loop", "schedule"})

#: The held inputs a retry of the same message replaces.
_RETRYABLE_HOLDS = frozenset(
    {
        "hook_blocked",
        "execution_failed_before_input_commit",
        HELD_BY_STOP,
        HELD_BY_RESTART,
    }
)


def capture_retry_input(
    history: TaskHistory,
    session_id: str,
    identity: str,
    *,
    stopping: bool,
) -> dict[str, Any] | None:
    """Capture exact input identity at the trusted human request boundary."""
    with history.serialized():
        source = history.mail_item(session_id, identity) if identity else None
        if source is None or source.kind not in {"human", "composer"}:
            return None
        admission = source.admission
        current_admission = (
            admission is not None
            and admission.input_revision == source.revision
            and admission.content == source.content
        )
        held = source.delivery == "held" and source.held_reason in _RETRYABLE_HOLDS
        if not held and not (stopping and source.delivery == "eligible" and current_admission):
            return None
        return {
            "id": source.id,
            "revision": source.revision,
            "content": source.content.model_dump(mode="json"),
            "admission": admission.model_dump(mode="json")
            if current_admission and admission
            else None,
        }


def apply_retry_supersession(history: TaskHistory, item: MailItem) -> None:
    """Retire the exact held input referenced by a trusted retry acceptance."""
    if item.kind not in {"human", "composer"}:
        return
    with history.serialized():
        value = history.read_content(item.content)
        binding = value.get("supersedes_input") if isinstance(value, dict) else None
        if not isinstance(binding, dict):
            return
        identity = binding.get("id")
        if not isinstance(identity, str) or identity == item.id:
            raise ValueError("Retry input binding is malformed")
        source = history.mail_item(item.recipient_session, identity)
        captured_admission = binding.get("admission")
        same_admission = False
        if source is not None and captured_admission is not None:
            accepted = MailAdmission.model_validate(captured_admission)
            current = source.admission
            same_admission = (
                current is not None
                and current.assignment_id == accepted.assignment_id
                and current.turn_id == accepted.turn_id
                and current.content == accepted.content == source.content
                and current.input_revision == source.revision
                and accepted.input_revision == binding.get("revision")
                and (
                    source.delivery == "eligible"
                    or source.delivery == "held"
                    and source.held_reason == HELD_BY_STOP
                )
            )
        if (
            source is not None
            and source.kind in {"human", "composer"}
            and (
                same_admission
                or source.delivery == "held"
                and source.held_reason in _RETRYABLE_HOLDS
                and source.revision == binding.get("revision")
            )
            and source.content.model_dump(mode="json") == binding.get("content")
            and source.id not in history.acknowledged_notifications(item.recipient_session)
            and not history.mail_withdrawn(item.recipient_session, source.id)
        ):
            history.withdraw_mail(item.recipient_session, source.id)


def input_delivery(item: MailItem, *, held: bool, reason: str = "") -> MailItem:
    """Preserve exact admission through an owner-only Stop hold/release transition."""
    revision = item.revision + 1
    admission = item.admission
    if (
        admission is not None
        and admission.input_revision == item.revision
        and admission.content == item.content
    ):
        admission = admission.model_copy(update={"input_revision": revision})
    return item.model_copy(
        update={
            "delivery": "held" if held else "eligible",
            "held_reason": reason if held else "",
            "revision": revision,
            "admission": admission,
        }
    )


def settle_held_inputs(
    history: TaskHistory, session_id: str, arrivals: tuple[MailItem, ...]
) -> None:
    """Decide what the inputs an interruption held become, now that others arrived.

    A request the person stopped before the model read it is cancelled. It goes on only
    when they Resume or Restart the conversation; their next message withdraws it, and
    nothing else that arrives touches it. Releasing it with any arrival made the
    cancelled request the new turn's trigger, so it ran after all.

    Everything else held (a delegation, a task's result, the input of a subagent that a
    restart cut off) was not cancelled and is delivered with what arrived.
    """
    if not arrivals:
        return
    with history.serialized():
        continues = any(
            item.kind == "control" and item.id.startswith(_PERSON_CONTROLS) for item in arrivals
        )
        spoke = any(item.kind in {"human", "composer"} for item in arrivals)
        for item in history.pending_mail(session_id):
            if item.delivery != "held" or item.held_reason not in {HELD_BY_STOP, HELD_BY_RESTART}:
                continue
            source = (
                history.task_snapshot(item.admission.assignment_id)
                if item.admission is not None
                else None
            )
            if source is not None and source.cancellation_requested_at is not None:
                continue
            cancelled = item.held_reason == HELD_BY_STOP and item.kind in _REQUEST_KINDS
            if not cancelled or continues:
                history.update_mail(
                    input_delivery(item, held=False), expected_revision=item.revision
                )
            elif spoke:
                history.withdraw_mail(session_id, item.id)


def release_for_own_turn(
    history: TaskHistory, session_id: str, eligible: Callable[[str, MailItem], bool]
) -> bool:
    """Let the first input go on that waits for a turn of its own; whether there was one.

    For admission, when no turn runs and nothing else would start one. The next one stays held
    until this one was read, so that two of them never share a turn. ``eligible`` says whether
    it could start one: not while the person's answer or their next message is waited for.
    """
    with history.serialized():
        waiting = [
            item
            for item in history.pending_mail(session_id)
            if item.held_reason == HELD_FOR_OWN_TURN
        ]
        if not waiting or any(item.delivery == "eligible" for item in waiting):
            return False
        first = waiting[0]
        released = input_delivery(first, held=False).model_copy(
            update={"held_reason": HELD_FOR_OWN_TURN}
        )
        if not eligible(session_id, released):
            return False
        history.update_mail(released, expected_revision=first.revision)
        return True


def withdraw_assignment_input(history: TaskHistory, session_id: str, handle: str) -> None:
    """Withdraw only exact, uncommitted admitted inputs of the cancelled assignment."""
    with history.serialized():
        for item in history.pending_mail(session_id):
            admission = item.admission
            if (item.kind in {"delegation", "control"} and item.handle == handle) or (
                admission is not None
                and admission.assignment_id == handle
                and admission.input_revision == item.revision
                and admission.content == item.content
            ):
                history.withdraw_mail(session_id, item.id)


def withdraw_message_inputs(app: Any, session_id: str, message_ids: list[str]) -> None:
    """Withdraw only pending human/composer inputs removed by an explicit human edit."""
    from clio_agent.gact.session_store import pending_input_messages

    removed = set(message_ids)
    if not removed:
        return
    history = app.state.task_history
    with history.serialized():
        for mail_id, message_id in pending_input_messages(history, session_id).items():
            if message_id in removed:
                history.withdraw_mail(session_id, mail_id)


def coalesce_pending_inputs(history: TaskHistory, session_id: str) -> None:
    """Withdraw older pending producer notices while retaining their full Core history."""
    with history.serialized():
        latest: set[str] = set()
        for item in reversed(history.pending_mail(session_id)):
            if item.kind != "hook":
                continue
            value = history.read_content(item.content)
            if not isinstance(value, dict) or value.get("source") != "hook":
                continue
            metadata = value.get("metadata")
            key = metadata.get("coalesce_key") if isinstance(metadata, dict) else None
            if not isinstance(key, str) or not key:
                continue
            if key in latest:
                history.withdraw_mail(session_id, item.id)
            else:
                latest.add(key)


def accept_session_input(
    app: Any,
    session_id: str,
    text: str,
    *,
    metadata: dict[str, Any] | None = None,
    steer_message_id: str = "",
    source: str = "hook",
    handle: str | None = None,
) -> str:
    """Confirm an attributed system injection and signal its exact Core mailbox."""
    history = app.state.task_history
    if app.state.sessions.get(session_id) is None:
        raise ValueError("Session input recipient is unavailable")
    metadata = dict(metadata or {})
    kind: MailKind = (
        "schedule"
        if metadata.get("scheduled")
        else "goal"
        if metadata.get("goal_id")
        else "loop"
        if metadata.get("loop_id")
        else "approval"
        if metadata.get("approval")
        else "a2ui"
        if source == "a2ui"
        else "spotter"
        if source == "spotter"
        else "hook"
    )
    identity = steer_message_id or "input_" + uuid4().hex
    with history.serialized():
        previous = history.mail_item(session_id, identity)
        value = {"text": text, "metadata": metadata, "source": source}
        if previous is not None:
            if (
                previous.kind != kind
                or previous.handle != handle
                or history.read_content(previous.content) != value
            ):
                raise ValueError("Session input identity was reused with different content")
            return previous.id
        content = history.write_content(session_id, value)
        history.record_mail(
            MailItem(
                id=identity,
                recipient_session=session_id,
                kind=kind,
                content=content,
                created_at=now(),
                handle=handle,
            )
        )
        coalesce_pending_inputs(history, session_id)
    return identity


#: Inputs that start work by themselves: a person's message, what the person set up, and
#: their Resume of a stopped assignment (a ``control`` input).
STARTING_KINDS = frozenset({"human", "composer", "goal", "loop", "schedule", "hook", "control"})

#: The ``control`` inputs that are the person acting on this conversation again: their
#: Resume and their Restart. Every other control input (the notice of a person's Stop or
#: Cancel of a task, an agent's control of a child, a boot recovery) reports work and
#: waits for the person after they stopped.
_PERSON_CONTROLS = ("resume:", "restart:")


def stopped_by_person(latest: Any) -> bool:
    """Whether the person stopped the latest assignment: Stop leaves it open as
    ``stopping`` / ``stopped`` until they write or Resume; a cancellation ends it."""
    if latest is None:
        return False
    if latest.terminal_at is None:
        return latest.activity in {"stopping", "stopped"}
    return latest.cancellation_requested_at is not None


def _starts_after_stop(item: MailItem, read: Callable[[Any], Any] | None) -> bool:
    if item.kind == "control":
        return item.id.startswith(_PERSON_CONTROLS)
    if item.kind == "hook" and read is not None:
        try:
            value = read(item.content)
        except (ClioError, OSError, RuntimeError, ValueError):  # unreadable: starts no work here
            return False
        metadata = value.get("metadata") if isinstance(value, dict) else None
        # A Stop hook's "not done, continue" is the agent's own loop, and a turn a plugin
        # follows up with is the plugin's: neither is the person.
        return not (
            isinstance(metadata, dict)
            and (metadata.get("stop_loop_redrive") or metadata.get("plugin_follow_up"))
        )
    return item.kind in STARTING_KINDS


def harness_wake_text(trigger: MailItem) -> str:
    """Harness-authored wake summary for non-person triggers (never impersonates the person)."""
    kind = trigger.kind.replace("_", " ")
    target = f" ({trigger.handle})" if trigger.handle else ""
    return (
        f"[CLIO harness event: {trigger.kind}] Queued {kind}{target} arrived while the "
        "conversation was idle; no new message was sent by the person."
    )


_WAKE_MAX_CHARS = 140
_WAKE_FALLBACKS: dict[str, str] = {
    "human": "Person message",
    "composer": "Queued message",
    "schedule": "Scheduled run",
    "loop": "Recurring loop run",
    "goal": "Goal check",
    "hook": "Hook event",
    "approval": "Approval update",
    "attention": "Task notice",
    "task_result": "Task finished",
    "task_change": "Task changed",
    "task_progress": "Task progress",
    "question_answer": "Question answered",
    "control": "Task control update",
    "peer": "Peer message",
    "delegation": "Delegated work",
    "a2ui": "Interface action",
    "spotter": "Spotter note",
    "memory": "Memory brief",
}


def _one_line(text: str, limit: int = _WAKE_MAX_CHARS) -> str:
    clean = " ".join(text.strip().split())
    if len(clean) <= limit:
        return clean
    return clean[: limit - 1].rstrip() + "…"


def _task_wake_subject(source: Any, fallback_handle: str) -> str:
    """Compact human subject for a task that woke a conversation (e.g. ``Relay: job 31860``)."""
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META  # noqa: PLC0415

    server = ""
    backend = getattr(source, "backend", None)
    if backend is not None and getattr(source, "kind", "") == "MCP":
        raw_server = str(getattr(backend, "server", "") or "").strip()
        if raw_server:
            server = raw_server.capitalize() if raw_server.islower() else raw_server
    subject = ""
    meta = getattr(source, "metadata", None)
    card = meta.get(RELAY_JOB_META) if isinstance(meta, dict) else None
    if isinstance(card, dict):
        jid = card.get("job_id") or card.get("slurm_job_id") or card.get("id")
        if jid is not None and str(jid).strip():
            raw_jid = str(jid).strip()
            subject = raw_jid if raw_jid.lower().startswith("job ") else f"job {raw_jid}"
    if not subject:
        subject = str(
            getattr(source, "label", "") or getattr(source, "tool", "") or fallback_handle
        ).strip()
    if server and subject and not subject.lower().startswith(server.lower()):
        return f"{server}: {subject}"
    return subject or server or fallback_handle


def _task_wake_detail(trigger: MailItem, value: Any, source: Any) -> str:
    """Concise reason/event clause for a task-linked wake notice."""
    payload = value if isinstance(value, dict) else {}
    kind = trigger.kind
    if kind == "task_change":
        raw = str(payload.get("message") or "").strip()
        if raw.startswith("Task changed:"):
            raw = raw[len("Task changed:") :].strip()
        return raw.rstrip(".")
    if kind == "attention":
        if payload.get("type") == "clio.code.notify":
            for task in payload.get("tasks") or ():
                if not isinstance(task, dict):
                    continue
                for note in task.get("notifies") or ():
                    if isinstance(note, dict) and str(note.get("message") or "").strip():
                        return str(note["message"]).strip()
        status = str(payload.get("status") or getattr(source, "status", "") or "")
        details = str(
            payload.get("details")
            or (getattr(getattr(source, "progress", None), "message", "") if source else "")
            or ""
        ).strip()
        if status == "task_state_uncertain":
            if details:
                return details.rstrip(".")
            if getattr(source, "connection_freshness", "") == "lost":
                return "link lost"
            return "state uncertain"
        raw = str(payload.get("message") or details).strip()
        return raw.rstrip(".")
    if kind == "task_result":
        status = str(getattr(source, "status", "") or payload.get("status") or "finished").strip()
        return status.replace("_", " ")
    if kind == "task_progress":
        raw = str(
            payload.get("message")
            or (getattr(getattr(source, "progress", None), "message", "") if source else "")
            or ""
        ).strip()
        return raw.rstrip(".")
    if kind == "question_answer":
        return "answered"
    if kind == "control":
        raw = str(payload.get("message") or payload.get("action") or "").strip()
        if raw:
            return raw.rstrip(".")
        if trigger.id.startswith("resume:"):
            return "resumed"
        if trigger.id.startswith("restart:"):
            return "restarted"
        return "control update"
    return ""


def describe_wake_trigger(history: Any, trigger: MailItem, value: Any, text: str) -> str:
    """Concise plain-language summary of what woke a conversation for ``TaskSnapshot.wake_trigger``."""
    if trigger.kind in {"human", "composer", "goal", "loop", "schedule", "hook", "approval"}:
        first_line = next((ln for ln in text.splitlines() if ln.strip()), "")
        return _one_line(first_line) if first_line else _WAKE_FALLBACKS[trigger.kind]

    if trigger.kind in {
        "task_change",
        "task_result",
        "task_progress",
        "attention",
        "question_answer",
        "control",
    }:
        source = history.task_snapshot(trigger.handle) if trigger.handle else None
        subject = _task_wake_subject(source, trigger.handle or "") if source is not None else ""
        detail = _task_wake_detail(trigger, value, source)
        if subject and detail:
            sep = " " if len(detail) <= 32 and " -> " not in detail else " — "
            return _one_line(f"{subject}{sep}{detail}")
        if subject:
            return _one_line(subject)
        if detail:
            return _one_line(detail)
        return _WAKE_FALLBACKS.get(trigger.kind, "Task notice")

    raw = ""
    if isinstance(value, dict):
        raw = str(value.get("message") or value.get("text") or value.get("summary") or "").strip()
    elif isinstance(value, str):
        raw = value.strip()
    if raw:
        first_line = next((ln for ln in raw.splitlines() if ln.strip()), "")
        if first_line:
            return _one_line(first_line)
    return _WAKE_FALLBACKS.get(trigger.kind, "Queued update")


def admission_trigger(
    session_id: str,
    items: tuple[MailItem, ...],
    latest: Any,
    read: Callable[[Any], Any] | None = None,
) -> MailItem | None:
    """The staged input a new turn answers, or ``None`` when nothing may start one.

    After the person stopped the latest assignment, nothing but the person starts the
    agent again: an outcome of the stopped work, the notice of the Stop or of a task
    cancelled with it, and a Stop hook's redrive stay eligible and reach the agent with
    the person's next message or Resume, which is then the turn's trigger. Before this,
    a shell command's outcome arriving after Stop woke the agent with a synthesized
    "continue" prompt, and again at the next boot; the agent went on installing packages
    and starting a server the person had stopped. Later, the parent notices of tasks
    cancelled with a Stop (``control`` mail) woke it the same way. ``read`` reads an
    input's content (``TaskHistory.read_content``).
    """
    if not stopped_by_person(latest):
        if not items:
            return None
        # When a person's message is in the same staged batch as earlier harness mail
        # (for example after a restart hold releases), attribute the turn to the person.
        person_trigger = next(
            (
                item
                for item in items
                if item.kind in {"human", "question_answer"}
                or (item.kind == "composer" and not item.automatic_promotion)
            ),
            None,
        )
        return person_trigger if person_trigger is not None else items[0]
    trigger = next((item for item in items if _starts_after_stop(item, read)), None)
    if trigger is None and items:
        from clio_agent.runtime import trace  # noqa: PLC0415

        trace.event(
            "CONVERSATION",
            "admission_waits reason=stopped_by_person session=%s outcomes=%d",
            session_id,
            len(items),
        )
    return trigger
