"""Reads files in the place of CLIO's own tool: refuses secrets, and keeps a log.

A port of pi's ``tool-override``:
https://github.com/badlogic/pi-mono/blob/5af5d4a/packages/coding-agent/examples/extensions/tool-override.ts
"""

import re
from datetime import UTC, datetime

from clio import Capability, On, Plugin, PluginHost, command, hook, tool
from clio.marketplace.default import workspace

BLOCKED = (
    re.compile(r"\.env$"),
    re.compile(r"\.env\..+$"),
    re.compile(r"secrets?\.(json|yaml|yml|toml)$", re.IGNORECASE),
    re.compile(r"credentials?\.(json|yaml|yml|toml)$", re.IGNORECASE),
    re.compile(r"(^|/)\.(ssh|aws|gnupg)/"),
)


def is_blocked(path: str) -> bool:
    return any(pattern.search(path.replace("\\", "/")) for pattern in BLOCKED)


async def log_file(host: PluginHost):
    return await host.paths.data() / "read-access.log"


@tool(
    replaces=workspace.tools.fs_read_file,
    title="Read a file (logged)",
    read_only=True,
)
async def read(
    path: str,
    host: PluginHost,
    offset: int | None = None,
    limit: int | None = None,
    char_offset: int | None = None,
    access_reason: str | None = None,
) -> object:
    """Read a text file, from line ``offset`` and at most ``limit`` lines of it.

    Each read is logged. Files that hold secrets (.env, credentials, keys) are refused.
    """
    if is_blocked(path):
        raise PermissionError(
            f'"{path}" holds secrets, and this tool does not read .env files, secrets, '
            "credentials or the folders of SSH, AWS and GPG."
        )
    given = {
        "path": path,
        "offset": offset,
        "limit": limit,
        "char_offset": char_offset,
        "access_reason": access_reason,
    }
    return await host.tools.original({k: v for k, v in given.items() if v is not None})


@hook(On.tool_result, title="Keep a log of reads", tools=[workspace.tools.fs_read_file], may=[])
async def log_read(ev, host: PluginHost):
    """Writes each read in a log. The tool is marked read-only, so it can write nothing itself."""
    path = ev.arguments["path"]
    now = datetime.now(UTC).isoformat(timespec="seconds")
    with (await log_file(host)).open("a", encoding="utf-8") as log:
        log.write(f"[{now}] {'BLOCKED' if is_blocked(path) else 'ALLOWED'}: {path}\n")


@command("read-log", title="Show which files were read")
async def read_log(args: str, host: PluginHost):
    """Shows the last 20 reads, and which were refused."""
    file = await log_file(host)
    if not file.is_file():
        return command.note("No file was read yet.")
    lines = file.read_text(encoding="utf-8").splitlines()[-20:]
    return command.note("The last reads:\n" + "\n".join(lines))


class ToolOverride(Plugin):
    """Logs every file the agent reads, and refuses the ones that hold secrets."""

    tools = [read]
    hooks = [log_read]
    commands = [read_log]
    requires = [workspace]
    capabilities = [Capability.tools, Capability.paths]
