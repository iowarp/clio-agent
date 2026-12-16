"""The shell ``bash`` tool's description: what the model reads about the host it runs on.

Pure functions of host facts and limits (#898, #1487), kept apart from the server that
detects those facts (:func:`~clio_agent.tools.servers.shell_server._detect_shell_env`).
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from clio_agent.tools.servers.shell_server import ShellLimits

# POSIX text utilities the model tends to reach for (and improvises `wsl bash -c`
# to get on Windows, booting a resident VM â€” iowarp/clio-agent#898). Their real
# presence on the host PATH is probed, not assumed.
_POSIX_TEXT_TOOLS = ("cut", "sed", "awk", "grep")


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


def describe_shell_tool(facts: ShellEnvFacts, limits: ShellLimits) -> str:
    """Compose the shell ``bash`` tool description from host facts and limits.

    Pure function of its inputs so the per-platform content is unit-pinnable
    (#898): the Windows text carries an explicit 'do NOT assume WSL exists' and
    the POSIX text does not. The limits sentence is generated from ``limits``,
    never hand-written numbers
    (#1487). Situational guidance lives where its situation arises: background
    task mechanics in the core ``task-protocol`` skill, the working directory,
    timeout and access rules on their arguments, the launcher-limit recipe in the
    ``command_too_long`` error and the spill explanation in the spill record.
    """
    limits_text = _limits_text(limits)
    task_text = (
        "background=true returns a Shell task handle as soon as the command starts; the "
        "task-protocol skill covers handles, Stop and cancellation. "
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
