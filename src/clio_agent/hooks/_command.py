"""A program as a hook: the event on its stdin, its answer in its exit code and stdout.

Exit 0 goes on, with the answer it printed, if any. Exit 2 refuses, and what it wrote to
stderr is the reason the agent reads. Any other exit is a failure of the hook, never a refusal.

The program runs in the conversation's sandbox (:mod:`clio_agent.hooks._command_fence`),
without the server's environment and without a terminal. A limit it passes, or a stopped turn,
ends it with every process it started.
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import replace
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio.hooks.events import HookEvent
from clio_agent.hooks import _command_fence as fence
from clio_agent.hooks._chain import HookFailed, HookStopped
from clio_agent.hooks._hook import Hook
from clio_agent.hooks._outcome import HookFailure
from clio_agent.hooks._reasons import record_hook_reason
from clio_agent.hooks._wire import envelope, read_answer

if TYPE_CHECKING:
    from clio_agent.plugins.npm_programs import NpmForPrograms
    from clio_agent.runtime.task_process_tree import TaskProcessTree

_POLL_S = 0.05


class CommandTransport:
    """Programs of ``hooks.json``."""

    def run(self, hook: Hook, event: HookEvent, cancel: threading.Event | None) -> Any:
        if workspace := fence.conversation_workspace(event):
            event = replace(event, cwd=workspace)
        # A payload may hold a value JSON has no form for: its text stands for it.
        given = json.dumps(self.body(hook, event), default=str)
        env = fence.visible_environment(hook, self.protocol_environment(hook, event))
        # Looked up here: behind the sandbox's launcher a missing program is only an exit code.
        program = shutil.which(hook.run.command, path=env.get("PATH"))
        if program is None:
            raise HookFailed(
                HookFailure.hook_missing_binary, f"there is no program {hook.run.command!r}"
            )
        argv = [program, *hook.run.args]
        packages = None
        if hook.npm:
            # Before its time limit begins: the first use of a plugin fetches them.
            npm = _npm(hook)
            env, packages = {**env, **npm.environment(env)}, npm.folder
        folder = self.working_folder(event)
        spawn = fence.confine(hook, event, argv, env=env, cwd=folder, packages=packages)
        try:
            code, stdout, stderr = _run(hook, spawn, given, cancel)
        finally:
            spawn.confined.release()
        return self._read(hook, event, spawn, code, stdout, fence.hidden_values(hook, stderr))

    def _read(
        self,
        hook: Hook,
        event: HookEvent,
        spawn: fence.HookSpawn,
        code: int,
        stdout: str,
        stderr: str,
    ) -> Any:
        if code == 2:
            raise PermissionError(stderr.strip() or f"hook {hook.id!r} refused it")
        if code != 0:
            cause, why = fence.explain_failure(spawn, hook, stderr)
            said = f"{why}. It said: " if why else ""
            raise HookFailed(
                HookFailure(cause) if cause else HookFailure.hook_crashed,
                f"it exited {code}: {said}{stderr.strip()[-500:]}",
            )
        if blocked := fence.boundary(spawn, hook, stderr):
            # It went on after a write the sandbox stopped: its answer stands, but what it
            # meant to write is not there.
            record_hook_reason(
                fence.HOOK_SANDBOX_DENIED, hook_id=hook.id, event=event.event, error=blocked
            )
        answer = read_answer(stdout, hook_id=hook.id, event=event.event)
        return None if answer is None else self.answer(answer, hook, event)

    # -- what a dialect says differently ------------------------------------- #

    def body(self, hook: Hook, event: HookEvent) -> dict[str, Any]:
        """The JSON the program reads."""

        return envelope(event, hook.id)

    def protocol_environment(self, hook: Hook, event: HookEvent) -> dict[str, str]:
        """The variables this wire defines; an entry's own are its ``env``."""

        del hook, event
        return {}

    def working_folder(self, event: HookEvent) -> Path:
        """Where the program starts: the server's folder, which its relative paths (and the
        trusted fingerprint of what they name) are read against."""

        del event
        return Path.cwd()

    def answer(self, given: Mapping[str, Any], hook: Hook, event: HookEvent) -> Any:
        """The program's answer in CLIO's form."""

        del hook, event
        return given


