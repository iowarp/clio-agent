"""Repository-contained scratch lifecycle for the CLIO test suite."""

from __future__ import annotations

import json
import os
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, MutableMapping
from dataclasses import dataclass
from pathlib import Path

_RUNTIME_PARENT_NAME = ".pytest-runtime"
_OWNER_FILE = ".clio-test-run.json"
_RUN_NAME = re.compile(r"run-(?P<pid>[0-9]+)-[A-Za-z0-9_-]+\Z")
_BOOTSTRAP_RUNTIME: TestRuntime | None = None


@dataclass(frozen=True)
class TestRuntime:
    """One pytest process's owned scratch layout."""

    parent: Path
    root: Path
    temp_dir: Path
    pytest_dir: Path
    cte_dir: Path
    cache_dir: Path
    state_dir: Path


def resolve_test_runtime_parent(
    checkout: Path,
    environ: MutableMapping[str, str],
) -> Path:
    """Resolve a scratch parent inside the checkout, rejecting external overrides."""
    resolved_checkout = checkout.resolve()
    configured = environ.get("CLIO_TEST_RUNTIME_ROOT", "").strip()
    candidate = Path(configured).expanduser() if configured else Path(_RUNTIME_PARENT_NAME)
    parent = (resolved_checkout / candidate).resolve()
    if parent == resolved_checkout or not parent.is_relative_to(resolved_checkout):
        raise ValueError("CLIO_TEST_RUNTIME_ROOT must be a directory inside the checkout")
    return parent


def create_test_runtime(
    checkout: Path,
    environ: MutableMapping[str, str],
    *,
    pid: int | None = None,
    nonce: str | None = None,
) -> TestRuntime:
    """Create one run-owned layout and redirect every conventional temp variable to it."""
    owner_pid = os.getpid() if pid is None else pid
    run_nonce = secrets.token_hex(6) if nonce is None else nonce
    if owner_pid < 1 or re.fullmatch(r"[A-Za-z0-9_-]+", run_nonce) is None:
        raise ValueError("invalid test runtime identity")

    parent = resolve_test_runtime_parent(checkout, environ)
    root = parent / f"run-{owner_pid}-{run_nonce}"
    root.mkdir(parents=True, exist_ok=False)
    temp_dir = root / "tmp"
    pytest_dir = root / "pytest"
    cte_dir = root / "cte"
    cache_dir = root / "cache"
    state_dir = root / "state"
    for directory in (temp_dir, pytest_dir, cte_dir, cache_dir, state_dir):
        directory.mkdir()
    root.joinpath(_OWNER_FILE).write_text(
        json.dumps({"pid": owner_pid, "checkout": str(checkout.resolve())}),
        encoding="utf-8",
    )

    for name in ("TEMP", "TMP", "TMPDIR"):
        environ[name] = str(temp_dir)
    contained_paths = {
        "UV_CACHE_DIR": cache_dir / "uv",
        "UV_PYTHON_INSTALL_DIR": cache_dir / "uv-python",
        "UV_TOOL_DIR": cache_dir / "uv-tools",
        "UV_TOOL_BIN_DIR": cache_dir / "uv-bin",
        "PIP_CACHE_DIR": cache_dir / "pip",
        "PYTHONPYCACHEPREFIX": cache_dir / "pycache",
        "RUFF_CACHE_DIR": cache_dir / "ruff",
        "MYPY_CACHE_DIR": cache_dir / "mypy",
        "XDG_CACHE_HOME": cache_dir / "xdg",
        "XDG_STATE_HOME": state_dir / "xdg",
        "XDG_CONFIG_HOME": state_dir / "config",
        "XDG_DATA_HOME": state_dir / "data",
        # The profile keeps Windows' own layout: the Known Folder API resolves AppData from
        # USERPROFILE and refuses a folder that does not exist, so a program asking for it
        # (Tectonic, through the `directories` crate) finds it under the test's profile.
        "LOCALAPPDATA": state_dir / "home" / "AppData" / "Local",
        "APPDATA": state_dir / "home" / "AppData" / "Roaming",
        "HOME": state_dir / "home",
        "USERPROFILE": state_dir / "home",
        "CLIO_USER_DIR": state_dir / "clio",
        "CLIO_RUNTIME_STATE_DIR": state_dir / "core",
        "FASTMCP_HOME": state_dir / "fastmcp",
        "MPLCONFIGDIR": cache_dir / "matplotlib",
    }
    for name, path in contained_paths.items():
        path.mkdir(parents=True, exist_ok=True)
        environ[name] = str(path)
    environ.setdefault("CLIO_SECRET_STORE", "memory")
    environ["CLIO_TEST_RUNTIME_DIR"] = str(root)
    environ["USER"] = f"clio-test-{owner_pid}-{run_nonce}"
    return TestRuntime(
        parent=parent,
        root=root,
        temp_dir=temp_dir,
        pytest_dir=pytest_dir,
        cte_dir=cte_dir,
        cache_dir=cache_dir,
        state_dir=state_dir,
    )


