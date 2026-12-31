"""The ``run_code`` kernels: one persistent Python process per ``(session, react scope)``.

A kernel is started on a script's first call in its scope and kept for the next, so
variables and imports persist. It runs the execution runtime's Python
(``CLIO_EXECUTION_PYTHON``, published when the workspace's execution runtime is
prepared) as ``python -I kernel_main.py``, composed by
:func:`sandbox.wrap_confined` with the shell's profile and write roots and the shell's
environment scrub (no CLIO tokens or plugin secrets). Without a prepared runtime it runs the server's own Python
and the trace says so (``code_kernel_server_python``).

Each kernel owns a fresh process group (Job on Windows), so stopping it stops what the
script started. Kernels end when their scope's session closes
(:func:`close_session`), after ``code.idle_minutes`` without a script (the reaper),
when a script is cancelled or its kernel exits (the state is gone; the next script
starts a new kernel), and at process exit. A kernel that replaces a scope's earlier one
(it had stopped, or the workspace or plan mode changed) says why (:attr:`Kernel.replaced`),
so the model is told its variables are gone.

Kernels are started from one long-lived thread (:func:`_spawn`): the ``pdeathsig``
wrapper kills a child when the *thread* that started it exits, and a script's first call
runs on a turn's worker thread, so a kernel started there was killed (SIGKILL) at the end
of its turn and the next turn's script lost its variables (qualification T12).
"""

from __future__ import annotations

import atexit
import collections
import concurrent.futures
import contextvars
import json
import queue
import subprocess
import sys
import threading
import time
from pathlib import Path
from typing import Any

from clio_agent import conf
from clio_agent.runtime import trace

__all__ = [
    "KERNEL_SERVER_PYTHON",
    "Kernel",
    "KernelError",
    "close_all",
    "close_session",
    "kernel_for",
]

#: Typed trace reason: no prepared execution runtime; the kernel runs the server's Python.
KERNEL_SERVER_PYTHON = "code_kernel_server_python"
_MAIN = Path(__file__).with_name("kernel_main.py")


class KernelError(RuntimeError):
    """The kernel could not start, or stopped answering."""


#: One thread that lives as long as the server and starts every kernel (see the module doc).
_SPAWNER = concurrent.futures.ThreadPoolExecutor(max_workers=1, thread_name_prefix="code-spawn")


def _spawn(argv: list[str], **kwargs: Any) -> "subprocess.Popen[bytes]":
    """``subprocess.Popen(argv, **kwargs)`` started from the long-lived spawner thread.

    The kernel's pipes carry UTF-8 JSON lines its reader decodes: they are binary.
    """
    return _SPAWNER.submit(
        lambda: subprocess.Popen[bytes](argv, text=False, **kwargs)  # noqa: S603 - kernel argv
    ).result()


def idle_minutes() -> float:
    """Minutes a kernel waits for its next script before it is stopped."""
    return conf.resolve("code.idle_minutes", env="CLIO_CODE_IDLE_MINUTES", default=30.0, cast=float)


def start_timeout_s() -> float:
    """Seconds a kernel has to start, or to take its tools, before it counts as failed.

    Raises:
        ValueError: The configured timeout is not positive.
    """
    value = conf.resolve(
        "code.start_timeout_s", env="CLIO_CODE_START_TIMEOUT_S", default=60.0, cast=conf.as_float
    )
    if not value > 0:
        raise ValueError(f"code.start_timeout_s must be positive, not {value}")
    return value


