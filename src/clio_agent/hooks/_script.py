"""A script's own hook, run in the script (``hooks = [...]`` on an ``Agent`` class).

The event goes over the script's connection (:mod:`clio_agent.gact.script_calls`) as JSON, and
the actions come back the same way, as they do from a plugin's own process.

When the script is not running, a hook that fails closed refuses what it was asked about, with
the reason ``script_hooks_offline``; any other is skipped, and its record has that reason.
"""

from __future__ import annotations

import threading
from typing import Any

from clio.hooks.events import HookEvent
from clio_agent.hooks._actions import actions_from_json
from clio_agent.hooks._chain import HookFailed, HookStopped
from clio_agent.hooks._events import event_to_json
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure
from clio_agent.hooks._points import WhenItFails, can_refuse, point_of
from clio_agent.hooks._reasons import record_hook_reason


class ScriptTransport:
    """The script that runs the agent answers for its hooks."""

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        from clio_agent.gact.context import active_app  # noqa: PLC0415 - app layer
        from clio_agent.gact.script_calls import (  # noqa: PLC0415
            ScriptCallStopped,
            ScriptCallTimeout,
            ScriptOffline,
            script_calls,
        )

        app = active_app()
        if app is None:
            raise HookFailed(HookFailure.script_hooks_offline, "no server is running its script")
        try:
            answer = script_calls(app).call(
                event.session_id,
                "hook",
                hook.id,
                {"event": event_to_json(event)},
                timeout_s=hook.timeout,
                stopped=cancel,
            )
        except ScriptOffline:
            _offline(hook, event)
        except ScriptCallStopped:
            raise HookStopped(running=True) from None
        except ScriptCallTimeout:
            raise HookFailed(
                HookFailure.hook_timed_out, f"it took longer than its {hook.timeout:g} seconds"
            ) from None
        if answer.error is None:
            return actions_from_json(event, answer.value)
        message = str(answer.error.get("message") or "")
        reason = str(answer.error.get("reason") or "")
        if reason == "denied":
            raise PermissionError(message)
        if reason == "not_data":
            raise HookFailed(HookFailure.hook_result_invalid, message)
        kind = str(answer.error.get("type") or reason or "an error")
        raise HookFailed(HookFailure.hook_raised, f"it raised {kind}: {message}")


def _offline(hook: Hook, event: HookEvent) -> None:
    """Refuse for a hook whose script is gone, or say that it was skipped."""

    row = point_of(event.event)
    refuses = hook.offline_refuses and row.fails is WhenItFails.refuse and can_refuse(row, event)
    if not refuses:
        raise HookFailed(
            HookFailure.script_hooks_offline, "it was skipped: its script is not running"
        )
    record_hook_reason(
        HookFailure.script_hooks_offline,
        hook_id=hook.id,
        event=event.event,
        session_id=event.session_id,
        refused=True,
    )
    raise PermissionError(
        f"{HookFailure.script_hooks_offline}: this needs the approval of {hook.id!r}, a check in "
        "the script that started this conversation, and that script is not running any more."
    )


__all__ = ["ScriptTransport"]
