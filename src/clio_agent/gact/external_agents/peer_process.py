"""One peer program that CLIO starts: its fence, its pipes, its last words and its end.

What is said over the pipes is not this module's: :mod:`acp_connection` hands them to the
protocol's SDK.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import signal
import subprocess
import sys
import time
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

import psutil

from clio_agent import paths
from clio_agent.gact.external_agents.lifetime import split_cleanup_exceptions
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.runtime import sandbox, trace
from clio_agent.runtime.command_environment import command_environ
from clio_agent.runtime.sign_ins import coding_agents
from clio_agent.runtime.task_process_tree import TaskProcessTree

logger = logging.getLogger(__name__)

_MAX_STDERR_LINES = 80
_STDIO_LIMIT = 16 * 1024 * 1024
_SHUTDOWN_GRACE_S = 2.5
_KILL_REAP_TIMEOUT_S = 2.0
_EXIT_RACE_WAIT_S = 0.1
_CREATE_SUSPENDED = 0x00000004


def _release_confined_spawn(confined_spawn: sandbox.ConfinedSpawn | None, label: str) -> None:
    if confined_spawn is None:
        return
    try:
        confined_spawn.release()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to release confined spawn for %s: %s", label, exc)


def _close_process_tree(process_tree: TaskProcessTree | None, label: str) -> None:
    if process_tree is None:
        return
    try:
        process_tree.close()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to close process tree for %s: %s", label, exc)


def _kill_windows_descendants(pid: int) -> None:
    try:
        descendants = psutil.Process(pid).children(recursive=True)
    except (psutil.NoSuchProcess, psutil.AccessDenied, OSError):
        return
    for child in reversed(descendants):
        with contextlib.suppress(psutil.NoSuchProcess, psutil.AccessDenied, OSError):
            child.kill()


def _kill_process_tree(
    proc: asyncio.subprocess.Process,
    *,
    process_tree: TaskProcessTree | None = None,
) -> None:
    pid = proc.pid
    if pid is None:
        return
    if sys.platform != "win32":
        try:
            os.killpg(pid, signal.SIGKILL)
            return
        except ProcessLookupError:
            if proc.returncode is not None:
                return
        except OSError as group_exc:
            if proc.returncode is not None:
                return
            try:
                proc.kill()
                return
            except OSError:
                raise group_exc from None
    if process_tree is not None:
        try:
            process_tree.terminate()
            return
        except OSError:
            if proc.returncode is not None:
                return
    if sys.platform == "win32":
        _kill_windows_descendants(pid)
    proc.kill()


async def _force_kill_and_reap(
    proc: asyncio.subprocess.Process,
    *,
    label: str,
    reap_timeout_s: float | None = None,
    process_tree: TaskProcessTree | None = None,
) -> None:
    timeout_s = _KILL_REAP_TIMEOUT_S if reap_timeout_s is None else reap_timeout_s
    if proc.returncode is not None:
        return
    try:
        _kill_process_tree(proc, process_tree=process_tree)
    except (ProcessLookupError, PermissionError, OSError) as exc:
        if proc.returncode is not None:
            return
        try:
            await asyncio.wait_for(proc.wait(), timeout=_EXIT_RACE_WAIT_S)
            return
        except asyncio.TimeoutError:
            if proc.returncode is not None:
                return
            raise ExternalAgentError(
                f"Could not terminate {label} (pid={proc.pid}): {exc}",
                reason="kill_failed",
                pid=proc.pid,
            ) from exc
    try:
        await asyncio.wait_for(proc.wait(), timeout=timeout_s)
    except asyncio.TimeoutError as exc:
        if proc.returncode is not None:
            return
        raise ExternalAgentError(
            f"{label} (pid={proc.pid}) did not exit after kill.",
            reason="kill_failed",
            pid=proc.pid,
        ) from exc


def has_write_fence(state: sandbox.SandboxResult) -> bool:
    """Use the same prerequisite for command discovery and the final spawn plan."""
    return bool(state.active and state.mechanism != sandbox.MECHANISM_NONE)


class PeerProcess:
    """A program in its own process group, with the fence it was started in.

    Attributes:
        answered: Whether it has answered anything yet. A launcher's fence that fails to
            start is told from a program that ends by it.
        detach: What stops the use of the pipes, called when closing begins.
    """

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        label: str = "external-agent",
        confined_spawn: sandbox.ConfinedSpawn | None = None,
        confinement_status: str = "none",
        confinement_mechanism: str = "",
        process_tree: TaskProcessTree | None = None,
    ) -> None:
        self.process = process
        self.label = label
        self._confined_spawn = confined_spawn
        self._process_tree = process_tree
        self.confinement_status = confinement_status
        self.confinement_mechanism = confinement_mechanism
        self.answered = False
        self.detach: Callable[[], Awaitable[None]] | None = None
        self._stderr: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._closed = False
        self._input_ended = False
        self._close_task: asyncio.Task[None] | None = None
        self._fast_close_event: asyncio.Event | None = None
        self.resources = contextlib.AsyncExitStack()
        self._stderr_task = asyncio.create_task(self._read_stderr(), name=f"{label}-stderr")

    @classmethod
    async def spawn(
        cls,
        argv: Sequence[str],
        *,
        cwd: str | None = None,
        env: Mapping[str, str] | None = None,
        inherit_env: bool = True,
        write_roots: Sequence[Path | str] = (),
        egress_root: str | None = None,
        belongs_to: str | None = None,
        confine: bool = True,
        confinement_mechanism: str = "",
        label: str = "external-agent",
    ) -> PeerProcess:
        """Start a peer's program.

        ``env`` is laid over the variables any program needs to start
        (:data:`~clio_agent.runtime.command_environment.BASELINE`). Nothing else of CLIO's
        environment reaches it. With ``inherit_env`` false, ``env`` is all it gets.
        ``belongs_to`` is the workspace of the conversation it works for, which ``cwd`` is not
        where it works in a copy (:func:`.sandbox.wrap_confined`); a check of its own has none.
        """

        if not argv:
            raise ExternalAgentError(f"Empty argv for {label}", reason="spawn_failed")
        merged_env = command_environ(()) if inherit_env else {}
        if env:
            merged_env.update(env)
        spawn_cmd = str(argv[0])
        spawn_args = [str(a) for a in argv[1:]]
        confined_spawn: sandbox.ConfinedSpawn | None = None
        extra_popen: dict[str, Any] = {}
        if confine:
            roots = tuple(Path(p) for p in write_roots if str(p).strip())
            if not roots and cwd:
                roots = (Path(cwd),)
            if roots and sys.platform == "win32":
                # MXC redirects TEMP into the first root's disposable cache, not the peer home.
                roots += (paths.workspace_cache_dir(roots[0]),)
            try:
                plan = sandbox.wrap_confined(
                    spawn_cmd,
                    spawn_args,
                    write_roots=roots,
                    profile=sandbox.PROFILE_SHELL,
                    pdeathsig=True,
                    cwd=cwd,
                    egress_root=egress_root,
                    belongs_to=belongs_to,
                    handed=coding_agents(),  # it signs in with its own, as outside CLIO
                )
            except sandbox.SandboxCompositionError as exc:
                raise ExternalAgentError(
                    str(exc),
                    reason=getattr(exc.__cause__, "reason", "") or "fence_composition_failed",
                ) from exc
            r = plan.result
            trace.event(
                "SANDBOX",
                "external_agent=%s engine=%s rung=%s active=%s reason=%s net_enforcement=%s",
                label,
                Path(spawn_cmd).name,
                r.mechanism,
                r.active,
                r.reason,
                r.details.get("net_enforcement"),
            )
            if not has_write_fence(r):
                plan.release()
                raise ExternalAgentError(
                    (
                        f"Refusing to launch external agent {label} without an active OS write fence "
                        f"({r.reason or 'sandbox_inactive'})"
                    ),
                    reason=r.reason or "sandbox_inactive",
                )
            confined_spawn = plan
            spawn_cmd = plan.command
            spawn_args = list(plan.args)
            merged_env = plan.launch_env(merged_env)
            extra_popen.update(plan.popen_kwargs)
            confinement_status = "active"
            active_mechanism = str(r.mechanism or "")
        else:
            mechanism = confinement_mechanism.strip()
            if not mechanism:
                raise ExternalAgentError(
                    f"Refusing unconfined launch for external agent {label}: no launcher confinement declared",
                    reason="confinement_required",
                )
            trace.event(
                "SANDBOX",
                "external_agent=%s engine=%s rung=%s status=selected_by_launcher",
                label,
                Path(spawn_cmd).name,
                mechanism,
            )
            confinement_status = "selected_by_launcher"
            active_mechanism = mechanism
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": cwd,
            "env": merged_env,
            "limit": _STDIO_LIMIT,
            **extra_popen,
        }
        if sys.platform == "win32":
            existing_flags = int(kwargs.get("creationflags", 0) or 0)
            kwargs["creationflags"] = (
                existing_flags
                | getattr(subprocess, "CREATE_NO_WINDOW", 0)
                | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
                | _CREATE_SUSPENDED
            )
        elif "start_new_session" not in kwargs:
            kwargs["start_new_session"] = True
        try:
            proc = await asyncio.create_subprocess_exec(spawn_cmd, *spawn_args, **kwargs)
        except OSError as exc:
            _release_confined_spawn(confined_spawn, label)
            raise ExternalAgentError(
                f"Failed to start {label}: {exc}",
                reason="spawn_failed",
                argv=list(argv),
            ) from exc
        except BaseException:
            _release_confined_spawn(confined_spawn, label)
            raise
        process_tree: TaskProcessTree | None = None
        try:
            if sys.platform == "win32" and proc.pid is not None:
                process_tree = TaskProcessTree(proc.pid)
            return cls(
                proc,
                label=label,
                confined_spawn=confined_spawn,
                confinement_status=confinement_status,
                confinement_mechanism=active_mechanism,
                process_tree=process_tree,
            )
        except BaseException:
            try:
                if proc.stdin is not None:
                    with contextlib.suppress(OSError):
                        proc.stdin.close()
                await _force_kill_and_reap(proc, label=label, process_tree=process_tree)
            finally:
                _close_process_tree(process_tree, label)
                _release_confined_spawn(confined_spawn, label)
            raise

    @property
    def alive(self) -> bool:
        return not self._closed and self.process.returncode is None

    @property
    def closed(self) -> bool:
        """Whether CLIO is ending it, or has."""
        return self._closed

    def stderr_tail(self, lines: int = 20) -> str:
        return "\n".join(list(self._stderr)[-lines:])

    def _exit_error_reason(self, stderr: str) -> str:
        if self.confinement_status == "selected_by_launcher":
            for raw_line in stderr.splitlines():
                line = raw_line.strip()
                if line.startswith("CLIO_CONFINEMENT_ERROR:"):
                    return "confinement_setup_failed"
                if (
                    self.confinement_mechanism == "wsl_bwrap"
                    and line.startswith("bwrap: ")
                    and not self.answered
                ):
                    return "confinement_setup_failed"
        return "process_exited"

    async def exit_error(self, what: str) -> ExternalAgentError:
        """Why the program no longer answers, with what it last said."""
        if self.process.returncode is None:
            with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
                await asyncio.wait_for(self.process.wait(), timeout=1.0)
        if self.process.returncode is not None:
            await asyncio.wait({self._stderr_task}, timeout=_EXIT_RACE_WAIT_S)
        rc, stderr = self.process.returncode, self.stderr_tail()
        return ExternalAgentError(
            f"{self.label} {what} (exit={rc})",
            reason="connection_closed" if self._closed else self._exit_error_reason(stderr),
            returncode=rc,
            stderr=stderr,
            confinement_status=self.confinement_status,
            confinement_mechanism=self.confinement_mechanism,
        )

    async def exchange(self, line: bytes, *, timeout: float) -> bytes:
        """Say one line and read one, before the pipes are handed to a protocol's SDK."""
        assert self.process.stdin and self.process.stdout
        answer = b""
        with contextlib.suppress(ConnectionError):
            self.process.stdin.write(line + b"\n")
            await self.process.stdin.drain()
            async with asyncio.timeout(timeout):
                answer = await self.process.stdout.readline()
        if not answer:
            raise await self.exit_error("closed its output")
        return answer

    async def _read_stderr(self) -> None:
        stream = self.process.stderr
        if stream is None:
            return
        try:
            while True:
                line = await stream.readline()
                if not line:
                    break
                text = line.decode("utf-8", "replace").rstrip()
                if text:
                    self._stderr.append(text)
        except asyncio.CancelledError:
            return
        except OSError:
            return

    async def end_input(self, timeout: float) -> bool:
        """Close the program's input and wait for it to end on that by itself.

        Its output is still read. :meth:`aclose` has to follow, and terminates what remains.

        Returns:
            Whether it ended within ``timeout`` seconds.
        """
        self._input_ended = True
        if self.process.stdin is not None:
            with contextlib.suppress(OSError):
                self.process.stdin.close()
        with contextlib.suppress(asyncio.TimeoutError):
            await asyncio.wait_for(self.process.wait(), timeout=timeout)
        return self.process.returncode is not None

    async def aclose(self, *, fast: bool = False) -> None:
        task = self._close_task
        if self._closed:
            if task is None or task.done():
                return
            fast_event = self._fast_close_event
            if fast and fast_event is not None:
                fast_event.set()
        else:
            self._closed = True
            fast_event = asyncio.Event()
            if fast:
                fast_event.set()
            self._fast_close_event = fast_event
            task = asyncio.create_task(self._aclose_body(fast=fast, fast_event=fast_event))
            self._close_task = task
        cancelled = False
        while True:
            try:
                await asyncio.shield(task)
                break
            except asyncio.CancelledError:
                if task.cancelled():
                    raise
                cancelled = True
                if fast_event is not None:
                    fast_event.set()
        if cancelled:
            raise asyncio.CancelledError

    async def _close_resources_fast(self) -> None:
        with contextlib.suppress(asyncio.CancelledError):
            await self.resources.__aexit__(asyncio.CancelledError, asyncio.CancelledError(), None)

    async def _close_resources(self, *, fast_event: asyncio.Event) -> None:
        if fast_event.is_set():
            await self._close_resources_fast()
            return
        res_task = asyncio.create_task(self.resources.aclose())
        fast_task = asyncio.create_task(fast_event.wait())
        try:
            done, _ = await asyncio.wait(
                {res_task, fast_task},
                return_when=asyncio.FIRST_COMPLETED,
            )
            if res_task in done:
                res_task.result()
                return
            res_task.cancel()
            try:
                await res_task
            except asyncio.CancelledError:
                pass
        finally:
            if not fast_task.done():
                fast_task.cancel()
            with contextlib.suppress(BaseException):
                await fast_task
            if not res_task.done():
                res_task.cancel()
                with contextlib.suppress(BaseException):
                    await res_task

    async def _aclose_body(self, *, fast: bool, fast_event: asyncio.Event) -> None:
        errors: list[BaseException] = []
        cancelled: asyncio.CancelledError | None = None

        def _collect(exc: BaseException) -> None:
            nonlocal cancelled
            real, cancel_exc = split_cleanup_exceptions(exc)
            errors.extend(real)
            if cancelled is None and cancel_exc is not None:
                cancelled = cancel_exc

        if fast or fast_event.is_set():
            # On fast shutdown/cancel, retire the protected client and its guest concurrently
            # rather than stacking client EOF/term grace ahead of guest cancel grace.
            results = await asyncio.gather(
                self._close_process(fast=True, fast_event=fast_event),
                self._close_resources_fast(),
                return_exceptions=True,
            )
            for result in results:
                if isinstance(result, BaseException):
                    _collect(result)
        else:
            try:
                await self._close_process(fast=False, fast_event=fast_event)
            except BaseException as exc:
                _collect(exc)
            try:
                await self._close_resources(fast_event=fast_event)
            except BaseException as exc:
                _collect(exc)
        if len(errors) == 1:
            raise errors[0]
        if errors:
            raise BaseExceptionGroup(f"{self.label} close failed", errors)
        if cancelled is not None:
            raise cancelled

    async def _wait_for_exit(
        self,
        *,
        normal_timeout_s: float,
        fast_timeout_s: float,
        fast: bool,
        fast_event: asyncio.Event,
    ) -> None:
        if fast or fast_event.is_set():
            await asyncio.wait_for(self.process.wait(), timeout=fast_timeout_s)
            return
        started = time.monotonic()
        wait_task = asyncio.create_task(self.process.wait())
        fast_task = asyncio.create_task(fast_event.wait())
        try:
            done, _ = await asyncio.wait(
                {wait_task, fast_task},
                timeout=normal_timeout_s,
                return_when=asyncio.FIRST_COMPLETED,
            )
            if wait_task in done:
                wait_task.result()
                return
            if fast_task in done:
                remaining = max(0.0, fast_timeout_s - (time.monotonic() - started))
                if remaining > 0.0:
                    done2, _ = await asyncio.wait({wait_task}, timeout=remaining)
                    if wait_task in done2:
                        wait_task.result()
                        return
                raise TimeoutError
            raise TimeoutError
        finally:
            for t in (wait_task, fast_task):
                if not t.done():
                    t.cancel()
                with contextlib.suppress(BaseException):
                    await t

    async def _close_process(
        self,
        *,
        fast: bool = False,
        fast_event: asyncio.Event | None = None,
    ) -> None:
        event = fast_event if fast_event is not None else asyncio.Event()
        detaching: asyncio.Task[None] | None = None
        try:
            if self.detach is not None:
                detaching = asyncio.create_task(self._detach(self.detach))
            if self.process.stdin is not None:
                with contextlib.suppress(OSError):
                    self.process.stdin.close()
            waited = self._input_ended  # :meth:`end_input` gave it that time already
            if self.process.returncode is None and sys.platform == "win32" and not waited:
                # Allow an ACP process to retire its child on EOF before terminating the parent.
                with contextlib.suppress(asyncio.TimeoutError):
                    await self._wait_for_exit(
                        normal_timeout_s=7.0,
                        fast_timeout_s=0.25,
                        fast=fast,
                        fast_event=event,
                    )
            if self.process.returncode is None:
                if self._terminate_tree():
                    try:
                        await self._wait_for_exit(
                            normal_timeout_s=_SHUTDOWN_GRACE_S,
                            fast_timeout_s=0.5,
                            fast=fast,
                            fast_event=event,
                        )
                    except asyncio.TimeoutError:
                        await _force_kill_and_reap(
                            self.process, label=self.label, process_tree=self._process_tree
                        )
                else:
                    await _force_kill_and_reap(
                        self.process, label=self.label, process_tree=self._process_tree
                    )
        finally:
            for task in (detaching, self._stderr_task):
                if task is not None:
                    task.cancel()
                    await asyncio.wait({task})
            _close_process_tree(self._process_tree, self.label)
            self._process_tree = None
            _release_confined_spawn(self._confined_spawn, self.label)
            self._confined_spawn = None

    async def _detach(self, detach: Callable[[], Awaitable[None]]) -> None:
        """Stop using the pipes, and keep the output flowing: a full pipe holds a program up."""
        try:
            await detach()
        except Exception as exc:  # noqa: BLE001 - the program is ended either way
            logger.warning("peer_detach_failed peer=%s error=%s", self.label, exc)
        stream = self.process.stdout
        while stream is not None and await stream.read(65536):
            pass

    def _terminate_tree(self) -> bool:
        pid = self.process.pid
        if pid is None or self.process.returncode is not None:
            return False
        if sys.platform != "win32":
            try:
                os.killpg(pid, signal.SIGTERM)
                return True
            except (ProcessLookupError, PermissionError, OSError):
                if self.process.returncode is not None:
                    return False
        if self._process_tree is not None:
            try:
                self._process_tree.terminate()
                return True
            except OSError:
                if self.process.returncode is not None:
                    return False
        if sys.platform == "win32":
            _kill_windows_descendants(pid)
        try:
            self.process.terminate()
            return True
        except (ProcessLookupError, PermissionError, OSError):
            return False
