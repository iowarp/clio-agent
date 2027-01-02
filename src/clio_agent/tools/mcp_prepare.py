"""Prepare a declared stdio MCP server separately from starting it.

Starting a plugin's MCP server used to do everything at once, inside the server spawn:
``uv run --project <plugin>`` resolved and synced the plugin's environment into
``<plugin>/.venv`` (writing into the installed plugin folder), and only then started the
server -- all of it measured against the server's start-up liveness, and repeated by a
second spawn when the session later connected. This module splits that work:

* **Provision** (:func:`provision`): build the server's environment with a separate,
  short-lived command, before the server starts.

  - A ``uv run --project <dir> <script>`` launcher syncs with ``uv sync --project <dir>``
    into a CLIO-owned environment (:func:`project_environment_dir`, under CLIO's cache)
    named by ``UV_PROJECT_ENVIRONMENT``, which every later spawn of the server also gets
    (:func:`uv_project_environment`), so nothing is written into the plugin folder. A
    marker in that environment records the inputs it was built from; while they match,
    provisioning is a file read.
  - A ``clio-kit mcp-server <name>`` launcher is prepared with
    ``clio-kit mcp-server --prepare <name>`` when the installed clio-kit offers that option
    (it is detected from ``clio-kit mcp-server --help``). Its one ``clio-kit.mcp-prepare.v1``
    result line on stdout is read, and its exit status maps to a typed reason
    (:data:`KIT_PREPARE_EXIT_REASONS`). Where builds run outside the
    fence (Windows, :func:`builds_outside_fence`), an older clio-kit is prepared by running
    its own build in the launcher's interpreter with the server's start left out
    (:data:`_KIT_BUILD_SHIM`, a fallback only). Otherwise an older clio-kit builds the
    environment when the server starts, as before; the provision step then records the
    typed reason :data:`PROVISION_UNSUPPORTED_LAUNCHER` and moves on.
  - Where builds run outside the fence, a ``uvx`` / ``uv tool run`` launcher is prepared
    by the same command with the server replaced by a ``python -c`` that names it
    (:func:`uvx_warm_argv`): it builds the ephemeral environment, a git source's clone
    included, into the cache the server's start then reuses.
  - So is a script that names its own packages (``uv run --script server.py``), by
    ``uv sync --script`` (:func:`uv_script_sync_argv`).
  - So is an ``npx`` package (:func:`.npx_launch.npx_warm_argv`).
  - Any other launcher has nothing to provision (:data:`PROVISION_NOT_APPLICABLE`).

  On Windows the provisioning command runs outside the sandbox: the AppContainer denies
  the executable writes a ``uv`` build makes (#1991). The server still starts confined.

* **Start**: the server is then started once; its tools are listed over that same
  connection (``gact.mcp_readiness``), not by a second, listing-only spawn.

Every namespace's preparation has one visible state in :data:`_STATES`
(``preparing`` / ``ready`` / ``failed``) with the phase it is in and, for a failure, a
typed reason from :data:`PREPARE_REASONS`. The MCP status surfaces read it
(:func:`preparation_state`) and callers can wait on it (:func:`wait_for_namespaces`).
A failure is never remembered as terminal: the next preparation starts fresh.
"""

from __future__ import annotations

import contextvars
import hashlib
import json
import logging
import os
import re
import subprocess
import sys
import threading
import time
from collections.abc import Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field, replace
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace
from clio_agent.tools.mcp_kit_build_shim import (
    _ENVIRONMENT_REPAIR_FAILED,
    _KIT_BUILD_SHIM,
    _KIT_SHIM_UNSUPPORTED,
)
from clio_agent.tools.npx_launch import npx_warm_argv
from clio_agent.tools.prepared_launch import (
    KIT_LAUNCH,
    WARM,
    is_prepared,
    remember,
    remember_joined,
)
from clio_agent.tools.uv_tool_launch import (
    launcher_interpreter,
    uv_script_sync_argv,
    uvx_warm_argv,
)

logger = logging.getLogger(__name__)

PREPARING = "preparing"
READY = "ready"
FAILED = "failed"

#: The phases a preparation passes through (the same words the session's
#: ``infrastructure.dependency.changed`` events use).
PHASE_PROVISION = "provision"
PHASE_LAUNCH = "launch"  # start the server and list its tools over that connection
PHASE_CONNECT = "connect"  # connect a server whose tools are already listed

#: Provision outcomes that are not failures (each still recorded, never silent).
PROVISIONED = "provisioned"
PROVISION_CACHED = "provision_cached"
PROVISION_NOT_APPLICABLE = "provision_not_applicable"
PROVISION_UNSUPPORTED_LAUNCHER = "mcp_prepare_provision_unsupported_launcher"

