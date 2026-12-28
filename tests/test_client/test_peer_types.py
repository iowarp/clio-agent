"""What a script writes about a peer, and what the server and its plugins read of it."""

from __future__ import annotations

import pytest

from clio import (
    A2aExternalAgent,
    AcpExternalAgent,
    AgentDefinitionError,
    Approval,
    ChangeKind,
    CodeFile,
    CodeReport,
    CodeTask,
    PeerWorkspace,
)
from clio_coder.task_report import prepare_task


def test_a_peer_is_sent_under_its_own_name_and_role() -> None:
    class Notebook(AcpExternalAgent):
        id = "notebook"
        title = "Notebook"
        description = "Publishes a notebook. It asks before it prints."
        command = "notebook"
        workspace_mode = "worktree"  # a plugin may write the text

    class Brief(Notebook):
        timeout = 60

    for peer in (Notebook, Brief):
        record = peer.wire()
        assert (record["id"], record["name"]) == ("notebook", "Notebook")
        assert record["role"] == "publishes a notebook"
    assert Notebook.workspace_mode is PeerWorkspace.worktree
    assert Notebook.declaration()["workspace_mode"] == "worktree"
    with pytest.raises(AgentDefinitionError, match="PeerWorkspace.worktree"):

        class _Wrong(AcpExternalAgent):
            id = "wrong"
            workspace_mode = "tree"


def test_an_a2a_peer_cannot_promise_a_structured_task_or_report() -> None:
    with pytest.raises(AgentDefinitionError, match="task_type"):

        class _Tasked(A2aExternalAgent):
            id = "tasked"
            task_type = CodeTask

    with pytest.raises(AgentDefinitionError, match="report_type"):

        class _Reporting(A2aExternalAgent):
            id = "reporting"
            report_type = CodeReport


def test_a_task_may_only_narrow_what_its_run_allows() -> None:
    class Coder(AcpExternalAgent):
        id = "coder"
        command = "coder"
        task_type = CodeTask

    task = CodeTask(task="Fix it", approval_mode=Approval.auto_edits)
    for session in ("bypass", "auto-edits"):
        _text, payload = Coder.task_input(task, approval=session)
        assert payload is not None
        assert prepare_task({}, payload)["approval_mode"] == "auto-edits"
    with pytest.raises(ValueError, match="approval=Approval.auto_edits to the run"):
        Coder.task_input(task, approval="ask")
    for refused in ("bypass", Approval.ai_review):
        with pytest.raises(ValueError, match="approval= to the run"):
            CodeTask(task="Fix it", approval_mode=refused)  # type: ignore[arg-type]


@pytest.mark.parametrize(
    ("letters", "kind"),
    [
        ("??", ChangeKind.created),
        ("AM", ChangeKind.created),
        ("M", ChangeKind.modified),
        ("AD", ChangeKind.deleted),
        ("R", ChangeKind.renamed),
        ("UU", "UU"),
    ],
)
def test_gits_letters_are_read_as_a_kind_of_change(letters: str, kind: str) -> None:
    file = CodeFile.model_validate(
        {"path": "a.py", "status": letters, "additions": 1, "deletions": 0}
    )
    assert isinstance(file.status, ChangeKind) and file.status == kind
    assert CodeFile.model_validate_json(file.model_dump_json()) == file