def bootstrap_test_runtime(checkout: Path) -> TestRuntime:
    """Isolate import-time writes before pytest or application imports occur."""
    global _BOOTSTRAP_RUNTIME

    parent = resolve_test_runtime_parent(checkout, os.environ)
    if _BOOTSTRAP_RUNTIME is None or not _BOOTSTRAP_RUNTIME.root.exists():
        _BOOTSTRAP_RUNTIME = create_test_runtime(checkout, os.environ)
        tempfile.tempdir = str(_BOOTSTRAP_RUNTIME.temp_dir)
        sys.dont_write_bytecode = True
        sys.pycache_prefix = os.environ["PYTHONPYCACHEPREFIX"]
        for name in list(os.environ):
            if name == "CLIO_AGENT_HOME" or re.fullmatch(r"CLIO_AGENT_\w+_DIR", name):
                del os.environ[name]
        os.environ.pop("CLIO_ENV_FILE", None)
        for name in (
            "CLIO_ARC_STORE_CONFIG",
            "CLIO_SERVER_CONF",
            "CLIO_CORE_PORT",
            "CLIO_CTE_POOL",
        ):
            os.environ.pop(name, None)
    elif _BOOTSTRAP_RUNTIME.parent != parent:
        raise RuntimeError("the test runtime belongs to a different checkout")
    return _BOOTSTRAP_RUNTIME


# Every child Python inherits the run's empty PYTHONPYCACHEPREFIX, so a stdio MCP
# fixture server compiles fastmcp, mcp and pydantic from source. Sixteen of them starting
# at once take about 30 s instead of 7 s, which overruns the host's server/discover
# budget under xdist. One server's startup compiled into the prefix first lets the rest
# start warm.
_BYTECODE_WARMUP_SOURCE = (
    "import fastmcp.apps, fastmcp_tasks.extension, fastmcp.server.extensions, "
    "fastmcp.utilities.tasks, mcp_types\n"
    "from fastmcp import FastMCP\n"
    "FastMCP('bytecode-warmup').run(transport='stdio', show_banner=False)\n"
)
_BYTECODE_WARMUP: subprocess.Popen[bytes] | None = None


def start_bytecode_warmup() -> None:
    """Compile a stdio MCP server's imports into this run's bytecode prefix, beside collection.

    Nothing waits for it: a server that starts first compiles what it needs itself.
    """
    global _BYTECODE_WARMUP

    if _BYTECODE_WARMUP is not None:
        return
    try:
        _BYTECODE_WARMUP = subprocess.Popen(
            [sys.executable, "-c", _BYTECODE_WARMUP_SOURCE],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )
    except OSError:
        _BYTECODE_WARMUP = None


def stop_bytecode_warmup() -> None:
    """End the warm-up before the run root is removed; its bytecode writes are atomic."""
    global _BYTECODE_WARMUP

    warmup, _BYTECODE_WARMUP = _BYTECODE_WARMUP, None
    if warmup is None:
        return
    if warmup.poll() is None:
        warmup.kill()
    warmup.wait()


