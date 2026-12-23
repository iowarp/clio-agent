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
from collections import deque
from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any

from clio_agent.gact.external_agents.types import ExternalAgentError

logger = logging.getLogger(__name__)

NotificationHandler = Callable[[str, dict[str, Any]], Awaitable[None] | None]
RequestHandler = Callable[[str, dict[str, Any]], Awaitable[Any]]

_MAX_STDERR_LINES = 80
_STDIO_LIMIT = 16 * 1024 * 1024
_SHUTDOWN_GRACE_S = 2.5


class JsonRpcClient:
    """Bidirectional NDJSON JSON-RPC 2.0 client owning one child process."""

    def __init__(
        self,
        process: asyncio.subprocess.Process,
        *,
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        label: str = "external-agent",
    ) -> None:
        self.process = process
        self._on_notification = on_notification
        self._on_request = on_request
        self._label = label
        self._next_id = 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._write_lock = asyncio.Lock()
        self._stderr: deque[str] = deque(maxlen=_MAX_STDERR_LINES)
        self._closed = False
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
        on_notification: NotificationHandler | None = None,
        on_request: RequestHandler | None = None,
        label: str = "external-agent",
    ) -> "JsonRpcClient":
        kwargs: dict[str, Any] = {
            "stdin": asyncio.subprocess.PIPE,
            "stdout": asyncio.subprocess.PIPE,
            "stderr": asyncio.subprocess.PIPE,
            "cwd": cwd,
            "env": dict(env) if env is not None else None,
            "limit": _STDIO_LIMIT,
        }
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(
                subprocess, "CREATE_NEW_PROCESS_GROUP", 0
            )
        else:
            kwargs["start_new_session"] = True
        try:
            proc = await asyncio.create_subprocess_exec(*argv, **kwargs)
        except OSError as exc:
            raise ExternalAgentError(
                f"Failed to start {label}: {exc}",
                reason="spawn_failed",
                argv=list(argv),
            ) from exc
        return cls(
            proc,
            on_notification=on_notification,
            on_request=on_request,
            label=label,
        )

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

    async def request(
        self, method: str, params: dict[str, Any] | None = None, *, timeout: float | None = 60.0
    ) -> Any:
        if self._closed or self.process.returncode is not None:
            raise ExternalAgentError(
                f"{self._label} exited before {method}",
                reason="process_exited",
                returncode=self.process.returncode,
                stderr=self.stderr_tail(),
            )
        req_id = self._next_id
        self._next_id += 1
        loop = asyncio.get_running_loop()
        fut: asyncio.Future[Any] = loop.create_future()
        self._pending[req_id] = fut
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
            raise ExternalAgentError(
                f"{self._label} timed out on {method} after {timeout}s",
                reason="rpc_timeout",
                method=method,
                stderr=self.stderr_tail(),
            ) from exc
        except asyncio.CancelledError:
            self._pending.pop(req_id, None)
            raise
        finally:
            self._pending.pop(req_id, None)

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
            self._fail_all(
                ExternalAgentError(
                    f"{self._label} closed stdout (exit={rc})",
                    reason="process_exited",
                    returncode=rc,
                    stderr=self.stderr_tail(),
                )
            )

    def _dispatch(self, msg: dict[str, Any]) -> None:
        has_method = isinstance(msg.get("method"), str)
        has_id = "id" in msg and msg.get("id") is not None
        if not has_method and has_id:
            req_id = msg["id"]
            fut = self._pending.pop(req_id, None)
            if fut is None or fut.done():
                return
            if "error" in msg and msg["error"] is not None:
                err = (
                    msg["error"]
                    if isinstance(msg["error"], dict)
                    else {"message": str(msg["error"])}
                )
                fut.set_exception(
                    ExternalAgentError(
                        str(err.get("message") or "JSON-RPC error"),
                        reason="rpc_error",
                        code=err.get("code"),
                        data=err.get("data"),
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
                        "error": {"code": -32601, "message": f"Method not handled: {method}"},
                    }
                )
            return
        try:
            result = await self._on_request(method, params)
            await self._send({"jsonrpc": "2.0", "id": req_id, "result": result})
        except Exception as exc:  # noqa: BLE001
            code = -32000
            with contextlib.suppress(ExternalAgentError):
                await self._send(
                    {
                        "jsonrpc": "2.0",
                        "id": req_id,
                        "error": {"code": code, "message": str(exc) or type(exc).__name__},
                    }
                )

    async def aclose(self) -> None:
        if self._closed:
            return
        self._closed = True
        for task in list(self._bg_tasks):
            task.cancel()
        if self.process.stdin is not None:
            with contextlib.suppress(OSError):
                self.process.stdin.close()
        if self.process.returncode is None:
            self._terminate_tree()
            try:
                await asyncio.wait_for(self.process.wait(), timeout=_SHUTDOWN_GRACE_S)
            except asyncio.TimeoutError:
                self._kill_tree()
                with contextlib.suppress(asyncio.TimeoutError):
                    await asyncio.wait_for(self.process.wait(), timeout=2.0)
        for reader in (self._stdout_task, self._stderr_task):
            reader.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await reader
        self._fail_all(ExternalAgentError(f"{self._label} closed", reason="connection_closed"))

    def _terminate_tree(self) -> None:
        pid = self.process.pid
        if pid is None:
            return
        if sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGTERM)
                return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            self.process.terminate()

    def _kill_tree(self) -> None:
        pid = self.process.pid
        if pid is None:
            return
        if sys.platform != "win32":
            with contextlib.suppress(ProcessLookupError, PermissionError):
                os.killpg(pid, signal.SIGKILL)
                return
        with contextlib.suppress(ProcessLookupError, PermissionError):
            self.process.kill()
