"""What firing a point gives: the event as it ended, the actions taken, one record per hook."""

from __future__ import annotations

import threading
from collections.abc import Mapping
from dataclasses import dataclass, field
from enum import StrEnum
from typing import TYPE_CHECKING, Any, Protocol

from clio.hooks.actions import Action, Add, Ask, Deny, StandIn
from clio.hooks.events import HookEvent
from clio.hooks.points import On
from clio.hooks.words import HookMode, Power

if TYPE_CHECKING:
    from clio_agent.injections.marks import SaidText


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
    #: The turn was stopped while it ran.
    hook_cancelled = "hook_cancelled"
    #: It runs in a process of its plugin's own, and there is none.
    hook_worker_unavailable = "hook_worker_unavailable"
    #: It asks for a ``PluginHost`` where hooks do not get one.
    hook_host_unavailable = "hook_host_unavailable"
    #: Its program ended with an exit code other than 0 and 2.
    hook_crashed = "hook_crashed"
    #: Its program is not on this computer, or is not one.
    hook_missing_binary = "hook_missing_binary"
    #: The computer refused to start its program, for example with no memory left.
    hook_spawn_failed = "hook_spawn_failed"
    #: Its program was not started because its sandbox could not be set up.
    hook_fence_failed = "hook_fence_failed"
    #: The sandbox kept its program from writing or reading something.
    hook_sandbox_denied = "hook_sandbox_denied"
    #: Its program needs a variable of the server's that hooks are not given.
    hook_env_withheld = "hook_env_withheld"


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
        message: The failure in words; else the reason of a refusal, the question it asked or the
            text it added.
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

    @property
    def name(self) -> dict[str, str]:
        """The hook as the transcript names it."""

        return {"id": self.hook, "title": self.title, "plugin": self.plugin}


@dataclass(frozen=True)
class Taken:
    """An action that counts, with the hook that gave it."""

    hook: str
    action: Action
    plugin: str = ""
    title: str = ""

    @property
    def name(self) -> dict[str, str]:
        """The hook as the transcript names it."""

        return {"id": self.hook, "title": self.title, "plugin": self.plugin}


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
        still_running: With ``stopped``: the hook that ran could not be ended, so what it does
            may go on for a while.
    """

    event: HookEvent
    ended: Taken | None = None
    taken: tuple[Taken, ...] = ()
    records: tuple[HookRecord, ...] = ()
    stopped: bool = False
    still_running: bool = False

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

    def added(self, *, objections: bool = False) -> SaidText:
        """The texts hooks added for the agent, one after the other, marked with those hooks."""

        from clio_agent.injections.marks import said_by  # noqa: PLC0415 - import cycle

        found = [
            (item, item.action.text)
            for item in self.taken
            if isinstance(item.action, Add) and item.action.objection is objections
        ]
        return said_by("\n".join(text for _item, text in found), [it.name for it, _text in found])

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
