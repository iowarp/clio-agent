"""The sandbox and the environment a hook's command runs in.

A command of ``hooks.json``, or of an imported Claude Code plugin, is started the way a shell
command of the same conversation is: inside the sandbox, writing only what that conversation
may write (:func:`clio_agent.runtime.sandbox.wrap_confined`). A hook with no conversation is
held to the workspace. Where this machine has no working sandbox, or it is turned off, the hook
runs without one, as a shell command does, and ``hook_unfenced`` says why.

It sees what any program needs to start (:data:`~clio_agent.runtime.command_environment.BASELINE`),
what its protocol defines, and the variables its entry names in ``env``: never the rest of the
server's environment, where the tokens are. A hook that fails for one of these reasons says so
(:func:`explain_failure`).
"""

from __future__ import annotations

import os
import re
import threading
import weakref
from collections.abc import Iterator, Mapping, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.hooks.events import HookEvent
from clio_agent.gact import context as _ctx
from clio_agent.hooks._chain import HookFailed
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure
from clio_agent.hooks._reasons import record_hook_reason

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import ConfinedSpawn

#: Typed reasons (:mod:`clio_agent.hooks._reasons`).
HOOK_UNFENCED = "hook_unfenced"
HOOK_FENCE_FAILED = HookFailure.hook_fence_failed
HOOK_SANDBOX_DENIED = HookFailure.hook_sandbox_denied
HOOK_ENV_WITHHELD = HookFailure.hook_env_withheld

#: A variable a command or an error names: ``$NAME``, ``'NAME'``, or ``A_NAME_LIKE_THIS``.
_NAMED = re.compile(r"\$\{?(\w+)|['\"`](\w+)['\"`]|\b([A-Z][A-Z0-9]*_[A-Z0-9_]+)\b")
#: A declared value shorter than this (``1``, ``true``) is no secret and is left in the text.
_SECRET_MIN_CHARS = 8

#: ``(hook id, why)`` already recorded as unfenced: once per server, not once per event.
_UNFENCED: set[tuple[str, str]] = set()
_UNFENCED_LOCK = threading.Lock()
_SERVER: weakref.ref[Any] | None = None


@dataclass(frozen=True)
class HookSpawn:
    """What to start for one hook: its confined command and the environment it sees."""

    confined: ConfinedSpawn
    env: dict[str, str]
    cwd: Path
    #: The hook's own command line, without the sandbox's launcher.
    line: tuple[str, ...] = ()

    @property
    def argv(self) -> list[str]:
        """The command, behind the sandbox's own launcher where there is one."""

        return [self.confined.command, *self.confined.args]


def serve(app: Any | None) -> None:
    """Say which application this server runs, for a hook fired outside any turn of it.

    ``None`` when it stops: a later hook in this process must not be given its workspaces.
    """

    global _SERVER
    _SERVER = None if app is None else weakref.ref(app)


def _app() -> Any | None:
    return _ctx.active_app() or (_SERVER() if _SERVER is not None else None)


@contextmanager
def _served() -> Iterator[Any | None]:
    """Bind the server's application where the hook was fired without one."""

    app = _app()
    if app is None or _ctx.active_app() is not None:
        yield app
        return
    token = _ctx.set_app(app)
    try:
        yield app
    finally:
        _ctx.reset(token)


def conversation_workspace(event: HookEvent) -> str:
    """The folder of the hook's conversation, else of the workspace its event names, or ``""``."""

    from clio_agent.gact.runtime.tool_session import _tool_workspace_root  # noqa: PLC0415
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

    with _served() as app:
        known = _tool_workspace_root(event.session_id) if app and event.session_id else ""
        workspace_id = str((event.payload or {}).get("workspace_id") or "")
        if app and not known and workspace_id:  # a conversation that was just deleted
            row = app.state.workspaces.get(workspace_id)
            known = str(getattr(row, "root_path", "") or "")
    return known or event.cwd or get_active_tool_workspace_root()


