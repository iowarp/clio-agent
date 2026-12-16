"""Async JSON-RPC 2.0 over stdio subprocess client for ACP agents."""

from __future__ import annotations

import asyncio
import contextlib
import inspect
import json
import logging
import os
import sys
from collections import deque
from collections.abc import Awaitable, Callable, Coroutine, Mapping, Sequence
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio_agent.gact.acp.types import AcpError, extract_acp_error_detail
from clio_agent.runtime import landlock_exec, sandbox, sandbox_acp_seatbelt, trace
from clio_agent.runtime.git_executable import with_bundled_git
from clio_agent.runtime.sandbox_landlock import probe_landlock

logger = logging.getLogger(__name__)
_METHOD_NOT_FOUND = -32601
_REQUEST_CANCELLED = -32800
_RPC_TIMEOUT_S = 120.0
_EXIT_WAIT_S = 2.0
_EOF_EXIT_WAIT_S = 1.0
_CLOSE_WAIT_S = 3.0


def port_carving_state(ports: Sequence[int]) -> sandbox.SandboxResult | None:
    """The fence for a worker that must reach ``ports`` on loopback while CLIO's stay refused."""
    state = sandbox.current_state()
    if ports and sys.platform == "darwin" and state and state.reason != sandbox.REASON_DISABLED:
        try:
            return sandbox_acp_seatbelt.seatbelt_state(state)
        except sandbox_acp_seatbelt.SeatbeltPolicyError as exc:
            raise AcpError(str(exc), reason=exc.reason, details={"platform": "darwin"}) from exc
    if not ports or state is None or not state.active:
        return None
    if state.mechanism in (sandbox.MECHANISM_LANDLOCK, sandbox.MECHANISM_NONE):
        return None
    probe = probe_landlock()
    if not probe.available or probe.abi < landlock_exec.ABI_NET:
        raise AcpError(
            f"the {state.mechanism} fence cannot admit the model proxy port and Landlock "
            f"network rules are unavailable (abi={probe.abi}); use native engine auth",
            reason="loopback_port_carve_unavailable",
            details={"mechanism": state.mechanism, "landlock_abi": probe.abi},
        )
    details = {
        **state.details,
        "net_enforcement": sandbox.NET_ENFORCEMENT_ENV_COOPERATIVE,
        "landlock_abi": probe.abi,
        "rung_override": f"{state.mechanism}_cannot_carve_loopback_port",
    }
    return replace(state, mechanism=sandbox.MECHANISM_LANDLOCK, details=details)


UpdateCallback = Callable[[dict[str, Any]], Awaitable[None] | None]
InboundRequestCallback = Callable[[dict[str, Any]], Awaitable[dict[str, Any]]]
ResponseCallback = Callable[[int, dict[str, Any]], Awaitable[None] | None]


