"""Local shell MCP server for CLIO utility commands.

The shell tool is intentionally small: it runs one command in a bounded
subprocess, returns stdout/stderr/exit code, and validates the working
directory against CLIO's file policy. The GACT permission gate treats tool
names containing ``shell`` as destructive, so agent-driven calls require the
normal user approval path.
"""

from __future__ import annotations

import asyncio
import logging
import os
import platform
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Protocol

from fastmcp import Context, FastMCP
from pydantic import Field

from clio_agent import conf
from clio_agent.paths import workspace_state_dir
from clio_agent.runtime import trace
from clio_agent.tools.builtin_annotations import (
    _BASH_ANNOTATIONS,
    resolve_shell_backend,
    shell_tool_title,
)
from clio_agent.tools.builtin_annotations import (
    SHELL_TOOL_ANNOTATIONS as SHELL_TOOL_ANNOTATIONS,
)
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError
from clio_agent.tools.servers import shell_confinement as confinement
from clio_agent.tools.servers.shell_commands import (
    POWERSHELL_PREAMBLE as POWERSHELL_PREAMBLE,
)
from clio_agent.tools.servers.shell_commands import (
    command_length_error,
    is_command_length_exception,
    windows_launch_error,
)
from clio_agent.tools.servers.shell_commands import (
    translate_windows_paths_for_bash as _translate_windows_paths_for_bash,
)
from clio_agent.tools.servers.shell_output import (
    ProgressReporter,
    StreamCapture,
    compose_shell_result,
    read_process_stream,
)
from clio_agent.tools.servers.shell_spawn_settle import _cancel_pending_spawn
from clio_agent.tools.servers.shell_spill_store import (
    active_session_id,
    new_call_id,
    spill_directory,
)
from clio_agent.tools.servers.shell_spill_store import spill_root as _spill_root

shell_server = FastMCP("shell")
logger = logging.getLogger(__name__)

# Declared MCP ToolAnnotations â€” the SINGLE source of truth for the shell tool's
# effect class (#1061). ``bash`` runs an arbitrary command whose writes/egress
# the gate cannot bound (they live behind the OS fence, not a gate-side parser),
# so it declares the most-restrictive open-world destructive hints: NOT read-only
# and openWorldHint=True. This projects to NO catalog read/write tag (effectful/
# unclassifiable) â€” preserving the pre-#1061 "no read tag => never read-only, and
# not an fs-write the auto-edits mode may auto-approve" classification.


# POSIX text utilities the model tends to reach for (and improvises `wsl bash -c`
# to get on Windows, booting a resident VM â€” iowarp/clio-agent#898). Their real
# presence on the host PATH is probed, not assumed.
_POSIX_TEXT_TOOLS = ("cut", "sed", "awk", "grep")

# Operational caps â€” resolved file â†’ env â†’ default (see clio_agent.conf).
# Timeouts: 0 means none. A command runs until it exits (a conversion, a batch
# job, a long `df`), the human cancels the turn, or the MODEL passes its own
# positive ``timeout_s``. An operator may still set a ceiling via
# ``limits.shell_max_timeout_s``; no ceiling is imposed by default.
_DEFAULT_TIMEOUT_S = conf.resolve(
    "limits.shell_default_timeout_s",
    env="CLIO_SHELL_DEFAULT_TIMEOUT_S",
    default=0.0,
    cast=conf.as_float,
)
_MAX_TIMEOUT_S = conf.resolve(
    "limits.shell_max_timeout_s", env="CLIO_SHELL_MAX_TIMEOUT_S", default=0.0, cast=conf.as_float
)


def shell_background_after_s() -> float:
    """Seconds a foreground command runs before it moves to a background task (0: never).

    Read at each call, so a changed setting takes effect without a restart. The default
    is 60 s: most commands end well inside it, and a healthy longer one (a build, an
    install) costs the agent one wait on the handle, where a command that never ends
    (a prompt, an application left open) used to hold the whole turn.
    """
    return max(
        0.0,
        conf.resolve(
            "limits.shell_foreground_background_after_s",
            env="CLIO_SHELL_FOREGROUND_BACKGROUND_AFTER_S",
            default=60.0,
            cast=conf.as_float,
        ),
    )


