"""Question lifecycle across the durable parent mailbox and the model input boundary."""

from clio_agent.arc.memory import ARCMemory
from clio_agent.arc.task_types import (
    ContextBoundary,
    MailItem,
    QuestionDefinition,
    QuestionReply,
    TaskOwner,
    TaskSnapshot,
    TaskSubscription,
)
from clio_agent.gact.native_work import now
from clio_agent.gact.questions import QuestionCommands
from clio_agent.gact.session_mail import SessionMail
from clio_agent.gact.task_access import TaskCaller
from clio_agent.gact.task_history import TaskHistory


def test_answer_between_render_and_commit_keeps_other_parent_input(arc: ARCMemory) -> None:
    history = TaskHistory(arc)
    caller = TaskCaller("parent", "human")
    mail = SessionMail(history, lambda _sid, _item: True)
    questions = QuestionCommands(history)
    for sid, parent in (("parent", None), ("child", "task_parent")):
        handle = "task_" + sid
        owner = TaskOwner(
            human_id="human", session_id=sid, assignment_id=handle, parent_handle=parent
        )
        history.record_snapshot(
            TaskSnapshot(
                handle=handle,
                kind="Subagent" if parent else "Session",
                owner=owner,
                label=sid,
                invocation_id=sid,
                tool="conversation",
                created_at=now(),
                updated_at=now(),
            ),
            observation_id=sid,
        )
    history.record_subscription(
        TaskSubscription(
            handle="task_child",
            recipient_session="parent",
            enabled=True,
            updated_at=now(),
            progress_every_s=1,
        )
    )
    first, second = [
        questions.create(
            TaskOwner(
                human_id="human",
                session_id="child",
                assignment_id="task_child",
                parent_handle="task_child",
            ),
            QuestionDefinition(prompt="Continue?"),
            invocation_id=invocation,
        )
        for invocation in ("one", "two")
    ]
    history.record_mail(
        MailItem(
            id="person",
            recipient_session="parent",
            sender_human="human",
            kind="human",
            content=history.write_content("parent", {"text": "Keep the notes."}),
            created_at=now(),
        )
    )
    staged = mail.stage(caller)
    rendered = tuple(
        history.write_content("parent", {"text": str(t)}) for _, t in staged.injections
    )
    assert len(rendered) == 3
    questions.answer(second.handle, QuestionReply(answer="yes", responder_human="human"))
    assert mail.interrupting_input(caller) == (staged.items[0].id, "person")
    record = mail.commit(
        caller,
        staged,
        assignment_id="task_parent",
        iteration_id="1",
        boundary=ContextBoundary(session_id="parent", scope="standard", logical_time=0),
        rendered_content=rendered,
    )
    assert record.rendered_content == (rendered[0], rendered[2])
    questions.cancel(first.handle)
    restored = TaskHistory(arc)
    restored.restore()
    assert restored.recipient_input("parent", record.id) == record
    assert restored.mail_withdrawn("parent", staged.items[1].id)
    assert not restored.pending_mail("parent")