def _npm(hook: Hook) -> NpmForPrograms:
    """The npm packages of the plugin whose hook it is."""

    from clio_agent.plugins.environment_errors import PluginPackagesError  # noqa: PLC0415
    from clio_agent.tools.plugin_npm import npm_of_program  # noqa: PLC0415 - heavy

    try:
        return npm_of_program(hook.npm, hook.run.command)
    except (PluginPackagesError, OSError) as exc:
        raise HookFailed(
            HookFailure.hook_packages_missing, f"its npm packages are not there: {exc}"
        ) from exc


def _run(
    hook: Hook, spawn: fence.HookSpawn, given: str, cancel: threading.Event | None
) -> tuple[int, str, str]:
    """Start the program, give it the event and wait for it and everything it started."""

    from clio_agent.runtime.task_process_tree import (  # noqa: PLC0415 - app layer
        TaskProcessTree,
        task_spawn_options,
    )

    options = task_spawn_options({**spawn.confined.popen_kwargs, **_no_terminal()})
    try:
        process = subprocess.Popen(  # noqa: S603 - a list, never a shell; an operator named it
            spawn.argv,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            cwd=str(spawn.cwd),
            env=spawn.env,
            **options,
        )
    except OSError as exc:  # no memory, no handles
        raise HookFailed(
            HookFailure.hook_spawn_failed, f"it could not be started: {type(exc).__name__}: {exc}"
        ) from exc
    try:
        tree = TaskProcessTree(process.pid)
    except BaseException:
        process.kill()
        process.wait()
        raise
    try:
        stdout, stderr = _wait(hook, process, tree, given, cancel)
        return process.returncode, stdout, stderr
    except BaseException:
        tree.terminate()
        with suppress(ValueError):  # its pipes were read to the end already
            process.communicate()
        while tree.active():
            time.sleep(_POLL_S)
        raise
    finally:
        tree.close()


def _wait(
    hook: Hook,
    process: subprocess.Popen[str],
    tree: TaskProcessTree,
    given: str,
    cancel: threading.Event | None,
) -> tuple[str, str]:
    """What the program printed, once it and its processes are over.

    ``communicate`` cannot be interrupted, so it runs on a thread of its own while this one
    looks at the clock and at ``cancel``.
    """

    said: dict[str, Any] = {}

    def talk() -> None:
        try:
            said["out"] = process.communicate(input=given)
        except BaseException as exc:  # noqa: BLE001 - raised again where it is waited for
            said["raised"] = exc

    talker = threading.Thread(target=talk, name="clio-hook-pipes", daemon=True)
    talker.start()
    deadline = None if hook.timeout is None else time.monotonic() + hook.timeout
    try:
        while talker.is_alive() or tree.active():
            if cancel is not None and cancel.is_set():
                raise HookStopped
            if deadline is not None and time.monotonic() >= deadline:
                raise HookFailed(
                    HookFailure.hook_timed_out, f"it took longer than its {hook.timeout:g} seconds"
                )
            if talker.is_alive():
                talker.join(_POLL_S)
            else:
                time.sleep(_POLL_S)
    except BaseException:
        # The pipes have one reader at a time: this one ends before the caller drains them.
        tree.terminate()
        talker.join()
        raise
    if "raised" in said:
        raise said["raised"]
    stdout, stderr = said["out"]
    return stdout or "", stderr or ""


def _no_terminal() -> dict[str, Any]:
    """What keeps the program off the server's terminal."""

    if sys.platform == "win32":
        return {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
    return {"start_new_session": True}


__all__ = ["CommandTransport"]