def shell_leftover_after_s() -> float:
    """Seconds a foreground command whose shell has exited waits for what it started
    before returning (0: until it all exits). The command is then a background task
    holding that program, which stays stoppable."""
    return max(
        0.0,
        conf.resolve(
            "limits.shell_leftover_background_after_s",
            env="CLIO_SHELL_LEFTOVER_BACKGROUND_AFTER_S",
            default=3.0,
            cast=conf.as_float,
        ),
    )


@dataclass(frozen=True)
class ShellLimits:
    """The effective shell limits, resolved from config (#1487).

    One object feeds BOTH the enforcement in :func:`bash` and the model-facing
    tool description, so the description can never drift from what is enforced.
    """

    max_command_chars: int
    default_output_bytes: int  # per stream, inline, when the caller passes none
    max_output_bytes: int  # per stream, the most a caller may request inline
    background_after_s: float = 0.0  # a foreground command moves to a task after this; 0 never


def resolve_shell_limits() -> ShellLimits:
    """Resolve the shell limits from ``limits.shell_*`` (file -> env -> default).

    Defaults, and why:

    * ``shell_max_command_chars`` 16,000 (was 4,000, which rejected ordinary
      heredoc profiling scripts). This is the CLIO input budget; Windows launchers
      can reject smaller commands, particularly cmd/.cmd/.bat at 8,191 characters.
      Quoting and wrapper arguments also count. Programs belong in workspace
      script files; the native launch string is checked separately.
    * ``shell_default_output_bytes`` 32,768 per stream, about the 30,000 characters
      of output Claude Code's shell returns. Larger output spills to a file.
    * ``shell_max_output_bytes`` 131,072: the per-call ceiling (memory holds twice
      this per stream). Either way the encoded result is fitted to the room one
      result has in the model's context window (:func:`shell_result_room`); the
      rest is in the spill file.
    """

    return ShellLimits(
        max_command_chars=conf.resolve(
            "limits.shell_max_command_chars",
            env="CLIO_SHELL_MAX_COMMAND_CHARS",
            default=16_000,
            cast=conf.as_int,
        ),
        default_output_bytes=conf.resolve(
            "limits.shell_default_output_bytes",
            env="CLIO_SHELL_DEFAULT_OUTPUT_BYTES",
            default=32 * 1024,
            cast=conf.as_int,
        ),
        max_output_bytes=conf.resolve(
            "limits.shell_max_output_bytes",
            env="CLIO_SHELL_MAX_OUTPUT_BYTES",
            default=128 * 1024,
            cast=conf.as_int,
        ),
        background_after_s=shell_background_after_s(),
    )


#: Resolved once at server build: the tool description below is registered from
#: it, and :func:`bash` enforces the same values.
_SHELL_LIMITS = resolve_shell_limits()


def _error(code: str, message: str, *, details: dict[str, Any] | None = None) -> dict[str, Any]:
    """Return the structured error shape used by CLIO tools."""

    return {
        "error": {
            "type": "shell",
            "code": code,
            "message": message,
            "details": details or {},
        }
    }


