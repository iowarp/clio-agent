"""The loop's context read: the scope's view folded into messages, the closed steps kept.

Every ReAct step reads its context back from the ARC live plane
(:func:`~clio_agent.gact.agents.clio_react_record.fold_steps` over the scope's
context view). Within one view generation the plane only grows at the end, so the
messages of every step that a later ``thought`` / ``user`` / ``summary`` closed can not
change: :class:`ContextReader` keeps them and re-folds only the open tail step. A new
generation (a recorded op: compaction, delete, rollback) folds from the start again.

Folding is split only at those boundary segments, where :func:`fold_steps` closes the
open step and starts afresh, so ``fold(segs[:b]) + fold(segs[b:]) == fold(segs)``.

A skill's text reaches the model as the result of its ``load_skill`` call, and the
skill can change after that (a plugin update, an edit, CLIO upgraded under a running
conversation). The model never sees the old text: each whole-skill read in context
shows what that read returns now, resolved once per forward, so a read stays one
read and the cached prefix changes only when a skill does.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from typing import Any

from dspy.lm15 import Message

__all__ = ["ContextReader"]

# Segment kinds that close the open step and start a new message group in fold_steps.
_BOUNDARY_KINDS = frozenset({"thought", "user", "summary"})


class ContextReader:
    """Reads one (session, scope)'s context as messages, caching the closed steps."""

    def __init__(self, arc: Any, session: str, scope: str, *, expert_id: str = "") -> None:
        """Bind the reader to a context plane and scope.

        Args:
            arc: The plane (``ARCMemory`` or the History-mode ``HistoryPlane``); it must
                answer ``context_view(session, scope)``.
            session: The session id.
            scope: The run-keyed agent scope.
            expert_id: The agent whose skill surface current skill text comes from.
        """
        self.arc = arc
        self.expert_id = expert_id
        #: Show what was sent as it was sent (:mod:`clio_agent.gact.agents.append_only`).
        self.append_only = False
        self._skill_texts: dict[str, str] = {}
        self.session = session
        self.scope = scope
        self._generation: int | None = None
        self._closed_upto = 0  # segments [0, n) are folded into ``_closed``
        self._closed: list[Message] = []
        self.snapshot: Any = None
        self._acknowledged: frozenset[str] = frozenset()
        self._observed: frozenset[str] = frozenset()
        self._input_messages: dict[str, list[Any]] = {}

    def read(self) -> list[Message]:
        """The scope's context now, as typed messages.

        Raises:
            ContextReadError: The plane could not be read.
            ContextFoldError: A segment cannot be folded exactly.
        """
        from clio_agent.gact.agents.clio_react_record import (  # noqa: PLC0415
            ContextReadError,
            fold_steps,
        )

        try:
            snapshot = self.arc.context_view(self.session, self.scope)
        except Exception as exc:  # noqa: BLE001 - re-raised typed, never swallowed
            raise ContextReadError(self.scope, exc) from exc
        if snapshot.generation != self._generation:
            live_inputs = {
                str(segment.id)
                for segment in snapshot.segments
                if segment.kind in {"recipient_input", "user"}
                and segment.content.get("rendered_content")
            }
            self._input_messages = {
                key: value for key, value in self._input_messages.items() if key in live_inputs
            }
        from clio_agent.gact import context

        history = getattr(getattr(context.active_app(), "state", None), "task_history", None)
        acknowledged = (
            history.acknowledged_notifications(self.session) if history is not None else frozenset()
        )
        observed = (
            history.committed_observations(self.session, self.scope)
            if history is not None
            else frozenset()
        )
        segments = model_context_segments(
            snapshot.segments,
            history,
            self.session,
            self.scope,
            cache=self._input_messages,
            skill_text=None if self.append_only else self.current_skill,
        )
        if self.append_only:
            from clio_agent.gact.agents.append_only import (  # noqa: PLC0415
                without_folded_thoughts,
            )

            segments = without_folded_thoughts(segments)
        self.snapshot = snapshot
        if (
            snapshot.generation != self._generation
            or len(segments) < self._closed_upto
            or acknowledged != self._acknowledged
            or observed != self._observed
        ):
            self._generation = snapshot.generation
            self._acknowledged = acknowledged
            self._observed = observed
            self._closed_upto = 0
            self._closed = []
        boundary = _last_boundary(segments, self._closed_upto)
        if boundary > self._closed_upto:
            _extend_coalesced(self._closed, fold_steps(segments[self._closed_upto : boundary]))
            self._closed_upto = boundary
        combined = list(self._closed)
        _extend_coalesced(combined, fold_steps(segments[self._closed_upto :]))
        return combined

    def current_skill(self, skill_id: str) -> str:
        """What a whole-skill read of ``skill_id`` returns now, once per forward."""
        if skill_id not in self._skill_texts:
            from clio_agent.gact.agents.skill_runtime import current_skill_text  # noqa: PLC0415

            self._skill_texts[skill_id] = current_skill_text(self.expert_id, skill_id)
        return self._skill_texts[skill_id]


