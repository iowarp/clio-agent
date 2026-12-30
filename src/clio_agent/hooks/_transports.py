"""What runs a hook: one interface, and a transport for each :class:`HookKind`.

A transport gives back what the hook returned, or raises: ``PermissionError`` for a refusal,
:class:`~clio_agent.hooks._chain.HookFailed` when it did not work, and
:class:`~clio_agent.hooks._chain.HookStopped` when ``cancel`` was set first. It keeps the hook's
own time limit.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

from clio.hooks import HookSpec
from clio.hooks.events import HookEvent
from clio.host import host_parameter
from clio_agent.hooks._actions import actions_from_json
from clio_agent.hooks._call import call_function
from clio_agent.hooks._chain import HookFailed, HookStopped
from clio_agent.hooks._events import event_to_json
from clio_agent.hooks._hook import Hook, HookKind
from clio_agent.hooks._outcome import HookFailure
from clio_agent.hooks._worker import PartFailed, WorkerProblem, WorkerUnavailable
from clio_agent.hooks._worker_messages import ErrorReason, PartKind

if TYPE_CHECKING:
    from clio_agent.plugin_host import ServerHost


class HookTransport(Protocol):
    """Runs hooks of one kind."""

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        """Run ``hook`` on ``event`` and give what it returned."""


class PythonTransport:
    """A plugin's function, in the server's process."""

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        function = self._function(hook)
        host = _host_of(hook, event) if host_parameter(function) else None
        return call_function(function, event, timeout=hook.timeout, cancel=cancel, host=host)

    @staticmethod
    def _function(hook: Hook) -> Any:
        if hook.run.function is not None:
            return hook.run.function
        from clio_agent.plugins.code import load_attribute  # noqa: PLC0415 - app layer

        try:
            found = load_attribute(hook.run.root, hook.run.module, hook.run.attr)
        except Exception as exc:  # noqa: BLE001 - a plugin's module may raise anything
            raise HookFailed(HookFailure.hook_raised, f"it could not be loaded: {exc}") from exc
        return found.function if isinstance(found, HookSpec) else found


class WorkerTransport:
    """A plugin's function, in a process of the plugin's own (:mod:`clio_agent.hooks._workers`)."""

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        from clio_agent.hooks._workers import CallStopped, run_in_worker_now  # noqa: PLC0415

        host = _host_of(hook, event)
        if host is None:
            raise HookFailed(
                HookFailure.hook_worker_unavailable,
                f"{hook.id} runs in a process of its plugin's own, for a conversation of a server",
            )
        try:
            value = run_in_worker_now(
                host,
                PartKind.hook,
                hook.id,
                {"event": event_to_json(event)},
                module=hook.run.module,
                attr=hook.run.attr,
                timeout=hook.timeout,
                stopped=cancel,
            )
        except CallStopped:
            raise HookStopped from None
        except TimeoutError as exc:
            raise HookFailed(HookFailure.hook_timed_out, str(exc)) from exc
        except WorkerUnavailable as gone:
            died = gone.problem is WorkerProblem.plugin_worker_died
            failure = HookFailure.hook_worker_died if died else HookFailure.hook_worker_unavailable
            raise HookFailed(failure, _at(str(gone), gone.where)) from gone
        except PartFailed as failed:
            if failed.reason is ErrorReason.denied:
                raise PermissionError(str(failed)) from failed
            if failed.reason is ErrorReason.not_data:
                raise HookFailed(HookFailure.hook_result_invalid, str(failed)) from failed
            message = f"{failed.code}: {failed}" if failed.code else str(failed)
            raise HookFailed(HookFailure.hook_raised, _at(message, failed.where)) from failed
        return actions_from_json(event, value)


def _at(message: str, where: str) -> str:
    return f"{message} ({where})" if where else message


def _host_of(hook: Hook, event: HookEvent) -> ServerHost | None:
    """What the hook's plugin may use of CLIO; ``None`` with no server or no conversation."""

    from clio_agent.gact.context import active_app  # noqa: PLC0415 - app layer
    from clio_agent.plugin_host import host_for  # noqa: PLC0415

    if active_app() is None or not event.session_id:
        return None
    call = str(getattr(event, "call", ""))
    return host_for(
        hook.plugin, None, event.session_id, call=call, turn=event.turn_id or None, part=hook.id
    )


def transports() -> Mapping[HookKind, HookTransport]:
    """The server's transport for every kind of hook."""

    from clio_agent.hooks._claude_code import ClaudeCodeTransport  # noqa: PLC0415 - app layer
    from clio_agent.hooks._command import CommandTransport  # noqa: PLC0415
    from clio_agent.hooks._script import ScriptTransport  # noqa: PLC0415

    return {
        HookKind.python: PythonTransport(),
        HookKind.worker: WorkerTransport(),
        HookKind.script: ScriptTransport(),
        HookKind.command: CommandTransport(),
        HookKind.claude_code: ClaudeCodeTransport(),
    }


__all__ = ["HookTransport", "PythonTransport", "WorkerTransport", "transports"]