def _resolve_cwd(cwd: str | None) -> Path:
    """Resolve and validate a shell working directory.

    An explicit ``cwd`` argument always wins. Otherwise this pins to the active
    session's workspace root (bound per tool call by
    ``clio_agent.tools.execution.tool_workspace_context``) rather than the OS
    process's own current directory. A single managed backend process outlives
    its boot-time cwd and can serve sessions across multiple workspaces, so
    falling back to ``Path.cwd()`` let commands without an explicit ``cwd``
    run outside the session's own workspace (iowarp/clio-agent â€” desktop
    ``sensor_readings_*.md`` files landing in the install directory instead of
    the workspace). ``Path.cwd()`` remains the last-resort fallback for the
    app-less CLI grounding path where no workspace is bound.
    """

    if cwd:
        raw = Path(cwd).expanduser()
    else:
        from clio_agent.tools.execution import (  # noqa: PLC0415 - avoid import cycle
            get_active_tool_workspace_root,
        )
        from clio_agent.tools.write_scope import active_tool_write_root  # noqa: PLC0415

        active_root = str(active_tool_write_root() or get_active_tool_workspace_root())
        if active_root:
            raw = Path(active_root)
        else:
            # No silent fallback: a managed session with no bound workspace root
            # falling back to the OS process's own cwd (the install directory, on
            # desktop) is exactly the failure mode this function exists to avoid.
            # The app-less CLI grounding path legitimately has no workspace bound,
            # so this stays a typed trace event rather than a hard error.
            trace.event(
                "TOOLS",
                "shell cwd fallback reason=no_active_workspace_root cwd=%s",
                Path.cwd(),
            )
            raw = Path.cwd()
    try:
        resolved = raw.resolve(strict=True)
    except FileNotFoundError as exc:
        raise FilePolicyError(
            code="cwd_not_found",
            message=f"Working directory does not exist: {raw}",
            field="cwd",
            path=str(raw),
            next_action="Choose an existing directory inside CLIO_ALLOWED_ROOTS.",
        ) from exc
    if not resolved.is_dir():
        raise FilePolicyError(
            code="cwd_not_directory",
            message=f"Working directory is not a directory: {resolved}",
            field="cwd",
            path=str(resolved),
            next_action="Choose a directory inside CLIO_ALLOWED_ROOTS.",
        )
    # Advisory boundary: this validates only the working DIRECTORY, not the arbitrary paths
    # the command then writes (``> /etc/x``, ``python -c "open(...).write()"``). Those are
    # covered by the OS write-fence the enforcing twin composes in ``bash`` below
    # (:func:`clio_agent.runtime.sandbox.wrap_confined`, #976): on a fenced platform an
    # out-of-root write is DENIED (EROFS/EACCES) and minted as a ``policy_violation``; on the
    # floor it succeeds and is recorded as a ``gap``. This check remains the advisory twin.
    policy = FileAccessPolicy.from_env()
    # A command may start wherever the read rules let it read (a blocked path is refused
    # typed, as by the file tools). Writes stay fenced to the permitted folders.
    policy._check_connected_storage(resolved, field="cwd")
    if not policy.allow_symlinks:
        from clio_agent.tools.file_policy import _has_symlink

        if _has_symlink(raw):
            raise FilePolicyError(
                code="symlink_denied",
                message=f"Symlinks are not allowed by file policy: {raw}",
                field="cwd",
                path=str(raw),
                next_action="Use a real directory path.",
            )
    return resolved


def _windows_shell_backend() -> str:
    """Return the configured Windows shell backend."""

    backend = conf.resolve(
        "tools.shell.windows_backend",
        env="CLIO_WINDOWS_SHELL_BACKEND",
        default="powershell",
        cast=conf.as_str,
    )
    normalized = backend.strip().lower()
    return normalized if normalized in {"powershell", "bash", "cmd"} else "powershell"


def _shell_argv(command: str, *, cwd: Path, prepared_environment: dict[str, str]) -> list[str]:
    """Prepare the shell invocation and any bindings its preamble needs."""

    resolved = resolve_shell_backend()
    if os.name == "nt":
        if resolved.kind == "bash":
            return [resolved.executable, "-lc", _translate_windows_paths_for_bash(command)]
        if resolved.kind == "powershell":
            # A fenced PowerShell can start its own location at the system drive root
            # despite CreateProcess's cwd. Pass the validated path as data, never script.
            prepared_environment["CLIO_SHELL_CWD"] = str(cwd)
            return [
                resolved.executable,
                "-NoLogo",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                POWERSHELL_PREAMBLE
                + "Set-Location -LiteralPath $env:CLIO_SHELL_CWD -ErrorAction Stop;"
                + "if($PWD.ProviderPath -ne $env:CLIO_SHELL_CWD){"
                + "throw 'PowerShell could not enter the requested working directory'};"
                + "Remove-Item Env:CLIO_SHELL_CWD;"
                + command,
            ]
        return [resolved.executable, "/d", "/s", "/c", command]
    if prepared_environment:
        from clio_agent.runtime.execution_environment import posix_command

        command = posix_command(command, prepared_environment)
    return [resolved.executable, "-lc", command]


@dataclass(frozen=True)
class ShellEnvFacts:
    """Host facts the shell tool description is computed from (#898).

    The tool description the model reads must describe the environment the
    command ACTUALLY executes in â€” the model improvised ``wsl bash -c "cut ..."``
    on Windows precisely because the tool called itself a *bash* and the host was
    not one. This is grounding, not a behavioural handcuff (CLAUDE.md âš‘ #3).
    """

    is_windows: bool
    system_label: str  # e.g. "Windows", "Linux", "Darwin"
    shell_label: str  # effective shell + version, e.g. "PowerShell 5.1", "bash 5.2"
    posix_text_tools: bool  # cut/sed/awk/grep present on PATH