#: Typed failure reasons of a preparation (closed set).
LAUNCHER_MISSING = "mcp_prepare_launcher_missing"
PROVISION_FAILED = "mcp_prepare_provision_failed"
PROVISION_NO_PROGRESS = "mcp_prepare_provision_no_progress"
START_FAILED = "mcp_prepare_start_failed"
START_NO_PROGRESS = "mcp_prepare_start_no_progress"
CACHE_LOCK_TIMEOUT = "mcp_prepare_cache_lock_timeout"
PROVISION_ACCESS_DENIED = "mcp_prepare_provision_access_denied"
PROVISION_PATH_TOO_LONG = "mcp_prepare_provision_path_too_long"
PROVISION_UNKNOWN_SERVER = "mcp_prepare_provision_unknown_server"
PROVISION_USAGE = "mcp_prepare_provision_usage"
PROVISION_NETWORK = "mcp_prepare_provision_network"
PROVISION_UV_MISSING = "mcp_prepare_provision_uv_missing"
PROVISION_ENVIRONMENT_INVALID = "mcp_prepare_provision_environment_invalid"
PLUGIN_PACKAGES = "mcp_prepare_plugin_packages"
PREPARE_REASONS: dict[str, str] = {
    PLUGIN_PACKAGES: "The npm packages of the server's plugin could not be installed.",
    LAUNCHER_MISSING: "The server's launcher command is not installed or not on PATH.",
    PROVISION_FAILED: "Building the server's environment failed (see detail).",
    PROVISION_ACCESS_DENIED: (
        "Building the server's environment was denied writing its executables (Windows "
        "'Failed to update Windows PE resources ... Access is denied'), as inside the "
        "AppContainer sandbox or under antivirus quarantine (see detail)."
    ),
    PROVISION_PATH_TOO_LONG: (
        "Building the server's environment hit the Windows path limit (WinError 206). "
        "Use a shorter CLIO_AGENT_HOME or CLIO_KIT_CACHE_DIR, or enable Windows long paths."
    ),
    PROVISION_UNKNOWN_SERVER: (
        "The installed clio-kit does not know this server (clio-kit 'mcp-server --prepare' "
        "exit 1). Update clio-kit or correct the server name in the declaration."
    ),
    PROVISION_USAGE: (
        "clio-kit rejected the preparation command as a usage error (exit 2), for example "
        "a declaration that combines the server with --branch."
    ),
    PROVISION_NETWORK: (
        "Building the server's environment could not download its packages (clio-kit "
        "'mcp-server --prepare' exit 13: fetch, connect or DNS failure). Check network or "
        "proxy access to the package index."
    ),
    PROVISION_UV_MISSING: (
        "clio-kit could not find 'uv' to build the server's environment (exit 14). Install "
        "uv or put it on PATH."
    ),
    PROVISION_ENVIRONMENT_INVALID: (
        "The server's environment directory is not a valid Python environment (a build "
        "or removal was interrupted) and could not be replaced: a file in it is held "
        "open, or its lock stayed busy. It is retried on the next start (see detail)."
    ),
    PROVISION_NO_PROGRESS: (
        "Building the server's environment stopped making progress, or ran past "
        "tools.mcp.provision_max_wait_s."
    ),
    START_FAILED: "The server process did not start or closed its connection.",
    START_NO_PROGRESS: (
        "The server neither answered nor did any work for tools.mcp.no_progress_s, or "
        "was still starting at tools.mcp.max_wait_s."
    ),
    CACHE_LOCK_TIMEOUT: "Another start held the shared launcher cache past its ceiling.",
    PROVISION_UNSUPPORTED_LAUNCHER: (
        "The installed launcher cannot prepare a server separately (clio-kit without "
        "'mcp-server --prepare'); the environment is built when the server starts."
    ),
}

_ENV_VAR = "UV_PROJECT_ENVIRONMENT"
_MARKER = ".clio-provisioned.json"
_DEFAULT_PROVISION_MAX_WAIT_S = 900.0
_POLL_S = 0.25

#: ``uv run`` options that ``uv sync`` takes with the same meaning (value-taking).
_SYNC_VALUE_FLAGS = frozenset(
    {
        "--project",
        "--directory",
        "--package",
        "--python",
        "-p",
        "--extra",
        "--group",
        "--no-group",
        "--only-group",
        "--index",
        "--default-index",
        "--index-url",
        "--extra-index-url",
        "--find-links",
        "-f",
        "--prerelease",
        "--resolution",
        "--exclude-newer",
    }
)
#: ``uv run`` options that ``uv sync`` takes with the same meaning (standalone).
_SYNC_BOOL_FLAGS = frozenset(
    {
        "--frozen",
        "--locked",
        "--dev",
        "--no-dev",
        "--only-dev",
        "--all-extras",
        "--all-groups",
        "--no-default-groups",
        "--no-editable",
        "--no-install-project",
        "--all-packages",
        "--no-sources",
        "--offline",
    }
)


class PrepareError(RuntimeError):
    """A typed preparation failure: ``reason`` is a :data:`PREPARE_REASONS` key."""

    def __init__(self, reason: str, detail: str, *, command: str = "") -> None:
        self.reason = reason
        self.detail = detail
        #: The declared launcher a ``LAUNCHER_MISSING`` names (DC5: typed, not parsed).
        self.command = command
        super().__init__(f"{reason}: {detail}")


# --------------------------------------------------------------------------- #
# Where a ``uv run --project`` server's environment lives                     #
# --------------------------------------------------------------------------- #


def project_environment_dir(project_dir: str) -> Path:
    """CLIO's environment for one ``uv`` project: ``<cache>/mcp/<12-hex>``."""

    from clio_agent import paths  # noqa: PLC0415 - paths reads the environment late

    resolved = Path(project_dir).expanduser()
    try:
        resolved = resolved.resolve()
    except OSError:
        pass
    digest = hashlib.sha256(os.path.normcase(str(resolved)).encode("utf-8")).hexdigest()[:12]
    return paths.mcp_build_cache_dir() / "mcp" / digest


def _uv_run(command: str, args: Sequence[str]) -> Any:
    from clio_agent.tools.uv_launcher import parse_uv_run_launcher  # noqa: PLC0415

    return parse_uv_run_launcher(command, [str(arg) for arg in args])


def uv_project_environment(
    command: str, args: Sequence[str], declared_env: Mapping[str, str]
) -> dict[str, str]:
    """``{UV_PROJECT_ENVIRONMENT: ...}`` for a ``uv run --project`` server, else ``{}``.

    A declaration that names its own environment keeps it, and a ``--no-sync`` launcher
    runs the environment its project already has (it declared that environment binding).
    """

    if _ENV_VAR in declared_env:
        return {}
    launcher = _uv_run(command, args)
    if launcher is None or launcher.sync_disabled:
        return {}
    return {_ENV_VAR: str(project_environment_dir(launcher.project_dir))}


# --------------------------------------------------------------------------- #
# Provision                                                                   #
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ProvisionPlan:
    """One provisioning command: ``argv`` with the extra ``env`` it runs under."""

    argv: tuple[str, ...]
    env: dict[str, str] = field(default_factory=dict)
    marker_dir: str = ""
    fingerprint: str = ""
    #: Project root for a ``uv run --project`` build (used for prebuilt adoption & Python reuse).
    project_dir: str = ""
    #: The command's exit status meaning "this launcher cannot provision" (0: none).
    unsupported_exit: int = 0
    #: ``clio-kit mcp-server --prepare``: one result line on stdout, typed exit codes.
    kit_prepare: bool = False
    #: What then says which environment that was (:mod:`.prepared_launch`): a command of its
    #: own, or ``()`` where ``argv`` already printed it. ``None``: nothing is asked.
    asks: tuple[str, ...] | None = None
    #: The launcher ``argv`` stands for, where that is not its first word.
    launcher: str = ""
    #: It is such a command: its answer is on stdout, and what went wrong on stderr.
    question: bool = False