class AcpJsonRpcClient:
    """Async JSON-RPC 2.0 client communicating with an ACP agent over stdio."""

    def __init__(
        self,
        command: str,
        args: Sequence[str] = (),
        *,
        cwd: Path | str | None = None,
        env: Mapping[str, str] | None = None,
        write_roots: Sequence[Path | str] = (),
        confine: bool = True,
        allow_connect_ports: Sequence[int] = (),
        on_update: UpdateCallback | None = None,
        notifications: Mapping[str, UpdateCallback] | None = None,
        on_permission: InboundRequestCallback | None = None,
        on_elicitation: InboundRequestCallback | None = None,
        on_elicitation_complete: UpdateCallback | None = None,
        on_response: ResponseCallback | None = None,
        stdin_preamble: bytes = b"",
    ) -> None:
        self.command, self.args, self._stdin_preamble = command, tuple(args), stdin_preamble
        self.cwd = str(cwd) if cwd is not None else None
        self._env = dict(env) if env is not None else None
        self._write_roots = tuple(Path(p) for p in write_roots)
        self._confine, self._allow_connect_ports = (
            confine,
            tuple(int(p) for p in allow_connect_ports),
        )
        self._notifications = dict(notifications or {})
        if on_update is not None:
            self._notifications["session/update"] = on_update
        if on_elicitation_complete is not None:
            self._notifications["elicitation/complete"] = on_elicitation_complete
        self._on_permission, self._on_elicitation, self._on_response = (
            on_permission,
            on_elicitation,
            on_response,
        )
        self.confined = False
        self._confined_spawn: sandbox.ConfinedSpawn | None = None
        self._process: asyncio.subprocess.Process | None = None
        self._stdout_task: asyncio.Task[None] | None = None
        self._stderr_task: asyncio.Task[None] | None = None
        self._bg_tasks: set[asyncio.Task[None]] = set()
        self._inbound: dict[Any, asyncio.Task[None]] = {}
        self._write_lock, self._next_id = asyncio.Lock(), 1
        self._pending: dict[int, asyncio.Future[Any]] = {}
        self._stderr_tail: deque[str] = deque(maxlen=64)
        self._closed = self._stdout_eof = False

    @property
    def stderr_tail(self) -> tuple[str, ...]:
        return tuple(self._stderr_tail)

    @property
    def is_running(self) -> bool:
        proc = self._process
        return not (self._closed or self._stdout_eof or proc is None or proc.returncode is not None)

    def _prepare_spawn(self) -> tuple[str, list[str], dict[str, str], dict[str, Any]]:
        merged_env = {**os.environ, **(self._env or {})}
        with_bundled_git(merged_env)
        spawn_cmd, spawn_args, extra_kwargs = self.command, list(self.args), {}
        if self._confine:
            try:
                plan = sandbox.wrap_confined(
                    self.command,
                    self.args,
                    write_roots=self._write_roots,
                    profile=sandbox.PROFILE_SHELL,
                    pdeathsig=True,
                    cwd=self.cwd,
                    state=port_carving_state(self._allow_connect_ports),
                    allow_connect_ports=self._allow_connect_ports,
                )
            except sandbox.SandboxCompositionError as exc:
                raise AcpError(
                    str(exc),
                    reason=getattr(exc.__cause__, "reason", "") or "fence_composition_failed",
                ) from exc
            self._confined_spawn = plan
            r, d = plan.result, plan.result.details
            ports, masks = d.get("allow_connect_ports") or (), d.get("mask_paths") or ()
            net = f"carved:{','.join(map(str, ports))}" if ports else d.get("net_enforcement", "-")
            trace.event(
                "SANDBOX",
                "engine=%s rung=%s active=%s reason=%s rung_override=%s masks=%d net=%s mask_paths=%s",
                Path(self.command).name,
                r.mechanism,
                r.active,
                r.reason,
                d.get("rung_override") or "-",
                len(masks),
                net,
                ",".join(masks) or "-",
            )
            self.confined = bool(r.active and r.mechanism != sandbox.MECHANISM_NONE)
            if self.confined:
                spawn_cmd, spawn_args = plan.command, list(plan.args)
                merged_env.update(plan.env_overlay)
                extra_kwargs.update(plan.popen_kwargs)
        return spawn_cmd, spawn_args, merged_env, extra_kwargs

    async def start(self) -> None:
        """Spawn the ACP child process and start stdout/stderr reader tasks."""
        if self._process is not None:
            return
        spawn_cmd, spawn_args, merged_env, extra_kwargs = self._prepare_spawn()
        self._process = await asyncio.create_subprocess_exec(
            spawn_cmd,
            *spawn_args,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            cwd=self.cwd,
            env=merged_env,
            **extra_kwargs,
        )
        if self._stdin_preamble and self._process.stdin is not None:
            self._process.stdin.write(self._stdin_preamble)
            await self._process.stdin.drain()
        self._stdout_task = asyncio.create_task(self._read_stdout(), name="acp-stdout")
        self._stderr_task = asyncio.create_task(self._read_stderr(), name="acp-stderr")

    async def _write_message(self, payload: Mapping[str, Any]) -> None:
        if self._closed or self._process is None or self._process.stdin is None:
            raise AcpError("ACP process stdin is closed", reason="process_closed")
        raw = (json.dumps(payload, separators=(",", ":")) + "\n").encode("utf-8")
        async with self._write_lock:
            self._process.stdin.write(raw)
            await self._process.stdin.drain()

    async def exit_code(self, timeout: float | None = None) -> int | None:
        if self._process is None:
            return None
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(
                self._process.wait(), _EXIT_WAIT_S if timeout is None else timeout
            )
        return self._process.returncode

    def reserve_id(self) -> int:
        req_id = self._next_id
        self._next_id += 1
        return req_id

    async def cancel_request(self, req_id: int | str) -> None:
        """Send an ACP request-scoped ``$/cancel_request`` notification for ``req_id``."""
        if self.is_running:
            await self.notify("$/cancel_request", {"requestId": req_id})

    async def request(
        self,
        method: str,
        params: Mapping[str, Any] | None = None,
        *,
        timeout: float | None = _RPC_TIMEOUT_S,
        req_id: int | None = None,
    ) -> Any:
        """Send a JSON-RPC 2.0 request and await its result."""
        if not self.is_running:
            raise AcpError("ACP process is not running", reason="process_closed")
        req_id = self.reserve_id() if req_id is None else req_id
        future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = future
        payload = {"jsonrpc": "2.0", "id": req_id, "method": method, "params": dict(params or {})}
        try:
            await self._write_message(payload)
            return await (future if timeout is None else asyncio.wait_for(future, timeout=timeout))
        except asyncio.TimeoutError as exc:
            self._pending.pop(req_id, None)
            with contextlib.suppress(AcpError, OSError):
                await self.cancel_request(req_id)
            msg = f"ACP request {method!r} timed out after {timeout}s"
            raise AcpError(msg, reason="request_timeout", method=method, timeout=timeout) from exc
        except asyncio.CancelledError:
            self._pending.pop(req_id, None)
            with contextlib.suppress(AcpError, OSError, asyncio.CancelledError):
                await asyncio.shield(self.cancel_request(req_id))
            raise
        finally:
            self._pending.pop(req_id, None)

    async def notify(self, method: str, params: Mapping[str, Any] | None = None) -> None:
        """Send a JSON-RPC 2.0 notification (no response expected)."""
        if not self.is_running:
            raise AcpError("ACP process is not running", reason="process_closed")
        await self._write_message(
            {"jsonrpc": "2.0", "method": method, "params": dict(params or {})}
        )

    def _fail_pending(self, reason: str, message: str) -> None:
        err = AcpError(message, reason=reason, stderr_tail=list(self._stderr_tail))
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(err)
        self._pending.clear()

    async def _read_stderr(self) -> None:
        assert self._process is not None and self._process.stderr is not None
        while line := await self._process.stderr.readline():
            self._stderr_tail.append(line.decode("utf-8", errors="replace").rstrip())

    async def _read_stdout(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        while line := await self._process.stdout.readline():
            if not (text := line.decode("utf-8", errors="replace").strip()):
                continue
            try:
                msg = json.loads(text)
            except json.JSONDecodeError:
                logger.warning("acp_invalid_json_line length=%d", len(text))
                continue
            if isinstance(msg, dict):
                await self._dispatch_message(msg)
        self._stdout_eof = True
        if not self._closed:
            code = await self.exit_code(timeout=_EOF_EXIT_WAIT_S)
            msg = f"ACP process exited unexpectedly (code={code})"
            if self._stderr_tail:
                msg += f": {extract_acp_error_detail(None, self._stderr_tail)}"
            self._fail_pending("process_exited", msg)

    async def _dispatch_message(self, msg: dict[str, Any]) -> None:
        has_id, method = "id" in msg and msg["id"] is not None, msg.get("method")
        if has_id and method is None:
            req_id = msg["id"]
            if (fut := self._pending.pop(req_id, None)) is None or fut.done():
                return
            if self._on_response is not None:
                await self._settle_callback(self._on_response(req_id, msg))
            if fut.done():
                return
            if (err := msg.get("error")) is not None:
                detail = extract_acp_error_detail(err, self._stderr_tail)
                fut.set_exception(AcpError(detail, reason="rpc_error", error=err))
            else:
                fut.set_result(msg.get("result"))
            return

        raw_params = msg.get("params")
        params: dict[str, Any] = raw_params if isinstance(raw_params, dict) else {}
        if not has_id and isinstance(method, str) and method in self._notifications:
            await self._settle_callback(self._notifications[method](params))
        elif method == "$/cancel_request":
            rid = params.get("requestId")
            if (
                isinstance(rid, (int, str))
                and not isinstance(rid, bool)
                and (task := self._inbound.get(rid)) is not None
            ):
                task.cancel(msg="engine_cancelled_request")
        elif has_id and isinstance(method, str):
            req_id = msg["id"]
            fallback: dict[str, Any]
            if method == "session/request_permission":
                handler, fallback = self._on_permission, {"outcome": {"outcome": "cancelled"}}
            elif method == "elicitation/create":
                handler, fallback = self._on_elicitation, {"action": "cancel"}
            else:
                logger.warning(
                    "acp_unknown_request reason=unknown_acp_request method=%s id=%r", method, req_id
                )
                err = {"code": _METHOD_NOT_FOUND, "message": f"Method not found: {method}"}
                self._spawn_bg(self._write_message({"jsonrpc": "2.0", "id": req_id, "error": err}))
                return
            task = self._spawn_bg(
                self._handle_inbound_request(req_id, method, params, handler, fallback)
            )
            self._inbound[req_id] = task
            task.add_done_callback(lambda _t: self._inbound.pop(req_id, None))

    def _spawn_bg(self, coro: Coroutine[Any, Any, Any]) -> asyncio.Task[Any]:
        async def safe() -> None:
            with contextlib.suppress(AcpError, OSError):
                await coro

        task = asyncio.create_task(safe())
        self._bg_tasks.add(task)
        task.add_done_callback(self._bg_tasks.discard)
        return task

    async def _settle_callback(self, res: Awaitable[None] | None) -> None:
        if inspect.isawaitable(res):
            try:
                await res
            except (RuntimeError, ValueError, OSError) as exc:
                logger.warning("acp_callback_failed: %s", exc)

    async def _handle_inbound_request(
        self,
        req_id: Any,
        method: str,
        params: dict[str, Any],
        handler: InboundRequestCallback | None,
        fallback: dict[str, Any],
    ) -> None:
        reply: dict[str, Any] = {"error": {"code": -32000, "message": f"{method} handler failed"}}
        try:
            reply = {"result": fallback if handler is None else await handler(params)}
        except (AcpError, OSError, RuntimeError, ValueError, LookupError, TypeError) as exc:
            logger.warning(
                "acp_inbound_handler_failed method=%s reason=%s: %s",
                method,
                type(exc).__name__,
                exc,
            )
            reply = {"error": {"code": -32000, "message": str(exc)}}
        except asyncio.CancelledError:
            reply = {"error": {"code": _REQUEST_CANCELLED, "message": "request cancelled"}}
            raise
        finally:
            try:
                await self._write_message({"jsonrpc": "2.0", "id": req_id, **reply})
            except (AcpError, OSError) as exc:
                logger.warning("acp_inbound_reply_failed method=%s: %s", method, exc)

    async def close(self) -> None:
        """Terminate the subprocess, cancel tasks, fail pending futures, and release sandbox."""
        if self._closed:
            return
        self._closed = True
        self._fail_pending("process_closed", "ACP client closed")
        for task in list(self._bg_tasks):
            task.cancel()
        self._bg_tasks.clear()
        if self._process is not None and self._process.returncode is None:
            with contextlib.suppress(ProcessLookupError, OSError):
                self._process.terminate()
            try:
                await asyncio.wait_for(self._process.wait(), timeout=_CLOSE_WAIT_S)
            except asyncio.TimeoutError:
                with contextlib.suppress(ProcessLookupError, OSError):
                    self._process.kill()
                with contextlib.suppress(OSError):
                    await self._process.wait()
        for reader in (self._stdout_task, self._stderr_task):
            if reader is not None and not reader.done():
                reader.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await reader
        self._stdout_task = self._stderr_task = None
        if self._confined_spawn is not None:
            self._confined_spawn.release()
            self._confined_spawn = None
