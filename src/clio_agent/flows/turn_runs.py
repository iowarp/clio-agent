"""Read-only joins from a flow's child turns to confirmed prompt and output runs."""

from __future__ import annotations

from collections import Counter
from typing import TYPE_CHECKING, Any

from clio_agent.gact.conversation_follow_up import follow_up_mail_id

if TYPE_CHECKING:
    from clio_agent.arc.task_types import (
        AssignmentDetails,
        AssignmentTurn,
        TaskSnapshot,
        WorkflowCheckpoint,
    )
    from clio_agent.gact.session_export_active import TaskRollbackFilter
    from clio_agent.gact.task_access import TaskAccess


class TurnRuns:
    """Resolve only original invocations of this run and its carried checkpoints."""

    def __init__(
        self,
        access: TaskAccess,
        rollback: TaskRollbackFilter,
        checkpoint: WorkflowCheckpoint,
        content: dict[str, Any],
    ) -> None:
        self.access = access
        self.rollback = rollback
        self.history = access.history
        self.caller = checkpoint.session_id
        self.execution = checkpoint.execution_id
        self.sources: set[str] = set()
        if self.history.requires_recovery or self.execution != content.get("run_id"):
            return
        discarded = rollback.discarded_input_ids(self.caller)
        if not self._visible(checkpoint, discarded):
            return
        self.sources.add(self.execution)
        for source in content.get("resumed_from") or ():
            if not isinstance(source, dict):
                continue
            previous = self.history.workflow_execution(
                str(source.get("root_handle") or ""), str(source.get("run_id") or "")
            )
            if previous and self._visible(previous, discarded):
                self.sources.add(previous.execution_id)

    def _visible(self, source: WorkflowCheckpoint, discarded: frozenset[str]) -> bool:
        root = self.history.task_snapshot(source.root_handle)
        if (
            root is None
            or root.recording != "confirmed"
            or source.session_id != self.caller
            or root.owner.session_id != self.caller
            or "read" not in self.access.rights(root)
            or self.rollback.is_discarded(root)
        ):
            return False
        # An agent's own flow is keyed by its triggering notification. A started
        # flow is keyed by its root assignment instead.
        if discarded:
            trigger = source.invocation_id.split(":", 2)[-1]
            receipt = self.history.committed_notification_input(self.caller, trigger)
            if trigger in discarded or (receipt and receipt.turn_id in discarded):
                return False
        return True

    def for_child(
        self, child: TaskSnapshot, details: AssignmentDetails
    ) -> dict[tuple[int, str], tuple[str, str | None]]:
        """Index exact assignment turns, omitting shared runs and conflicting evidence."""
        if (
            not self.sources
            or child.kind != "Subagent"
            or child.recording != "confirmed"
            or child.owner.assignment_id != child.handle
            or self.rollback.is_discarded(child)
        ):
            return {}
        invocations = {1: child.invocation_id}
        settled: dict[int, AssignmentTurn | None] = {}
        output_counts: Counter[str] = Counter()
        for row in details.turns:
            if invocations.setdefault(row.turn, row.invocation_id) != row.invocation_id:
                invocations[row.turn] = ""
            settled[row.turn] = None if row.turn in settled else row
            if row.output_run_id:
                output_counts[row.output_run_id] += 1
        active = details.active_turn_invocation
        if active and invocations.setdefault(child.turn, active) != active:
            invocations[child.turn] = ""

        discarded = self.rollback.discarded_input_ids(child.owner.session_id)
        excluded = self.rollback.discarded_follow_ups(child, self.caller)
        matches: dict[tuple[int, str], str] = {}
        for turn, original in invocations.items():
            source, _, suffix = original.partition(":")
            if source not in self.sources or not suffix or turn > child.turn:
                continue
            if turn in excluded or (turn > 1) != suffix.startswith("follow_up:"):
                continue
            # Only the journal prefix changes across restart. Mail is addressed
            # by the original invocation and the flow caller, even for grandchildren.
            identity = (
                "assignment:" + child.handle
                if turn == 1
                else follow_up_mail_id(self.caller, original)
            )
            run = self._confirmed(child, identity)
            if run and run not in discarded and identity not in discarded:
                matches[turn, self.execution + ":" + suffix] = run
        counts = Counter(matches.values())
        links: dict[tuple[int, str], tuple[str, str | None]] = {}
        for key, run in matches.items():
            if counts[run] != 1:
                continue
            output = _settled_output(child, settled.get(key[0]))
            if output and (
                output in discarded
                or output_counts[output] != 1
                or (output != run and output in counts)
            ):
                output = None
            links[key] = run, output
        return links

    def _confirmed(self, child: TaskSnapshot, identity: str) -> str | None:
        sid = child.owner.session_id
        mail = self.history.mail_item(sid, identity)
        if (
            mail is None
            or mail.id != identity
            or mail.kind != "delegation"
            or mail.delivery != "eligible"
            or mail.recipient_session != sid
            or mail.sender_session != self.caller
            or mail.handle != child.handle
            or self.history.mail_withdrawn(sid, identity)
        ):
            return None
        receipt = self.history.committed_notification_input(sid, identity)
        if (
            receipt is None
            or receipt.session_id != sid
            or receipt.assignment_id != child.handle
            or not receipt.turn_id.strip()
            or identity not in receipt.notification_ids
        ):
            return None
        # A single model input can consume multiple queued delegations, including
        # one not present in this checkpoint. It cannot identify either answer.
        for other in receipt.notification_ids:
            if other != identity:
                item = self.history.mail_item(sid, other)
                if item is None or item.kind == "delegation":
                    return None
        return receipt.turn_id


def _settled_output(child: TaskSnapshot, row: AssignmentTurn | None) -> str | None:
    """The archive owns earlier turns; the current one must agree with its live snapshot."""
    if (
        row is None
        or row.status != "completed"
        or not row.terminal_at
        or row.result is None
        or row.result.session_id != child.owner.session_id
        or not row.output_run_id
        or not row.output_run_id.strip()
    ):
        return None
    if row.turn == child.turn and (
        child.status != "completed"
        or child.settlement != "confirmed"
        or child.terminal_at != row.terminal_at
        or child.result != row.result
    ):
        return None
    return row.output_run_id