def _sync_argv(command: str, args: Sequence[str]) -> list[str]:
    """The ``uv sync`` argv for a ``uv run`` launcher: its project flags, nothing else.

    Only called for an argv :func:`~clio_agent.tools.uv_launcher.parse_uv_run_launcher`
    accepted, so every option before the entry point is one it models.
    """

    from clio_agent.tools.uv_launcher import _VALUE_FLAGS  # noqa: PLC0415

    argv = [command, "sync"]
    tokens = [str(arg) for arg in args][1:]  # drop "run"
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token == "--" or not token.startswith("-") or token == "-":
            break
        flag, _, inline = token.partition("=")
        takes_value = flag in _VALUE_FLAGS and not inline
        if flag in _SYNC_VALUE_FLAGS or flag in _SYNC_BOOL_FLAGS:
            argv.extend(tokens[index : index + (2 if takes_value else 1)])
        index += 2 if takes_value else 1
    return argv


def _project_fingerprint(project_dir: str, argv: Sequence[str]) -> str:
    digest = hashlib.sha256(json.dumps(list(argv[1:])).encode("utf-8"))
    for name in ("pyproject.toml", "uv.lock", ".python-version"):
        try:
            digest.update(name.encode() + b"\0" + (Path(project_dir) / name).read_bytes())
        except OSError:
            digest.update(name.encode() + b"\0-")
    return digest.hexdigest()


_PREPARE_OPTION: dict[tuple[str, ...], bool] = {}
_PREPARE_OPTION_LOCK = threading.Lock()


def launcher_supports_prepare(command: str | Sequence[str]) -> bool:
    """Whether this clio-kit offers ``mcp-server --prepare`` (read once from its help).

    ``command`` is the launcher executable, or the full launcher prefix when clio-kit
    runs through the desktop runtime's interpreter (``python -c <entry>``).
    """

    prefix = (command,) if isinstance(command, str) else tuple(command)
    with _PREPARE_OPTION_LOCK:
        known = _PREPARE_OPTION.get(prefix)
    if known is not None:
        return known
    try:
        done = subprocess.run(  # noqa: S603 - the declared launcher, fixed arguments
            [*prefix, "mcp-server", "--help"],
            capture_output=True,
            text=True,
            timeout=20,
            check=False,
            stdin=subprocess.DEVNULL,
        )
        supported = done.returncode == 0 and "--prepare" in done.stdout
    except (OSError, subprocess.TimeoutExpired):
        supported = False
    with _PREPARE_OPTION_LOCK:
        _PREPARE_OPTION[prefix] = supported
    return supported


def builds_outside_fence() -> bool:
    """Whether MCP environments are built unconfined, before the confined server starts.

    On Windows the fence (AppContainer, or the offline sandbox accounts) cannot host a
    ``uv`` build: writing a console script's PE resources is denied (#1991). The build
    is CLIO's own step, like installing the plugin, so it runs outside; the server it
    builds for still starts confined. Elsewhere the fence hosts the build unchanged.
    """

    return os.name == "nt"


def _kit_build_plan(interpreter: str, args: Sequence[str], env: Mapping[str, str]) -> ProvisionPlan:
    return ProvisionPlan(
        argv=(interpreter, "-c", _KIT_BUILD_SHIM, *[str(arg) for arg in args[1:]]),
        env=dict(env),
        unsupported_exit=_KIT_SHIM_UNSUPPORTED,
    )


def _clio_kit_plan(
    prefix: tuple[str, ...], interpreter: str | None, args: Sequence[str], env: Mapping[str, str]
) -> ProvisionPlan | str:
    """``mcp-server --prepare`` when offered, else the build shim where builds run outside."""

    if launcher_supports_prepare(prefix if len(prefix) > 1 else prefix[0]):
        return ProvisionPlan(
            argv=(*prefix, "mcp-server", "--prepare", args[1]),
            env=dict(env),
            kit_prepare=True,
            asks=(interpreter, "-c", KIT_LAUNCH, *args[1:])
            if builds_outside_fence() and interpreter
            else None,
        )
    if builds_outside_fence() and interpreter:
        return _kit_build_plan(interpreter, args, env)
    return PROVISION_UNSUPPORTED_LAUNCHER


#: A plugin's server reads its environment and does not write there, so Python could not keep what
#: it compiles and would do it again at every start.
_COMPILED = {"UV_COMPILE_BYTECODE": "1"}


def provision_plan(spec: Any, resolved_command: str) -> ProvisionPlan | str:
    """The provisioning command for ``spec``, or the typed outcome when there is none."""

    from clio_agent.tools.launcher_cache_lock import _launcher_name  # noqa: PLC0415

    command, args = str(spec.command), [str(arg) for arg in spec.args]
    if builds_outside_fence():
        if (warm := uvx_warm_argv(command, args, resolved_command)) is not None:
            return ProvisionPlan(argv=warm, env=dict(_COMPILED), asks=())
        if (npx := npx_warm_argv(command, args, resolved_command)) is not None:
            return ProvisionPlan(argv=npx, asks=(), launcher=resolved_command)
        if (sync := uv_script_sync_argv(command, args, resolved_command)) is not None:
            where = (resolved_command, "python", "find", *sync[-2:])
            return ProvisionPlan(argv=sync, env=dict(_COMPILED), asks=where)
    launcher = _uv_run(command, args)
    if launcher is not None:
        if launcher.sync_disabled:
            return PROVISION_NOT_APPLICABLE
        argv = _sync_argv(resolved_command, args)
        redirect = uv_project_environment(command, args, spec.env)
        environment = redirect.get(_ENV_VAR) or str(spec.env.get(_ENV_VAR, ""))
        return ProvisionPlan(
            argv=tuple(argv),
            env={**redirect, **(_COMPILED if builds_outside_fence() else {})},
            marker_dir=environment,
            fingerprint=_project_fingerprint(launcher.project_dir, argv),
            project_dir=launcher.project_dir,
        )
    if _launcher_name(command) == "clio-kit" and len(args) >= 2 and args[0] == "mcp-server":
        interpreter = launcher_interpreter(resolved_command) if builds_outside_fence() else None
        return _clio_kit_plan((resolved_command,), interpreter, args, {})
    return PROVISION_NOT_APPLICABLE


