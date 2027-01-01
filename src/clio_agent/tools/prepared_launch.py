"""Start a server from the environment its launcher prepared, not through the launcher.

``uvx``, ``uv run --script``, ``npx`` and ``clio-kit`` each look up a server's environment, build it where
it is missing and run a program in it. CLIO has them build it before the server starts
(:mod:`clio_agent.tools.mcp_prepare`), and where builds run outside the fence it also asks them
then which environment that is. The server's own program then starts from there: a launcher needs
the null device and the whole of its cache, which a plugin's Windows container has neither of.

What was found is kept while this process runs. The next one prepares the environment again,
which is when a launcher would look for a newer one.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace
from clio_agent.tools.uv_provisioned_launch import _console_script, _with_environment

__all__ = [
    "KIT_LAUNCH",
    "WARM",
    "is_prepared",
    "packages_of",
    "prepared_launch",
    "remember",
    "remember_joined",
    "starts_from_environment",
]

#: What a ``uvx`` environment's Python runs in place of the server: it names the environment.
WARM = "import sys; print(sys.prefix)"
#: The same question for ``clio-kit``, asked of its own code by its own Python. It changes
#: nothing: the environment was prepared before.
KIT_LAUNCH = r"""
import json, sys
import clio_kit as kit
from clio_kit.component_store import server_project
commands, folders = kit.auto_discover_mcps()
name = sys.argv[1].lower()
env = kit.subprocess_env_with_github_https_rewrite()
runtime = kit._locked_server_runtime(
    server_project(folders[name], kit.get_servers_path()), env
)
argv = kit._python_direct_launch(runtime, commands[name], tuple(sys.argv[2:]), env)
given = {key: value for key, value in env.items() if key.startswith("CLIO_KIT_LOCKED_SERVER_")}
print(json.dumps({"environment": str(runtime.environment), "argv": argv, "env": given}))
"""


@dataclass(frozen=True)
class _Launch:
    environment: Path
    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    #: The script that names the packages, and when it was last changed: then they may be others.
    script: tuple[Path, int] | None = None
    #: The folders a program of it finds commands in first; empty: a Python environment's own.
    commands: tuple[Path, ...] = ()

    def holds(self) -> bool:
        """Whether its program is there, and its script is as it was."""
        try:
            return Path(self.argv[0]).is_file() and (
                self.script is None or self.script[0].stat().st_mtime_ns == self.script[1]
            )
        except OSError:
            return False


_LOCK = threading.Lock()
_READY: dict[tuple[str, ...], _Launch] = {}
#: The last answer to each preparation, by its command: servers with other arguments share one.
_ANSWERS: dict[tuple[str, ...], str] = {}


def _key(spec: Any) -> tuple[str, ...]:
    return (str(spec.command), *map(str, spec.args))


def remember(spec: Any, prepared: tuple[str, ...], answer: str, resolved: str = "") -> None:
    """Keep what the launcher of ``spec`` answered (its last line) about the environment that
    the command ``prepared`` built. ``resolved`` is that launcher's own path.

    Where that names no program, the trace has the answer, and the server starts through its
    launcher, as declared."""
    last = next((line.strip() for line in reversed(answer.splitlines()) if line.strip()), "")
    found = (
        _kit_launch(last)
        if last.startswith("{")
        else _npx_launch(spec, last, resolved) or _uv_launch(spec, last)
    )
    trace.event(
        "TOOLS",
        "mcp_spawn_prepared_direct namespace=%s environment=%s",
        spec.name,
        found.environment if found else f"unknown: {last[:200]}",
    )
    with _LOCK:
        _ANSWERS[prepared] = answer
        if found is not None:
            _READY[_key(spec)] = found


def remember_joined(spec: Any, prepared: tuple[str, ...], resolved: str = "") -> None:
    """:func:`remember` for a server whose environment another one's start had just built."""
    with _LOCK:
        answer = _ANSWERS.get(prepared)
    if answer is not None:
        remember(spec, prepared, answer, resolved)


def _kit_launch(answer: str) -> _Launch | None:
    try:
        said = json.loads(answer)
    except ValueError:
        return None
    if not said.get("argv"):  # a server that is not Python
        return None
    return _Launch(Path(said["environment"]), tuple(said["argv"]), dict(said["env"]))


def _npx_launch(spec: Any, answer: str, resolved: str) -> _Launch | None:
    from clio_agent.tools.npx_launch import npx_program  # noqa: PLC0415

    found = npx_program(str(spec.command), spec.args, resolved, answer)
    if found is None:
        return None
    modules, argv = found
    return _Launch(modules, argv, commands=(modules / ".bin",))


def _uv_launch(spec: Any, answer: str) -> _Launch | None:
    from clio_agent.tools.uv_tool_launch import script_of, uvx_server  # noqa: PLC0415

    place = Path(answer)
    if not answer or not place.is_absolute() or not place.exists():
        return None
    command, args = str(spec.command), [str(arg) for arg in spec.args]
    if (server := uvx_server(command, args)) is not None:
        program = _console_script(place, server[0].partition("@")[0])
        return _Launch(place, (str(program), *server[1:])) if program else None
    if (script := script_of(command, args)) is not None:  # the answer is its Python
        source = Path(script[0])
        stamp = (source, source.stat().st_mtime_ns) if source.is_file() else None
        return _Launch(place.parent.parent, (answer, *script), script=stamp)
    return None


def starts_from_environment(command: str, args: Sequence[str]) -> bool:
    """Whether CLIO prepares the environment of a server declared so and starts it from there."""
    from clio_agent.tools.launcher_cache_lock import _launcher_name  # noqa: PLC0415
    from clio_agent.tools.npx_launch import _parts as _npx_parts  # noqa: PLC0415
    from clio_agent.tools.uv_launcher import parse_uv_run_launcher  # noqa: PLC0415
    from clio_agent.tools.uv_tool_launch import script_of, uvx_server  # noqa: PLC0415

    return (
        (_launcher_name(command) == "clio-kit" and [*args[:1]] == ["mcp-server"])
        or uvx_server(command, args) is not None
        or _npx_parts(command, args) is not None
        or script_of(command, args) is not None
        or parse_uv_run_launcher(command, list(args)) is not None
    )


def is_prepared(spec: Any) -> bool:
    """Whether ``spec``'s environment was prepared in this process and still holds."""
    with _LOCK:
        found = _READY.get(_key(spec))
        if found is not None and not found.holds():
            del _READY[_key(spec)]  # a cache was cleaned, or the script changed
            found = None
    return found is not None


def packages_of(command: str, args: Sequence[str]) -> Path | None:
    """The folder of packages CLIO had ``npx`` prepare for a server that starts as ``command``
    with ``args``; ``None`` for any other. The command line alone must not open such a folder:
    those of other plugins are beside it."""
    line = (command, *args)
    with _LOCK:
        found = (one for one in _READY.values() if one.commands and one.argv == line)
        return next((one.environment for one in found), None)


def prepared_launch(
    spec: Any, env: Mapping[str, str]
) -> tuple[str, list[str], dict[str, str]] | None:
    """``(command, args, env)`` that starts ``spec``'s server from its environment, if it is
    known and still there."""
    if not is_prepared(spec):
        return None
    found = _READY[_key(spec)]
    if found.commands:
        first = (*map(str, found.commands), env.get("PATH", ""))
        return found.argv[0], list(found.argv[1:]), {**env, "PATH": os.pathsep.join(first)}
    scripts = found.environment / ("Scripts" if os.name == "nt" else "bin")
    given = _with_environment({**env, **found.env}, found.environment, scripts)
    return found.argv[0], list(found.argv[1:]), given
