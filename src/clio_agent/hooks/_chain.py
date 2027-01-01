"""The chain: what several hooks on one point come to.

A point runs in two passes. The hooks that may change what the event carries, answer in its
place, route or repeat a request run first, each on what the one before it left. Every other
hook then judges the event in the form it ended in. An administrator's hooks run last, and
always. :data:`~clio_agent.hooks._actions.PASSES` says what goes on; here it is applied, and
nothing a hook returns is dropped without a reason in its
:class:`~clio_agent.hooks._outcome.HookRecord`.

Who may refuse or ask, and has run before the event took its final form, is asked again about
that form, whoever gave it: what it said before was about something else. So is a program of
``hooks.json``, which says what it does only when it runs. A change made in that answer starts the
judging again, :data:`_ROUNDS` times at most. Hooks that still change each other's result then
have shown that there is no final form, and the point does not go on
(``hook_changes_unsettled``).

The chain runs hooks through a function it is given, so the server, a plugin's process and
``clio.testing.run_hook`` use the same one.
"""

from __future__ import annotations

import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime
from enum import StrEnum
from typing import Any

from clio.hooks import On
from clio.hooks.actions import (
    ACTIONS,
    Action,
    Add,
    Allow,
    Change,
    Defer,
    Deny,
    Revise,
    Route,
    StandIn,
)
from clio.hooks.events import HookEvent
from clio.hooks.view import ViewError
from clio.hooks.words import ChangeField, HookMode, Power
from clio_agent.hooks._actions import (
    NotAnAction,
    Pass,
    actions_to_json,
    changed,
    read_returned,
)
from clio_agent.hooks._events import WireError
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure, HookOutcome, HookRecord, Taken
from clio_agent.hooks._points import (
    HookPoint,
    WhenItFails,
    accepts,
    can_refuse,
    must_go_on,
    point_of,
)

#: Runs one hook on an event and gives what it returned. It raises ``PermissionError`` for a
#: refusal, :class:`HookFailed` or :class:`HookStopped`.
type Runner = Callable[[Hook, HookEvent, threading.Event | None], Any]


class HookFailed(Exception):
    """A hook did not run to its end, or gave nothing usable: ``failure`` says which."""

    def __init__(self, failure: HookFailure, message: str) -> None:
        super().__init__(message)
        self.failure = failure
        self.message = message


class HookStopped(Exception):
    """The turn was stopped while a hook ran.

    ``running``: its code could not be ended and may go on for a while, unheard.
    """

    def __init__(self, *, running: bool = False) -> None:
        super().__init__("the turn was stopped while a hook ran")
        self.running = running


#: How often what was changed while it was judged is judged again.
_ROUNDS = 5
#: Powers whose holders judge: no form of the event goes on that they have not seen.
_JUDGING = frozenset({Power.deny, Power.ask})
#: Actions of which one counts for the whole point: the last hook's.
_LAST_WINS = (Route, Revise)
#: What an action says in words, by its field: a question, the reason of a refusal, a text.
_SAID = ("question", "reason", "text")
_WORDS = {kind: word for word, kind in ACTIONS.items()}