@contextmanager
def _conversation(event: HookEvent) -> Iterator[None]:
    """Bind what decides where the conversation may write, as its shell command has it bound."""

    from clio_agent.gact.node_folders import session_node_folder  # noqa: PLC0415
    from clio_agent.gact.runtime.tool_session import _tree_root  # noqa: PLC0415
    from clio_agent.gact.side_sessions import (  # noqa: PLC0415
        is_read_only_side_session,
    )
    from clio_agent.tools.caller_scope import tool_caller_context  # noqa: PLC0415
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415
    from clio_agent.tools.write_scope import (  # noqa: PLC0415
        tool_read_only_context,
        tool_write_root_context,
    )

    sid = event.session_id
    with ExitStack() as bound:
        app = bound.enter_context(_served())
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        session = sessions.get(sid) if sessions is not None and sid else None
        if sid and sid != _ctx.active_session_id():
            bound.callback(_ctx.reset, _ctx.set_session_id(sid))
        bound.enter_context(tool_workspace_context(event.cwd))
        if session is not None:
            # Its questions about the network go to the person in this conversation.
            bound.enter_context(tool_caller_context(sid, _tree_root(app, sid)))
            bound.enter_context(tool_write_root_context(session_node_folder(app, sid)))
            bound.enter_context(tool_read_only_context(is_read_only_side_session(session)))
        yield


def visible_environment(hook: Hook, protocol: Mapping[str, str]) -> dict[str, str]:
    """What the hook's command sees of the server's environment, with ``protocol`` on top."""

    from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415
    from clio_agent.runtime.github_cli import without_bus_launch  # noqa: PLC0415

    return without_bus_launch({**command_environ(hook.env, script=True), **protocol})


def confine(
    hook: Hook,
    event: HookEvent,
    argv: list[str],
    *,
    env: dict[str, str],
    cwd: Path,
    packages: Path | None = None,
) -> HookSpawn:
    """``argv`` in the sandbox of the hook's conversation (``event.cwd`` is its workspace).

    ``packages`` is the folder of its plugin's npm packages, for it to read.

    Raises:
        HookFailed: The machine has a sandbox and it could not be set up for this command.
            The hook then does not run, as a shell command would not.
    """

    from clio_agent.plugins import shared_sign_ins  # noqa: PLC0415
    from clio_agent.plugins.servers import plugin_data_dir  # noqa: PLC0415
    from clio_agent.runtime import egress_origin, sandbox  # noqa: PLC0415
    from clio_agent.runtime.fence_loopback_resolve import shell_identity  # noqa: PLC0415
    from clio_agent.tools.write_scope import active_tool_read_only  # noqa: PLC0415

    # With no conversation the folder the server runs in is nobody's workspace.
    workspace = Path(event.cwd) if event.cwd else None
    root = workspace or cwd
    try:
        own = (plugin_data_dir(hook.plugin),) if hook.plugin else ()
        with _conversation(event):
            writes = (
                *sandbox.effective_write_roots(
                    sandbox.PROFILE_SHELL, workspace_root=str(workspace) if workspace else None
                ),
                *(() if active_tool_read_only() else own),
            )
            confined = sandbox.wrap_confined(
                argv[0],
                argv[1:],
                write_roots=writes,
                net_policy=sandbox.NET_ALLOW_RECORD,
                profile=sandbox.PROFILE_SHELL,
                cwd=cwd,
                egress_root=workspace,
                handed=own,  # of what plugins keep, only its own
                of_plugin=bool(hook.plugin),
                before_sharing=partial(
                    shared_sign_ins.check, hook.plugin, hook.id.removeprefix(f"{hook.plugin}.")
                )
                if hook.plugin
                else None,
                runs_from=[packages] if packages is not None else (),
                container=_container(hook, argv, root, writes, packages),
            )
    except (sandbox.SandboxCompositionError, OSError) as exc:
        raise HookFailed(
            HOOK_FENCE_FAILED, f"it was not run: its sandbox could not be set up: {exc}"
        ) from exc
    if net_child := str(confined.result.details.get("net_child_id") or ""):
        egress_origin.serves(net_child, shell_identity(root))
    if not confined.result.active:
        _record_unfenced(hook, event, confined.result.reason)
    return HookSpawn(confined=confined, env=confined.launch_env(env), cwd=cwd, line=tuple(argv))


def _container(
    hook: Hook, argv: list[str], root: Path, writes: Sequence[Path], packages: Path | None
) -> Any:
    """What a plugin's hook has in a Windows container of its own; None for a hook of the
    person's, which is theirs, and where there are no containers. A hook that runs Git, or a
    shell that does not start in one, stays in the fence of the shell commands."""

    from clio_agent.runtime import sandbox, windows_containers  # noqa: PLC0415 - import cycle

    state = sandbox.current_state()
    if not hook.plugin or state is None or not windows_containers.usable(state.details):
        return None
    from clio_agent.runtime.read_profiles import plugin_hook_profile  # noqa: PLC0415

    source = Path(hook.source) if hook.source else None
    return plugin_hook_profile(
        source if source is not None and source.exists() else None,
        argv,
        writes,
        root,
        prepared=(packages,) if packages is not None else (),
    )


