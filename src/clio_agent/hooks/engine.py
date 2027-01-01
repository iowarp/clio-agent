"""The hooks of this server: which run for an event, and firing it.

A call site makes the event of its point and calls :func:`fire`. The conversation's plugins
come first, in the order their resolution gives (:func:`clio_agent.plugins.resolve`), then the
entries of ``hooks.json`` by id, then the administrator's. :mod:`clio_agent.hooks._chain` runs
them, and each run is recorded (:mod:`clio_agent.hooks._records`).
"""

from __future__ import annotations

import threading
from collections.abc import Callable, Mapping, Sequence
from enum import StrEnum
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.hooks import HOOK_EVENTS, On
from clio.hooks.events import HookEvent
from clio.hooks.words import HookMode
from clio_agent.hooks import _config
from clio_agent.hooks._chain import run_chain
from clio_agent.hooks._hook import Hook, HookKind
from clio_agent.hooks._mode import HookModes, modes_of
from clio_agent.hooks._observer import Observer
from clio_agent.hooks._outcome import HookOutcome, Taken
from clio_agent.hooks._points import SEMANTIC_EVENT
from clio_agent.hooks._records import keep
from clio_agent.hooks._transports import HookTransport, transports
from clio_agent.plugin_host._caller import CALLING_PLUGIN
from clio_agent.plugins.code import CodeHome, home_in
from clio_agent.plugins.records import Diagnostic

if TYPE_CHECKING:
    from clio_agent.plugins.resolve import Resolution

#: What ``GET /v1/capabilities`` calls this engine.
BACKEND = "declarative"


class Dispatcher:
    """Fires points for conversations."""

    def __init__(
        self,
        hooks: Sequence[Hook] = (),
        *,
        findings: Sequence[Diagnostic] = (),
        by_kind: Mapping[HookKind, HookTransport] | None = None,
    ) -> None:
        """Take the configured ``hooks``; a conversation's plugins bring theirs with it."""

        self.configured = tuple(sorted(hooks, key=lambda hook: (hook.administrators, hook.id)))
        #: What was wrong with entries that were left out.
        self.findings = tuple(findings)
        self._by_kind = transports() if by_kind is None else by_kind
        self._observer = Observer(lambda hook, event: self._run(hook, event, None))

    def hooks_of(self, session_id: str) -> list[Hook]:
        """Every hook of a conversation, in the order they run."""

        return [*plugin_hooks(session_id), *self.configured]

    def runs_on(self, point: On, session_id: str) -> bool:
        """Whether any hook of the conversation can run at ``point``."""

        modes = modes_of(session_id)
        return any(
            hook.runs_on(HOOK_EVENTS[point]) and modes.of(hook) is not HookMode.off
            for hook in self.hooks_of(session_id)
        )

    def fire(
        self,
        point: On,
        payload: HookEvent,
        cancel: threading.Event | None = None,
        *,
        admit: Callable[[Hook, HookEvent], bool] = lambda _hook, _event: True,
        lacks: frozenset[StrEnum] = frozenset(),
        check: Callable[[HookEvent], None] = lambda _event: None,
        routed: Callable[[HookEvent, Taken], HookEvent] = lambda event, _route: event,
        shaped: bool = False,
    ) -> HookOutcome:
        """Run the hooks of the event's conversation at ``point``.

        Args:
            point: The point.
            payload: Its event.
            cancel: Set when the turn is stopped. Without one, Stop on the conversation's turn
                ends the hooks as well.
            admit: Leaves out the hooks it says no to, for the event in the form it then has.
            lacks: What this call site cannot apply (:func:`~clio_agent.hooks._chain.run_chain`).
            check: Raises ``ValueError`` for an event this call site cannot go on with.
            routed: Gives the event the model a route leads to.
            shaped: Only those who judge are asked, about a form somebody else gave it.
        """

        if payload.event != HOOK_EVENTS[point]:
            raise ValueError(f"a {payload.event} event was fired at {point}")
        sid = payload.session_id
        here = [
            hook
            for hook in self.hooks_of(sid)
            if hook.runs_on(payload.event)
            # A call a plugin's code makes does not fire the plugin's own hooks.
            and not (hook.plugin and hook.plugin == CALLING_PLUGIN.get())
        ]

        def wants(hook: Hook, event: HookEvent) -> bool:
            return hook.runs_for(event) and admit(hook, event)

        if not any(wants(hook, payload) for hook in here):
            return HookOutcome(payload)
        outcome = run_chain(
            here,
            payload,
            self._run,
            cancel=cancel or _stop_of(sid),
            mode_of=modes_of(sid).of,
            lacks=lacks,
            check=check,
            wants=wants,
            routed=routed,
            shaped=shaped,
        )
        by_id = {hook.id: hook for hook in here}
        for record in outcome.records:
            keep(record, by_id[record.hook], payload)
        return outcome

    def observe(self, session_id: str, payload: Callable[[], Mapping[str, Any]]) -> None:
        """Show a semantic event to the entries that watch them, without waiting for them.

        ``payload`` is called only when there is one.
        """

        watching = [hook for hook in self.configured if hook.runs_on(SEMANTIC_EVENT)]
        if not watching:
            return
        modes = modes_of(session_id)
        event = HookEvent(SEMANTIC_EVENT, session_id=session_id, payload=dict(payload()))
        for hook in watching:
            if hook.match.matches(event) and modes.of(hook) is not HookMode.off:
                self._observer.put(hook, event)

    def close(self, timeout: float) -> None:
        """The server stops: the hooks that look at events get ``timeout`` seconds more."""

        self._observer.close(timeout)

    def _run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        return self._by_kind[hook.run.kind].run(hook, event, cancel)

    # -- what the server says of its hooks ----------------------------------- #

    def metadata(self) -> dict[str, Any]:
        """For ``GET /v1/capabilities``: the configured entries that can run."""

        active = [hook for hook in self.configured if hook.enabled and hook.is_trusted]
        counts = dict.fromkeys(sorted(_config.KNOWN_EVENTS), 0)
        for hook in active:
            for event in hook.on:
                counts[event] += 1
        return {
            "backend": BACKEND,
            "enabled": True,
            "hook_count": len(active),
            "handler_counts": counts,
            "hook_ids": [hook.id for hook in active],
        }

    def inspect(self, session_id: str = "") -> list[dict[str, Any]]:
        """For ``GET /v1/hooks``: every hook, also those that do not run, in their order.

        With ``session_id``, that conversation's plugin and script hooks are among them.
        """

        from clio_agent.hooks._command_fence import sandbox_row  # noqa: PLC0415 - app layer

        sandbox = sandbox_row()
        modes = modes_of(session_id)
        return [_row(hook, modes, sandbox) for hook in self.hooks_of(session_id)]


