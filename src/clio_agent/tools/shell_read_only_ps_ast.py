"""PowerShell AST-based read-only classifier.

Uses PowerShell's own parser (``[System.Management.Automation.Language.Parser]::ParseInput``)
without executing any code. Every AST node type must be on an explicit allowlist; any
syntax error, unknown command, write cmdlet, file redirection, call operator (``&`` / ``.``),
method invocation, scope/drive assignment (``$env:``, ``$global:``, ``$script:``), or
secret-store reference fails closed.
"""

from __future__ import annotations

import functools
import json
import shutil
import subprocess
from collections.abc import Iterable
from pathlib import Path

_PS_AST_TIMEOUT_SECONDS = 15.0
_PS_AST_SCRIPT = Path(__file__).with_name("_ps_read_only_ast.ps1")


def _powershell_executable() -> str | None:
    return (
        shutil.which("pwsh")
        or shutil.which("pwsh.exe")
        or shutil.which("powershell.exe")
        or shutil.which("powershell")
    )


@functools.lru_cache(maxsize=256)
def _run_ps_ast_check(exe: str, reads_key: tuple[str, ...], command: str) -> bool:
    if not _PS_AST_SCRIPT.is_file():
        return False
    payload = json.dumps({"reads": list(reads_key), "command": command})
    try:
        proc = subprocess.run(
            [
                exe,
                "-NoProfile",
                "-NonInteractive",
                "-ExecutionPolicy",
                "Bypass",
                "-File",
                str(_PS_AST_SCRIPT),
            ],
            input=payload,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_PS_AST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return proc.returncode == 0 and proc.stdout.strip() == "ALLOW"


def ps_ast_is_read_only(command: str, reads: Iterable[str]) -> bool | None:
    """Validate ``command`` using PowerShell's real AST parser.

    Returns ``True``/``False`` when PowerShell is available on this host, or ``None``
    when neither ``pwsh`` nor ``powershell.exe`` is installed (e.g. Linux CI).
    """

    exe = _powershell_executable()
    if not exe or not _PS_AST_SCRIPT.is_file():
        return None
    reads_key = tuple(sorted(reads))
    return _run_ps_ast_check(exe, reads_key, command)
