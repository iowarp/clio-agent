"""The chain: what several hooks on one point come to.

A point runs in two passes. The hooks that may change what the event carries, answer in its
place, route or repeat a request run first, each on what the one before it left. Every other
hook then judges the event in the form it ended in. An administrator's hooks run last, and
always. :data:`~clio_agent.hooks._actions.PASSES` and :data:`~clio_agent.hooks._actions.MERGES`
are the rules; here they are applied, and nothing a hook returns is dropped without a reason in
its :class:`~clio_agent.hooks._outcome.HookRecord`.

A program of ``hooks.json`` says what it does only when it runs, so it runs in the first pass.
When a later hook changed or answered the event, the program is asked again about the final
form: what it said before was about something else.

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
) -> HookOutcome:
    """Run ``hooks``, in their order, on ``event``.

    Args:
        hooks: The hooks that run for this event.
        event: The event.
        run: What runs one hook.
        cancel: Set when the turn is stopped. It ends the hook that runs, and the chain.
        mode_of: The mode of each hook. An administrator's hook acts whatever it says.
        lacks: Powers and fields of a change that the caller cannot apply. They are refused
            as something the point does not take.
        check: Raises ``ValueError`` for an event the caller cannot go on with. The change
            that made it so is not taken (``hook_change_invalid``).
    """

    chain = _Chain(point_of(event.event), event, run, cancel, mode_of, lacks, check)
    ours = [hook for hook in hooks if not hook.administrators]
    shaping = [hook for hook in ours if hook.pass_at(chain.row) is Pass.shape]
    first = {hook.id for hook in shaping}
    try:
        for hook in shaping:
            if chain.ended is not None:
                break
            chain.step(hook)
        for hook in ours:
            if chain.denied:
                break
            if hook.id not in first or (hook.configured and chain.is_news_to(hook)):
                chain.step(hook)
        for hook in hooks:
            if hook.administrators:
                chain.step(hook)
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
    ended: Taken | None = None
    taken: list[Taken] = field(default_factory=list)
    records: list[HookRecord] = field(default_factory=list)
    #: Counts the changes and answers so far, and how many of them each hook knows of.
    version: int = 0
    seen: dict[str, int] = field(default_factory=dict)

    @property
    def denied(self) -> bool:
        return self.ended is not None and isinstance(self.ended.action, Deny)

    def is_news_to(self, hook: Hook) -> bool:
        """Whether ``hook`` did not run, or the event took its form after it did."""

        if hook.id in self.seen and self.mode_of(hook) is not HookMode.on:
            return False
        return self.seen.get(hook.id) != self.version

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

        mode = HookMode.on if hook.administrators else self.mode_of(hook)
        if mode is HookMode.off:
            return
        if self.cancel is not None and self.cancel.is_set():
            raise HookStopped
        # What it said about an earlier form of the event no longer stands.
        self.taken = [item for item in self.taken if item.hook != hook.id]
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
                self._change(action, given, note)
            elif isinstance(action, Deny):
                self._end(hook, action, note)
                break
            elif isinstance(action, StandIn):
                if self.ended is not None:
                    note.replaced_by = self.ended.hook
                    continue
                self._end(hook, action, note)
                self.version += 1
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

    def _change(self, action: Change, given: HookEvent, note: _Note) -> None:
        try:
            after = self._changed(action)
        except ValueError as wrong:
            note.fail(HookFailure.hook_change_invalid, str(wrong))
            return
        if after is self.event:
            return  # it gave back what it got
        self._remember(action, given, note)
        self.event = after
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

    def _give_way(self, kind: type[Action], hook: Hook) -> None:
        """The last hook that routes or revises counts; the record of an earlier one says so."""

        lost = {item.hook for item in self.taken if type(item.action) is kind}
        self.taken = [item for item in self.taken if type(item.action) is not kind]
        self.records = [
            replace(record, replaced_by=hook.id) if record.hook in lost else record
            for record in self.records
        ]

    def _close(self, hook: Hook, note: _Note) -> None:
        """A hook that fails closed failed: refuse, or withhold what already happened."""

        name = hook.title or hook.id
        if self.row.fails is WhenItFails.refuse:
            if must_go_on(self.event):
                return
            self._end(hook, Deny(_closed_text(name, note)), note)
        elif self.row.fails is WhenItFails.withhold:
            text = f"This was withheld. {_closed_text(name, note)}"
            fields: dict[ChangeField, Any] = {}
            for change, value in (
                (ChangeField.result, text),
                (ChangeField.text, text),
                (ChangeField.calls, ()),
            ):
                if change in self.row.changes:
                    fields[change] = value
            self.event = changed(self.event, Change(fields))
            self.version += 1
            note.applied.append(_WORDS[Change])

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