def _detect_shell_env() -> ShellEnvFacts:
    """Detect the effective shell environment for the running host (#898).

    Reads the platform, the effective shell backend (honouring
    :func:`_windows_shell_backend`, matching what :func:`_shell_argv` actually
    invokes), and whether the POSIX text tools are truly present on PATH. Platform
    detection is via ``os.name`` so tests can monkeypatch it.

    Deliberately spawns **no subprocess**: this runs at server build (module
    import), a hot path for every gact/CLI/test boot, so it must not block on a
    shell version probe. The shell *name* (not a live version string) is enough
    grounding to stop the model calling a POSIX shell a "bash".
    """
    is_windows = os.name == "nt"
    posix_text_tools = all(shutil.which(tool) for tool in _POSIX_TEXT_TOOLS)

    if is_windows:
        backend = _windows_shell_backend()
        if backend == "bash" and (shutil.which("bash.exe") or shutil.which("bash")):
            shell_label = "bash (Windows, e.g. Git Bash)"
        elif backend == "cmd" or not (shutil.which("pwsh.exe") or shutil.which("powershell.exe")):
            shell_label = "cmd.exe" if backend == "cmd" else "cmd.exe (PowerShell not on PATH)"
        elif shutil.which("pwsh.exe"):
            shell_label = "PowerShell Core (pwsh.exe)"
        else:
            shell_label = "Windows PowerShell (powershell.exe)"
        return ShellEnvFacts(
            is_windows=True,
            system_label=platform.system() or "Windows",
            shell_label=shell_label,
            posix_text_tools=posix_text_tools,
        )

    shell = shutil.which("bash") or shutil.which("sh") or "sh"
    return ShellEnvFacts(
        is_windows=False,
        system_label=platform.system() or "POSIX",
        shell_label=Path(shell).name,
        posix_text_tools=posix_text_tools,
    )


def _limits_text(limits: ShellLimits) -> str:
    """Model-facing statement of the effective limits (#1487).

    How to continue after a spill is said in the spill record itself
    (:data:`~clio_agent.tools.servers.shell_output.SPILL_NOTE`), and how to work
    around a launcher limit in the ``command_too_long`` error, where each arises.
    """

    return (
        f"stdout and stderr each return inline up to max_output_bytes (default "
        f"{limits.default_output_bytes}, at most {limits.max_output_bytes}) within the room one "
        "result has in your context window; the complete stream of a longer output is saved to "
        f"a file the result names. CLIO accepts up to {limits.max_command_chars} command "
        "characters; native shells and launchers can impose smaller limits."
    )