def run_chain(
    hooks: Sequence[Hook],
    event: HookEvent,
    run: Runner,
    *,
    cancel: threading.Event | None = None,
    mode_of: Callable[[Hook], HookMode] = lambda _hook: HookMode.on,
    lacks: frozenset[StrEnum] = frozenset(),
    check: Callable[[HookEvent], None] = lambda _event: None,
    wants: Callable[[Hook, HookEvent], bool] = lambda _hook, _event: True,
    routed: Callable[[HookEvent, Taken], HookEvent] = lambda event, _route: event,
    shaped: bool = False,
) -> HookOutcome:
    """Run ``hooks``, in their order, on ``event``.

    Args:
        hooks: The hooks of this point.
        event: The event.
        run: What runs one hook.
        cancel: Set when the turn is stopped. It ends the hook that runs, and the chain.
        mode_of: The mode of each hook. An administrator's hook acts whatever it says.
        lacks: Powers and fields of a change that the caller cannot apply. They are refused
            as something the point does not take.
        check: Raises ``ValueError`` for an event the caller cannot go on with. The change
            that made it so is not taken (``hook_change_invalid``).
        wants: Whether a hook runs for the event in the form it has when its turn comes: a
            change can make it one that a hook is about.
        routed: The event as the route that counts leaves it, with the model that answers.
        shaped: Somebody else gave the event its form, such as the person who approved it: the
            first pass is left out.
    """

    row = point_of(event.event)
    chain = _Chain(row, event, run, cancel, mode_of, lacks, check, wants, routed)
    ours = [hook for hook in hooks if not hook.administrators]
    shaping = [hook for hook in ours if hook.pass_at(row) is Pass.shape]
    judging = [
        *(hook for hook in shaping if hook.configured or hook.powers(row) & _JUDGING),
        *(hook for hook in ours if hook.pass_at(row) is Pass.judge),
        *(hook for hook in hooks if hook.administrators),
    ]
    try:
        for hook in () if shaped else shaping:
            if chain.ended is not None:
                break
            if wants(hook, chain.event):
                chain.step(hook)
        chain.judge(judging)
    except HookStopped as stopped:
        return chain.outcome(stopped=True, still_running=stopped.running)
    return chain.outcome()


