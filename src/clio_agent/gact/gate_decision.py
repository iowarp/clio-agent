"""What the permission gate decided about one call, and the call it decided on.

Every caller of the gate gets a :class:`GateDecision`. It *is* the word ``"allow"`` or
``"deny"``, so ``decision != "allow"`` reads as it always did, and it carries what else the
caller must obey: the arguments a hook or an approver left the call with, or the result one
of them gave in the tool's place. A caller that runs the call runs :attr:`GateDecision.arguments`,
never the ones it asked about. A caller that only wants a verdict asks the gate with
``changeable=False``, and a change or an answer is then a refusal with the reason
:data:`HOOK_CHANGE_UNSUPPORTED`.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, Self

__all__ = ["HOOK_CHANGE_UNSUPPORTED", "GateDecision"]

#: Typed reason: a hook (or the person who approved its deferred call) changed or answered
#: a call whose caller cannot run anything but the call it asked about.
HOOK_CHANGE_UNSUPPORTED = "hook_change_unsupported"

_ALLOW = "allow"
_DENY = "deny"


class GateDecision(str):
    """The gate's verdict on one call; equal to ``"allow"`` or ``"deny"``."""

    __slots__ = (
        "answered",
        "answers",
        "arguments",
        "boundary",
        "changed",
        "decided_by",
        "hook_records",
        "message",
        "note",
        "outcome",
        "reason",
        "result",
        "server_confirm",
    )

    #: The arguments the call runs with; ``None`` when the gate was not asked about any.
    arguments: dict[str, Any] | None
    #: Whether a hook or an approver changed them.
    changed: bool
    #: Whether a hook or an approver answered in the tool's place: the tool must not run.
    answered: bool
    #: That answer (``None`` is a valid one: read :attr:`answered`).
    result: Any
    #: What was answered about the call, in order: who said it (``by``), ``action``, the
    #: ``comment`` they wrote and, for hooks' questions, the ``choices``
    #: (:func:`clio_agent.gact.call_ledger.answer_of`).
    answers: tuple[Mapping[str, Any], ...]
    #: For a refusal, what the agent reads.
    message: str
    #: What refused the call when no person did, in words for the person.
    decided_by: str
    #: For an allow, what the agent reads beside the result (the person's comment).
    note: str
    #: The typed reason of a refusal that has one.
    reason: str
    #: For a refusal by the sandbox, what the call's row tells the person of it, in the form of
    #: the sandbox's other findings (``boundary`` of a shell result).
    boundary: Mapping[str, Any] | None
    #: ``"cancelled"`` when the turn stopped while the question waited: nobody refused.
    outcome: str
    #: The tool's own server asks the person about this call (``mcp_server_confirm``).
    server_confirm: bool
    #: One record per hook that ran, as the dispatcher wrote them.
    hook_records: tuple[Mapping[str, Any], ...]

    def __new__(
        cls,
        verdict: str,
        *,
        arguments: Mapping[str, Any] | None = None,
        changed: bool = False,
        answered: bool = False,
        result: Any = None,
        answers: tuple[Mapping[str, Any], ...] = (),
        message: str = "",
        decided_by: str = "",
        note: str = "",
        reason: str = "",
        boundary: Mapping[str, Any] | None = None,
        outcome: str = "",
        server_confirm: bool = False,
        hook_records: tuple[Mapping[str, Any], ...] = (),
    ) -> Self:
        if verdict not in (_ALLOW, _DENY):
            raise ValueError(f"a gate decides allow or deny, not {verdict!r}")
        made = super().__new__(cls, verdict)
        made.arguments = None if arguments is None else dict(arguments)
        made.changed, made.answered, made.result = changed, answered, result
        made.answers = tuple(answers)
        made.message, made.decided_by, made.note = message, decided_by, note
        made.reason, made.outcome, made.server_confirm = reason, outcome, server_confirm
        made.boundary, made.hook_records = boundary, tuple(hook_records)
        return made

    @classmethod
    def allow(cls, **fields: Any) -> Self:
        """An allow with ``fields``."""
        return cls(_ALLOW, **fields)

    @classmethod
    def deny(cls, message: str = "", decided_by: str = "", **fields: Any) -> Self:
        """A refusal the agent reads as ``message``."""
        return cls(_DENY, message=message, decided_by=decided_by, **fields)

    @classmethod
    def of(cls, decision: str) -> GateDecision:
        """``decision`` as a :class:`GateDecision` (a custom gate may return a plain word)."""
        if isinstance(decision, GateDecision):
            return decision
        return cls(_ALLOW if decision == _ALLOW else _DENY)

    @property
    def verdict(self) -> str:
        """``"allow"`` or ``"deny"``."""
        return str.__str__(self)

    def replaced(self, **fields: Any) -> GateDecision:
        """This decision with ``fields`` replaced."""
        kept = {name: getattr(self, name) for name in self.__slots__}
        return GateDecision(self.verdict, **{**kept, **fields})
