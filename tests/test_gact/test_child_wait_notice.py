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
        "label": handle,
    }
    return TaskSnapshot.model_construct(**{**fields, **more})


class _History:
    """Assignments by session and tasks by handle, as the notice reads them."""

    def __init__(self, *assignments: Any, tasks: tuple[Any, ...] = ()) -> None:
        self.assignments = {a.owner.session_id: a for a in assignments if a is not None}
        self.tasks = {t.handle: t for t in (*assignments, *tasks) if t is not None}
        self.snapshots: list[Any] = []
        self.written: list[tuple[str, dict[str, Any]]] = []

    def latest_assignment(self, session_id: str) -> Any:
        return self.assignments.get(session_id)

    def task_snapshot(self, handle: str) -> Any:
        return self.tasks.get(handle)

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

    assert question_posted(history, QUESTION, CONSENT) == 1  # type: ignore[arg-type]

    (notice,) = published
    assert notice["episode"] == WAITING_EPISODE + "task_q"
    assert notice["task"].handle == "task_child"
    message = notice["task"].progress.message
    assert message.startswith("Waiting for the person: a tool it called asked “Allow web searches")
    assert "Every other call that needs the same answer" in message
    assert "\n" not in message
    assert history.snapshots == [notice["task"]]
    (session, content) = history.written[0]
    assert session == "sess_child"
    assert content["waiting_on"] == "person" and content["question"] == "task_q"
    assert content["source"] == "search" and content["message"] == message


def test_the_notice_travels_up_to_the_root_agent(published: list[dict[str, Any]]) -> None:
    """leaf asks -> the researcher that started it and the root that started the researcher."""
    root_turn = _task("task_root_turn", "Session", "sess_root")
    mid = _task("task_mid", "Subagent", "sess_mid", parent="task_root_turn")
    mid_call = _task("task_mid_spawn", "Code", "sess_mid", parent="task_mid")
    leaf = _task("task_child", "Subagent", "sess_child", parent="task_mid_spawn")
    history = _History(leaf, mid, tasks=(root_turn, mid_call))
    history.assignments["sess_root"] = root_turn

    assert question_posted(history, QUESTION, CONSENT) == 2  # type: ignore[arg-type]

    assert [n["task"].handle for n in published] == ["task_child", "task_mid"]
    assert {n["episode"] for n in published} == {WAITING_EPISODE + "task_q"}
    above = published[1]["task"].progress.message
    assert above.startswith("A subagent under it (task_child) is waiting for the person")
    assert [session for session, _ in history.written] == ["sess_child", "sess_mid"]


def test_a_root_conversations_question_tells_nobody(published: list[dict[str, Any]]) -> None:
    history = _History(_task("task_turn", "Session", "sess_child"))
    assert question_posted(history, QUESTION, CONSENT) == 0  # type: ignore[arg-type]
    assert published == [] and history.snapshots == [] and history.written == []


def test_a_finished_or_unknown_child_tells_nobody(published: list[dict[str, Any]]) -> None:
    done = _task(
        "task_child",
        "Subagent",
        "sess_child",
        parent="task_flow",
        terminal_at="2026-01-01T00:01:00+00:00",
    )
    assert question_posted(_History(done), QUESTION, CONSENT) == 0  # type: ignore[arg-type]
    assert question_posted(_History(), QUESTION, CONSENT) == 0  # type: ignore[arg-type]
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


def _approval(key: str) -> QuestionDefinition:
    return QuestionDefinition(
        prompt="Run porosity_scan on ares?",
        source="mcp_elicitation",
        metadata={"elicitation": {"input_key": key}},
    )


def test_a_task_that_stops_to_ask_after_its_call_returned_tells_the_agent_holding_it(
    published: list[dict[str, Any]],
) -> None:
    """SABOTAGE: drop the ``asking_task`` branch and the agent hears nothing of the hold."""
    run = _task("task_run", "MCP", "sess_root")
    question = _task("task_q2", "Question", "sess_root", parent="task_run")
    history = _History(tasks=(run,))

    assert question_posted(history, question, _approval("request-7")) == 1  # type: ignore[arg-type]

    (notice,) = published
    assert notice["task"].handle == "task_run"
    assert is_waiting_notice("attention", notice["episode"])
    message = notice["task"].progress.message
    assert "waiting for the person" in message and "Run porosity_scan on ares?" in message
    assert history.written[0][0] == "sess_root"


def test_a_question_from_a_call_the_agent_is_still_inside_tells_nobody(
    published: list[dict[str, Any]],
) -> None:
    run = _task("task_run", "MCP", "sess_root")
    question = _task("task_q2", "Question", "sess_root", parent="task_run")

    told = question_posted(_History(tasks=(run,)), question, _approval("inline:3"))  # type: ignore[arg-type]

    assert told == 0 and published == []


def test_a_finished_task_is_not_reported_as_waiting(published: list[dict[str, Any]]) -> None:
    run = _task("task_run", "MCP", "sess_root", terminal_at="2026-01-01T00:00:01+00:00")
    question = _task("task_q2", "Question", "sess_root", parent="task_run")

    assert question_posted(_History(tasks=(run,)), question, _approval("request-7")) == 0  # type: ignore[arg-type]
    assert published == []


def test_a_subagents_silent_tool_call_is_told_to_every_agent_above_it(
    published: list[dict[str, Any]],
) -> None:
    """SABOTAGE: drop ``call_stalled`` and a parent waits behind a call it cannot see."""
    middle = _task("task_mid", "Subagent", "sess_mid", parent="task_root_turn", label="lane-a")
    leaf = _task("task_leaf", "Subagent", "sess_leaf", parent="task_mid_turn")
    turn = _task("task_mid_turn", "Session", "sess_mid")
    history = _History(middle, leaf, tasks=(turn,))

    told = child_wait_notice.call_stalled(history, "sess_leaf", "relay", "exec_read", 95.0, "c1")  # type: ignore[arg-type]

    assert told == 2
    first, second = published
    assert first["task"].handle == "task_leaf" and second["task"].handle == "task_mid"
    assert is_waiting_notice("attention", first["episode"])
    assert first["episode"] == second["episode"] and "stall:relay:exec_read:c1" in first["episode"]
    assert "relay exec_read has been silent for 1m 35s" in first["task"].progress.message
    assert second["task"].progress.message.startswith("A subagent under it (")


def test_a_root_conversations_silent_call_tells_nobody(published: list[dict[str, Any]]) -> None:
    assert child_wait_notice.call_stalled(_History(), "sess_root", "relay", "run", 40.0, "c") == 0  # type: ignore[arg-type]
    assert published == []