def build_shell_tool_description(facts: ShellEnvFacts, limits: ShellLimits | None = None) -> str:
    """Compose the shell ``bash`` tool description from host facts and limits.

    Pure function of its inputs so the per-platform content is unit-pinnable
    (#898): the Windows text carries an explicit 'do NOT assume WSL exists' and
    the POSIX text does not. The limits sentence is generated from ``limits``
    (default: the effective :data:`_SHELL_LIMITS`), never hand-written numbers
    (#1487). Situational guidance lives where its situation arises: background
    task mechanics in the core ``task-protocol`` skill, the working directory,
    timeout and access rules on their arguments, the launcher-limit recipe in the
    ``command_too_long`` error and the spill explanation in the spill record.
    """
    limits_text = _limits_text(limits or _SHELL_LIMITS)
    after = (limits or _SHELL_LIMITS).background_after_s
    moves = (
        f"A foreground command still running after {after:g} s becomes a background task by "
        "itself: the call returns its handle and the output so far, and nothing is stopped. "
        if after > 0
        else ""
    )
    task_text = (
        "A foreground command returns when everything it started has exited; a program "
        "meant to stay open (an application, a server, a watcher) is started with "
        "background=true, which returns a Shell task handle as soon as the command starts. "
        "A script you may correct and run again costs least as a file: write it once, change "
        "the lines that are wrong with fs_edit_file, and run it by its path. "
        f"{moves}The task-protocol skill covers handles, Stop and cancellation. "
    )
    tools = ", ".join(_POSIX_TEXT_TOOLS)
    tools_line = (
        f"POSIX text tools ({tools}) are available on this host's PATH."
        if facts.posix_text_tools
        else f"POSIX text tools ({tools}) are not available on this host's PATH."
    )
    if facts.is_windows:
        is_bash = facts.shell_label.lower().startswith("bash")
        invocation = (
            "Windows drive paths in commands are translated to /mnt/<drive>/ for bash. "
            if is_bash
            else "The tool invokes PowerShell with -NoLogo -NoProfile -NonInteractive -Command, "
            "with UTF-8 console I/O and UTF-8 the default for Get-Content, Select-String "
            "and Import-Csv. "
            if "PowerShell" in facts.shell_label
            else "The tool invokes cmd.exe with /d /s /c. "
        )
        return (
            f"Run one local shell command per call on a {facts.system_label} host and return "
            f"stdout, stderr, and exit code. Commands execute under {facts.shell_label} "
            f"semantics{' (not a bash/POSIX shell)' if not is_bash else ''}. "
            f"{invocation}"
            f"{tools_line} "
            "WSL may not exist here, so reach for neither `wsl`, `wsl bash -c` nor POSIX "
            "pipelines for cut/sed/awk/grep: on a host without WSL they fail, and the first "
            "`wsl` call boots a utility VM that stays resident holding gigabytes. "
            "Paths use Windows conventions (drive letters, backslashes) unless the bash "
            "backend is active. "
            f"{task_text}{limits_text}"
        )
    return (
        f"Run one local shell command per call on a {facts.system_label} host and return stdout, "
        f"stderr, and exit code. Commands execute under {facts.shell_label}. "
        f"{tools_line} "
        "Paths use POSIX conventions (forward slashes). "
        f"{task_text}{limits_text}"
    )


#: Computed once at server build from the running host (#898). The model reads
#: this as the ``bash`` tool description, so it is grounded in the real platform,
#: shell, and tool availability rather than a static "bash"-flavoured string.
_SHELL_TOOL_DESCRIPTION = build_shell_tool_description(_detect_shell_env())


def _log_shell_phase(
    call_id: str, phase: str, started: float, *, outcome: str = "completed"
) -> float:
    """Log wall time for one call stage without adding command contents to diagnostics."""
    finished = time.perf_counter()
    from clio_agent.runtime.stream_audit import stream_audit  # noqa: PLC0415

    elapsed = round((finished - started) * 1000, 3)
    stream_audit("shell.phase", call=call_id, phase=phase, outcome=outcome, ms=elapsed)
    logger.info(
        "shell_phase call=%s phase=%s outcome=%s elapsed_ms=%.3f",
        call_id,
        phase,
        outcome,
        (finished - started) * 1000,
    )
    return finished


