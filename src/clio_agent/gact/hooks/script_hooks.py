"""Run a script's own hook in the script (``hooks = [...]`` on an ``Agent`` class).

To the dispatcher it is a hook like any other: matched, ordered, merged and audited the
same way. Its function runs in the script (:mod:`clio_agent.gact.script_calls`), with the
fields of the :class:`clio.HookEvent` a plugin's hook gets.

When the script is not running, the hook declares what happens (``offline``):

- ``refuse``: what it was asked about does not happen, with the typed reason
  ``script_hooks_offline``. Only an event that can be refused does this.
- ``skip``: it goes on without the hook. The hook's audit record says
  ``script_hooks_offline``.

There is no time limit while the script is there: a hook may run a test suite. Stopping the
turn ends the wait.
"""

from __future__ import annotations

import threading

from pydantic_core import to_jsonable_python

from clio_agent.gact import context as _ctx
from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.hooks.adapters import HookAdapter
from clio_agent.gact.hooks.config import HookEntry
from clio_agent.gact.hooks.events import PRE_TOOL_USE, is_deny_capable
from clio_agent.gact.hooks.plugin_hooks import decision_from, hook_event
from clio_agent.gact.hooks.wire import (
    HookCancelled,
    HookDecision,
    HookEnvelope,
    HookInfraError,
    record_hook_reason,
)
from clio_agent.gact.script_calls import ScriptCallStopped, ScriptOffline, script_calls

SCRIPT_HOOKS_OFFLINE = "script_hooks_offline"


class ScriptHookAdapter(HookAdapter):
    """The transport of a hook whose function is in the script that runs the agent."""

    def invoke(
        self,
        entry: HookEntry,
        envelope: HookEnvelope,
        *,
        cancel_event: threading.Event | None = None,
    ) -> HookDecision:
        app = _ctx.active_app()
        if app is None:  # never: the entry came from this app's session
            raise HookInfraError("hook_crashed", f"hook {entry.id!r} has no app", hook_id=entry.id)
        event = to_jsonable_python(hook_event(envelope), fallback=str)
        stopped = cancel_event or question_cancel_token(app, envelope.session_id)
        try:
            answer = script_calls(app).call(
                envelope.session_id, "hook", entry.id, {"event": event}, stopped=stopped
            )
        except ScriptOffline:
            return self._offline(entry, envelope)
        except ScriptCallStopped:
            if envelope.hook_event_name == PRE_TOOL_USE:
                return HookDecision(
                    decision="deny",
                    reason="The turn was stopped before the script's hook answered.",
                    hook_id=entry.id,
                )
            if cancel_event is not None:  # the caller tears its turn down on this
                raise HookCancelled(entry.id, invocation_started=True) from None
            raise HookInfraError(
                "hook_cancelled", f"hook {entry.id!r}: the turn was stopped", hook_id=entry.id
            ) from None
        except RuntimeError as exc:
            raise HookInfraError(
                "hook_crashed", f"hook {entry.id!r}: {exc}", hook_id=entry.id
            ) from exc
        if answer.error is None:
            return decision_from(answer.value, entry.id)
        message = str(answer.error.get("message") or "")
        if answer.error.get("reason") == "denied":
            return HookDecision(
                decision="deny", reason=message or "denied by hook", hook_id=entry.id
            )
        kind = str(answer.error.get("type") or answer.error.get("reason") or "error")
        raise HookInfraError(
            "hook_crashed", f"hook {entry.id!r} raised {kind}: {message}", hook_id=entry.id
        )

    @staticmethod
    def _offline(entry: HookEntry, envelope: HookEnvelope) -> HookDecision:
        refuses = entry.run.command == "refuse" and is_deny_capable(envelope.hook_event_name)
        record_hook_reason(
            SCRIPT_HOOKS_OFFLINE,
            hook_id=entry.id,
            event=envelope.hook_event_name,
            session_id=envelope.session_id,
            refused=refuses,
        )
        if not refuses:
            raise HookInfraError(
                SCRIPT_HOOKS_OFFLINE,
                f"hook {entry.id!r} was skipped: its script is not running",
                hook_id=entry.id,
            )
        return HookDecision(
            decision="deny",
            reason=(
                f"{SCRIPT_HOOKS_OFFLINE}: this needs the approval of {entry.id!r}, a check in the "
                "script that started this conversation, and that script is not running any more."
            ),
            hook_id=entry.id,
        )


__all__ = ["SCRIPT_HOOKS_OFFLINE", "ScriptHookAdapter"]
