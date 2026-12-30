"""Select bundled execution tools and expose prepared tools to workspace shells."""

from __future__ import annotations

import hashlib
import os
import shlex
import shutil
import sys
import tempfile
from collections.abc import Mapping
from pathlib import Path
from threading import RLock
from typing import Any

from clio_agent.runtime import trace

_ENVIRONMENTS: dict[Path, dict[str, str]] = {}
_LOCK = RLock()


def installed_github_cli() -> Path | None:
    """Resolve GitHub's installed binary only when a workspace needs its shell tools."""
    from clio_agent.runtime.github_cli import installed_github_cli as resolve

    return resolve()


def bundled_root() -> Path | None:
    """Find the desktop runtime independent of its installation directory."""
    configured = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "")
    candidates = [Path(configured)] if configured else []
    candidates.extend(Path(sys.executable).resolve().parents[:4])
    return next((root for root in candidates if (root / "runtime.json").is_file()), None)


def protect_bundled_runtime() -> bool:
    """Keep this process and its children from writing bytecode into a bundled runtime.

    The desktop runtime is a signed, read-only bundle: a ``.pyc`` written beside
    its sources breaks the macOS code seal. ``runtime.json`` declares
    ``PYTHONDONTWRITEBYTECODE`` for the server it launches, but setup entry points
    and supervisors that do not apply the manifest's env would otherwise compile
    into it (every interpreter or venv derived from the bundle imports its stdlib).

    Returns:
        ``True`` when running from a bundled runtime.
    """

    if bundled_root() is None:
        return False
    sys.dont_write_bytecode = True
    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    return True


def _wrapper(path: Path, argv: list[str]) -> None:
    if os.name == "nt":
        quoted = " ".join('"' + item.replace("%", "%%") + '"' for item in argv)
        path.with_suffix(".cmd").write_text(
            f"@echo off\r\nchcp 65001 >nul\r\n{quoted} %*\r\n", encoding="utf-8"
        )
    else:
        path.write_text(f'#!/bin/sh\nexec {shlex.join(argv)} "$@"\n', encoding="utf-8")
        path.chmod(0o755)


def publish_environment(workspace: Path, runtime: dict[str, Any], cache: Path) -> None:
    """Bind verified interpreter paths to future shell calls in this workspace."""
    from clio_agent.runtime.document_stack.process import scratch_root

    scratch = str(scratch_root(workspace))
    tools = cache / "shell-bin"
    tools.mkdir(exist_ok=True)
    _wrapper(tools / "python", runtime["python_argv"])
    _wrapper(tools / "python3", runtime["python_argv"])
    directories = [str(tools), str(Path(runtime["uv"]).parent)]
    javascript = runtime["javascript"]
    if javascript["status"] == "ready":
        if javascript.get("pnpm_argv"):
            _wrapper(tools / "pnpm", javascript["pnpm_argv"])
        directories.append(str(Path(runtime["node"]).parent))
    from clio_agent.runtime.runtime_packages.layout import npm_additions_dir  # noqa: PLC0415

    npm_modules = npm_additions_dir() / "node_modules"
    npm_bin = npm_modules / ".bin"
    if npm_bin.is_dir():
        directories.append(str(npm_bin))
    existing_node_path = os.environ.get("NODE_PATH", "")
    node_path_parts = [str(npm_modules), *(p for p in existing_node_path.split(os.pathsep) if p)]
    environment = {
        "PATH": os.pathsep.join([*directories, os.environ.get("PATH", "")]),
        "CLIO_EXECUTION_PATH": os.pathsep.join(directories),
        "CLIO_EXECUTION_PYTHON": runtime["python"],
        "NODE_PATH": os.pathsep.join(node_path_parts),
        "CLIO_DOCUMENT_OFFICE_ROOT": runtime["office_root"],
        **(
            {"CLIO_DOCUMENT_OFFICE_PROFILES": runtime["office_profiles"]}
            if runtime.get("office_profiles")
            else {}
        ),
        "CLIO_DOCUMENT_SCRATCH": scratch,
        "CLIO_DOCUMENT_SHORT_TEMP": tempfile.gettempdir(),
        # uv otherwise chooses an AppContainer-profile cache that the write
        # fence does not grant. Task dependencies belong to this workspace.
        "UV_CACHE_DIR": str(Path(scratch) / "uv-cache"),
        "TMPDIR": scratch,
        "TEMP": scratch,
        "TMP": scratch,
    }
    runtime["scratch_directory"] = scratch
    runtime["shell_environment"] = environment
    with _LOCK:
        _ENVIRONMENTS[workspace.resolve()] = environment