@shell_server.tool(
    description=_SHELL_TOOL_DESCRIPTION,
    annotations={**_BASH_ANNOTATIONS, "title": shell_tool_title()},
)
async def bash(
    ctx: Context,
    command: str,
    cwd: Annotated[
        str | None,
        Field(
            description="Working directory, inside CLIO_ALLOWED_ROOTS or an approved downloaded source directory."
        ),
    ] = None,
    timeout_s: Annotated[
        float,
        Field(
            description="Seconds before the command is killed; 0 means no per-command deadline. Omitted uses the configured default; an operator ceiling may still apply. It is the command's own deadline: a program the command started and left running is not killed by it, and is stopped by cancelling the task."
        ),
    ] = _DEFAULT_TIMEOUT_S,
    max_output_bytes: int = _SHELL_LIMITS.default_output_bytes,
    background: Annotated[
        bool,
        Field(
            description="True returns a durable task handle before completion, for a program meant to stay open or work you will check later; false waits until the command and everything it started has exited, or until it is moved to a background task."
        ),
    ] = False,
    access_paths: Annotated[
        list[str] | None,
        Field(
            description="Files or folders outside the permitted folders this command writes, moves or deletes (for a move, both source and destination); CLIO asks the person to approve them before it runs. With reading anywhere turned off, also name the files or folders it reads there. Stored sign-in tokens and API keys are never readable."
        ),
    ] = None,
    access_reason: Annotated[
        str, Field(description="Explain why this command needs the declared external paths.")
    ] = "",
    outside_sandbox: Annotated[
        bool,
        Field(
            description="Run this one command outside CLIO's sandbox. Use it only when the sandbox, not the account, blocked the command (a boundary of kind privilege_denied or launch_blocked, or a system install the sandbox cannot run even with folders allowed), and give access_reason. CLIO shows the person the exact command and runs it only if they allow; it never takes a password."
        ),
    ] = False,
) -> dict[str, Any]:
    """Run one local shell command and return stdout, stderr, and exit code.

    The model-facing description is computed at server build from the host and
    the effective limits (:data:`_SHELL_TOOL_DESCRIPTION`, #898/#1487); this
    docstring is the developer reference. The command runs until it exits unless
    ``timeout_s`` is positive (or an operator ceiling applies) and the working
    directory must be inside ``CLIO_ALLOWED_ROOTS`` or an approved source copy.
    Output that does not fit the
    result budget is spilled in full under Agent-managed ``tool-output/`` state and excerpted
    (:mod:`clio_agent.tools.servers.shell_output`). Foreground turn cancellation
    kills its process tree; background tasks, and a foreground command moved to one
    (:mod:`clio_agent.gact.shell_foreground`), require explicit cancellation.
    """

    if background:
        return _error(
            "native_submission_required", "Background shell must use the native MCP task client."
        )
    return await execute_shell(
        ctx,
        command,
        cwd,
        timeout_s,
        max_output_bytes,
        access_paths=access_paths,
        outside_sandbox=outside_sandbox,
    )


class ShellCleanupObserver(Protocol):
    """Attempt-specific evidence supplied to the native worker, never a task driver."""

    def acquiring_effects(self) -> None:
        """Mark process acquisition before the spawn can produce side effects."""

    def confirm_cleanup(self) -> None:
        """Confirm actual process-tree and reader retirement."""


class ShellForegroundObserver(Protocol):
    """What a foreground call watches of its command to hand it to a task while it runs.

    The command and its capture are the task's throughout; this only reads them
    (:mod:`clio_agent.gact.shell_foreground`).
    """

    def attach(
        self, process: Any, tree: Any, captures: list[StreamCapture], cwd: Path, root: Path
    ) -> None:
        """The command's process, owned tree and output captures, once started."""

    def process_exited(self, exit_code: int | None) -> None:
        """The command's own process has exited (what it started may still run)."""


