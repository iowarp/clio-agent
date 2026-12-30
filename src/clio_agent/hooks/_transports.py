"""What runs a hook: one interface, and a transport for each :class:`HookKind`.

A transport gives back what the hook returned, or raises: ``PermissionError`` for a refusal,
:class:`~clio_agent.hooks._chain.HookFailed` when it did not work, and
:class:`~clio_agent.hooks._chain.HookStopped` when ``cancel`` was set first. It keeps the hook's
own time limit.
"""

from __future__ import annotations

import threading
from collections.abc import Mapping
from typing import Any, Protocol

from clio.hooks import HookSpec
from clio.hooks.events import HookEvent
from clio.host import PluginHost, host_parameter
from clio_agent.hooks._call import call_function
from clio_agent.hooks._chain import HookFailed
from clio_agent.hooks._hook import Hook, HookKind
from clio_agent.hooks._outcome import HookFailure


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
        from clio_agent.plugins.loader import load_attribute  # noqa: PLC0415 - app layer

        try:
            found = load_attribute(hook.run.root, hook.run.module, hook.run.attr)
        except Exception as exc:  # noqa: BLE001 - a plugin's module may raise anything
            raise HookFailed(HookFailure.hook_raised, f"it could not be loaded: {exc}") from exc
        return found.function if isinstance(found, HookSpec) else found


class WorkerTransport:
    """A plugin's function, in the plugin's own process.

    The process is the plugin worker's. Until there is one, a hook of this kind says so
    instead of running somewhere it should not.
    """

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        del event, cancel
        raise HookFailed(
            HookFailure.hook_worker_unavailable,
            f"{hook.id} runs in a process of its plugin's own, and this server has none",
        )


def _host_of(hook: Hook, event: HookEvent) -> PluginHost | None:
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