def shell_environment(
    workspace: Path, *, session_id: str | None = None, read_only: bool | None = None
) -> dict[str, str]:
    """Return only this process's verified workspace binding, never workspace input.

    ``TMPDIR``/``TEMP``/``TMP`` point at the session's own scratch folder (TD56) when a
    session owns the call (``session_id``, else the active one), through a short link when
    that folder is too deep for a unix socket; ``UV_CACHE_DIR`` and
    ``CLIO_DOCUMENT_SCRATCH`` stay on the workspace scratch. A uv cache too deep for its
    packages' native libraries or entry-point ``#!`` lines moves to a short stand-in
    (``short_uv_cache``). Both go through ``session_scratch.short_root``, with each OS's
    own limits.
    ``read_only`` says the caller's fence grants only scratch and temp (a plan-mode
    kernel); ``None`` reads the active tool's mode.
    """
    with _LOCK:
        environment = dict(_ENVIRONMENTS.get(workspace.resolve(), {}))
    environment.update(_session_temp(session_id))
    from clio_agent.runtime import session_scratch  # noqa: PLC0415

    # The uv cache comes from the real scratch folder, before TMPDIR takes its socket link.
    environment.update(_clio_tools(environment, workspace, read_only=read_only))
    environment.update(session_scratch.socket_safe_temp(environment))
    if cache := environment.get("UV_CACHE_DIR"):
        short = session_scratch.short_uv_cache(Path(cache))
        if short != Path(cache):
            environment["UV_CACHE_DIR"] = str(short)
    _bundled_git(environment)
    environment.update(_without_command_line_tools_stubs(environment))
    from clio_agent.runtime.fence_ssh import fence_ssh_environment  # noqa: PLC0415

    environment.update(fence_ssh_environment(environment))
    from clio_agent.runtime.github_cli_account import linked_config_dir  # noqa: PLC0415

    # GitHub linked in CLIO: the agent's gh reads that one link from CLIO's gh config.
    if (gh_config := linked_config_dir()) is not None:
        environment["GH_CONFIG_DIR"] = str(gh_config)
    environment.update(_session_bus(environment))
    path = environment.get("PATH", os.environ.get("PATH", ""))
    if shutil.which("gh", path=path):
        return environment
    executable = installed_github_cli()
    if executable is not None:
        directory = str(executable.parent)
        environment["PATH"] = os.pathsep.join([directory, path])
        prefix = environment.get("CLIO_EXECUTION_PATH", "")
        environment["CLIO_EXECUTION_PATH"] = os.pathsep.join(
            part for part in (directory, prefix) if part
        )
    return environment


def _session_bus(environment: Mapping[str, str]) -> dict[str, str]:
    """The session bus of a shell's programs: the running one, or none at all.

    ``gh`` looks for its token in the desktop's keyring, and without a bus it would start one
    that outlives the command (:func:`~clio_agent.runtime.github_cli.without_bus_launch`).
    """
    from clio_agent.runtime.github_cli import without_bus_launch  # noqa: PLC0415

    name = "DBUS_SESSION_BUS_ADDRESS"
    address = without_bus_launch({**os.environ, **environment}).get(name)
    return {name: address} if address else {}


def _bundled_git(environment: dict[str, str]) -> None:
    """Give shells CLIO's bundled git when their PATH has no real one (macOS placeholder)."""
    from clio_agent.runtime.git_executable import with_bundled_git  # noqa: PLC0415

    before = environment.get("PATH", os.environ.get("PATH", ""))
    with_bundled_git(environment)
    after = environment.get("PATH", before)
    if after == before:
        return
    directory = after.split(os.pathsep, 1)[0]
    prefix = environment.get("CLIO_EXECUTION_PATH", "")
    environment["CLIO_EXECUTION_PATH"] = os.pathsep.join(
        part for part in (directory, prefix) if part
    )


#: The variables naming CLIO's own interpreter, uv, and host theme file in every shell and kernel.
CLIO_TOOL_VARIABLES = (
    "CLIO_PYTHON",
    "CLIO_UV",
    "CLIO_THEME_FILE",
    "UV_CACHE_DIR",
    "UV_PYTHON_INSTALL_DIR",
    "UV_PYTHON_INSTALL_BIN",
    "UV_PYTHON_INSTALL_REGISTRY",
)


