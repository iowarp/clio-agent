"""What firing a point gives: the event as it ended, the actions taken, one record per hook."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import Any, Protocol

from clio.hooks.actions import Action, Ask, Deny, StandIn
from clio.hooks.events import HookEvent
from clio.hooks.points import On
from clio.hooks.words import HookMode, Power


class HookFailure(StrEnum):
    """Why a hook, or something it returned, did not count."""

    #: Its code raised something other than ``PermissionError``.
    hook_raised = "hook_raised"
    #: Its process ended.
    hook_worker_died = "hook_worker_died"
    #: It returned something that is not an action.
    hook_result_invalid = "hook_result_invalid"
    #: The point does not take the action.
    hook_action_unsupported = "hook_action_unsupported"
    #: The action is missing from ``may=``.
    hook_power_not_declared = "hook_power_not_declared"
    #: The changed arguments, result or view do not validate.
    hook_change_invalid = "hook_change_invalid"
    #: This call cannot be changed.
    hook_change_unsupported = "hook_change_unsupported"
    #: The model is not connected or not known.
    hook_route_unavailable = "hook_route_unavailable"
    #: It passed the time limit it declared.
    hook_timed_out = "hook_timed_out"
    #: Its script is not running.
    script_hooks_offline = "script_hooks_offline"


@dataclass(frozen=True)
class HookRecord:
    """One run of one hook: what the trace, the ledger and the transcript are written from.

    Attributes:
        hook: Its id, ``<plugin>.<name>`` or the id of a ``hooks.json`` entry.
        point: Where it ran.
        plugin: Its plugin; empty for an entry of ``hooks.json``.
        title: Its name in the interface.
        mode: Whether it acted or was only watched.
        returned: The words of the actions it returned (``ask``, ``change``, ...).
        applied: Those that counted.
        failure: Why it, or one of its actions, did not count.
        message: The failure in words, or the reason of a refusal.
        before: The values a change replaced, by field; of a view, nothing.
        after: The values it gave; of a view, its operations.
        replaced_by: The hook whose ``route`` or ``revise`` took the place of this one's.
        started_at: When it started, as ISO 8601 text.
        duration_ms: How long it took.
    """

    hook: str
    point: On
    plugin: str = ""
    title: str = ""
    mode: HookMode = HookMode.on
    returned: tuple[str, ...] = ()
    applied: tuple[str, ...] = ()
    failure: HookFailure | None = None
    message: str = ""
    before: Mapping[str, Any] = field(default_factory=dict)
    after: Mapping[str, Any] = field(default_factory=dict)
    replaced_by: str = ""
    started_at: str = ""
    duration_ms: float = 0.0


@dataclass(frozen=True)
class Taken:
    """An action that counts, with the hook that gave it."""

    hook: str
    action: Action
    plugin: str = ""
    title: str = ""


@dataclass(frozen=True)
class HookOutcome:
    """What all hooks of a point came to.

    Attributes:
        event: The event after every change.
        ended: The refusal or the answer that ended it, if one did. A refusal goes before an
            answer.
        taken: The other actions that count, in the order their hooks ran. Changes are in
            ``event`` already.
        records: One record per hook that ran, or would have.
        stopped: The turn was stopped while a hook ran: nothing here is to be applied.
    """

    event: HookEvent
    ended: Taken | None = None
    taken: tuple[Taken, ...] = ()
    records: tuple[HookRecord, ...] = ()
    stopped: bool = False

    @property
    def denied(self) -> Deny | None:
        """The refusal, if there was one."""

        action = self.ended.action if self.ended else None
        return action if isinstance(action, Deny) else None

    @property
    def answered(self) -> StandIn | None:
        """The answer in place of the tool, the model or the turn, if there was one."""

        action = self.ended.action if self.ended else None
        return action if isinstance(action, StandIn) else None

    @property
    def questions(self) -> tuple[Taken, ...]:
        """The questions for the person, who is asked once with all of them."""

        return tuple(item for item in self.taken if isinstance(item.action, Ask))

    def of(self, power: Power) -> tuple[Taken, ...]:
        """The actions of one power among :attr:`taken`."""

        return tuple(item for item in self.taken if item.action.power is power)


class HookDispatcher(Protocol):
    """Fires a point for a conversation, in its mode."""

    def fire(
        self, point: On, payload: HookEvent, cancel: threading.Event | None = None
    ) -> HookOutcome:
        """Run the hooks of the event's conversation at ``point``.

        It returns when the last one is done, and with ``stopped`` soon after ``cancel`` is
        set. A failure of a hook is in its record and never raised.
        """


__all__ = ["HookDispatcher", "HookFailure", "HookOutcome", "HookRecord", "Taken"]