def _pid_is_live(pid: int) -> bool:
    try:
        import psutil  # noqa: PLC0415

        return psutil.pid_exists(pid)
    except ImportError:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return False
        except (PermissionError, OSError):
            return True
        return True


def stale_test_runtimes(
    parent: Path,
    *,
    pid_is_live: Callable[[int], bool] = _pid_is_live,
) -> list[Path]:
    """Return dead, marker-authenticated run roots without touching active or unrelated data."""
    if not parent.is_dir():
        return []
    stale: list[Path] = []
    for candidate in sorted(parent.iterdir()):
        match = _RUN_NAME.fullmatch(candidate.name)
        if match is None or not candidate.is_dir() or candidate.is_symlink():
            continue
        try:
            owner = json.loads(candidate.joinpath(_OWNER_FILE).read_text(encoding="utf-8"))
            pid = int(owner["pid"])
        except (OSError, KeyError, TypeError, ValueError, json.JSONDecodeError):
            continue
        if pid != int(match.group("pid")):
            continue
        if not pid_is_live(pid):
            stale.append(candidate)
    return stale


def _clear_readonly_and_retry(
    operation: Callable[[str], object],
    path: str,
    _exc_info: object,
) -> None:
    os.chmod(path, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
    operation(path)


def _removal_path(path: Path) -> str:
    """Return a Windows extended-length path so deep plugin caches can be removed."""

    resolved = str(path.resolve())
    if os.name == "nt" and not resolved.startswith("\\\\?\\"):
        return f"\\\\?\\{resolved}"
    return resolved


def cleanup_test_runtime(
    root: Path,
    parent: Path,
    *,
    attempts: int = 8,
    retry_delay_seconds: float = 0.1,
) -> None:
    """Remove one identity-stable owned run, including readonly Windows fixture files."""
    if attempts < 1 or retry_delay_seconds < 0:
        raise ValueError("test runtime cleanup retry bounds are invalid")
    expected_parent = parent.resolve()
    if root.parent.resolve() != expected_parent or _RUN_NAME.fullmatch(root.name) is None:
        raise RuntimeError(f"refusing to remove an unexpected test runtime: {root}")
    try:
        initial = root.lstat()
    except FileNotFoundError:
        return
    file_attributes = getattr(initial, "st_file_attributes", 0)
    reparse_attribute = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if (
        not stat.S_ISDIR(initial.st_mode)
        or stat.S_ISLNK(initial.st_mode)
        or (reparse_attribute and file_attributes & reparse_attribute)
    ):
        raise RuntimeError(f"refusing to remove a linked test runtime: {root}")
    identity = (initial.st_dev, initial.st_ino)
    last_error: OSError | None = None
    for attempt in range(attempts):
        try:
            current = root.lstat()
            if (current.st_dev, current.st_ino) != identity:
                raise RuntimeError(f"test runtime identity changed before cleanup: {root}")
            # POSIX unlink needs a writable parent, not a writable file. Storage
            # fixtures deliberately protect every snapshot directory. Walk only
            # this identity-checked run and never follow directory symlinks.
            for directory, _, _ in os.walk(_removal_path(root), followlinks=False):
                os.chmod(directory, stat.S_IRUSR | stat.S_IWUSR | stat.S_IXUSR)
            shutil.rmtree(_removal_path(root), onexc=_clear_readonly_and_retry)
            if root.exists() or root.is_symlink():
                raise OSError(f"test runtime remained after cleanup: {root}")
            try:
                expected_parent.rmdir()
            except OSError:
                pass
            return
        except FileNotFoundError:
            return
        except OSError as exc:
            last_error = exc
            if attempt + 1 < attempts:
                time.sleep(retry_delay_seconds)
    raise RuntimeError(f"could not remove test runtime: {root}: {last_error}") from last_error