def _environment(
    workspace: Path, session_id: str, *, read_only: bool = False
) -> tuple[str, dict[str, str]]:
    from clio_agent.paths import workspace_state_dir  # noqa: PLC0415
    from clio_agent.runtime.execution_environment import shell_environment  # noqa: PLC0415

    # The kernel belongs to one session: its TMPDIR is that session's scratch (TD56).
    # A plan-mode kernel's fence grants only scratch and temp: its uv cache stays there.
    prepared = shell_environment(workspace, session_id=session_id, read_only=read_only)
    python = prepared.get("CLIO_EXECUTION_PYTHON") or ""
    if not python:
        python = sys.executable
        trace.event("CODE", "%s python=%s", KERNEL_SERVER_PYTHON, python)
    from clio_agent.gact.run_sandbox import environment_list  # noqa: PLC0415
    from clio_agent.runtime.command_environment import command_environ  # noqa: PLC0415

    # Host credentials (CLIO's own, a model provider's key, and cloud keys a source may
    # use) stay host-side; a run may list the variables its scripts need.
    visible = command_environ(environment_list(), script=True)
    env = {**visible, **prepared, "PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}
    env["CLIO_AGENT_WORKSPACE_STATE_DIR"] = str(workspace_state_dir(workspace))
    return python, env


class Kernel:
    """One kernel process and its protocol channel."""

    def __init__(self, key: tuple[str, str], workspace: Path, *, read_only: bool = False) -> None:
        self.key = key
        self.workspace = workspace
        #: Plan mode: the kernel may write only its scratch folder and temp.
        self.read_only = read_only
        #: The folders the kernel may write, as its fence was given them (plan mode: only
        #: scratch and temp), and the fence's resolved state: a script's denial is diagnosed
        #: against exactly these (#1905).
        self.write_roots: tuple[Path, ...] = ()
        self.confinement: Any = None
        #: Why this kernel replaced the scope's earlier one (``replaced_dead``,
        #: ``replaced_mode_changed``, ``replaced_workspace_changed``); ``""`` when it did not.
        #: The first script it runs reports it and clears it.
        self.replaced = ""
        self.messages: queue.Queue[dict[str, Any] | None] = queue.Queue()
        self.stderr: collections.deque[str] = collections.deque(maxlen=200)
        self.bound_digest = ""
        #: Digest of each plugin binding the kernel holds now.
        self.bound_bindings: dict[str, str] = {}
        self.last_used = time.monotonic()
        self.lock = threading.Lock()  # one script at a time per kernel
        self.send_lock = threading.Lock()  # results come back from several call threads
        self.process: subprocess.Popen[bytes] | None = None
        self.tree: Any = None
        self.spawn: Any = None
        self.python = ""
        #: Start runs once, outside the registry lock; a script arriving meanwhile waits on
        #: it rather than taking the starting kernel for a dead one and replacing it.
        self._start_lock = threading.Lock()
        self._start_state = "pending"  # "pending", "started" or the KernelError text
        self._used = False
        self._own_processes = 0

    @property
    def starting(self) -> bool:
        """Registered, but its first start has not finished yet."""
        return self._start_state == "pending"

    def ensure_started(self, *, call_ids: tuple[str, ...] = ()) -> None:
        """Start the kernel once; a concurrent caller waits for that start and shares its
        outcome (a failed start raises for every caller, and the next script replaces it)."""
        from clio_agent.gact.approval_wait_timing import track_startup  # noqa: PLC0415

        with self._start_lock:
            if self._start_state == "started":
                return
            if self._start_state != "pending":
                raise KernelError(self._start_state)
            try:
                with track_startup("python_kernel", label="Python kernel", call_ids=call_ids):
                    self.start()
            except KernelError as error:
                self._start_state = str(error) or "the Python kernel did not start"
                raise
            except BaseException:
                self._start_state = "the Python kernel did not start"
                raise
            self._start_state = "started"

    def start(self) -> None:
        from dataclasses import replace  # noqa: PLC0415

        from clio_agent.runtime import egress_origin, sandbox  # noqa: PLC0415
        from clio_agent.runtime.fence_loopback import (  # noqa: PLC0415
            AGENT_OUTSIDE,
            publisher,
            wrap_publishing,
        )
        from clio_agent.runtime.fence_loopback_resolve import shell_identity  # noqa: PLC0415
        from clio_agent.runtime.github_cli_account import handed_folders  # noqa: PLC0415
        from clio_agent.runtime.sandbox_roots import read_only_write_roots  # noqa: PLC0415
        from clio_agent.runtime.task_process_tree import (  # noqa: PLC0415
            TaskProcessTree,
            task_spawn_options,
        )

        python, env = _environment(self.workspace, self.key[0], read_only=self.read_only)
        self.python = python
        self.write_roots = (
            read_only_write_roots()
            if self.read_only
            else sandbox.effective_write_roots(
                sandbox.PROFILE_SHELL, workspace_root=str(self.workspace)
            )
        )
        identity = shell_identity(self.workspace)
        state = sandbox.current_state()
        cmd = python
        # -I ignores PYTHONUTF8, so UTF-8 mode is asked for on the command line:
        # otherwise a Windows kernel prints through cp1252 and a script fails on
        # the first non-ASCII character a tool returns.
        args = ["-I", "-X", "utf8", str(_MAIN)]
        loopback_env: dict[str, str] = {}
        token = ""
        if not self.read_only and not AGENT_OUTSIDE:
            cmd, args, loopback_env, token = wrap_publishing(cmd, args, state, "", identity)
        temp_env: dict[str, str] = {k: env[k] for k in ("TEMP", "TMP") if k in env}
        container_env: dict[str, str] | None = (
            {**temp_env, **loopback_env} if (temp_env or loopback_env) else None
        )
        confined = sandbox.wrap_confined(
            cmd,
            args,
            write_roots=self.write_roots,
            net_policy=sandbox.NET_ALLOW_RECORD,
            profile=sandbox.PROFILE_SHELL,
            pdeathsig=True,
            cwd=self.workspace,
            egress_root=None if self.read_only else self.workspace,
            container_env=container_env,
            handed=handed_folders(),
        )
        if not self.read_only and AGENT_OUTSIDE and confined.result.active:
            wrapped_cmd, wrapped_args, loopback_env, token = wrap_publishing(
                confined.command, confined.args, state, "", identity
            )
            if token:
                confined = replace(confined, command=wrapped_cmd, args=wrapped_args)
        if loopback_env:
            confined = replace(confined, env_overlay={**confined.env_overlay, **loopback_env})
        net_child = str(confined.result.details.get("net_child_id") or "")
        if net_child and not self.read_only:
            egress_origin.serves(net_child, identity)
        if token:
            publisher().label(token, net_child)
        self.confinement = confined.result
        self.spawn = confined
        self.process = _spawn(  # the confined, resolved kernel argv
            [confined.command, *confined.args],
            cwd=str(self.workspace),
            env=confined.launch_env(env),
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            **task_spawn_options(confined.popen_kwargs),
        )
        self.tree = TaskProcessTree(self.process.pid)
        threading.Thread(target=self._read, name="code-kernel-out", daemon=True).start()
        threading.Thread(target=self._drain, name="code-kernel-err", daemon=True).start()
        ready = self.receive(start_timeout_s())
        if not ready or ready.get("type") != "ready":
            self.stop("start_failed")
            raise KernelError(f"the Python kernel did not start: {self.diagnostics()}")
        trace.event("CODE", "kernel started key=%s pid=%s", self.key, ready.get("pid"))
        self._own_processes = self.tree.processes()  # the kernel (and its fence's launcher)

    def leftover_processes(self) -> int | None:
        """How many processes earlier scripts started are running now; ``None`` when the
        tree cannot be counted."""
        try:
            return max(0, self.tree.processes() - self._own_processes)
        except (OSError, AttributeError):
            return None

    def _read(self) -> None:
        assert self.process is not None and self.process.stdout is not None
        for line in self.process.stdout:
            try:
                self.messages.put(json.loads(line))
            except json.JSONDecodeError:
                self.stderr.append(line.decode("utf-8", "replace").rstrip())
        self.messages.put(None)

    def _drain(self) -> None:
        assert self.process is not None and self.process.stderr is not None
        for line in self.process.stderr:
            self.stderr.append(line.decode("utf-8", "replace").rstrip())

    def diagnostics(self) -> str:
        code = self.process.poll() if self.process is not None else None
        tail = "\n".join(list(self.stderr)[-20:])
        return f"exit code {code}; {tail}" if tail else f"exit code {code}"

    def alive(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def send(self, message: dict[str, Any]) -> None:
        if not self.alive() or self.process is None or self.process.stdin is None:
            raise KernelError(f"the Python kernel stopped: {self.diagnostics()}")
        line = (json.dumps(message, default=repr) + "\n").encode("utf-8")
        try:
            with self.send_lock:
                self.process.stdin.write(line)
                self.process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise KernelError(f"the Python kernel stopped: {self.diagnostics()}") from exc

    def receive(self, timeout: float) -> dict[str, Any] | None:
        """The kernel's next message, ``None`` at end of stream; raises ``queue.Empty``."""
        message = self.messages.get(timeout=timeout)
        if message is None:
            self.messages.put(None)  # stay at end of stream for later readers
        return message

    def bind(
        self, table: dict[str, Any], bindings: dict[str, dict[str, str]] | None = None
    ) -> None:
        """Send the stub table and the plugin bindings that changed since the last script."""
        bindings = bindings or {}
        message: dict[str, Any] = {"type": "bind"}
        digest = json.dumps(table, sort_keys=True, default=str)
        if digest != self.bound_digest:
            message["stubs"] = table
        changed = {
            name: spec
            for name, spec in bindings.items()
            if self.bound_bindings.get(name) != spec.get("digest")
        }
        if changed:
            message["bindings"] = changed
        gone = sorted(set(self.bound_bindings) - set(bindings))
        if gone:
            message["unbind"] = gone
        if len(message) == 1:
            return
        self.send(message)
        answer = self.receive(start_timeout_s())
        if not answer or answer.get("type") != "bound":
            raise KernelError(f"the Python kernel did not take its tools: {self.diagnostics()}")
        self.bound_digest = digest
        for name in gone:
            self.bound_bindings.pop(name, None)
        failed = answer.get("failed") or {}
        for name, spec in changed.items():
            if name in failed:
                self.bound_bindings.pop(name, None)
                trace.event("CODE", "kernel_binding_failed name=%s error=%s", name, failed[name])
            else:
                self.bound_bindings[name] = str(spec.get("digest") or "")

    def stop(self, reason: str) -> None:
        """Stop the kernel and everything it started."""
        process, self.process = self.process, None
        if process is None:
            return
        try:
            if self.tree is not None:
                self.tree.terminate()
            process.kill()
            process.wait(timeout=10)
        except (OSError, subprocess.TimeoutExpired):
            trace.event("CODE", "kernel stop incomplete key=%s pid=%s", self.key, process.pid)
        finally:
            if self.tree is not None:
                self.tree.close()
            if self.spawn is not None:
                self.spawn.release()
        for stream in (process.stdin, process.stdout, process.stderr):
            if stream is not None:
                stream.close()
        trace.event("CODE", "kernel stopped key=%s reason=%s", self.key, reason)


_KERNELS: dict[tuple[str, str], Kernel] = {}
#: Scopes whose kernel left with a script moved to a background task: the scope's next
#: kernel says why it is new (``replaced_backgrounded``).
_DETACHED: dict[tuple[str, str], str] = {}
_LOCK = threading.Lock()
_REAPER: threading.Thread | None = None


def _replaced_because(kernel: Kernel, workspace: Path, read_only: bool) -> str:
    """Why a scope's kernel is not reused, for the trace (its state is lost); the first
    word is the typed reason."""
    if not kernel.alive():
        return f"replaced_dead ({kernel.diagnostics()})"[:400]
    if kernel.workspace != workspace:
        return f"replaced_workspace_changed ({kernel.workspace} -> {workspace})"
    return f"replaced_mode_changed (read_only={read_only})"


def _get_or_register_kernel(
    session_id: str,
    scope: str,
    workspace: Path,
    *,
    read_only: bool = False,
) -> tuple[Kernel, bool]:
    """Return ``(kernel, created)`` for ``(session_id, scope)`` under ``_LOCK``."""
    key = (session_id, scope)
    with _LOCK:
        kernel = _KERNELS.get(key)
        if (
            kernel is not None
            and (kernel.alive() or kernel.starting)
            and kernel.workspace == workspace
            and kernel.read_only == read_only
        ):
            kernel.last_used = time.monotonic()
            return kernel, False
        replaced = _DETACHED.pop(key, "")
        if kernel is not None:
            why = _replaced_because(kernel, workspace, read_only)
            kernel.stop(why)
            replaced = why.split(" ", 1)[0]
        kernel = Kernel(key, workspace, read_only=read_only)
        kernel.replaced = replaced
        _KERNELS[key] = kernel
        _start_reaper()
        return kernel, True


def kernel_for(session_id: str, scope: str, workspace: Path, *, read_only: bool = False) -> Kernel:
    """The scope's running kernel, started when there is none (or it died).

    A kernel started in the other mode is replaced: a plan-mode script never runs in a
    kernel that can write the workspace, and its variables do not carry across. A
    replacement carries the typed reason in :attr:`Kernel.replaced`."""
    kernel, _ = _get_or_register_kernel(session_id, scope, workspace, read_only=read_only)
    kernel._used = True
    kernel.ensure_started()
    return kernel


def prewarm_kernel(
    session_id: str,
    scope: str,
    workspace: Path,
    *,
    read_only: bool = False,
    call_ids: tuple[str, ...] = (),
) -> Kernel | None:
    """Start the scope's empty confined kernel on a background thread while approval waits.

    No user or agent code runs until ``kernel.send({"type": "exec", ...})`` after approval.
    Returns the newly created kernel (for cleanup if approval is denied) or ``None`` if a
    matching live/starting kernel already exists.
    """
    kernel, created = _get_or_register_kernel(session_id, scope, workspace, read_only=read_only)
    if not created:
        return None

    ctx = contextvars.copy_context()

    def _start() -> None:
        try:
            ctx.run(kernel.ensure_started, call_ids=call_ids)
        except BaseException:  # noqa: BLE001 - ensure_started records failure for foreground caller
            pass

    threading.Thread(
        target=_start,
        name=f"clio-kernel-prewarm-{session_id[:8]}",
        daemon=True,
    ).start()
    return kernel


def cancel_prewarm(kernel: Kernel | None) -> None:
    """Stop an unused prewarmed kernel off-thread when approval was denied or cancelled."""
    if kernel is None:
        return

    def _cleanup() -> None:
        with kernel._start_lock:
            if kernel._used:
                return
        discard(kernel, "approval_not_granted")

    threading.Thread(
        target=_cleanup,
        name=f"clio-kernel-cancel-{kernel.key[0][:8]}",
        daemon=True,
    ).start()


def detach(kernel: Kernel, reason: str) -> None:
    """Take a running kernel from its scope without stopping it: its script now belongs
    to a background task, which stops it when the script ends. The scope's next script
    starts a new kernel whose :attr:`Kernel.replaced` is ``reason``."""
    with _LOCK:
        if _KERNELS.get(kernel.key) is kernel:
            del _KERNELS[kernel.key]
            _DETACHED[kernel.key] = reason
    trace.event("CODE", "kernel detached key=%s reason=%s", kernel.key, reason)


def discard(kernel: Kernel, reason: str) -> None:
    """Stop a kernel whose state can no longer be trusted (cancelled, exited, settled)."""
    with _LOCK:
        if _KERNELS.get(kernel.key) is kernel:
            del _KERNELS[kernel.key]
    kernel.stop(reason)


def close_session(session_id: str) -> None:
    """Stop every kernel of a session (it closed or was deleted)."""
    with _LOCK:
        doomed = [k for key, k in _KERNELS.items() if key[0] == session_id]
        for kernel in doomed:
            del _KERNELS[kernel.key]
    for kernel in doomed:
        kernel.stop("session_closed")


def close_all() -> None:
    """Stop every kernel (process exit)."""
    with _LOCK:
        doomed = list(_KERNELS.values())
        _KERNELS.clear()
    for kernel in doomed:
        kernel.stop("shutdown")


def reap_idle() -> list[Any]:
    """Stop every kernel idle for longer than ``code.idle_minutes`` and not running."""
    limit = idle_minutes() * 60
    now = time.monotonic()
    with _LOCK:
        idle = [k for k in _KERNELS.values() if now - k.last_used > limit and not k.lock.locked()]
        for kernel in idle:
            del _KERNELS[kernel.key]
    for kernel in idle:
        kernel.stop("idle")
    return idle


def _reap() -> None:
    while True:
        time.sleep(60)
        reap_idle()


def _start_reaper() -> None:
    global _REAPER
    if _REAPER is None or not _REAPER.is_alive():
        _REAPER = threading.Thread(target=_reap, name="code-kernel-reaper", daemon=True)
        _REAPER.start()


atexit.register(close_all)