def _clio_tools(
    environment: dict[str, str], workspace: Path | None = None, *, read_only: bool | None = None
) -> dict[str, str]:
    """CLIO's own interpreter and uv, so a command can use them on a host with neither.

    ``CLIO_PYTHON`` is the interpreter ``run_code`` runs on (the prepared execution
    Python, else CLIO's own); ``CLIO_UV`` is CLIO's uv (bundled first, see
    ``clio_tool``). uv's cache and the Pythons it installs stay CLIO's, never the
    person's own: the prepared workspace scratch, else :func:`shared_uv_cache` and
    :func:`shared_uv_python`. uv locks its Python folder even to look a Python up, so
    the folder must be one the shell's fence grants. A read-only shell writes only its
    scratch, so both stay there. An installed Python is not added to the person's
    ``PATH`` or registry: the shell's fence does not grant either.
    """
    from clio_agent.gact.infrastructure.native_service_platform import clio_tool  # noqa: PLC0415
    from clio_agent.runtime.theme_tokens import ensure_theme_file  # noqa: PLC0415
    from clio_agent.runtime.tool_isolation import apply_tool_isolation  # noqa: PLC0415

    python = environment.get("CLIO_EXECUTION_PYTHON") or sys.executable
    tools: dict[str, str] = {
        "CLIO_PYTHON": python,
        "CLIO_THEME_FILE": str(ensure_theme_file()),
    }
    uv = clio_tool("uv", python)
    if uv:
        tools["CLIO_UV"] = uv
    from clio_agent.tools.write_scope import (  # noqa: PLC0415
        active_tool_read_only,
        active_tool_write_root,
    )

    if read_only is None:
        read_only = active_tool_read_only()
    narrowed_root = active_tool_write_root()
    scratch = Path(environment["TMPDIR"]) if environment.get("TMPDIR") else None
    tool_cache_root: Path | None = None
    if narrowed_root is not None and not read_only:
        from clio_agent import paths  # noqa: PLC0415

        tool_cache_root = paths.workspace_cache_dir(str(narrowed_root))
    elif workspace is not None and not read_only:
        from clio_agent import paths  # noqa: PLC0415

        tool_cache_root = paths.workspace_cache_dir(workspace)
    elif scratch is not None:
        tool_cache_root = scratch / "tool-cache"
    if tool_cache_root is not None:
        try:
            tool_cache_root.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            trace.event(
                "SHELL-ENV",
                "tool_cache_root_unavailable reason=tool_cache_root_create_failed "
                "dir=%s error=%s: %s",
                tool_cache_root,
                type(exc).__name__,
                exc,
            )
            tool_cache_root = None
    uv_cache: Path | None = None
    uv_python: Path | None = None
    if "UV_CACHE_DIR" not in environment:
        if workspace is not None and not read_only:
            uv_cache = shared_uv_cache(workspace)
        elif scratch is not None:
            uv_cache = scratch / "uv-cache"
    if "UV_PYTHON_INSTALL_DIR" not in environment:
        if workspace is not None and not read_only:
            uv_python = shared_uv_python(workspace)
        elif scratch is not None:
            uv_python = scratch / "uv-python"
    isolated: dict[str, str] = {"PATH": environment.get("PATH") or os.environ.get("PATH", "")}
    preserve = [k for k in ("UV_CACHE_DIR", "UV_PYTHON_INSTALL_DIR") if k in environment]
    apply_tool_isolation(
        isolated,
        cache_root=tool_cache_root,
        uv_cache=uv_cache,
        uv_python=uv_python,
        preserve_keys=preserve,
        interpreter=python,
    )
    tools.update(isolated)
    return tools


def shared_uv_python(workspace: Path) -> Path:
    """The folder a writable shell of ``workspace`` installs uv's Pythons into.

    Every workspace's shells share :func:`clio_agent.paths.shared_uv_python_dir`, so a
    Python one session installs serves the next. The shell fence grants it like the
    uv cache (:func:`shared_uv_cache`); it is created here, before the shell is
    confined. If it cannot be, the workspace's sandbox cache is used and the reason
    is traced.
    """
    from clio_agent import paths  # noqa: PLC0415

    return _shared_folder(
        paths.shared_uv_python_dir(),
        paths.workspace_cache_dir(workspace) / "uv-python",
        "shared_uv_python",
    )


