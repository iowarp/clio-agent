"""One fenced PTY shell per session: a Code thread's in its worktree, a conversation's in
its workspace root.

The shell runs under the same OS write fence as the thread's ACP worker
(:func:`clio_agent.runtime.sandbox.wrap_confined`, territory = the worktree plus the
thread's :func:`~clio_agent.gact.code_git.commit_fence`), so a person's commit writes the
thread's own object store and branch ref, and CLIO absorbs those objects as it does an
engine's. Output is
kept in a bounded scrollback that a newly connected viewer receives first, then live.
The terminal outlives a disconnected viewer; it ends when the shell exits, when the
thread is deleted, or when the server stops.
"""

from __future__ import annotations

import asyncio
import contextlib
import errno
import logging
import os
import shutil
import signal
import struct
import sys
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import psutil

from clio_agent import paths
from clio_agent.gact.acp.jsonrpc_client import port_carving_state
from clio_agent.gact.acp.types import AcpError
from clio_agent.gact.browser.preview import TerminalPreviews
from clio_agent.gact.code_git.object_store import absorb_or_report, commit_fence
from clio_agent.runtime import sandbox
from clio_agent.runtime.git_executable import with_bundled_git

logger = logging.getLogger(__name__)

SCROLLBACK_BYTES = 512 * 1024
VIEWER_QUEUE_LIMIT = 2048
_KILL_GRACE_S = 2.0


class CodeTerminalError(Exception):
    """A terminal could not be opened or used; ``reason`` is machine-stable."""

    def __init__(self, message: str, *, reason: str) -> None:
        super().__init__(message)
        self.reason = reason


@dataclass(frozen=True)
class TerminalLaunch:
    """Custom fenced PTY command (such as an interactive fx session) instead of a login shell."""

    command: str
    args: tuple[str, ...] = ()
    env: Mapping[str, str] = field(default_factory=dict)
    write_roots: tuple[Path, ...] = ()
    allow_connect_ports: tuple[int, ...] = ()
    label: str = ""
    on_exit: Callable[[CodeTerminal], Awaitable[None]] | None = None


@dataclass
class CodeTerminal:
    """A running (or exited) PTY shell for one Code thread."""

    session_id: str
    cwd: str
    shell: str
    cols: int
    rows: int
    process: asyncio.subprocess.Process
    master_fd: int
    plan: sandbox.ConfinedSpawn
    started_at: float = field(default_factory=time.time)
    exit_code: int | None = None
    scrollback: bytearray = field(default_factory=bytearray)
    viewers: set[asyncio.Queue[bytes | dict[str, Any]]] = field(default_factory=set)
    exited: asyncio.Event = field(default_factory=asyncio.Event)
    previews: TerminalPreviews = field(default_factory=TerminalPreviews)
    on_exit: Callable[[CodeTerminal], Awaitable[None]] | None = None

    @property
    def running(self) -> bool:
        return not self.exited.is_set()

    def info(self) -> dict[str, Any]:
        """The wire description of this terminal (``CodeTerminalInfo``)."""
        result = self.plan.result
        return {
            "session_id": self.session_id,
            "cwd": self.cwd,
            "shell": self.shell,
            "pid": self.process.pid,
            "cols": self.cols,
            "rows": self.rows,
            "running": self.running,
            "exit_code": self.exit_code,
            "confined": bool(result.active and result.mechanism != sandbox.MECHANISM_NONE),
            "sandbox_mechanism": result.mechanism,
            "sandbox_reason": result.reason,
            "started_at": self.started_at,
        }


def _set_winsize(fd: int, cols: int, rows: int) -> None:
    import fcntl  # noqa: PLC0415
    import termios  # noqa: PLC0415

    fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))


def _take_controlling_tty() -> None:
    import fcntl  # noqa: PLC0415
    import termios  # noqa: PLC0415

    fcntl.ioctl(0, termios.TIOCSCTTY, 0)


def _login_shell() -> str:
    """Resolve the POSIX user's shell, including hosts with no passwd entry."""
    if shell := os.environ.get("SHELL"):
        return shell
    import pwd  # noqa: PLC0415

    try:
        if shell := pwd.getpwuid(os.getuid()).pw_shell:
            return shell
    except KeyError:
        logger.info("code_terminal_shell_discovery reason=no_passwd_entry")
    if shell := shutil.which("bash") or shutil.which("sh"):
        return shell
    raise CodeTerminalError("No shell found; set SHELL.", reason="terminal_shell_missing")


