"""The table of points: the one place that says where hooks run and what they may do there.

The docs of the points, ``plugin check``, the plugin card, the chain and ``clio.testing`` read
this table. Nothing else repeats it.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType

from clio.hooks.actions import Action, Allow, Change, Defer
from clio.hooks.events import EVENT_OF, HookEvent
from clio.hooks.points import HOOK_EVENTS, On
from clio.hooks.words import ChangeField, CompactReason, Power, Purpose


class ReleasedForm(StrEnum):
    """What hooks could return before the actions existed: a key or a ``decision``."""

    #: ``additional_context`` (``additionalContext`` from ``hooks.json``).
    context = "context"
    #: ``"decision": "deny"``, exit code 2, or a raised ``PermissionError``.
    deny = "deny"
    #: ``"decision": "ask"`` with ``reason``.
    ask = "ask"
    #: ``"decision": "defer"`` with ``reason``.
    defer = "defer"
    #: ``"decision": "modify"`` with ``input``.
    input = "input"
    #: ``"decision": "synthesize"`` with ``result``.
    result = "result"
    #: ``output``, ``answer``, ``updatedToolOutput`` or ``updatedAnswer``.
    output = "output"
    note = "note"
    check = "check"
    #: ``llm_response``, with ``"decision": "synthesize"`` before a request.
    llm_response = "llm_response"
    #: ``"decision": "modify"`` with ``model_override``.
    model_override = "model_override"
    #: ``"decision": "modify"`` with ``request_patch``.
    request_patch = "request_patch"


class WhenItFails(StrEnum):
    """What ``fail_closed=True`` does when the hook itself fails."""

    #: What the hook was asked about does not happen.
    refuse = "refuse"
    #: It has happened: the agent reads that the content was withheld, and why.
    withhold = "withhold"
    #: There is nothing to stop. ``plugin check`` reports ``fail_closed=True`` here.
    nothing = "nothing"


@dataclass(frozen=True)
class HookPoint:
    """One point.

    Attributes:
        point: Its name.
        when: When hooks run, in words for the docs.
        fires: Where it fires, in words for the docs.
        actions: What a hook may do there. Text a hook adds is ``add``.
        changes: What ``hook.change`` takes there, and the attribute of the event it replaces.
        released: The released return forms with an effect there, and the action of each.
        fails: What ``fail_closed`` means there.
        timeout: The most seconds a hook with no ``timeout`` of its own gets; ``None``: no
            limit. An entry of ``hooks.json`` brings its own.
        defers: An entry of ``hooks.json`` may answer ``defer`` there.
        new: Hooks could not run there before this table.
    """

    point: On
    when: str
    fires: str
    actions: frozenset[Power] = frozenset()
    changes: Mapping[ChangeField, str] = field(default_factory=dict)
    released: Mapping[ReleasedForm, type[Action]] = field(default_factory=dict)
    fails: WhenItFails = WhenItFails.nothing
    timeout: float | None = None
    defers: bool = False
    new: bool = False

    @property
    def event(self) -> str:
        """Its name in ``hooks.json``."""

        return HOOK_EVENTS[self.point]

    @property
    def payload(self) -> type[HookEvent]:
        """The class of its event."""

        return EVENT_OF[self.point]

    @property
    def observed(self) -> bool:
        """A hook can only look."""

        return not self.actions

    @property
    def can_change(self) -> bool:
        """A hook may replace what the event carries, or answer for it."""

        return bool(self.actions & {Power.change, Power.answer, Power.revise})


def _table() -> dict[On, HookPoint]:
    from clio.hooks import actions as a  # noqa: PLC0415 - short names for the table

    p, c, r, f = Power, ChangeField, ReleasedForm, WhenItFails
    rows = [
        HookPoint(
            On.session_start,
            when="A conversation is created",
            fires="once, when the conversation is created",
            actions=frozenset({p.add}),
            released={r.context: a.Add},
        ),
        HookPoint(
            On.session_fork,
            when="Before a fork or rewind",
            fires="before anything is copied or taken back; no turn runs",
            actions=frozenset({p.deny, p.ask}),
            released={r.deny: a.Deny, r.ask: a.Ask},
            fails=f.refuse,
            new=True,
        ),
        HookPoint(
            On.session_end,
            when="A conversation is closed",
            fires="once, after it was removed",
        ),
        HookPoint(
            On.prompt_submit,
            when="A message is accepted, before anything is added to it",
            fires="when the message is admitted, also while a turn runs, on the text as typed",
            actions=frozenset({p.deny, p.ask, p.change, p.answer, p.add}),
            changes={c.text: "prompt"},
            released={r.deny: a.Deny, r.ask: a.Ask, r.defer: a.Defer, r.context: a.Add},
            fails=f.refuse,
            defers=True,
        ),
        HookPoint(
            On.prompt_expansion,
            when="A command became its prompt",
            fires="when a typed command is admitted, on the prompt it became",
            actions=frozenset({p.deny, p.ask, p.change, p.add}),
            changes={c.text: "prompt"},
            released={r.deny: a.Deny, r.ask: a.Ask, r.context: a.Add},
            fails=f.refuse,
        ),
        HookPoint(
            On.turn_start,
            when="Before the prompt and tools of the turn are built",
            fires="once a turn, before its system prompt and tool list are fixed",
            actions=frozenset({p.change, p.add}),
            changes={c.tools: "tools"},
            released={r.context: a.Add},
            fails=f.refuse,
            new=True,
        ),
        HookPoint(
            On.before_model,
            when="Every model request",
            fires="for each request, of every purpose, once its model is settled",
            actions=frozenset({p.deny, p.route, p.change, p.answer}),
            changes={c.view: "view", c.params: "params"},
            released={
                r.deny: a.Deny,
                r.llm_response: a.StandIn,
                r.model_override: a.Route,
                r.request_patch: a.Change,
            },
            fails=f.refuse,
        ),
        HookPoint(
            On.after_model,
            when="Every reply, before it is shown or recorded",
            fires="for each reply, one that a hook gave included",
            actions=frozenset({p.change, p.again}),
            changes={c.text: "text", c.calls: "calls"},
            released={r.llm_response: a.Change},
            fails=f.withhold,
        ),
        HookPoint(
            On.model_failed,
            when="A request failed after the provider's own retries",
            fires="for each request that gave no reply",
            actions=frozenset({p.again, p.route}),
            new=True,
        ),
        HookPoint(
            On.tool_call,
            when="Every tool call",
            fires="once per call, before any check, wherever the call comes from",
            actions=frozenset({p.deny, p.ask, p.change, p.answer}),
            changes={c.arguments: "tool_input"},
            released={
                r.deny: a.Deny,
                r.ask: a.Ask,
                r.defer: a.Defer,
                r.input: a.Change,
                r.result: a.StandIn,
            },
            fails=f.refuse,
            defers=True,
        ),
        HookPoint(
            On.tool_result,
            when="Every result, raised errors included",
            fires="once per call that ran or was answered, before the agent reads the result",
            actions=frozenset({p.change, p.add}),
            changes={c.result: "output", c.failed: "is_error"},
            # A deny here never undid anything: the agent reads it as an objection.
            released={r.deny: a.Add, r.output: a.Change, r.context: a.Add},
            fails=f.withhold,
        ),
        HookPoint(
            On.step_end,
            when="A step is recorded, before the next request",
            fires="after each reply and its calls",
            actions=frozenset({p.add, p.compact, p.finish}),
            released={r.context: a.Add},
            new=True,
        ),
        HookPoint(
            On.pre_compact,
            when="Before a compaction",
            fires="before the summary is written; one for overflow cannot be refused",
            actions=frozenset({p.deny, p.change, p.add}),
            changes={c.focus: "focus", c.keep: "keep", c.summary: "summary"},
            released={r.deny: a.Deny, r.context: a.Add},
            fails=f.refuse,
        ),
        HookPoint(
            On.post_compact,
            when="After a compaction succeeded or failed",
            fires="once a compaction ended",
            actions=frozenset({p.add}),
            released={r.context: a.Add},
            new=True,
        ),
        HookPoint(
            On.subagent_start,
            when="Before a child starts",
            fires="before the subagent is admitted",
            actions=frozenset({p.deny, p.ask, p.change, p.add}),
            changes={c.task: "task"},
            released={r.deny: a.Deny, r.ask: a.Ask, r.context: a.Add},
            fails=f.refuse,
        ),
        HookPoint(
            On.subagent_stop,
            when="A child finished, before its caller reads the answer",
            fires="once a subagent ended, before its answer is delivered",
            actions=frozenset({p.deny, p.change, p.add}),
            changes={c.result: "output"},
            released={r.deny: a.Deny, r.output: a.Change, r.context: a.Add},
            fails=f.withhold,
        ),
        HookPoint(
            On.stop,
            when="The agent wants to end the turn",
            fires="when a turn is about to end; not when the person stopped it",
            actions=frozenset({p.deny}),
            released={r.deny: a.Deny, r.defer: a.Defer},
            defers=True,
        ),
        HookPoint(
            On.answer,
            when="The final answer, before it is saved",
            fires="once a turn, on the answer it settled on",
            actions=frozenset({p.note, p.check, p.revise}),
            released={r.output: a.Revise, r.note: a.Note, r.check: a.Check},
        ),
        HookPoint(
            On.turn_settled,
            when="After the turn is published",
            fires="once a turn, after everything about it is saved and shown",
            actions=frozenset({p.follow_up}),
            new=True,
        ),
    ]
    return {row.point: row for row in rows}


#: Every point, in the order an agent meets them.
POINTS: Mapping[On, HookPoint] = MappingProxyType(_table())

#: Points under a released name: a hook on one runs where the other does.
RENAMED: Mapping[On, On] = MappingProxyType({On.tool_batch: On.step_end})

#: What ``hooks.json`` can watch and no plugin can: every semantic event, to look at only.
SEMANTIC_EVENT = "SemanticEvent"

#: What a Python hook that has no ``may`` can do: what hooks could before it existed. It can
#: also change a tool's result (:func:`released_powers`).
RELEASED_POWERS: frozenset[Power] = frozenset(
    {Power.deny, Power.add, Power.note, Power.check, Power.revise}
)


def point_of(name: str) -> HookPoint:
    """The row of a point by its name (``tool_call``) or its event (``PreToolUse``).

    Raises:
        KeyError: There is none.
    """

    point = _BY_EVENT.get(name) or On(name) if name in _NAMES else None
    if point is None:
        raise KeyError(name)
    return POINTS[RENAMED.get(point, point)]


def accepts(point: HookPoint, action: Action, *, configured: bool = False) -> bool:
    """Whether ``action`` can be taken at ``point``.

    ``configured``: the hook is an entry of ``hooks.json``, which alone may ``defer``.
    """

    if isinstance(action, Allow):
        return True
    if isinstance(action, Defer):
        return configured and point.defers
    if action.power not in point.actions:
        return False
    return not isinstance(action, Change) or set(action.fields) <= set(point.changes)


def released_powers(point: HookPoint) -> frozenset[Power]:
    """What a Python hook without ``may`` can do at ``point``."""

    powers = RELEASED_POWERS & point.actions
    return powers | {Power.change} if point.point is On.tool_result else powers


def can_refuse(point: HookPoint, event: HookEvent) -> bool:
    """Whether a refusal counts for this event."""

    return Power.deny in point.actions and not must_go_on(event)


def must_go_on(event: HookEvent) -> bool:
    """Whether nothing may stop it: a compaction because a request no longer fitted."""

    return getattr(event, "reason", None) is CompactReason.overflow


def runs_for(purposes: tuple[str, ...], may: frozenset[Power], purpose: str) -> bool:
    """Whether a hook on a model point runs for a request with ``purpose``.

    One that may change the request runs for every purpose unless it names some, so that hiding
    something covers a compaction too. Any other runs for the agent's own work.
    """

    if purposes:
        return purpose in purposes
    return Power.change in may or purpose == Purpose.agent


_BY_EVENT: Mapping[str, On] = {event: On(point) for point, event in HOOK_EVENTS.items()}
_NAMES = frozenset({*_BY_EVENT, *On})

__all__ = [
    "POINTS",
    "RELEASED_POWERS",
    "RENAMED",
    "SEMANTIC_EVENT",
    "HookPoint",
    "ReleasedForm",
    "WhenItFails",
    "accepts",
    "can_refuse",
    "must_go_on",
    "point_of",
    "released_powers",
    "runs_for",
]
