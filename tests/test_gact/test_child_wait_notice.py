"""A child that starts waiting on the person is reported to the agent that started it."""

from __future__ import annotations

from typing import Any

import pytest

from clio_agent.arc.task_types import QuestionDefinition, TaskOwner, TaskProgress, TaskSnapshot
from clio_agent.gact import child_wait_notice
from clio_agent.gact.child_wait_notice import WAITING_EPISODE, is_waiting_notice, question_posted


def _task(handle: str, kind: str, session: str, parent: str | None = None, **more: Any) -> Any:
    fields: dict[str, Any] = {
        "handle": handle,
        "kind": kind,
        "status": "running",
        "terminal_at": None,
        "progress": TaskProgress(),
        "updated_at": "2026-01-01T00:00:00+00:00",
        "owner": TaskOwner(
            human_id="h", session_id=session, assignment_id="a", parent_handle=parent
        ),
        "invocation_id": "inv",
    }
    return TaskSnapshot.model_construct(**{**fields, **more})


class _History:
    def __init__(self, assignment: Any) -> None:
        self.assignment = assignment
        self.snapshots: list[Any] = []
        self.written: list[tuple[str, dict[str, Any]]] = []

    def latest_assignment(self, session_id: str) -> Any:
        return self.assignment if self.assignment and session_id == "sess_child" else None

    def record_snapshot(self, task: Any, *, observation_id: str) -> None:
        assert observation_id
        self.snapshots.append(task)

    def write_content(self, session_id: str, content: dict[str, Any]) -> str:
        self.written.append((session_id, content))
        return "ref:1"


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    seen: list[dict[str, Any]] = []

    def record(
        history: Any, task: Any, *, episode: str = "", attention_content: Any = None
    ) -> None:
        seen.append({"task": task, "episode": episode, "content": attention_content})

    monkeypatch.setattr(child_wait_notice, "publish_task_notice", record)
    return seen


QUESTION = _task("task_q", "Question", "sess_child", parent="task_search")
CONSENT = QuestionDefinition(prompt="Allow web searches\n through Keenable?", source="search")


def test_a_subagents_pending_question_is_published_to_its_owner(
    published: list[dict[str, Any]],
) -> None:
    child = _task("task_child", "Subagent", "sess_child", parent="task_flow")
    history = _History(child)

    assert question_posted(history, QUESTION, CONSENT) is True  # type: ignore[arg-type]

    (notice,) = published
    assert notice["episode"] == WAITING_EPISODE + "task_q"
    assert notice["task"].handle == "task_child"
    message = notice["task"].progress.message
    assert message.startswith("Waiting for the person: a tool it called asked “Allow web searches")
    assert "\n" not in message
    assert history.snapshots == [notice["task"]]
    (session, content) = history.written[0]
    assert session == "sess_child"
    assert content["waiting_on"] == "person" and content["question"] == "task_q"
    assert content["source"] == "search" and content["message"] == message


def test_a_root_conversations_question_tells_nobody(published: list[dict[str, Any]]) -> None:
    history = _History(_task("task_turn", "Session", "sess_child"))
    assert question_posted(history, QUESTION, CONSENT) is False  # type: ignore[arg-type]
    assert published == [] and history.snapshots == [] and history.written == []


def test_a_finished_or_unknown_child_tells_nobody(published: list[dict[str, Any]]) -> None:
    done = _task(
        "task_child",
        "Subagent",
        "sess_child",
        parent="task_flow",
        terminal_at="2026-01-01T00:01:00+00:00",
    )
    assert question_posted(_History(done), QUESTION, CONSENT) is False  # type: ignore[arg-type]
    assert question_posted(_History(None), QUESTION, CONSENT) is False  # type: ignore[arg-type]
    assert published == []


def test_the_agents_own_question_and_a_long_prompt_are_worded_and_bounded() -> None:
    own = QuestionDefinition(prompt="Which scan? " + "x" * 400)
    message = child_wait_notice.waiting_message(own)
    assert message.startswith("Waiting for the person: it asked “Which scan? x")
    assert "…”" in message and len(message) < 520


def test_only_a_childs_wait_on_the_person_ends_a_wait() -> None:
    assert is_waiting_notice("attention", WAITING_EPISODE + "task_q")
    assert not is_waiting_notice("attention", "startup-interrupted:sess")
    assert not is_waiting_notice("attention", None)
    assert not is_waiting_notice("task_result", WAITING_EPISODE + "task_q")