def shared_uv_cache(workspace: Path) -> Path:
    """The uv cache a writable shell of ``workspace`` uses: one per machine.

    Every workspace's shells share :func:`clio_agent.paths.shared_uv_cache_dir`, so a
    package is downloaded and unpacked once (one cache per workspace held 160-560 MB
    each; one per session, 4 GB across 30 sessions, filled the disk). The shell fence
    grants that folder itself (``sandbox_roots.effective_write_roots``), so uv's staging
    directories and the buckets it renames them into sit in one granted tree, which
    Landlock ABI 1 (no REFER) needs. A fence rules only on existing paths, so the folder
    is created here, before the shell is confined. If it cannot be, the workspace's
    sandbox cache (also granted) is used and the reason is traced.
    """
    from clio_agent import paths  # noqa: PLC0415

    return _shared_folder(
        paths.shared_uv_cache_dir(),
        paths.workspace_cache_dir(workspace) / "uv-cache",
        "shared_uv_cache",
    )


def _shared_folder(shared: Path, fallback: Path, kind: str) -> Path:
    """Create ``shared`` before the fence rules on it, else trace why ``fallback`` is used."""
    try:
        shared.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        trace.event(
            "SHELL-ENV",
            "%s_unavailable reason=%s_create_failed dir=%s fallback=%s error=%s: %s",
            kind,
            kind,
            shared,
            fallback,
            type(exc).__name__,
            exc,
        )
        return fallback
    return shared


def _without_command_line_tools_stubs(environment: dict[str, str]) -> dict[str, str]:
    """On a Mac without the Command Line Tools, keep shells away from their stubs.

    ``python3`` there is ``/usr/bin/python3``, a stub that opens the "Install Command
    Line Developer Tools" dialog; it answers with CLIO's Python instead. uv patches
    each Python it downloads with ``install_name_tool``, another stub; the stand-in
    fails, so uv warns and keeps the interpreter unpatched.
    """
    from clio_agent.runtime.macos_clt import is_command_line_tools_stub  # noqa: PLC0415

    path = environment.get("PATH", os.environ.get("PATH", ""))
    found = shutil.which("python3", path=path)
    if found is None or not is_command_line_tools_stub(found):
        return {}
    from clio_agent import paths  # noqa: PLC0415

    python = environment.get("CLIO_PYTHON") or sys.executable
    digest = hashlib.sha256(python.encode("utf-8")).hexdigest()[:16]
    tools = paths.user_cache_dir() / "clt-free-bin" / digest
    if not (tools / "install_name_tool").is_file():
        tools.mkdir(parents=True, exist_ok=True)
        _wrapper(tools / "python3", [python])
        (tools / "install_name_tool").write_text(
            "#!/bin/sh\necho 'clio: install_name_tool needs the Command Line Tools;"
            " the library is left as it is' >&2\nexit 1\n",
            encoding="utf-8",
        )
        (tools / "install_name_tool").chmod(0o755)
    prefix = environment.get("CLIO_EXECUTION_PATH", "")
    return {
        "PATH": os.pathsep.join(item for item in (str(tools), path) if item),
        "CLIO_EXECUTION_PATH": os.pathsep.join(item for item in (str(tools), prefix) if item),
    }


def _session_temp(session_id: str | None) -> dict[str, str]:
    """The temp-dir and publish-dir variables for the session's scratch folder, empty off-session."""
    from clio_agent.runtime import session_scratch  # noqa: PLC0415

    sid = session_scratch.active_session() if session_id is None else session_id
    folder = session_scratch.session_scratch_dir(sid) if sid else None
    if folder is None:
        return {}
    env = {key: str(folder) for key in ("TMPDIR", "TEMP", "TMP")}
    publish = session_scratch.session_publish_dir(sid)
    if publish is not None:
        env["CLIO_PUBLISH_DIR"] = str(publish)
    return env


def posix_command(command: str, environment: dict[str, str]) -> str:
    """Restore managed tools after login profiles initialize the host's PATH."""
    prefix = environment.get("CLIO_EXECUTION_PATH", "")
    return f'export PATH={shlex.quote(prefix)}:"$PATH"\n{command}' if prefix else command
