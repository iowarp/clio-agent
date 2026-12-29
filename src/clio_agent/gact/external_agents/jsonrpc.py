"""Line-delimited JSON-RPC 2.0 client over subprocess stdin/stdout."""

from __future__ import annotations

import asyncio
import contextlib
import json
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

from clio_agent import paths
from clio_agent.gact.external_agents.lifetime import split_cleanup_exceptions
from clio_agent.gact.external_agents.types import ExternalAgentError
from clio_agent.runtime import sandbox, trace

logger = logging.getLogger(__name__)

NotificationHandler = Callable[[str, dict[str, Any]], Awaitable[None] | None]
RequestHandler = Callable[[int | str, str, dict[str, Any]], Awaitable[Any]]

_MAX_STDERR_LINES = 80
_STDIO_LIMIT = 16 * 1024 * 1024
_SHUTDOWN_GRACE_S = 2.5
_KILL_REAP_TIMEOUT_S = 2.0
_EXIT_RACE_WAIT_S = 0.1


_METHOD_NOT_FOUND = -32601
_INTERNAL_ERROR = -32603


class MethodNotFound(ExternalAgentError):
    """Raised by a request handler for a method it does not have."""

    def __init__(self, method: str) -> None:
        super().__init__(f"Method not found: {method}", reason="method_not_found", method=method)


def _release_confined_spawn(confined_spawn: sandbox.ConfinedSpawn | None, label: str) -> None:
    if confined_spawn is None:
        return
    try:
        confined_spawn.release()
    except Exception as exc:  # noqa: BLE001
        logger.warning("Failed to release confined spawn for %s: %s", label, exc)


def _kill_process_tree(proc: asyncio.subprocess.Process) -> None:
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
    proc.kill()


async def _force_kill_and_reap(
    proc: asyncio.subprocess.Process,
    *,
    label: str,
    reap_timeout_s: float | None = None,
) -> None:
    timeout_s = _KILL_REAP_TIMEOUT_S if reap_timeout_s is None else reap_timeout_s
    if proc.returncode is not None:
        return
    try:
        _kill_process_tree(proc)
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


