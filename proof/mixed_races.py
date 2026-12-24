"""Installed Windows fault injection: real conversation, recording, recovery and mail code."""

import asyncio
import hashlib
import json
import sys
from pathlib import Path
from threading import Event, RLock
from types import SimpleNamespace as NS

from clio_agent.arc.task_types import CoreReference, MailItem, TaskOwner, TaskSnapshot
from clio_agent.gact import child_yield_notice, conversation_stop_hold
from clio_agent.gact.conversation_assignments import ConversationOutcome, ConversationSegment
from clio_agent.gact.conversations import Conversations
from clio_agent.gact.core_recovery import CoreRecovery
from clio_agent.gact.native_work import now

assert Path(child_yield_notice.__file__).is_relative_to(sys.prefix)
print("Installed yield owner:", child_yield_notice.__file__)


def assignment(sid, kind, owner):
    return TaskSnapshot(
        handle=sid,
        kind=kind,
        label=sid,
        tool="spawn_agent_task",
        invocation_id=sid,
        created_at=now(),
        updated_at=now(),
        activity="busy",
        owner=TaskOwner(human_id="person", session_id=sid, assignment_id=sid, parent_handle=owner),
    )


async def case(mode):
    tasks = {
        "child": assignment("child", "Subagent", "parent"),
        "parent": assignment("parent", "Session", None),
    }
    sessions = {"child": NS(metadata={}), "parent": NS(metadata={})}
    store, mail, callbacks, calls, attempts, reports = {}, {}, [], [], [], asyncio.Queue()
    lock = RLock()

    async def io(fn, *args):
        return fn(*args)

    async def settle(sid):
        assert sid == "child"

    async def execute(segment):
        calls.append(segment.turn_id)
        return ConversationOutcome({"answer": "synthetic"}, disposition="yield")

    def snapshot(task, **kw):
        if task.activity == "yielded":
            attempts.append(task)
            if mode in ("retry", "superseded_retry") and len(attempts) == 1:
                history.requires_recovery = True
                raise OSError("synthetic finish write failure")
        tasks[task.handle] = task

    def write(sid, value):
        key = hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()
        store[key] = value
        if value.get("source") == "yield":
            if mode == "stop_at_publish":
                sessions["child"].metadata[conversation_stop_hold.STOPPED_KEY] = now()
            if mode == "cancel_at_publish":
                owner._control_holds.add("child")
            if mode == "advance_at_publish":
                advance()
        return CoreReference(session_id=sid, scope="proof", content_id=key, sha256=key)

    def deliver(item):
        assert item.id not in mail
        mail[item.id] = item
        if mode == "lost_ack":
            history.requires_recovery = True
            raise OSError("synthetic lost mail acknowledgement")

    def advance():
        tasks["child"] = tasks["child"].model_copy(update={"turn": 2, "activity": "yielded"})

    history = NS(
        io=NS(run=io),
        serialized=lambda: lock,
        task_snapshot=tasks.get,
        latest_assignment=tasks.get,
        record_snapshot=snapshot,
        tree_handles=lambda *a, **k: (),
        task_handles=lambda **k: (),
        pending_mail=lambda sid: (),
        write_content=write,
        read_content=lambda ref: store[ref.content_id],
        subscriptions=lambda handle: (),
        record_mail=deliver,
        mail_item=lambda sid, identity: mail.get(identity),
        requires_recovery=False,
        arc=NS(_store=NS(exists=lambda *a: True)),
        restore=lambda: setattr(history, "requires_recovery", False),
    )
    recovery = CoreRecovery(history)
    runner = NS(
        signal=lambda sid: None,
        cancellation=lambda sid: Event(),
        busy=lambda sid: False,
        settle_admission=settle,
        run_when_released=lambda sid, callback: callbacks.append(callback),
    )
    app = NS(
        state=NS(
            turn_runner=runner,
            task_history=history,
            sessions=NS(get=sessions.get, startup_retirement_error=lambda sid: None),
        )
    )
    owner = Conversations(app, history, recovery, execute, None, None, None)
    app.state.conversations = owner
    owner._restoring = False
    retain = owner.retain_control

    def capture(identity, report):
        retain(identity, report)
        reports.put_nowait(report)

    owner.retain_control = capture
    trigger = MailItem(
        id="original",
        recipient_session="child",
        kind="delegation",
        handle="child",
        content=write("child", {}),
        created_at=now(),
    )
    segment = ConversationSegment("child", tasks["child"], "first", trigger, "start")
    await owner._run(segment)
    if mode in ("retry", "superseded_retry"):
        assert not callbacks and recovery.pending and owner._model_recording
        if mode == "superseded_retry":
            advance()
        await recovery.drain()
        assert not owner._model_recording and not recovery.pending
    assert calls == ["first"]
    if mode == "superseded_retry":
        assert tasks["child"].turn == 2 and not mail and not callbacks and len(attempts) == 1
        return
    assert len(callbacks) == 1 and len(attempts) == (2 if mode == "retry" else 1)
    if mode == "newer_yield":
        advance()
    if mode == "newer_segment":
        details = store[tasks["child"].details.content_id]
        ref = write("child", dict(details, yield_turn_id="second"))
        tasks["child"] = tasks["child"].model_copy(update={"details": ref})
    if mode == "benign_update":
        tasks["child"] = tasks["child"].model_copy(update={"updated_at": "2099-01-01"})
    if mode == "stopped":
        tasks["child"] = tasks["child"].model_copy(update={"activity": "stopped"})
    if mode == "cancelled":
        tasks["child"] = tasks["child"].model_copy(update={"cancellation_requested_at": now()})
    callbacks.pop()()
    await (await reports.get())
    if mode == "lost_ack":
        assert recovery.pending
        await recovery.drain()
        assert not recovery.pending and len(attempts) == 1
    if mode in ("retry", "lost_ack", "queue", "benign_update"):
        (notice,) = mail.values()
        assert notice.recipient_session == "parent" and notice.episode.endswith(":first")
        assert owner.eligible("parent", notice)
        first = tasks["child"]
        tasks["child"] = first.model_copy(update={"updated_at": "2099-01-02"})
        assert owner.eligible("parent", notice)
        tasks["child"] = first
        sessions["parent"].metadata[conversation_stop_hold.STOPPED_KEY] = now()
        assert not owner.eligible("parent", notice)
        sessions["parent"].metadata.clear()
        sessions["child"].metadata[conversation_stop_hold.STOPPED_KEY] = now()
        assert not owner.eligible("parent", notice)
        sessions["child"].metadata.clear()
        details = store[first.details.content_id]
        ref = write("child", dict(details, yield_turn_id="second"))
        tasks["child"] = first.model_copy(update={"details": ref})
        assert not owner.eligible("parent", notice)
        tasks["child"] = first
        advance()
        assert not owner.eligible("parent", notice)
        assert owner.eligible("parent", notice.model_copy(update={"episode": "waiting:question"}))
    else:
        assert not mail, mail
    assert calls == ["first"]


async def main():
    for mode in (
        "queue",
        "newer_yield",
        "newer_segment",
        "benign_update",
        "stopped",
        "cancelled",
        "stop_at_publish",
        "cancel_at_publish",
        "advance_at_publish",
        "retry",
        "superseded_retry",
        "lost_ack",
    ):
        await asyncio.wait_for(case(mode), 10)
        print("PASS", mode)


asyncio.run(main())