def _pty_launch(command: str, args: Sequence[str]) -> tuple[str, list[str], bool]:
    """Wrap ``command`` with ``setsid --ctty`` on Linux so it claims the PTY inside a fence."""
    setsid = shutil.which("setsid") if sys.platform.startswith("linux") else None
    if setsid is None:
        return command, list(args), True
    return setsid, ["--wait", "--ctty", command, *args], False


def _shell_launch(shell: str) -> tuple[str, list[str], bool]:
    """Command, args and whether the spawner claims the PTY for an interactive shell.

    Linux fences such as bwrap start a new session, which drops the controlling
    terminal, so the shell claims the PTY itself from inside the fence.
    """
    args = (
        ["--rcfile", str(Path(__file__).with_name("terminal.bashrc"))]
        if Path(shell).name == "bash"
        else []
    )
    return _pty_launch(shell, args)


def _shell_cache_dir(cwd: str) -> Path:
    """Create the already granted state and runtime directories before composing the fence."""
    cache_dir = paths.workspace_cache_dir(cwd)
    for folder in ("terminal", "state", "run"):
        (cache_dir / folder).mkdir(parents=True, mode=0o700, exist_ok=True)
    return cache_dir


def _rc_state_env(
    plan: sandbox.ConfinedSpawn, cache_dir: Path, write_roots: list[Path], shell: str, sid: str
) -> dict[str, str]:
    """Keep shell history and rc state writable without changing the fence's grants."""
    # Prompt engines cache generated shell code. Don't reuse snippets generated
    # by the service's parent shell or by a noninteractive workspace tool.
    env = {
        "XDG_CACHE_HOME": str(cache_dir / "terminal"),
        "XDG_STATE_HOME": str(cache_dir / "state"),
    }
    if Path(shell).name in {"bash", "zsh"}:
        env["HISTFILE"] = str(cache_dir / "state" / f"history-{sid}")
    if plan.result.mechanism == sandbox.MECHANISM_CODEX and sys.platform.startswith("linux"):
        from clio_agent.runtime.sandbox_codex_profile import (  # noqa: PLC0415 - Linux only
            linux_control_socket_masks,
        )

        runtime = os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{os.getuid()}"
        masks = linux_control_socket_masks([str(root) for root in write_roots])
        if os.path.realpath(runtime) in masks:
            env["XDG_RUNTIME_DIR"] = str(cache_dir / "run")
    return env


def _clamp(value: int, low: int, high: int) -> int:
    return max(low, min(high, int(value)))


def _session_members(pid: int) -> list[psutil.Process]:
    """The shell and everything it started: its descendants and any process in its session."""
    found: dict[int, psutil.Process] = {}
    with contextlib.suppress(psutil.NoSuchProcess):
        root = psutil.Process(pid)
        found = {p.pid: p for p in [root, *root.children(recursive=True)]}
    for proc in psutil.process_iter():
        with contextlib.suppress(ProcessLookupError, PermissionError):
            if proc.pid not in found and os.getsid(proc.pid) == pid:
                found[proc.pid] = proc
    return list(found.values())


def _kill_tree(pid: int) -> None:
    """Hang up the shell and its jobs, then terminate and kill what remains."""
    procs = _session_members(pid)
    # Killing the fence wrapper first tears down its shell before bash saves history.
    shells = []
    for proc in procs:
        with contextlib.suppress(psutil.NoSuchProcess, ProcessLookupError):
            if os.getsid(proc.pid) == proc.pid and proc.terminal():
                proc.send_signal(signal.SIGHUP)
                shells.append(proc)
    psutil.wait_procs(shells, timeout=_KILL_GRACE_S)
    for proc in procs:
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.terminate()
    _, alive = psutil.wait_procs(procs, timeout=_KILL_GRACE_S)
    for proc in alive:
        with contextlib.suppress(psutil.NoSuchProcess):
            proc.kill()
    if alive:
        logger.warning("code_terminal_forced_kill pid=%s survivors=%d", pid, len(alive))