def _row(hook: Hook, modes: HookModes, sandbox: dict[str, Any]) -> dict[str, Any]:
    match = hook.match
    mode = modes.of(hook)
    return {
        "id": hook.id,
        "plugin": hook.plugin,
        "title": hook.title,
        "on": sorted(hook.on),
        "may": None if hook.may is None else [str(power) for power in hook.may],
        "match": {
            "tool": match.tool.pattern if match.tool is not None else None,
            "annotations": dict(match.annotations),
            "argsPattern": match.args_pattern.pattern if match.args_pattern is not None else None,
        },
        "run_type": str(hook.run.kind),
        "source": hook.scope or "unknown",
        "source_path": hook.source,
        "trust": hook.trust,
        "fingerprint": hook.fingerprint,
        "enabled": hook.enabled,
        "mode": str(mode),
        "runs": hook.enabled and hook.is_trusted and mode is not HookMode.off,
        "timeout_s": hook.timeout,
        "fail_closed": hook.fail_closed,
        "env": list(hook.env),
        "sandbox": sandbox if hook.configured else None,
    }


def _stop_of(session_id: str) -> threading.Event | None:
    """What says that the conversation's turn is stopped.

    The mark of a turn that was stopped stays until the next one starts, and what fires then is
    about a turn that is over: nothing is left to stop.
    """

    from clio_agent.gact.code_task_context import question_cancel_token  # noqa: PLC0415
    from clio_agent.gact.context import active_app  # noqa: PLC0415

    app = active_app()
    if app is None or not session_id:
        return None
    stop = question_cancel_token(app, session_id)
    return None if stop is None or stop.is_set() else stop


# --------------------------------------------------------------------------- #
# a conversation's plugins
# --------------------------------------------------------------------------- #

_PLUGIN_HOOKS: dict[str, list[Hook]] = {}
_PLUGIN_LOCK = threading.Lock()