@dataclass
class _Chain:
    """One run of :func:`run_chain`, as far as it got."""

    row: HookPoint
    event: HookEvent
    run: Runner
    cancel: threading.Event | None
    mode_of: Callable[[Hook], HookMode]
    lacks: frozenset[StrEnum]
    check: Callable[[HookEvent], None]
    wants: Callable[[Hook, HookEvent], bool]
    routed: Callable[[HookEvent, Taken], HookEvent]
    ended: Taken | None = None
    taken: list[Taken] = field(default_factory=list)
    records: list[HookRecord] = field(default_factory=list)
    #: Counts the changes so far, and how many of them each hook knows of.
    version: int = 0
    seen: dict[str, int] = field(default_factory=dict)
    #: The hook that changed the event last, and the route the event has the model of.
    changer: Hook | None = None
    route: Taken | None = None

    @property
    def denied(self) -> bool:
        return self.ended is not None and isinstance(self.ended.action, Deny)

    def judge(self, hooks: Sequence[Hook]) -> None:
        """Ask ``hooks`` about the event until each of them has seen the form it ends in."""

        # Where nothing can be refused, one who changed it after the others saw it is let be.
        rounds = _ROUNDS if Power.deny in self.row.actions else 1
        for _ in range(rounds):
            if not self._due(hooks):
                return
            for hook in hooks:
                if self._is_due(hook):
                    self.step(hook)
        if rounds > 1 and self._due(hooks):
            self._unsettled()

    def _mode(self, hook: Hook) -> HookMode:
        return HookMode.on if hook.administrators else self.mode_of(hook)

    def _due(self, hooks: Sequence[Hook]) -> list[Hook]:
        self._follow_route()
        return [hook for hook in hooks if self._is_due(hook)]

    def _is_due(self, hook: Hook) -> bool:
        """Whether ``hook`` has something to say that it has not said yet."""

        # After a refusal nobody is asked again, and only an administrator's hook still runs.
        if self.denied and (not hook.administrators or hook.id in self.seen):
            return False
        if self.seen.get(hook.id) == self.version:
            return False
        if self._mode(hook) is not HookMode.off and self.wants(hook, self.event):
            return True
        self._forget(hook)
        return False

    def _follow_route(self) -> None:
        """Give the event the model of the route that counts, for those who judge it."""

        route = next((item for item in self.taken if isinstance(item.action, Route)), None)
        if route is None or route is self.route or self.ended is not None:
            return
        self.route, after = route, self.routed(self.event, route)
        if _same(after, self.event):
            return
        self.event = after
        knew = self.seen.get(route.hook) == self.version
        self.version += 1
        if knew:  # its own choice is no news to it
            self.seen[route.hook] = self.version

    def _forget(self, hook: Hook) -> None:
        """What ``hook`` said of an earlier form of the event no longer stands.

        A route stays, as a change does: the event has it.
        """

        gone = [i for i in self.taken if i.hook == hook.id and not isinstance(i.action, Route)]
        if not gone:
            return
        words = {_WORDS[type(item.action)] for item in gone}
        self.taken = [item for item in self.taken if item not in gone]
        self.records = [
            replace(record, applied=tuple(word for word in record.applied if word not in words))
            if record.hook == hook.id
            else record
            for record in self.records
        ]

    def _unsettled(self) -> None:
        """Hooks keep changing what the others judge: what was asked about does not go on."""

        hook = self.changer
        assert hook is not None  # a hook that was judged is due only after a change
        names = dict.fromkeys(
            record.title or record.hook for record in self.records if "change" in record.applied
        )
        note, started, clock = _Note(), datetime.now(UTC).isoformat(), time.perf_counter()
        note.fail(
            HookFailure.hook_changes_unsettled,
            f"{' and '.join(names)} kept changing what was asked about after it was checked, "
            f"{_ROUNDS} times over, so there is no final form to check",
        )
        self._stop(hook, f"hook_changes_unsettled: {note.message}.", note)
        self._record(hook, HookMode.on, note, (), started, clock)

    def outcome(self, *, stopped: bool = False, still_running: bool = False) -> HookOutcome:
        return HookOutcome(
            event=self.event,
            ended=self.ended,
            taken=tuple(self.taken),
            records=tuple(self.records),
            stopped=stopped,
            still_running=still_running,
        )

    def step(self, hook: Hook) -> None:
        """Run one hook and take what it returned."""

        mode = self._mode(hook)
        if mode is HookMode.off:
            return
        if self.cancel is not None and self.cancel.is_set():
            raise HookStopped
        self._forget(hook)
        started, clock = datetime.now(UTC).isoformat(), time.perf_counter()
        given = hook.sees(self.event)
        note = _Note()
        actions: tuple[Action, ...] = ()
        try:
            try:
                returned = self.run(hook, given, self.cancel)
            except PermissionError as refusal:
                returned = Deny(str(refusal) or "denied by hook")
            actions = read_returned(given, returned)
        except HookFailed as failed:
            note.fail(failed.failure, failed.message)
        except (NotAnAction, WireError) as wrong:
            note.fail(HookFailure.hook_result_invalid, str(wrong))
        except ViewError as wrong:
            note.fail(HookFailure.hook_change_invalid, str(wrong))
        except HookStopped:
            note.fail(HookFailure.hook_cancelled, "the turn was stopped while it ran")
            self._record(hook, mode, note, (), started, clock)
            raise
        except Exception as raised:  # noqa: BLE001 - its author's code: any fault is its own
            note.fail(HookFailure.hook_raised, f"it raised {type(raised).__name__}: {raised}")
        if mode is HookMode.watch:
            self._watch(hook, given, actions, note)
        else:
            self._take(hook, given, actions, note)
        self.seen[hook.id] = self.version
        self._record(hook, mode, note, actions, started, clock)

    # -- taking actions ----------------------------------------------------- #

    def _take(self, hook: Hook, given: HookEvent, actions: tuple[Action, ...], note: _Note) -> None:
        for action in actions:
            if self._refused(hook, action, note):
                continue
            if isinstance(action, Allow):
                note.applied.append(_WORDS[Allow])
            elif isinstance(action, Change):
                self._change(hook, action, given, note)
            elif isinstance(action, Deny):
                self._end(hook, action, note)
                break
            elif isinstance(action, StandIn):
                if self.ended is not None:
                    note.replaced_by = self.ended.hook
                    continue
                self._end(hook, action, note)
            elif isinstance(action, Route) and (later := self._routed_over(hook)):
                note.replaced_by = later
            else:
                if isinstance(action, _LAST_WINS):
                    self._give_way(type(action), hook)
                self.taken.append(Taken(hook.id, action, hook.plugin, hook.title))
                note.applied.append(_WORDS[type(action)])
                note.say(action)
        if note.closes and hook.fail_closed:
            self._close(hook, note)

    def _refused(self, hook: Hook, action: Action, note: _Note) -> bool:
        """Whether ``action`` cannot be taken from ``hook`` here; ``note`` says why."""

        word = _WORDS[type(action)]
        # Text nobody can read protects nothing, so its loss never stops what was asked about.
        closes = not isinstance(action, Add)
        fields = frozenset(action.fields) if isinstance(action, Change) else frozenset()
        lost = self.lacks & {action.power, *fields}
        if not accepts(self.row, action, configured=hook.configured) or (
            isinstance(action, Defer) and hook.plugin
        ):
            what = f"{word} of {', '.join(sorted(fields))}" if fields else word
            note.fail(
                HookFailure.hook_action_unsupported,
                f"{self.row.point} does not take {what}; {_takes(self.row)}",
                closes=closes,
            )
        elif lost:
            note.fail(
                HookFailure.hook_action_unsupported,
                f"{word} cannot be applied where {self.row.point} runs now",
                closes=closes,
            )
        elif action.power is not None and action.power not in hook.powers(self.row):
            note.fail(
                HookFailure.hook_power_not_declared,
                f"it returned {word}, which its may does not list: add Power.{action.power}",
                closes=closes,
            )
        elif isinstance(action, Deny) and not can_refuse(self.row, self.event):
            note.fail(
                HookFailure.hook_action_unsupported,
                "a compaction because a request no longer fitted cannot be refused",
            )
        else:
            return False
        return True

    def _change(self, hook: Hook, action: Change, given: HookEvent, note: _Note) -> None:
        try:
            after = self._changed(action)
        except ValueError as wrong:
            note.fail(HookFailure.hook_change_invalid, str(wrong))
            return
        if after is self.event:
            return  # it gave back what it got
        self._remember(action, given, note)
        self._becomes(hook, after, note)

    def _becomes(self, hook: Hook, after: HookEvent, note: _Note) -> None:
        self.event, self.changer = after, hook
        self.version += 1
        note.applied.append(_WORDS[Change])

    def _changed(self, action: Change) -> HookEvent:
        """The event with ``action`` made, or the one there is when nothing is different.

        Raises:
            ValueError: The point or the caller does not take it.
        """

        after = changed(self.event, action)
        if _same(after, self.event):
            return self.event
        self.check(after)
        return after

    def _remember(self, action: Change, given: HookEvent, note: _Note) -> None:
        """The values before and after a change; of a view, its operations."""

        try:
            after = actions_to_json(given, [action])[0]["fields"]
        except ValueError:  # bytes that are no text, or a cycle: the change stands
            after = {name: str(value) for name, value in action.fields.items()}
        note.after |= {str(name): value for name, value in after.items()}
        note.before |= {
            str(name): getattr(self.event, self.row.changes[name])
            for name in action.fields
            if name is not ChangeField.view
        }

    def _end(self, hook: Hook, action: Deny | StandIn, note: _Note) -> None:
        note.applied.append(_WORDS[type(action)])
        note.say(action)
        if self.denied:  # an administrator's word after another refusal: the call is refused
            return
        self.ended = Taken(hook.id, action, hook.plugin, hook.title)

    def _routed_over(self, hook: Hook) -> str:
        """The hook that routed after ``hook`` did, when ``hook`` is asked again.

        It is asked whether that model will do: it can refuse, and not route in its turn.
        """

        others = (i.hook for i in self.taken if isinstance(i.action, Route) and i.hook != hook.id)
        return next(others, "") if hook.id in self.seen else ""

    def _give_way(self, kind: type[Action], hook: Hook) -> None:
        """The last hook that routes or revises counts; the record of an earlier one says so."""

        lost = {item.hook for item in self.taken if type(item.action) is kind}
        self.taken = [item for item in self.taken if type(item.action) is not kind]
        self.records = [
            replace(record, replaced_by=hook.id) if record.hook in lost else record
            for record in self.records
        ]

    def _close(self, hook: Hook, note: _Note) -> None:
        """A hook that fails closed failed: what it was asked about does not go on."""

        self._stop(hook, _closed_text(hook.title or hook.id, note), note)

    def _stop(self, hook: Hook, text: str, note: _Note) -> None:
        """Refuse what was asked about, or withhold what already happened, because of a fault."""

        if self.row.fails is WhenItFails.refuse:
            if not must_go_on(self.event):
                self._end(hook, Deny(text), note)
        elif self.row.fails is WhenItFails.withhold:
            fields: dict[ChangeField, Any] = {}
            for change, value in (
                (ChangeField.result, f"This was withheld. {text}"),
                (ChangeField.text, f"This was withheld. {text}"),
                (ChangeField.calls, ()),
            ):
                if change in self.row.changes:
                    fields[change] = value
            self._becomes(hook, changed(self.event, Change(fields)), note)

    # -- watching and recording --------------------------------------------- #

    def _watch(
        self, hook: Hook, given: HookEvent, actions: tuple[Action, ...], note: _Note
    ) -> None:
        """Note what ``actions`` would have done, and do none of it."""

        for action in actions:
            if self._refused(hook, action, note) or not isinstance(action, Change):
                continue
            try:
                if self._changed(action) is not self.event:
                    self._remember(action, given, note)
            except ValueError as wrong:
                note.fail(HookFailure.hook_change_invalid, str(wrong))
        refusal = next((item for item in actions if isinstance(item, Deny)), None)
        for action in (refusal,) if refusal is not None else actions:
            note.say(action)

    def _record(
        self,
        hook: Hook,
        mode: HookMode,
        note: _Note,
        actions: tuple[Action, ...],
        started: str,
        clock: float,
    ) -> None:
        self.records.append(
            HookRecord(
                hook=hook.id,
                point=On(self.event.point),
                plugin=hook.plugin,
                title=hook.title,
                mode=mode,
                returned=tuple(_WORDS[type(action)] for action in actions),
                applied=tuple(dict.fromkeys(note.applied)),
                failure=note.failure,
                message=note.message,
                before=note.before,
                after=note.after,
                replaced_by=note.replaced_by,
                started_at=started,
                duration_ms=round((time.perf_counter() - clock) * 1000, 3),
            )
        )