def bundled_provision_plan(
    launcher: tuple[str, Sequence[str], Mapping[str, str]],
) -> ProvisionPlan | str:
    """The provisioning plan for a server the desktop runtime starts with its own interpreter.

    ``launcher`` is :func:`~clio_agent.tools.desktop_mcp_runtime.bundled_module_launcher`'s
    result. A preinstalled adapter (the Web Search MCP) has nothing to build; a bundled
    clio-kit server is prepared through the same interpreter, with the same environment
    (bundled ``uv`` on ``PATH``, ``CLIO_KIT_CACHE_DIR``) as the server's start.
    """

    from clio_agent.tools.desktop_mcp_runtime import CLIO_KIT_ENTRY  # noqa: PLC0415

    executable, argv, env = launcher
    argv = [str(value) for value in argv]
    if argv[:2] != ["-c", CLIO_KIT_ENTRY]:
        return PROVISION_NOT_APPLICABLE
    args = argv[2:]
    if len(args) < 2 or args[0] != "mcp-server":
        return PROVISION_NOT_APPLICABLE
    prefix = (str(executable), "-c", CLIO_KIT_ENTRY)
    return _clio_kit_plan(prefix, str(executable), args, env)


def provision_max_wait_s() -> float:
    """``tools.mcp.provision_max_wait_s`` (900 s): ceiling on building one environment."""

    from clio_agent import conf  # noqa: PLC0415

    value = conf.resolve(
        "tools.mcp.provision_max_wait_s",
        env="CLIO_MCP_PROVISION_MAX_WAIT_S",
        default=_DEFAULT_PROVISION_MAX_WAIT_S,
        cast=conf.as_float,
    )
    return value if value > 0 else _DEFAULT_PROVISION_MAX_WAIT_S