async def execute_shell(
    ctx: ProgressReporter,
    command: str,
    cwd: str | None = None,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    max_output_bytes: int = _SHELL_LIMITS.default_output_bytes,
    *,
    cleanup: ShellCleanupObserver | None = None,
    access_paths: list[str] | None = None,
    outside_sandbox: bool = False,
    foreground: ShellForegroundObserver | None = None,
) -> dict[str, Any]:
    """Execute the retained confined workload, shared by both native shell modes.

    ``outside_sandbox`` runs it unfenced, only with a person's allow (:mod:`shell_confinement`).
    ``foreground`` lets a waiting call read the running command to move it to a background
    task; it changes nothing the command does.
    """
    if not isinstance(command, str) or not command.strip():
        return _error(
            "invalid_command",
            "command must be a non-empty string.",
            details={"field": "command"},
        )
    if refused := confinement.folder_refusal(access_paths, outside_sandbox):
        return refused
    command = command.strip()
    max_chars = _SHELL_LIMITS.max_command_chars
    if len(command) > max_chars:
        return command_length_error(
            command,
            f"command is {len(command)} characters; the limit is {max_chars}.",
            bound="clio_input",
            max_chars=max_chars,
        )
    try:
        timeout = float(timeout_s)
    except (TypeError, ValueError):
        return _error("invalid_timeout", "timeout_s must be a number.")
    if timeout < 0 or (_MAX_TIMEOUT_S > 0 and timeout > _MAX_TIMEOUT_S):
        ceiling = f" and <= {_MAX_TIMEOUT_S:g}" if _MAX_TIMEOUT_S > 0 else ""
        return _error(
            "invalid_timeout",
            f"timeout_s must be >= 0{ceiling} (0 means no timeout).",
            details={"received": timeout_s, "max_timeout_s": _MAX_TIMEOUT_S},
        )
    if timeout == 0 and _MAX_TIMEOUT_S > 0:
        timeout = _MAX_TIMEOUT_S
    if not isinstance(max_output_bytes, int) or isinstance(max_output_bytes, bool):
        return _error("invalid_max_output", "max_output_bytes must be an integer.")
    ceiling_bytes = _SHELL_LIMITS.max_output_bytes
    if max_output_bytes <= 0 or max_output_bytes > ceiling_bytes:
        return _error(
            "invalid_max_output",
            f"max_output_bytes must be > 0 and <= {ceiling_bytes}.",
            details={"received": max_output_bytes, "max_output_bytes": ceiling_bytes},
        )
    call_id = new_call_id()
    phase_started = time.perf_counter()
    try:
        safe_cwd = _resolve_cwd(cwd)
        from clio_agent.runtime.execution_environment import shell_environment

        # Off the app loop, which every other call's timers and exit callbacks share.
        prepared = await asyncio.to_thread(shell_environment, _spill_root(safe_cwd))
        argv = _shell_argv(command, cwd=safe_cwd, prepared_environment=prepared)
    except FilePolicyError as exc:
        _log_shell_phase(call_id, "environment", phase_started, outcome="denied")
        return exc.to_result()
    except Exception as exc:  # noqa: BLE001
        _log_shell_phase(call_id, "environment", phase_started, outcome="failed")
        return _error("shell_unavailable", str(exc))
    phase_started = _log_shell_phase(call_id, "environment", phase_started)

    # #975: route the shell subprocess through the single confinement composer with the
    # per-invocation `shell` profile (write territory computed from THIS command's cwd).
    if outside_sandbox and (refused := confinement.outside_refusal(command, call_id)):
        return refused
    try:
        confined = await confinement.confine_off_loop(
            argv,
            safe_cwd,
            outside_sandbox=outside_sandbox,
            temp={key: prepared[key] for key in ("TEMP", "TMP") if key in prepared},
        )
    except Exception:
        _log_shell_phase(call_id, "confinement", phase_started, outcome="failed")
        raise
    phase_started = _log_shell_phase(call_id, "confinement", phase_started)
    try:
        run_argv = [confined.command, *confined.args]
        if os.name == "nt" and (launch_error := windows_launch_error(run_argv, command)):
            return launch_error
        from clio_agent.gact.run_sandbox import environment_list
        from clio_agent.runtime.command_environment import command_environ

        # No credential of CLIO's or a model provider's; a run may list what it needs.
        visible = command_environ(environment_list())
        run_env = confined.launch_env({**visible, **prepared, "PYTHONUTF8": "1"})
        # Prepared scratch (the session's own folder) is already writable territory.
        run_env.update({key: prepared[key] for key in ("TEMP", "TMP", "TMPDIR") if key in prepared})
        # Skills run in isolated uv environments and cannot import this resolver.
        # Supply the bound workspace's canonical path, never an inherited host value
        # or an explicit command subdirectory. The existing write fence still applies.
        run_env["CLIO_AGENT_WORKSPACE_STATE_DIR"] = str(workspace_state_dir(_spill_root(safe_cwd)))

        spill_root = _spill_root(safe_cwd)
        spill_dir = spill_directory(spill_root, session_id=active_session_id())
        captures = [
            StreamCapture(
                name,
                inline_limit=max_output_bytes,
                spill_path=spill_dir / f"{call_id}.{name}.txt",
            )
            for name in ("stdout", "stderr")
        ]
        try:
            from clio_agent.runtime.task_process_tree import task_spawn_options

            process_options = task_spawn_options(confined.popen_kwargs)
            if cleanup is not None:
                cleanup.acquiring_effects()
            spawn = asyncio.create_task(
                asyncio.create_subprocess_exec(
                    *run_argv,
                    cwd=str(safe_cwd),
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    env=run_env,
                    **process_options,
                    # Give the child an immediately-EOF stdin. Without this the spawned
                    # shell inherits clio-agent's own stdin (a pipe the parent holds open
                    # and never closes), and PowerShell/cmd block at startup waiting on
                    # that stream â€” every command then hits the timeout with empty output.
                    stdin=subprocess.DEVNULL,
                )
            )
            try:
                process = await asyncio.shield(spawn)
            except asyncio.CancelledError:
                # A cancelled submission waiter cannot abandon a newly created
                # suspended process. Resolve this exact spawn before stopping it.
                await _cancel_pending_spawn(spawn)
                if cleanup is not None:
                    cleanup.confirm_cleanup()
                raise
        except Exception as exc:  # noqa: BLE001
            if cleanup is not None:
                cleanup.confirm_cleanup()
            _log_shell_phase(call_id, "process_start", phase_started, outcome="failed")
            if is_command_length_exception(exc):
                return command_length_error(command, str(exc), bound="native_spawn")
            return _error("execution_failed", str(exc), details={"command": command})
        phase_started = _log_shell_phase(call_id, "process_start", phase_started)

        assert process.stdout is not None
        assert process.stderr is not None
        from clio_agent.runtime.task_process_tree import TaskProcessTree

        try:
            tree = TaskProcessTree(process.pid)
        except Exception:
            # Windows ownership failure kills the still-suspended process; wait
            # for its actual exit before allowing the worker to leave.
            if process.returncode is None:
                process.kill()
            await process.wait()

            raise
        readers = [
            asyncio.create_task(read_process_stream(pipe, capture=capture, ctx=ctx))
            for pipe, capture in zip((process.stdout, process.stderr), captures, strict=True)
        ]
        timed_out = False
        physical_settlement = False
        result: dict[str, Any] | None = None
        if foreground is not None:
            foreground.attach(process, tree, captures, safe_cwd, spill_root)

        async def exited() -> None:
            await process.wait()
            if foreground is not None:
                foreground.process_exited(process.returncode)

        async def settle() -> None:
            await exited()
            while tree.active():
                await asyncio.sleep(0.05)

        try:
            # The deadline is the command's own. Once its process has exited in time, a
            # program it started is not killed by that deadline: it stays the task's,
            # and cancelling the task ends it.
            await asyncio.wait_for(exited(), timeout=timeout or None)
            await settle()
            physical_settlement = True
        except TimeoutError:
            timed_out = True
            tree.terminate()
            await settle()
            physical_settlement = True
        except BaseException:
            _log_shell_phase(call_id, "child_lifetime", phase_started, outcome="interrupted")
            # Signal the owned OS tree directly; Core I/O may occupy the executor.
            # The receipt still follows actual process exit and output-reader retirement.
            tree.terminate()
            await settle()
            physical_settlement = True
            raise
        finally:
            phase_started = _log_shell_phase(
                call_id,
                "child_lifetime",
                phase_started,
                outcome="timed_out"
                if timed_out
                else "completed"
                if physical_settlement
                else "unsettled",
            )
            try:
                await asyncio.gather(*readers)
                _log_shell_phase(call_id, "output_drain", phase_started)
            finally:
                tree.close()
                if physical_settlement:
                    if cleanup is not None and all(reader.done() for reader in readers):
                        # A reader failure can leave output custody unconfirmed.
                        if all(
                            not reader.cancelled() and reader.exception() is None
                            for reader in readers
                        ):
                            cleanup.confirm_cleanup()
                    # The command is not echoed back: the caller wrote it, and it is in
                    # the call (L1: 35.6k of 84.9k shell result characters were the echo).
                    # The person's terminal view shows it from the call's arguments.
                    base: dict[str, Any] = {
                        "cwd": str(safe_cwd),
                        "exit_code": None if timed_out else process.returncode,
                        "timed_out": timed_out,
                        "timeout_s": timeout,
                    }
                    # #1905: why the fence refused, against the roots it was given.
                    result = await compose_shell_result(
                        base,
                        captures,
                        confined.result,
                        command=command,
                        cwd=safe_cwd,
                        root=spill_root,
                    )
        if result is None:
            raise RuntimeError("Shell exited without confirmed process-tree settlement")
        return result
    finally:
        # The child has exited (or never started): its egress channel goes with it.
        await asyncio.to_thread(confined.release)


__all__ = [
    "SHELL_TOOL_ANNOTATIONS",
    "ShellEnvFacts",
    "ShellForegroundObserver",
    "ShellLimits",
    "build_shell_tool_description",
    "resolve_shell_limits",
    "shell_background_after_s",
    "shell_leftover_after_s",
    "shell_server",
]