@dataclass
class _Note:
    """What becomes the record of one run."""

    applied: list[str] = field(default_factory=list)
    failure: HookFailure | None = None
    message: str = ""
    before: dict[str, Any] = field(default_factory=dict)
    after: dict[str, Any] = field(default_factory=dict)
    replaced_by: str = ""
    #: The failure is one that ``fail_closed`` is about.
    closes: bool = False

    def fail(self, failure: HookFailure, message: str, *, closes: bool = True) -> None:
        """Note a failure; the first one names the record, the texts of all are kept."""

        self.failure = self.failure or failure
        self.message = "; ".join(filter(None, (self.message, message)))
        self.closes = self.closes or closes

    def say(self, action: Action) -> None:
        """Note the words of an action, unless something failed: that is what is told then."""

        said = next((getattr(action, name, "") for name in _SAID if hasattr(action, name)), "")
        if self.failure is None and said:
            self.message = "\n".join(filter(None, (self.message, str(said))))


def _same(one: HookEvent, other: HookEvent) -> bool:
    """Whether two events say the same. A value that cannot be compared counts as another."""

    try:
        return bool(one == other)
    except Exception:  # noqa: BLE001 - a tool's result may be of any type
        return False


def _takes(row: HookPoint) -> str:
    words = sorted(str(power) for power in row.actions if power is not Power.change)
    words += [f"change of {name}" for name in row.changes]
    return f"it takes {', '.join(words)}" if words else "a hook can only look there"


def _closed_text(name: str, note: _Note) -> str:
    return (
        f"The check {name!r} failed ({note.failure}: {note.message}), and it stops what it "
        "checks when it fails. This is a fault of the check, not a refusal by a person."
    )


__all__ = ["HookFailed", "HookStopped", "Runner", "run_chain"]