def skill_reads(segments: Sequence[Any]) -> dict[str, str]:
    """The text of each skill the agent has read whole, as its newest read returned it."""
    calls: dict[str, str] = {}
    found: dict[str, str] = {}
    for segment in segments:
        content = segment.content
        if segment.kind == "tool_call":
            calls[str(content.get("id") or "")] = _whole_skill(content)
        elif segment.kind == "observation" and not content.get("is_error"):
            skill_id = calls.get(str(content.get("call_id") or ""), "")
            text = str(content.get("text") or "")
            if skill_id and text.startswith(f"# Skill: {skill_id}\n"):
                found[skill_id] = text
    return found


def _whole_skill(call: Mapping[str, Any]) -> str:
    """The skill a call reads whole, or ``""`` for any other call."""
    args = call.get("args") or {}
    if call.get("name") != "load_skill" or args.get("file") or args.get("files"):
        return ""
    return str(args.get("skill_id") or "").strip()


def model_context_segments(
    segments: Sequence[Any],
    history: Any,
    session: str,
    scope: str,
    *,
    cache: dict[str, list[Any]] | None = None,
    skill_text: Callable[[str], str] | None = None,
) -> list[Any]:
    """Resolve confirmed input references identically for model reads and compaction.

    Saved task hints follow the reading session's workspace without rewriting the record.
    With ``skill_text`` (the skill id to what a whole-skill read returns now, "" if
    unknown), each whole-skill ``load_skill`` result shows that text."""
    from types import SimpleNamespace

    from clio_agent.arc.task_types import CoreReference
    from clio_agent.gact import context
    from clio_agent.gact.agents.clio_react_record import ContextReadError
    from clio_agent.gact.task_result_spill import current_task_links

    app = context.active_app()
    acknowledged = (
        history.acknowledged_notifications(session) if history is not None else frozenset()
    )
    proofs = history.committed_observations(session, scope) if history is not None else frozenset()
    result = []
    loads: dict[str, str] = {}  # call id -> skill id, for whole-skill load_skill calls
    for segment in segments:
        if skill_text is not None and segment.kind == "tool_call":
            loads[str(segment.content.get("id") or "")] = _whole_skill(segment.content)
        if segment.kind in {"recipient_input", "user"} and segment.content.get("rendered_content"):
            if history is None:
                raise ContextReadError(
                    scope, ValueError("Confirmed input needs its Core content resolver")
                )
            identity = str(segment.id)
            messages = cache.get(identity) if cache is not None else None
            if messages is None:
                messages = [
                    SimpleNamespace(
                        id=f"{identity}:{index}",
                        kind="user",
                        content=history.read_content(CoreReference.model_validate(reference)),
                        logical_time=segment.logical_time,
                    )
                    for index, reference in enumerate(segment.content["rendered_content"])
                ]
                if cache is not None:
                    cache[identity] = messages
            result.extend(messages)
        elif (
            segment.kind == "observation"
            and (
                segment.content.get("notification_ids")
                or segment.content.get("task_read_handles")
                or segment.content.get("task_observe_handles")
            )
            and str(segment.id) not in proofs
        ):
            result.append(
                SimpleNamespace(
                    id=segment.id,
                    kind="observation",
                    content={
                        "call_id": segment.content["call_id"],
                        "is_error": True,
                        "text": "Result recording is retained, but recipient input commitment or authorization is pending.",
                    },
                )
            )
        elif (
            segment.kind == "observation"
            and app is not None
            and not segment.content.get("is_error")
            and isinstance(value := segment.content.get("text"), dict)
            and (
                segment.content.get("task_read_handles")
                or value.get("result_kind") == "shared_evidence"
            )
            and (projected := current_task_links(app, session, value)) is not value
        ):
            result.append(
                SimpleNamespace(
                    id=segment.id,
                    kind="observation",
                    content={**segment.content, "text": projected},
                )
            )
        elif (
            segment.kind == "user"
            and segment.content.get("notification_ids")
            and not set(segment.content["notification_ids"]) <= acknowledged
        ):
            continue  # historical staging is readable data, never an acknowledgement
        elif (
            skill_text is not None
            and segment.kind == "observation"
            and not segment.content.get("is_error")
            and (skill_id := loads.get(str(segment.content.get("call_id") or "")))
            and str(segment.content.get("text") or "").startswith(f"# Skill: {skill_id}\n")
            and (current := skill_text(skill_id))
            and current != segment.content.get("text")
        ):
            result.append(
                SimpleNamespace(
                    id=segment.id, kind="observation", content={**segment.content, "text": current}
                )
            )
        else:
            result.append(segment)
    return result


def _last_boundary(segments: Sequence[Any], start: int) -> int:
    """Index of the last boundary segment at or after ``start`` (``start`` if none)."""
    for index in range(len(segments) - 1, start, -1):
        if getattr(segments[index], "kind", "") in _BOUNDARY_KINDS:
            return index
    return start


def _extend_coalesced(target: list[Message], incoming: Sequence[Message]) -> None:
    """Append ``incoming`` to ``target``, merging adjacent ``developer`` messages into one."""
    from clio_agent.gact.agents.clio_react_codec import add_coalesced  # noqa: PLC0415

    for msg in incoming:
        add_coalesced(target, msg)