def _marker_matches(plan: ProvisionPlan) -> bool:
    from clio_agent.tools.mcp_environment_repair import environment_problem  # noqa: PLC0415

    if not plan.marker_dir or not plan.fingerprint:
        return False
    try:
        recorded = json.loads((Path(plan.marker_dir) / _MARKER).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(recorded, dict) or recorded.get("fingerprint") != plan.fingerprint:
        return False
    # A recorded build whose environment was since damaged is built again.
    environment = Path(plan.marker_dir)
    return (environment / "pyvenv.cfg").is_file() and environment_problem(environment) is None


def _write_marker(plan: ProvisionPlan) -> None:
    if not plan.marker_dir or not plan.fingerprint:
        return
    marker = Path(plan.marker_dir) / _MARKER
    partial = marker.with_name(f"{_MARKER}.{os.getpid()}.tmp")
    try:
        partial.write_text(
            json.dumps({"fingerprint": plan.fingerprint, "argv": list(plan.argv[1:])}),
            encoding="utf-8",
        )
        os.replace(partial, marker)  # never a half-written marker
    except OSError as exc:  # the environment is built; only the shortcut is lost
        partial.unlink(missing_ok=True)
        trace.event("TOOLS", "mcp_prepare_marker_unwritable path=%s error=%r", marker, exc)


def _plan_label(plan: ProvisionPlan) -> str:
    """A short name for ``plan``'s command in failures (never the build shim's source)."""

    if plan.question:
        return f"{Path(plan.argv[0]).stem} (which environment)"
    if plan.launcher:
        return f"npx {' '.join(w for w in plan.argv if w.startswith('--package='))} (package only)"
    if plan.unsupported_exit:
        return f"clio-kit mcp-server {' '.join(plan.argv[3:])} (build only)"
    if plan.kit_prepare:
        return f"clio-kit mcp-server --prepare {plan.argv[-1]}"
    if plan.argv[-3:] == ("python", "-c", WARM):
        return f"{Path(plan.argv[0]).stem} {' '.join(plan.argv[1:-3])} (environment only)"
    return " ".join(plan.argv[:2])


#: ``clio-kit mcp-server --prepare`` exit status -> typed reason (clio-kit #402 contract).
KIT_PREPARE_EXIT_REASONS: dict[int, str] = {
    1: PROVISION_UNKNOWN_SERVER,
    2: PROVISION_USAGE,
    10: PROVISION_FAILED,
    11: PROVISION_ACCESS_DENIED,
    12: PROVISION_PATH_TOO_LONG,
    13: PROVISION_NETWORK,
    14: PROVISION_UV_MISSING,
}
#: The same contract's ``error`` kinds, for an exit status outside the table above.
_KIT_PREPARE_ERROR_REASONS: dict[str, str] = {
    "unknown_server": PROVISION_UNKNOWN_SERVER,
    "build_failed": PROVISION_FAILED,
    "access_denied": PROVISION_ACCESS_DENIED,
    "path_too_long": PROVISION_PATH_TOO_LONG,
    "network": PROVISION_NETWORK,
    "uv_missing": PROVISION_UV_MISSING,
}
KIT_PREPARE_SCHEMA = "clio-kit.mcp-prepare.v1"


def kit_prepare_result(stdout: str) -> dict[str, Any] | None:
    """The ``clio-kit.mcp-prepare.v1`` result line in ``stdout`` (the last one), if any."""

    for line in reversed(stdout.splitlines()):
        line = line.strip()
        if not line.startswith("{"):
            continue
        try:
            value = json.loads(line)
        except ValueError:
            continue
        if isinstance(value, dict) and value.get("schema") == KIT_PREPARE_SCHEMA:
            return value
    return None


def kit_prepare_reason(returncode: int, result: Mapping[str, Any] | None, output: str) -> str:
    """The typed reason of a failed ``--prepare``: its exit code, then its result's kind."""

    reason = KIT_PREPARE_EXIT_REASONS.get(returncode)
    if reason is None and result is not None:
        reason = _KIT_PREPARE_ERROR_REASONS.get(str(result.get("error") or ""))
    return reason or _failure_reason(output)


def _failure_reason(output: str) -> str:
    """The typed reason a failed build's ``output`` names (Windows-specific causes)."""

    lowered = output.lower()
    if any(
        marker in lowered
        for marker in (
            _ENVIRONMENT_REPAIR_FAILED,
            "not a valid python environment",
            "failed to query python interpreter",
        )
    ):
        return PROVISION_ENVIRONMENT_INVALID
    if "windows pe resources" in lowered:
        return PROVISION_ACCESS_DENIED
    if any(
        marker in lowered
        for marker in ("os error 206", "winerror 206", "filename or extension is too long")
    ):
        return PROVISION_PATH_TOO_LONG
    return PROVISION_FAILED


class _UnsupportedLauncher(Exception):
    """The provisioning command reported :attr:`ProvisionPlan.unsupported_exit`."""


def _spawn(plan: ProvisionPlan, cwd: str) -> Any:
    """``plan``'s spawn: unconfined where builds run outside the fence, else confined."""

    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle

    if builds_outside_fence():
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
        return _Unconfined(
            command=plan.argv[0],
            args=list(plan.argv[1:]),
            popen_kwargs={"creationflags": flags} if flags else {},
        )
    return sandbox.wrap_confined(
        plan.argv[0],
        list(plan.argv[1:]),
        write_roots=sandbox.effective_write_roots(sandbox.PROFILE_FLEET, workspace_root=None),
        net_policy=sandbox.NET_ALLOW_RECORD,
        profile=sandbox.PROFILE_FLEET,
        pdeathsig=True,
        cwd=cwd,
    )


@dataclass
class _Unconfined:
    """An unconfined spawn with :class:`~clio_agent.runtime.sandbox.ConfinedSpawn`'s shape."""

    command: str
    args: list[str]
    popen_kwargs: dict[str, Any] = field(default_factory=dict)

    def launch_env(self, env: Mapping[str, str]) -> dict[str, str]:
        """``env``: there is no fence whose needs it lacks."""

        return dict(env)

    def release(self) -> None:
        """Nothing to release: no egress channel was opened."""


def _kill_tree(process: subprocess.Popen[bytes]) -> None:
    import psutil  # noqa: PLC0415

    try:
        children = psutil.Process(process.pid).children(recursive=True)
    except psutil.Error:
        children = []
    for child in children:
        try:
            child.kill()
        except psutil.Error:
            continue
    process.kill()
    process.wait()


#: The process trees of this process's provisions now running, by provisioning pid.
_RUNNING: dict[int, Any] = {}
_RUNNING_LOCK = threading.Lock()


def running_provisions() -> tuple[Any, ...]:
    """The :class:`~clio_agent.runtime.progress.ProcessTreeWork` of each running provision.

    A server whose ``uv run`` queues behind a build's uv lock does no work of its own
    while that build does; its wait measures these trees too
    (:func:`clio_agent.tools.mcp_server_progress.wait_while_server_works`).
    """

    with _RUNNING_LOCK:
        return tuple(_RUNNING.values())


def _run_provision_process(
    namespace: str, plan: ProvisionPlan, env: dict[str, str], cwd: str, deadline: float
) -> tuple[int, str, str]:
    """Run one provisioning process while its tree works, within the build deadline."""

    from clio_agent.runtime.progress import ProcessTreeWork, progressed  # noqa: PLC0415
    from clio_agent.tools.mcp_server_progress import mcp_no_progress_s  # noqa: PLC0415

    confined = _spawn(plan, cwd)
    label = _plan_label(plan)
    trace.event(
        "TOOLS",
        "mcp_prepare_provision_start namespace=%s command=%s fence=%s",
        namespace,
        label,
        "outside" if isinstance(confined, _Unconfined) else "confined",
    )
    try:
        process = subprocess.Popen(  # noqa: S603 - declared launcher, composed argv
            [confined.command, *confined.args],
            env=confined.launch_env(env),
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            # ``--prepare`` keeps stdout for its one result line; uv's output is on stderr.
            stderr=subprocess.PIPE if plan.kit_prepare or plan.question else subprocess.STDOUT,
            **confined.popen_kwargs,
        )
    except OSError as exc:
        confined.release()
        raise PrepareError(LAUNCHER_MISSING, f"{plan.argv[0]}: {exc}") from exc
    output: list[bytes] = []
    errors: list[bytes] = []
    readers = [
        threading.Thread(
            target=lambda stream, sink: sink.extend(iter(lambda: stream.read(4096), b"")),
            args=(stream, sink),
            name=f"clio-provision-{namespace}",
            daemon=True,
        )
        for stream, sink in ((process.stdout, output), (process.stderr, errors))
        if stream is not None
    ]
    for reader in readers:
        reader.start()
    tree = ProcessTreeWork(process.pid)
    window = mcp_no_progress_s()
    started = last_check = time.monotonic()
    last = tree.sample()
    with _RUNNING_LOCK:
        _RUNNING[process.pid] = tree
    try:
        while (code := process.poll()) is None:
            time.sleep(_POLL_S)
            now = time.monotonic()
            if now - last_check < window and now < deadline:
                continue
            work = tree.sample()
            if not progressed(work, last) or now >= deadline:
                _kill_tree(process)
                why = "no progress" if now < deadline else "ceiling reached"
                raise PrepareError(
                    PROVISION_NO_PROGRESS, f"{label} {why} after {now - started:.0f}s"
                )
            last, last_check = work, now
    finally:
        with _RUNNING_LOCK:
            _RUNNING.pop(process.pid, None)
        for reader in readers:
            reader.join(timeout=5)
        confined.release()
    stdout = b"".join(output).decode("utf-8", errors="replace").strip()
    stderr = b"".join(errors).decode("utf-8", errors="replace").strip()
    return code, stdout, stderr


def _run_provision(
    namespace: str, plan: ProvisionPlan, env: dict[str, str], cwd: str, spec: Any
) -> dict[str, Any] | None:
    """Run ``plan``, keep what it says about its environment (:mod:`.prepared_launch`), and
    return the kit prepare result, or raise a typed failure."""

    started = time.monotonic()
    deadline = started + provision_max_wait_s()
    code, stdout, stderr = _run_provision_process(namespace, plan, env, cwd, deadline)
    # Only uv's environment-only warm-up is safe to repeat, never the server or its tools.
    if (
        os.name == "nt"
        and code == 2
        and plan.argv[-3:] == ("python", "-c", WARM)
        and "failed to rename file" in stdout
        and "(os error 32)" in stdout
        and time.monotonic() + 0.5 < deadline
    ):
        trace.event(
            "TOOLS",
            "mcp_prepare_provision_retry namespace=%s reason=uv_cache_rename_sharing_violation "
            "winerror=32 attempt=2",
            namespace,
        )
        time.sleep(0.5)
        code, stdout, stderr = _run_provision_process(namespace, plan, env, cwd, deadline)
    label = _plan_label(plan)
    if code == 0 and plan.asks is not None:
        said = stdout
        if plan.asks:
            ask = replace(plan, argv=plan.asks, asks=None, question=True)
            asked, said, why = _run_provision_process(namespace, ask, env, cwd, deadline)
            if asked != 0:
                said = why[-200:]  # the server starts through its launcher then
        remember(spec, plan.argv, said, plan.launcher)
    if plan.kit_prepare:
        result = kit_prepare_result(stdout)
        if code == 0:
            return result
        detail = str((result or {}).get("detail") or "") or (stderr or stdout)[-1500:]
        raise PrepareError(
            kit_prepare_reason(code, result, f"{stderr}\n{stdout}"),
            f"{label} exited {code}: {detail}",
        )
    if code != 0:
        text = stdout
        if plan.unsupported_exit and code == plan.unsupported_exit:
            raise _UnsupportedLauncher(text[-500:])
        raise PrepareError(_failure_reason(text), f"{label} exited {code}: {text[-1500:]}")
    if phases := _UV_PHASE_LINE.findall(stdout):
        trace.event(
            "TOOLS",
            "mcp_prepare_uv_phases namespace=%s seconds=%.1f %s",
            namespace,
            time.monotonic() - started,
            "; ".join(line.strip() for line in phases),
        )
    return None


#: uv's own per-phase summary lines (resolve, git fetch, download/build, venv install).
_UV_PHASE_LINE = re.compile(
    r"^\s*(?:Resolved|Updated|Prepared|Built|Installed|Downloaded) .*$", re.MULTILINE
)


@contextmanager
def _owned_environment(environment: str) -> Iterator[None]:
    """Hold CLIO's own ``uv`` project environment's lock while it is built.

    Builds of one environment are serialized across processes, and one an interrupted
    build left invalid is removed first, so ``uv sync`` rebuilds it instead of refusing it.
    Empty ``environment`` (a declared or clio-kit environment) does nothing.
    """

    if not environment:
        yield
        return
    from clio_agent.tools.mcp_environment_repair import (  # noqa: PLC0415
        LOCKS_DIRNAME,
        environment_lock,
        repair_environment,
    )

    target = Path(environment)
    lock_root = target.parent / LOCKS_DIRNAME
    ceiling = provision_max_wait_s()
    with environment_lock(lock_root, target.name, timeout=ceiling) as locked:
        if not locked:
            raise PrepareError(
                CACHE_LOCK_TIMEOUT, f"{target.name}: another build held it past {ceiling:.0f}s"
            )
        repair_environment(target, lock_root, lock_held=True)
        yield


def _flight_key(plan: ProvisionPlan) -> str:
    """One build's identity: the same command in the same environment is one flight."""

    return hashlib.sha256(
        json.dumps([list(plan.argv), sorted(plan.env.items())]).encode("utf-8")
    ).hexdigest()[:24]


@dataclass
class _Flight:
    """One in-process provision that every concurrent caller of the same build shares."""

    done: threading.Event = field(default_factory=threading.Event)
    outcome: str = ""
    result: dict[str, Any] | None = None
    error: BaseException | None = None


_FLIGHTS: dict[str, _Flight] = {}
_FLIGHTS_LOCK = threading.Lock()


@contextmanager
def _peer_builds_excluded(key: str, label: str) -> Iterator[None]:
    """Hold this build's cross-process lock: a peer's identical build is waited for.

    Waiting here is not a stall (the peer's own watchdog bounds its build), so it is
    bounded only by ``tools.mcp.provision_max_wait_s``.
    """

    from clio_agent.tools.mcp_cache import _mcp_uv_cache_dir  # noqa: PLC0415
    from clio_agent.tools.mcp_environment_repair import environment_lock  # noqa: PLC0415

    ceiling = provision_max_wait_s()
    lock_root = _mcp_uv_cache_dir().parent / "provision-locks"
    with environment_lock(lock_root, key, timeout=ceiling) as locked:
        if not locked:
            raise PrepareError(
                CACHE_LOCK_TIMEOUT, f"{label}: another build held it past {ceiling:.0f}s"
            )
        yield


def provision(namespace: str, spec: Any, *, cwd: str | None = None) -> str:
    """Build ``spec``'s environment before its server starts; return the typed outcome.

    Returns :data:`PROVISIONED`, :data:`PROVISION_CACHED`, :data:`PROVISION_NOT_APPLICABLE`
    or :data:`PROVISION_UNSUPPORTED_LAUNCHER`.

    Concurrent provisions of the same build are single-flight: one runs it and the others
    wait for its outcome, never racing it into each other's locks.

    Raises:
        PrepareError: The launcher is missing, or the provisioning command failed or
            stopped making progress.
    """

    from clio_agent.tools.desktop_mcp_runtime import bundled_module_launcher  # noqa: PLC0415

    if getattr(spec, "transport", "") != "stdio" or not getattr(spec, "command", ""):
        return PROVISION_NOT_APPLICABLE
    # The desktop runtime ships clio-kit and the Web Search adapter as modules of its
    # interpreter, not as console scripts on PATH; the server's start
    # (``mcp_config.transport_for``) prefers them, so provisioning must too.
    bundled = bundled_module_launcher(str(spec.command), [str(arg) for arg in spec.args])
    if bundled is not None:
        plan = bundled_provision_plan(bundled)
    else:
        from clio_agent.runtime.managed_launchers import resolve_launcher  # noqa: PLC0415

        resolved = resolve_launcher(str(spec.command))
        if not resolved:
            raise PrepareError(
                LAUNCHER_MISSING, f"{spec.command!r} is not on PATH", command=str(spec.command)
            )
        plan = provision_plan(spec, resolved)
    if isinstance(plan, str):
        if plan == PROVISION_UNSUPPORTED_LAUNCHER:
            trace.event("TOOLS", "%s namespace=%s launcher=%s", plan, namespace, spec.command)
        return plan
    if _marker_matches(plan) or is_prepared(spec):
        return PROVISION_CACHED
    key = _flight_key(plan)
    with _FLIGHTS_LOCK:
        flight = _FLIGHTS.get(key)
        leading = flight is None
        if flight is None:
            flight = _FLIGHTS[key] = _Flight()
    if leading:
        # The build runs on its own thread: a caller whose turn is stopped stops waiting
        # and the build goes on for whoever needs it next (its watchdog still bounds it).
        context = contextvars.copy_context()
        threading.Thread(
            target=context.run,
            args=(_lead_flight, key, flight, namespace, spec, plan, cwd),
            name=f"clio-provision-flight-{namespace}",
            daemon=True,
        ).start()
        return _lead_outcome(plan, flight)
    outcome = _join_flight(namespace, plan, flight)
    remember_joined(spec, plan.argv, plan.launcher)
    return outcome


def _lead_flight(
    key: str, flight: _Flight, namespace: str, spec: Any, plan: ProvisionPlan, cwd: str | None
) -> None:
    try:
        flight.outcome, flight.result = _provision_plan(namespace, spec, plan, cwd)
    except BaseException as exc:  # noqa: BLE001 - forwards: to every caller of the flight
        flight.error = exc
    finally:
        with _FLIGHTS_LOCK:
            _FLIGHTS.pop(key, None)
        flight.done.set()


def _lead_outcome(plan: ProvisionPlan, flight: _Flight) -> str:
    """Wait for the build this call started; its own error is raised as it was."""

    from clio_agent.tools.call_cancellation import wait_event  # noqa: PLC0415

    wait_event(flight.done, stage=f"provision {_plan_label(plan)}")
    if flight.error is not None:
        raise flight.error
    return flight.outcome


def _join_flight(namespace: str, plan: ProvisionPlan, flight: _Flight) -> str:
    """Wait for the provision already building ``plan`` and take its outcome as ours."""

    from clio_agent.tools.call_cancellation import wait_event  # noqa: PLC0415

    label = _plan_label(plan)
    trace.event("TOOLS", "mcp_prepare_provision_joined namespace=%s command=%s", namespace, label)
    ceiling = provision_max_wait_s()
    if not wait_event(flight.done, ceiling + 60.0, stage=f"provision {label}"):
        raise PrepareError(
            PROVISION_NO_PROGRESS, f"{label}: the build it waited on ran past {ceiling:.0f}s"
        )
    error = flight.error
    if isinstance(error, PrepareError):
        raise PrepareError(error.reason, error.detail) from error
    if error is not None:
        raise PrepareError(PROVISION_FAILED, f"{label}: {error!r}") from error
    if flight.result is not None:
        from clio_agent.tools import spawn_diet_transport  # noqa: PLC0415 - lazy fastmcp

        spawn_diet_transport.record_prepared(namespace, flight.result)
    return flight.outcome


def _bundled_python_for_project(project_dir: str, argv: Sequence[str]) -> str | None:
    """Return this runtime's base Python when it satisfies ``project_dir``'s version constraint.

    Avoids ``uv sync`` spending 15-20 s downloading a standalone CPython build when the
    interpreter already running CLIO satisfies the project's ``requires-python``.
    """

    if not project_dir:
        return None
    if any(tok in ("--python", "-p") or tok.startswith(("--python=", "-p=")) for tok in argv):
        return None
    base_exe = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    if not base_exe.is_file():
        return None
    minor = f"{sys.version_info.major}.{sys.version_info.minor}"
    py_ver_file = Path(project_dir) / ".python-version"
    if py_ver_file.is_file():
        try:
            for raw in py_ver_file.read_text(encoding="utf-8").splitlines():
                line = raw.strip()
                if line and not line.startswith("#"):
                    if not line.startswith(minor):
                        return None
                    break
        except OSError:
            return None
    pyproject = Path(project_dir) / "pyproject.toml"
    if pyproject.is_file():
        try:
            import tomllib  # noqa: PLC0415

            from packaging.specifiers import InvalidSpecifier, SpecifierSet  # noqa: PLC0415

            data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
            req = str((data.get("project") or {}).get("requires-python") or "").strip()
            if req:
                current = f"{minor}.{sys.version_info.micro}"
                if not SpecifierSet(req).contains(current, prereleases=True):
                    return None
        except (OSError, ValueError, InvalidSpecifier):
            return None
    return str(base_exe)


def _provision_plan(
    namespace: str, spec: Any, plan: ProvisionPlan, cwd: str | None
) -> tuple[str, dict[str, Any] | None]:
    """Run ``plan`` once (this process's only build of it) and return its outcome."""

    from clio_agent.tools.launcher_cache_lock import (  # noqa: PLC0415
        acquire_launcher_cache_lock,
        uses_shared_launcher_cache,
    )
    from clio_agent.tools.mcp_cache import _mcp_uv_cache_dir  # noqa: PLC0415
    from clio_agent.tools.mcp_environment import stdio_environment  # noqa: PLC0415
    from clio_agent.tools.prebuilt_plugin_envs import (  # noqa: PLC0415
        adopt_prebuilt_env,
        find_prebuilt_env,
    )

    env = stdio_environment(spec.env, command=str(spec.command), args=spec.args)
    env.update(plan.env)
    if "UV_CACHE_DIR" not in spec.env:
        uv_cache = _mcp_uv_cache_dir()
        uv_cache.mkdir(parents=True, exist_ok=True)
        env["UV_CACHE_DIR"] = str(uv_cache)
    work_dir = cwd or os.getcwd()
    started = time.monotonic()
    result: dict[str, Any] | None = None
    try:
        with _peer_builds_excluded(_flight_key(plan), _plan_label(plan)):
            if _marker_matches(plan):  # a peer process built it while this one waited
                return PROVISION_CACHED, None
            with _owned_environment(plan.env.get(_ENV_VAR, "")):
                adopted = False
                if plan.project_dir and plan.marker_dir:
                    prebuilt = find_prebuilt_env(Path(plan.project_dir), plan.argv)
                    if prebuilt is not None:
                        adopted = adopt_prebuilt_env(
                            prebuilt, Path(plan.marker_dir), namespace=namespace
                        )
                if not adopted:
                    exec_plan = plan
                    exec_env = env
                    if bundled_py := _bundled_python_for_project(plan.project_dir, plan.argv):
                        exec_plan = replace(
                            plan,
                            argv=(*plan.argv, "--python", bundled_py, "--no-python-downloads"),
                        )
                        exec_env = {**env, "UV_NO_MANAGED_PYTHON": "1"}
                    if uses_shared_launcher_cache(spec):
                        with acquire_launcher_cache_lock(namespace, spec=spec):
                            result = _run_provision(namespace, exec_plan, exec_env, work_dir, spec)
                    else:
                        result = _run_provision(namespace, exec_plan, exec_env, work_dir, spec)
    except _UnsupportedLauncher as exc:
        trace.event(
            "TOOLS",
            "%s namespace=%s launcher=%s detail=%s",
            PROVISION_UNSUPPORTED_LAUNCHER,
            namespace,
            spec.command,
            str(exc)[-300:],
        )
        return PROVISION_UNSUPPORTED_LAUNCHER, None
    _write_marker(plan)
    if result is not None:
        from clio_agent.tools import spawn_diet_transport  # noqa: PLC0415 - VF-D9; lazy fastmcp

        spawn_diet_transport.record_prepared(namespace, result)  # traced; drops a stale plan
        if result.get("status") == "not_applicable":
            return PROVISION_NOT_APPLICABLE, result
    trace.event(
        "TOOLS",
        "mcp_prepare_provisioned namespace=%s seconds=%.1f argv=%s",
        namespace,
        time.monotonic() - started,
        _plan_label(plan),
    )
    return PROVISIONED, result


def classify(exc: BaseException, phase: str) -> str:
    """The typed reason for a preparation failure in ``phase``."""

    from clio_agent.tools.launcher_cache_lock import LauncherCacheLockTimeoutError  # noqa: PLC0415
    from clio_agent.tools.mcp_config import MCPSpawnError  # noqa: PLC0415
    from clio_agent.tools.mcp_server_progress import NoProgressTimeout  # noqa: PLC0415

    if isinstance(exc, PrepareError):
        return exc.reason
    if isinstance(exc, LauncherCacheLockTimeoutError):
        return CACHE_LOCK_TIMEOUT
    if isinstance(exc, (MCPSpawnError, FileNotFoundError)):
        return LAUNCHER_MISSING
    if isinstance(exc, NoProgressTimeout):
        return PROVISION_NO_PROGRESS if phase == PHASE_PROVISION else START_NO_PROGRESS
    return PROVISION_FAILED if phase == PHASE_PROVISION else START_FAILED


# --------------------------------------------------------------------------- #
# Visible state                                                               #
# --------------------------------------------------------------------------- #


@dataclass
class Preparation:
    """One namespace's current preparation (what the status surfaces show)."""

    namespace: str
    state: str
    phase: str
    reason: str = ""
    detail: str = ""
    provision: str = ""
    attempt: int = 1
    tool_count: int | None = None
    started_at: float = field(default_factory=time.time)
    updated_at: float = field(default_factory=time.time)

    def as_row(self) -> dict[str, Any]:
        """The JSON shape of this preparation."""

        row = asdict(self)
        row["elapsed_s"] = round(self.updated_at - self.started_at, 2)
        return {key: value for key, value in row.items() if value not in ("", None)}


_STATES: dict[str, Preparation] = {}
_CHANGED = threading.Condition()


def record(namespace: str, state: str, phase: str, **fields: Any) -> Preparation:
    """Record ``namespace``'s preparation state and wake every waiter.

    A new ``preparing`` record after a finished one starts a new preparation (its clock
    restarts); ``reason``/``detail`` are kept only on the record they were given to.
    """

    with _CHANGED:
        current = _STATES.get(namespace)
        now = time.time()
        if current is None or (state == PREPARING and current.state != PREPARING):
            current = Preparation(namespace=namespace, state=state, phase=phase)
        current.state, current.phase, current.updated_at = state, phase, now
        current.reason = str(fields.pop("reason", "") or "")
        current.detail = str(fields.pop("detail", "") or "")[:2000]
        for key, value in fields.items():
            setattr(current, key, value)
        _STATES[namespace] = current
        _CHANGED.notify_all()
    if state == FAILED:
        trace.event(
            "TOOLS",
            "mcp_prepare_failed namespace=%s phase=%s reason=%s detail=%s",
            namespace,
            phase,
            current.reason,
            current.detail[:300],
        )
    return current


def forget(namespace: str) -> None:
    """Drop ``namespace``'s record (its server set was reset; a reconnect follows)."""

    with _CHANGED:
        _STATES.pop(namespace, None)
        _CHANGED.notify_all()


def preparation_state(namespace: str) -> dict[str, Any] | None:
    """``namespace``'s current preparation row, or ``None`` when none was recorded."""

    with _CHANGED:
        current = _STATES.get(namespace)
        return current.as_row() if current is not None else None


def is_preparing(namespace: str) -> bool:
    """Whether a preparation of ``namespace`` is in progress."""

    with _CHANGED:
        current = _STATES.get(namespace)
        return current is not None and current.state == PREPARING


def wait_for_namespaces(
    namespaces: Iterable[str], timeout_s: float
) -> dict[str, dict[str, Any] | None]:
    """Wait until none of ``namespaces`` is ``preparing`` (or ``timeout_s`` passes).

    Returns each namespace's state row at return time (``None`` for one never recorded).
    """

    names = sorted(set(namespaces))
    deadline = time.monotonic() + max(0.0, timeout_s)
    with _CHANGED:
        while True:
            pending = [name for name in names if (s := _STATES.get(name)) and s.state == PREPARING]
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                break
            _CHANGED.wait(min(remaining, 1.0))
        return {name: (_STATES[name].as_row() if name in _STATES else None) for name in names}


_OBSERVERS: dict[str, Any] = {}


def observe_listings(key: str, callback: Any) -> None:
    """Call ``callback(namespace, tools)`` after each live listing (``key`` replaces).

    The default gateway's tool catalog uses it to learn a server's tools when an agent
    first prepares that server, instead of starting every server at boot.
    """

    with _CHANGED:
        _OBSERVERS[key] = callback


def notify_listed(namespace: str, tools: Mapping[str, Any]) -> None:
    """Hand a fresh live listing of ``namespace`` to every observer.

    An observer records its own failures (the agent's catalog merge does, typed): one
    that raises fails this preparation's listing step, never silently.
    """

    with _CHANGED:
        observers = list(_OBSERVERS.values())
    for callback in observers:
        callback(namespace, dict(tools))


__all__ = [
    "FAILED",
    "PHASE_CONNECT",
    "PHASE_LAUNCH",
    "PHASE_PROVISION",
    "PREPARE_REASONS",
    "PREPARING",
    "PROVISIONED",
    "PROVISION_ACCESS_DENIED",
    "PROVISION_CACHED",
    "PROVISION_ENVIRONMENT_INVALID",
    "PROVISION_NETWORK",
    "PROVISION_NOT_APPLICABLE",
    "PROVISION_PATH_TOO_LONG",
    "PROVISION_UNKNOWN_SERVER",
    "PROVISION_UNSUPPORTED_LAUNCHER",
    "PROVISION_USAGE",
    "PROVISION_UV_MISSING",
    "READY",
    "PrepareError",
    "Preparation",
    "ProvisionPlan",
    "builds_outside_fence",
    "classify",
    "forget",
    "is_preparing",
    "launcher_interpreter",
    "launcher_supports_prepare",
    "notify_listed",
    "observe_listings",
    "preparation_state",
    "project_environment_dir",
    "provision",
    "provision_max_wait_s",
    "provision_plan",
    "record",
    "uv_project_environment",
    "uvx_warm_argv",
    "wait_for_namespaces",
]