def plugin_hooks(session_id: str) -> list[Hook]:
    """The hooks of the plugins the conversation is pinned to, a script's among them."""

    if not session_id:
        return []
    from clio_agent.gact.agents.resolution import (  # noqa: PLC0415 - app layer
        SessionAgentUnavailable,
        session_resolution,
    )
    from clio_agent.gact.context import active_app  # noqa: PLC0415
    from clio_agent.runtime import trace  # noqa: PLC0415

    app = active_app()
    if getattr(getattr(app, "state", None), "plugin_service", None) is None:
        return []
    try:
        resolution = session_resolution(app, session_id)
    except SessionAgentUnavailable as exc:
        trace.event(
            "HOOKS",
            "plugin_hooks_unavailable reason=%s session=%s agent=%s",
            exc.reason,
            session_id,
            exc.ref,
        )
        return []
    with _PLUGIN_LOCK:
        found = _PLUGIN_HOOKS.get(resolution.digest)
        if found is None:
            found = [Hook.of_row(_at_home(row, resolution)) for row in resolution.hooks]
            _PLUGIN_HOOKS[resolution.digest] = found
    return found


def _at_home(row: Mapping[str, Any], resolution: Resolution) -> Mapping[str, Any]:
    """The row of a plugin's function, with the kind of the place its code runs in."""

    if row["kind"] != HookKind.python or home_in(resolution, row["plugin"]) is CodeHome.server:
        return row
    return {**row, "kind": str(HookKind.worker)}


# --------------------------------------------------------------------------- #
# the one this server has
# --------------------------------------------------------------------------- #

_INSTALLED: Dispatcher | None = None


def install(dispatcher: Dispatcher | None) -> None:
    """Make ``dispatcher`` the server's; ``None``: no hooks at all."""

    global _INSTALLED  # noqa: PLW0603 - one per process, as the server is
    _INSTALLED = dispatcher


def installed() -> Dispatcher | None:
    """The server's dispatcher, or ``None``."""

    return _INSTALLED


def close(timeout: float = 2.0) -> None:
    """:meth:`Dispatcher.close` on the server's dispatcher.

    A desktop app that closes gives its whole server about three seconds.
    """

    if _INSTALLED is not None:
        _INSTALLED.close(timeout)


def fire(
    point: On,
    payload: HookEvent,
    cancel: threading.Event | None = None,
    *,
    admit: Callable[[Hook, HookEvent], bool] = lambda _hook, _event: True,
    lacks: frozenset[StrEnum] = frozenset(),
    check: Callable[[HookEvent], None] = lambda _event: None,
    routed: Callable[[HookEvent, Taken], HookEvent] = lambda event, _route: event,
    shaped: bool = False,
) -> HookOutcome:
    """:meth:`Dispatcher.fire` on the server's dispatcher; nothing happens without one."""

    if _INSTALLED is None:
        return HookOutcome(payload)
    return _INSTALLED.fire(
        point,
        payload,
        cancel,
        admit=admit,
        lacks=lacks,
        check=check,
        routed=routed,
        shaped=shaped,
    )


def build_dispatcher(*, cwd: Path | None = None) -> Dispatcher:
    """The dispatcher of the hooks files this server is configured with."""

    from clio_agent import conf, paths  # noqa: PLC0415 - app layer
    from clio_agent.hooks._trust import evaluate_trust  # noqa: PLC0415

    def path(text: str) -> Path | None:
        return Path(text.strip()).expanduser() if text.strip() else None

    only = path(conf.resolve("hooks.config", env="CLIO_HOOKS_CONFIG", default="", cast=conf.as_str))
    store = path(
        conf.resolve(
            "hooks.trust_store", env="CLIO_HOOKS_TRUST_STORE", default="", cast=conf.as_str
        )
    )
    managed = path(
        conf.resolve(
            "hooks.managed_config", env="CLIO_HOOKS_MANAGED_CONFIG", default="", cast=conf.as_str
        )
    )
    user: Path | None
    if only is not None:  # one file in place of the person's and the project's
        user, project = None, only
        beside = only.with_name(f"{only.name}.trust.json")
    else:
        user = paths.user_config_dir() / _config.FILE
        project = paths.workspace_config_path(cwd or Path.cwd(), _config.FILE)
        beside = paths.user_config_dir() / "hooks.trust.json"
    found = _config.discover(
        user=user,
        project=project,
        managed=managed,
        managed_only=conf.resolve(
            "hooks.allow_managed_only",
            env="CLIO_HOOKS_ALLOW_MANAGED_ONLY",
            default=False,
            cast=conf.as_bool,
        ),
    )
    return Dispatcher(evaluate_trust(found.hooks, store=store or beside), findings=found.findings)


__all__ = [
    "BACKEND",
    "Dispatcher",
    "build_dispatcher",
    "close",
    "fire",
    "install",
    "installed",
    "plugin_hooks",
]