def _record_unfenced(hook: Hook, event: HookEvent, why: str) -> None:
    with _UNFENCED_LOCK:
        if (hook.id, why) in _UNFENCED:
            return
        _UNFENCED.add((hook.id, why))
    record_hook_reason(HOOK_UNFENCED, hook_id=hook.id, event=event.event, sandbox_reason=why)


def hidden_values(hook: Hook, text: str) -> str:
    """``text`` without the values of the variables ``hook`` declares: each reads ``[NAME]``."""

    for name in hook.env:
        value = os.environ.get(name, "")
        if len(value) >= _SECRET_MIN_CHARS:
            text = text.replace(value, f"[{name}]")
    return text


def boundary(spawn: HookSpawn, hook: Hook, stderr: str) -> str:
    """What the sandbox kept the hook from doing, by its error output; ``""`` for nothing."""

    from clio_agent.runtime import sandbox_diagnosis as diagnosis  # noqa: PLC0415
    from clio_agent.runtime.sandbox_read_denial import KIND_READ_DENIED  # noqa: PLC0415

    found = diagnosis.diagnose_confined(
        spawn.confined.result,
        exit_code=1,
        stderr=stderr,
        command=" ".join([hook.run.command, *hook.run.args]),
        cwd=spawn.cwd,
        seam="script",
        narrowed=False,
    )
    if found is None or not found["paths"]:
        return ""
    paths = ", ".join(found["paths"])
    if found["kind"] == diagnosis.KIND_WRITE_DENIED:
        return (
            f"it could not write outside the workspace ({paths}): a hook writes only where "
            "its conversation may"
        )
    if found["kind"] == KIND_READ_DENIED:
        return f"it could not read {paths}: the read rules keep it from this conversation"
    return f"the sandbox kept it from {paths}"


def _withheld(hook: Hook, env: Mapping[str, str], text: str) -> list[str]:
    """The server's variables that ``text`` names and the hook was not given."""

    named = {name for match in _NAMED.finditer(text) for name in match.groups() if name}
    return sorted(name for name in named if name in os.environ and name not in env)


def explain_failure(spawn: HookSpawn, hook: Hook, stderr: str) -> tuple[str, str]:
    """``(typed reason, sentence)`` when the sandbox or the environment explains a failed hook.

    Both are ``""`` when nothing says so; the hook then simply crashed.
    """

    from clio_agent.runtime import windows_containers  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.windows_containers import Containers  # noqa: PLC0415

    said: list[str] = []
    reason = ""
    if blocked := boundary(spawn, hook, stderr):
        reason = HOOK_SANDBOX_DENIED
        said.append(blocked)
    if spawn.confined.result.details.get("container") == Containers.usable:
        if note := windows_containers.left(spawn.line, stderr):
            reason = reason or HOOK_SANDBOX_DENIED
            said.append(f"{note} From now on CLIO runs this hook in its other fence")
    text = " ".join([hook.run.command, *hook.run.args, stderr])
    if names := _withheld(hook, spawn.env, text):
        reason = reason or HOOK_ENV_WITHHELD
        said.append(_withheld_text(hook, names))
    return reason, "; ".join(said)


def _withheld_text(hook: Hook, names: list[str]) -> str:
    from clio_agent.runtime.command_environment import without_own  # noqa: PLC0415

    own = [name for name in names if name not in without_own(dict.fromkeys(names, ""))]
    others = [name for name in names if name not in own]
    said = []
    if others:
        which = f"variable{'s' if len(others) > 1 else ''} {', '.join(others)}"
        verb = "are" if len(others) > 1 else "is"
        how = f"declare {'them' if len(others) > 1 else 'it'} in the hook's 'env'"
        said.append(f"the {which} {verb} not passed to hooks: {how}")
    if own:
        said.append(f"{', '.join(own)} holds a credential of CLIO's own, which no hook may see")
    return "; ".join(said)


def sandbox_row() -> dict[str, Any]:
    """The sandbox a hook's command gets on this server, for ``GET /v1/hooks``."""

    from clio_agent.runtime import sandbox  # noqa: PLC0415

    state = sandbox.current_state()
    if state is None:
        return {"active": False, "reason": sandbox.REASON_NOT_INSTALLED}
    return {"active": state.active, "reason": state.reason}


__all__ = [
    "HOOK_ENV_WITHHELD",
    "HOOK_FENCE_FAILED",
    "HOOK_SANDBOX_DENIED",
    "HOOK_UNFENCED",
    "HookSpawn",
    "boundary",
    "confine",
    "conversation_workspace",
    "explain_failure",
    "hidden_values",
    "sandbox_row",
    "serve",
    "visible_environment",
]