class CodeTerminalOwner:
    """Owns every Code thread's terminal for one GACT app."""

    def __init__(self) -> None:
        self._terminals: dict[str, CodeTerminal] = {}
        self._locks: dict[str, asyncio.Lock] = {}
        self._settling: set[asyncio.Task[None]] = set()

    def get(self, session_id: str) -> CodeTerminal | None:
        return self._terminals.get(session_id)

    @contextlib.asynccontextmanager
    async def quiescent(self, session_id: str):
        """Do not admit a PTY while a rewind owns the files."""
        async with self._locks.setdefault(session_id, asyncio.Lock()):
            if (term := self.get(session_id)) and term.running:
                raise CodeTerminalError(
                    "Close the terminal before rewinding", reason="terminal_active"
                )
            yield

    async def open(
        self,
        session_id: str,
        cwd: str,
        *,
        cols: int,
        rows: int,
        launch: TerminalLaunch | None = None,
    ) -> CodeTerminal:
        """Return the thread's running terminal, starting a new process when none runs."""
        lock = self._locks.setdefault(session_id, asyncio.Lock())
        async with lock:
            current = self._terminals.get(session_id)
            if current is not None and current.running:
                return current
            if current is not None:
                await self._retire(current)
            terminal = await self._spawn(session_id, cwd, cols=cols, rows=rows, launch=launch)
            self._terminals[session_id] = terminal
            return terminal

    async def _spawn(
        self,
        session_id: str,
        cwd: str,
        *,
        cols: int,
        rows: int,
        launch: TerminalLaunch | None = None,
    ) -> CodeTerminal:
        if sys.platform == "win32":
            raise CodeTerminalError(
                "Code terminals need a POSIX pseudo-terminal", reason="terminal_unsupported"
            )
        import pty  # noqa: PLC0415

        if not Path(cwd).is_dir():
            raise CodeTerminalError(
                f"the thread's directory does not exist: {cwd}", reason="terminal_cwd_missing"
            )
        if launch is None:
            shell = await asyncio.to_thread(_login_shell)
            command, args, claim_tty = _shell_launch(shell)
        else:
            shell = launch.label or Path(launch.command).name
            command, args, claim_tty = _pty_launch(launch.command, launch.args)
        fence = await asyncio.to_thread(commit_fence, Path(cwd))
        try:
            cache_dir = await asyncio.to_thread(_shell_cache_dir, cwd)
        except OSError as exc:
            raise CodeTerminalError(str(exc), reason="terminal_spawn_failed") from exc
        write_roots = [
            Path(cwd),
            cache_dir,
            *fence.roots,
            *(launch.write_roots if launch is not None else ()),
        ]
        ports = launch.allow_connect_ports if launch is not None else ()
        try:
            state = port_carving_state(ports) if ports else None
            plan = sandbox.wrap_confined(
                command,
                args,
                write_roots=write_roots,
                profile=sandbox.PROFILE_SHELL,
                pdeathsig=True,
                cwd=cwd,
                state=state,
                allow_connect_ports=ports,
            )
        except AcpError as exc:
            raise CodeTerminalError(str(exc), reason=exc.reason) from exc
        except sandbox.SandboxCompositionError as exc:
            raise CodeTerminalError(str(exc), reason="terminal_fence_failed") from exc
        cols, rows = _clamp(cols, 2, 1000), _clamp(rows, 1, 500)
        master_fd, slave_fd = pty.openpty()
        # A service launched from an interactive prompt inherits its editor session,
        # but not its functions or open descriptors. This PTY starts a fresh editor.
        env = os.environ.copy()
        for key in (
            "BLE_SESSION_ID",
            "POSH_SESSION_ID",
            "_ble_util_fdvars_export",
            "_ble_util_fdlist_cloexec",
        ):
            env.pop(key, None)
        env.update(
            plan.env_overlay | fence.env | {"TERM": "xterm-256color", "COLORTERM": "truecolor"}
        )
        with_bundled_git(env)
        if launch is None:
            env.update(_rc_state_env(plan, cache_dir, write_roots, shell, session_id))
        else:
            env.update(launch.env)
        try:
            _set_winsize(master_fd, cols, rows)
            process = await asyncio.create_subprocess_exec(
                plan.command,
                *plan.args,
                stdin=slave_fd,
                stdout=slave_fd,
                stderr=slave_fd,
                cwd=cwd,
                env=env,
                start_new_session=True,
                preexec_fn=_take_controlling_tty if claim_tty else None,
                **plan.popen_kwargs,
            )
        except OSError as exc:
            os.close(master_fd)
            plan.release()
            raise CodeTerminalError(str(exc), reason="terminal_spawn_failed") from exc
        finally:
            os.close(slave_fd)
        os.set_blocking(master_fd, False)
        terminal = CodeTerminal(
            session_id=session_id,
            cwd=cwd,
            shell=shell,
            cols=cols,
            rows=rows,
            process=process,
            master_fd=master_fd,
            plan=plan,
            on_exit=launch.on_exit if launch is not None else None,
        )
        loop = asyncio.get_running_loop()
        loop.add_reader(master_fd, self._on_readable, terminal)
        logger.info(
            "code_terminal_started session=%s pid=%s mechanism=%s reason=%s",
            session_id,
            process.pid,
            plan.result.mechanism,
            plan.result.reason,
        )
        return terminal

    def _on_readable(self, terminal: CodeTerminal) -> None:
        try:
            chunk = os.read(terminal.master_fd, 65536)
        except BlockingIOError:
            return
        except OSError as exc:
            if exc.errno != errno.EIO:  # EIO is the PTY's end of output once the shell exits
                logger.warning("code_terminal_read_failed session=%s", terminal.session_id)
            chunk = b""
        if not chunk:
            asyncio.get_running_loop().remove_reader(terminal.master_fd)
            task = asyncio.create_task(self._settle(terminal))
            self._settling.add(task)
            task.add_done_callback(self._settling.discard)
            return
        terminal.scrollback.extend(chunk)
        overflow = len(terminal.scrollback) - SCROLLBACK_BYTES
        if overflow > 0:
            del terminal.scrollback[:overflow]
        self._broadcast(terminal, chunk)

    def _broadcast(self, terminal: CodeTerminal, item: bytes | dict[str, Any]) -> None:
        for queue in list(terminal.viewers):
            if queue.qsize() >= VIEWER_QUEUE_LIMIT:
                terminal.viewers.discard(queue)
                queue.put_nowait({"type": "error", "reason": "viewer_too_slow"})
                continue
            queue.put_nowait(item)

    async def _settle(self, terminal: CodeTerminal) -> None:
        terminal.exit_code = await terminal.process.wait()
        if terminal.exited.is_set():
            return
        terminal.exited.set()
        with contextlib.suppress(OSError):
            os.close(terminal.master_fd)
        terminal.plan.release()
        await terminal.previews.retire()
        await asyncio.to_thread(absorb_or_report, Path(terminal.cwd))
        if terminal.on_exit is not None:
            try:
                await terminal.on_exit(terminal)
            except Exception:  # noqa: BLE001 - exit hooks must not block viewer settlement
                logger.exception("code_terminal_on_exit_failed session=%s", terminal.session_id)
        self._broadcast(terminal, {"type": "exit", "exit_code": terminal.exit_code})
        logger.info(
            "code_terminal_exited session=%s exit_code=%s",
            terminal.session_id,
            terminal.exit_code,
        )

    def subscribe(self, terminal: CodeTerminal) -> tuple[bytes, asyncio.Queue[Any]]:
        """The scrollback so far and a queue of later output and lifecycle messages."""
        queue: asyncio.Queue[Any] = asyncio.Queue()
        terminal.viewers.add(queue)
        if not terminal.running:
            queue.put_nowait({"type": "exit", "exit_code": terminal.exit_code})
        return bytes(terminal.scrollback), queue

    def write(self, terminal: CodeTerminal, data: bytes) -> None:
        if not terminal.running:
            raise CodeTerminalError("the terminal's shell has exited", reason="terminal_exited")
        view = memoryview(data)
        while view:
            try:
                written = os.write(terminal.master_fd, view)
            except BlockingIOError:
                raise CodeTerminalError(
                    "the shell is not reading its input", reason="terminal_input_blocked"
                ) from None
            view = view[written:]

    def resize(self, terminal: CodeTerminal, cols: int, rows: int) -> None:
        terminal.cols, terminal.rows = _clamp(cols, 2, 1000), _clamp(rows, 1, 500)
        if terminal.running:
            _set_winsize(terminal.master_fd, terminal.cols, terminal.rows)

    async def _retire(self, terminal: CodeTerminal) -> None:
        if terminal.running:
            asyncio.get_running_loop().remove_reader(terminal.master_fd)
            await asyncio.to_thread(_kill_tree, terminal.process.pid)
            await self._settle(terminal)
        await terminal.previews.retire()

    async def close(self, session_id: str) -> bool:
        """Stop the thread's shell and every process it started. Whether one existed."""
        terminal = self._terminals.pop(session_id, None)
        if not (lock := self._locks.get(session_id)) or not lock.locked():
            self._locks.pop(session_id, None)
        if terminal is None:
            return False
        await self._retire(terminal)
        return True

    async def shutdown(self) -> None:
        for session_id in list(self._terminals):
            await self.close(session_id)


__all__ = ["CodeTerminal", "CodeTerminalError", "CodeTerminalOwner", "TerminalLaunch"]