class JsonRpcClient:
    """Bidirectional NDJSON JSON-RPC 2.0 client owning one child process."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        label: str = "external-agent",
        confined_spawn: sandbox.ConfinedSpawn | None = None,
        confined: bool = False,
        confinement_status: str = "none",
        confinement_mechanism: str = "",
    ) -> None:
        self.process = process
        self._on_notification = on_notification
        self._on_request = on_request
        self._label = label
        self._confined_spawn = confined_spawn
        self.confined = confined
        self.confinement_status = confinement_status
        self.confinement_mechanism = confinement_mechanism
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._pending_methods: dict[int, str] = {}
        self._write_lock = asyncio.Lock()
        self._stderr: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._closed = False
        self._input_ended = False
        self._close_task: asyncio.Task[None] | None = None
        self._fast_close_event: asyncio.Event | None = None
        self.resources = contextlib.AsyncExitStack()
        self._bg_tasks: set[asyncio.Task[Any]] = set()
        self._stdout_task = asyncio.create_task(self._read_stdout(), name=f"{label}-stdout")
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
        confine: bool = True,
        confinement_mechanism: str = "",
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        label: str = "external-agent",
    ) -> "JsonRpcClient":
        if not argv:
            raise ExternalAgentError(f"Empty argv for {label}", reason="spawn_failed")
        merged_env = dict(os.environ) if inherit_env else {}
        if env:
            merged_env.update(env)
        spawn_cmd = str(argv[0])
        spawn_args = [str(a) for a in argv[1:]]
        confined_spawn: sandbox.ConfinedSpawn | None = None
        is_confined = False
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
            is_confined = has_write_fence(r)
            if not is_confined:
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
            is_confined = True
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
        try:
            return cls(
                proc,
                on_notification=on_notification,
                on_request=on_request,
                label=label,
                confined_spawn=confined_spawn,
                confined=is_confined,
                confinement_status=confinement_status,
                confinement_mechanism=active_mechanism,
            )
        except BaseException:
            try:
                if proc.stdin is not None:
                    with contextlib.suppress(OSError):
                        proc.stdin.close()
                await _force_kill_and_reap(proc, label=label)
            finally:
                _release_confined_spawn(confined_spawn, label)
            raise

    @property
    def alive(self) -> bool:
        return not self._closed and self.process.returncode is None

    def stderr_tail(self, lines: int = 20) -> str:
        return "\n".join(list(self._stderr)[-lines:])

    async def _send(self, payload: dict[str, Any]) -> None:
        if self._closed or self.process.stdin is None:
            raise ExternalAgentError(
                f"{self._label} connection is closed", reason="connection_closed"
            )
        encoded = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            try:
                self.process.stdin.write(encoded)
                await self.process.stdin.drain()
            except (BrokenPipeError, ConnectionResetError, OSError) as exc:
                raise ExternalAgentError(
                    f"Writing to {self._label} failed: {exc}",
                    reason="write_failed",
                    stderr=self.stderr_tail(),
                ) from exc

    def _exit_error_reason(self, stderr: str) -> str:
        if self.confinement_status == "selected_by_launcher":
            for raw_line in stderr.splitlines():
                line = raw_line.strip()
                if line.startswith("CLIO_CONFINEMENT_ERROR:"):
                    return "confinement_setup_failed"
                if (
                    self.confinement_mechanism == "wsl_bwrap"
                    and line.startswith("bwrap: ")
                    and self._next_id <= 2
                ):
                    return "confinement_setup_failed"
        return "process_exited"

    async def request(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = 60.0
    ) -> Any:
        if self._closed or self.process.returncode is not None:
            stderr = self.stderr_tail()
            raise ExternalAgentError(
                f"{self._label} exited before {method}",
                reason=self._exit_error_reason(stderr),
                returncode=self.process.returncode,
                stderr=stderr,
                confinement_status=self.confinement_status,
                confinement_mechanism=self.confinement_mechanism,
            )
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
        self._pending_methods[req_id] = method
        msg: dict[str, Any] = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            msg["params"] = params
        try:
            await self._send(msg)
            if timeout is None:
                return await fut
            return await asyncio.wait_for(fut, timeout=timeout)
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            self._pending_methods.pop(req_id, None)
            raise ExternalAgentError(
                f"{self._label} timed out on {method} after {timeout}s",
                reason="rpc_timeout",
                method=method,
                stderr=self.stderr_tail(),
            ) from exc
        except asyncio.CancelledError:
            self._pending.pop(req_id, None)
            self._pending_methods.pop(req_id, None)
            raise
        finally:
            self._pending.pop(req_id, None)
            self._pending_methods.pop(req_id, None)

    async def notify(self, method: str, params: dict[str, Any] | None = None) -> None:
        msg: dict[str, Any] = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        await self._send(msg)

    def _fail_all(self, exc: Exception) -> None:
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(exc)
        self._pending.clear()
        self._pending_methods.clear()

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

    async def _read_stdout(self) -> None:
        stream = self.process.stdout
        if stream is None:
            return
        try:
            while True:
                raw = await stream.readline()
                if not raw:
                    break
                text = raw.decode("utf-8", "replace").strip()
                if not text:
                    continue
                try:
                    msg = json.loads(text)
                except ValueError:
                    logger.debug("%s non-json stdout line: %s", self._label, text[:200])
                    continue
                if not isinstance(msg, dict):
                    continue
                self._dispatch(msg)
        except asyncio.CancelledError:
            return
        except Exception as exc:  # noqa: BLE001
            self._fail_all(
                ExternalAgentError(
                    f"{self._label} stdout reader failed: {exc}",
                    reason="reader_failed",
                    stderr=self.stderr_tail(),
                )
            )
            return
        finally:
            rc = self.process.returncode
            if rc is None:
                with contextlib.suppress(asyncio.TimeoutError, ProcessLookupError):
                    rc = await asyncio.wait_for(self.process.wait(), timeout=1.0)
            stderr = self.stderr_tail()
            self._fail_all(
                ExternalAgentError(
                    f"{self._label} closed stdout (exit={rc})",
                    reason=self._exit_error_reason(stderr),
                    returncode=rc,
                    stderr=stderr,
                    confinement_status=self.confinement_status,
                    confinement_mechanism=self.confinement_mechanism,
                )
            )

    def _dispatch(self, msg: dict[str, Any]) -> None:
        has_method = isinstance(msg.get("method"), str)
        has_id = "id" in msg and msg.get("id") is not None
        if not has_method and has_id:
            req_id = msg["id"]
            fut = self._pending.pop(req_id, None)
            method = self._pending_methods.pop(req_id, "")
            if fut is None or fut.done():
                return
            if "error" in msg and msg["error"] is not None:
                err = (
                    msg["error"]
                    if isinstance(msg["error"], dict)
                    else {"message": str(msg["error"])}
                )
                err_details: dict[str, Any] = {
                    "code": err.get("code"),
                    "data": err.get("data"),
                }
                if method:
                    err_details["method"] = method
                fut.set_exception(
                    ExternalAgentError(
                        str(err.get("message") or "JSON-RPC error"),
                        reason="rpc_error",
                        **err_details,
                    )
                )
            else:
                fut.set_result(msg.get("result"))
            return
        if has_method and has_id:
            raw_params = msg.get("params")
            req_params: dict[str, Any] = dict(raw_params) if isinstance(raw_params, dict) else {}
            task = asyncio.create_task(
                self._handle_incoming_request(msg["id"], msg["method"], req_params)
            )
            self._bg_tasks.add(task)
            task.add_done_callback(self._bg_tasks.discard)
            return
        if has_method and self._on_notification is not None:
            raw_notif = msg.get("params")
            params: dict[str, Any] = dict(raw_notif) if isinstance(raw_notif, dict) else {}
            res = self._on_notification(msg["method"], params)
            if asyncio.iscoroutine(res):
                task = asyncio.create_task(res)
                self._bg_tasks.add(task)
                task.add_done_callback(self._bg_tasks.discard)

    async def _handle_incoming_request(
        self, req_id: Any, method: str, params: dict[str, Any]
    ) -> None:
        if self._on_request is None:
            with contextlib.suppress(ExternalAgentError):
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {
                            "code": _METHOD_NOT_FOUND,
                            "message": f"Method not found: {method}",
                        },
                    }
                )
            return
        try:
            result = await self._on_request(req_id, method, params)
            await self._send({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:  # noqa: BLE001
            # Not a code of its own (-32000 and up): the protocol gives those a meaning.
            code = _METHOD_NOT_FOUND if isinstance(exc, MethodNotFound) else _INTERNAL_ERROR
            with contextlib.suppress(ExternalAgentError):
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": code, "message": str(exc) or type(exc).__name__},
                    }
                )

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
            raise BaseExceptionGroup(f"{self._label} close failed", errors)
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
        try:
            for task in list(self._bg_tasks):
                task.cancel()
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
                        await _force_kill_and_reap(self.process, label=self._label)
                else:
                    await _force_kill_and_reap(self.process, label=self._label)
        finally:
            for reader in (self._stdout_task, self._stderr_task):
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
            _release_confined_spawn(self._confined_spawn, self._label)
            self._confined_spawn = None
            self._fail_all(ExternalAgentError(f"{self._label} closed", reason="connection_closed"))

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
        try:
            self.process.terminate()
            return True
        except (ProcessLookupError, PermissionError, OSError):
            return False

    def _kill_tree(self) -> None:
        _kill_process_tree(self.process)
