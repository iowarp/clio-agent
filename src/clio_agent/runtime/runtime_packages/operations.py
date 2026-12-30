"""Low-level install, uninstall, and restore executors for Python, npm, and browser."""

from __future__ import annotations

import csv
import json
import os
import shutil
import subprocess
from collections.abc import Callable
from pathlib import Path
from typing import Any

from clio_agent.runtime.document_stack.npm_package import managed_npm
from clio_agent.runtime.managed_packages_bg import default_workspace, prepare_browser
from clio_agent.runtime.runtime_packages.inspect import _scan_dist_infos
from clio_agent.runtime.runtime_packages.layout import (
    DefaultPackageSpec,
    document_js_workspace,
    document_python_env,
    document_python_executable,
    ensure_python_additions_pth,
    npm_additions_dir,
    npm_cache_dir,
    python_additions_dir,
    uv_cache_dir,
    venv_site_packages,
)
from clio_agent.runtime.runtime_packages.validation import canonical_name

LogSink = Callable[[str, str], None]


class PackageOperationError(RuntimeError):
    """A package tool returned a non-zero exit status or could not run."""


def _remove_path(path: Path) -> None:
    """Remove a file, directory, symlink, or Windows NTFS junction without following links."""
    if not os.path.lexists(path):
        return
    if path.is_symlink():
        path.unlink()
    elif hasattr(path, "is_junction") and path.is_junction():
        path.rmdir()
    elif path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink()


def _stream_command(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    emit: LogSink,
    timeout: float = 300.0,
) -> None:
    """Run ``command`` and forward output lines to ``emit(line, stream)``."""
    flags: dict[str, Any] = {}
    if os.name == "nt":
        flags["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    emit(f"$ {' '.join(command)}", "stdout")
    try:
        proc = subprocess.Popen(
            command,
            cwd=str(cwd),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            **flags,
        )
    except OSError as exc:
        raise PackageOperationError(f"Could not start {Path(command[0]).name}: {exc}") from exc

    tail: list[str] = []
    assert proc.stdout is not None
    for raw_line in proc.stdout:
        line = raw_line.rstrip("\r\n")
        if line:
            emit(line, "stdout")
            tail.append(line)
            if len(tail) > 40:
                tail.pop(0)
    try:
        rc = proc.wait(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        raise PackageOperationError(
            f"{Path(command[0]).name} timed out after {int(timeout)} seconds"
        ) from exc
    if rc != 0:
        detail = "\n".join(tail[-12:]) if tail else f"exit code {rc}"
        raise PackageOperationError(detail)


def _ensure_python_venv(emit: LogSink) -> tuple[str, Path, Path]:
    from clio_agent.runtime.document_runtime import prepare_document_runtime  # noqa: PLC0415
    from clio_agent.runtime.uv_environments import clio_uv  # noqa: PLC0415

    uv = clio_uv()
    if not uv:
        raise PackageOperationError("uv is not available in this CLIO installation")
    env_dir = document_python_env()
    python = document_python_executable(env_dir)
    if not python.is_file():
        from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415

        emit("Preparing CLIO's managed Python runtime first...", "stdout")
        ws = default_workspace()
        ws.mkdir(parents=True, exist_ok=True)
        with tool_workspace_context(ws):
            prepare_document_runtime(ws, discovery_only=True, progress=lambda m: emit(m, "stdout"))
    if not python.is_file():
        raise PackageOperationError(f"Managed Python environment is missing at {env_dir}")
    ensure_python_additions_pth(env_dir)
    return uv, env_dir, python


def _remove_dist_from_dir(base_dir: Path, target_key: str) -> bool:
    """Remove a single distribution from an overlay directory using its ``RECORD`` file."""
    if not base_dir.is_dir():
        return False
    removed = False
    for entry in list(base_dir.iterdir()):
        if not (entry.is_dir() and entry.name.endswith(".dist-info")):
            continue
        meta = _scan_dist_infos(base_dir)
        # Match by canonical metadata name.
        info = meta.get(target_key)
        if info is None:
            continue
        # Verify this specific .dist-info matches target_key.
        stem = entry.name[: -len(".dist-info")]
        dist_name = stem.rsplit("-", 1)[0] if "-" in stem else stem
        if canonical_name("python", dist_name) != target_key:
            continue
        record = entry / "RECORD"
        if record.is_file():
            try:
                with record.open("r", encoding="utf-8", errors="replace", newline="") as stream:
                    for row in csv.reader(stream):
                        if not row or not row[0]:
                            continue
                        candidate = (base_dir / row[0]).resolve()
                        try:
                            if not candidate.is_relative_to(base_dir.resolve()):
                                continue
                        except ValueError:
                            continue
                        if os.path.lexists(candidate):
                            try:
                                _remove_path(candidate)
                            except OSError:
                                pass
            except OSError:
                pass
        try:
            _remove_path(entry)
        except OSError:
            pass
        # Clean up empty parent directories left behind in the overlay.
        for child in list(base_dir.iterdir()):
            if child.is_dir() and not child.is_symlink():
                if hasattr(child, "is_junction") and child.is_junction():
                    continue
                try:
                    if not any(child.rglob("*")):
                        _remove_path(child)
                except OSError:
                    pass
        removed = True
    return removed


def install_python_package(
    name: str,
    version: str | None,
    *,
    restore_default: DefaultPackageSpec | None,
    emit: LogSink,
) -> str | None:
    """Install or restore one Python package; returns the installed version."""
    uv, env_dir, python = _ensure_python_venv(emit)
    cache = uv_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    env = {**os.environ, "UV_CACHE_DIR": str(cache)}
    key = canonical_name("python", name)

    if restore_default is not None:
        # Restore the pinned default directly into the base managed venv.
        req = f"{restore_default.name}=={restore_default.version}"
        _remove_dist_from_dir(python_additions_dir(), key)
        _stream_command(
            [uv, "pip", "install", "--python", str(python), req],
            cwd=env_dir,
            env=env,
            emit=emit,
        )
        ensure_python_additions_pth(env_dir)
        base_meta = _scan_dist_infos(venv_site_packages(env_dir))
        return (base_meta.get(key) or {}).get("version") or restore_default.version

    additions = python_additions_dir()
    additions.mkdir(parents=True, exist_ok=True)
    req = f"{name}{version}" if version else name
    _stream_command(
        [
            uv,
            "pip",
            "install",
            "--python",
            str(python),
            "--target",
            str(additions),
            "--upgrade",
            req,
        ],
        cwd=additions,
        env=env,
        emit=emit,
    )
    ensure_python_additions_pth(env_dir)
    overlay_meta = _scan_dist_infos(additions)
    return (overlay_meta.get(key) or {}).get("version")


def uninstall_python_package(name: str, *, emit: LogSink) -> None:
    """Remove a Python package from the overlay and/or the base managed venv."""
    uv, env_dir, python = _ensure_python_venv(emit)
    key = canonical_name("python", name)
    additions = python_additions_dir()
    removed_overlay = _remove_dist_from_dir(additions, key)
    if removed_overlay:
        emit(f"Removed {name} from CLIO's Python additions overlay.", "stdout")

    base_meta = _scan_dist_infos(venv_site_packages(env_dir))
    if key in base_meta:
        cache = uv_cache_dir()
        cache.mkdir(parents=True, exist_ok=True)
        env = {**os.environ, "UV_CACHE_DIR": str(cache)}
        _stream_command(
            [uv, "pip", "uninstall", "--python", str(python), name],
            cwd=env_dir,
            env=env,
            emit=emit,
        )
    elif not removed_overlay:
        raise PackageOperationError(f"Python package {name!r} is not installed")


def _ensure_node_and_npm(emit: LogSink) -> tuple[Path, Path]:
    env_dir = document_python_env()
    from clio_agent.runtime.document_runtime import (  # noqa: PLC0415
        _managed_node,
        prepare_document_runtime,
    )

    node = _managed_node(env_dir) if env_dir.is_dir() else None
    if node is None:
        from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415

        emit("Preparing CLIO's managed Node.js runtime first...", "stdout")
        ws = default_workspace()
        ws.mkdir(parents=True, exist_ok=True)
        with tool_workspace_context(ws):
            prepare_document_runtime(ws, discovery_only=True, progress=lambda m: emit(m, "stdout"))
        node = _managed_node(env_dir)
    if node is None:
        raise PackageOperationError("CLIO's managed Node.js executable is not available")
    node_root = node.parent.parent if node.parent.name == "bin" else node.parent
    try:
        npm_cli = managed_npm(node_root)
    except OSError as exc:
        raise PackageOperationError(f"Could not unpack managed npm: {exc}") from exc
    if not npm_cli.is_file():
        raise PackageOperationError("Managed npm entry point is missing")
    return node, npm_cli


def _ensure_npm_prefix() -> Path:
    prefix = npm_additions_dir()
    prefix.mkdir(parents=True, exist_ok=True)
    pkg_json = prefix / "package.json"
    if not pkg_json.is_file():
        pkg_json.write_text(
            json.dumps({"name": "clio-runtime-npm-additions", "private": True}, indent=2) + "\n",
            encoding="utf-8",
        )
    return prefix


def _read_npm_version(root: Path, name: str) -> str | None:
    pkg_json = root / "node_modules" / Path(*name.split("/")) / "package.json"
    if not pkg_json.is_file():
        return None
    try:
        data = json.loads(pkg_json.read_text(encoding="utf-8", errors="replace"))
        return str(data.get("version")) if isinstance(data, dict) and data.get("version") else None
    except (OSError, ValueError):
        return None


def install_npm_package(
    name: str,
    version: str | None,
    *,
    restore_default: DefaultPackageSpec | None,
    emit: LogSink,
) -> str | None:
    """Install an npm addition into CLIO's npm prefix, or restore a pinned document default."""
    node, npm_cli = _ensure_node_and_npm(emit)
    cache = npm_cache_dir()
    cache.mkdir(parents=True, exist_ok=True)
    env = {
        **os.environ,
        "PATH": str(node.parent) + os.pathsep + os.environ.get("PATH", ""),
        "npm_config_cache": str(cache),
    }

    prefix = _ensure_npm_prefix()
    if restore_default is not None:
        # document_js_workspace uses a .pnpm-structured node_modules tree; install the
        # pinned default into CLIO's clean npm prefix (on NODE_PATH) instead of mutating it.
        spec = (
            f"{restore_default.name}@{restore_default.version}"
            if restore_default.version
            else restore_default.name
        )
        target_name = restore_default.name
    else:
        spec = f"{name}@{version}" if version else name
        target_name = name
    _stream_command(
        [
            str(node),
            str(npm_cli),
            "install",
            "--prefix",
            str(prefix),
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            spec,
        ],
        cwd=prefix,
        env=env,
        emit=emit,
    )
    return _read_npm_version(prefix, target_name) or (
        restore_default.version if restore_default is not None else None
    )


def uninstall_npm_package(name: str, *, emit: LogSink) -> None:
    """Remove an npm package from CLIO's npm prefix and/or the document JS workspace."""
    node, npm_cli = _ensure_node_and_npm(emit)
    prefix = npm_additions_dir()
    js_work = document_js_workspace()
    removed_any = False

    prefix_pkg = prefix / "node_modules" / Path(*name.split("/"))
    if os.path.lexists(prefix_pkg):
        if prefix_pkg.is_symlink() or (
            hasattr(prefix_pkg, "is_junction") and prefix_pkg.is_junction()
        ):
            _remove_path(prefix_pkg)
        else:
            cache = npm_cache_dir()
            cache.mkdir(parents=True, exist_ok=True)
            env = {
                **os.environ,
                "PATH": str(node.parent) + os.pathsep + os.environ.get("PATH", ""),
                "npm_config_cache": str(cache),
            }
            _stream_command(
                [
                    str(node),
                    str(npm_cli),
                    "uninstall",
                    "--prefix",
                    str(prefix),
                    "--no-audit",
                    "--no-fund",
                    name,
                ],
                cwd=prefix,
                env=env,
                emit=emit,
            )
            if os.path.lexists(prefix_pkg):
                _remove_path(prefix_pkg)
        removed_any = True

    default_dir = js_work / "node_modules" / Path(*name.split("/"))
    if os.path.lexists(default_dir):
        # Remove the package folder or symlink/junction without mutating package.json.
        _remove_path(default_dir)
        emit(f"Removed {name} from CLIO's Node.js document stack.", "stdout")
        removed_any = True

    if not removed_any:
        raise PackageOperationError(f"npm package {name!r} is not installed")


def install_browser_chromium(*, emit: LogSink) -> str | None:
    """Install or restore Playwright's pinned Chromium build via ``prepare_browser``."""
    from clio_agent.gact.browser import install as browser_install  # noqa: PLC0415

    outcome = prepare_browser(False, lambda msg: emit(msg, "stdout"))
    if outcome.get("status") != "ready":
        raise PackageOperationError(str(outcome.get("error") or "Chromium installation failed"))
    try:
        return browser_install.chromium_revision()
    except Exception:
        return None


def uninstall_browser_chromium(*, emit: LogSink) -> None:
    """Remove CLIO's bundled Playwright Chromium directory."""
    from clio_agent.gact.browser import install as browser_install  # noqa: PLC0415

    revision = browser_install.chromium_revision()
    folder = browser_install.browsers_root() / f"chromium-{revision}"
    if not os.path.lexists(folder):
        raise PackageOperationError("Bundled Chromium is not installed")
    emit(f"Removing bundled Chromium at {folder}...", "stdout")
    _remove_path(folder)
    emit("Bundled Chromium removed.", "stdout")


def repair_python_ecosystem(
    *,
    active_additions: list[tuple[str, str | None]],
    emit: LogSink,
) -> str | None:
    """Rebuild CLIO's managed Python environment with all defaults plus active additions."""
    from clio_agent.runtime.document_runtime import prepare_document_runtime  # noqa: PLC0415
    from clio_agent.runtime.uv_environments import clio_uv  # noqa: PLC0415
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415

    uv = clio_uv()
    if not uv:
        raise PackageOperationError("uv is not available in this CLIO installation")

    emit("Rebuilding CLIO's managed Python environment...", "stdout")
    ws = default_workspace()
    ws.mkdir(parents=True, exist_ok=True)
    with tool_workspace_context(ws):
        prepare_document_runtime(
            ws,
            discovery_only=True,
            force_python_resync=True,
            progress=lambda m: emit(m, "stdout"),
        )

    env_dir = document_python_env()
    python = document_python_executable(env_dir)
    if not python.is_file():
        raise PackageOperationError(f"Managed Python environment is still missing at {env_dir}")
    ensure_python_additions_pth(env_dir)

    if active_additions:
        additions = python_additions_dir()
        present = _scan_dist_infos(additions)
        for pkg_name, pinned_version in active_additions:
            if canonical_name("python", pkg_name) in present:
                continue
            spec = f"=={pinned_version}" if pinned_version else None
            emit(f"Reinstalling Python addition {pkg_name}...", "stdout")
            install_python_package(pkg_name, spec, restore_default=None, emit=emit)
    return None


def npm_needs_python_repair() -> bool:
    """Return True when managed Python or its bundled Node.js executable is missing."""
    from clio_agent.runtime.document_runtime import _managed_node  # noqa: PLC0415

    env_dir = document_python_env()
    python = document_python_executable(env_dir)
    return not python.is_file() or _managed_node(env_dir) is None


def repair_npm_ecosystem(
    *,
    active_additions: list[tuple[str, str | None]],
    python_additions: list[tuple[str, str | None]] | None = None,
    emit: LogSink,
) -> bool:
    """Rebuild CLIO's managed Node.js/npm stack, repairing Python first when needed.

    Returns ``True`` when the managed Python environment (which hosts ``nodejs_wheel``)
    was also rebuilt.
    """
    from clio_agent.runtime.document_runtime import (  # noqa: PLC0415
        _managed_node,
        prepare_document_runtime,
    )
    from clio_agent.tools.execution import tool_workspace_context  # noqa: PLC0415

    rebuilt_python = npm_needs_python_repair()
    ws = default_workspace()
    ws.mkdir(parents=True, exist_ok=True)
    if rebuilt_python:
        emit(
            "Managed Node.js depends on CLIO's Python environment; repairing Python first...",
            "stdout",
        )
        repair_python_ecosystem(
            active_additions=list(python_additions or ()),
            emit=emit,
        )
        # Re-check the JS workspace after Python rebuild; prepare_document_runtime
        # already prepared it, so this verifies its status without another Python resync.
        with tool_workspace_context(ws):
            inventory = prepare_document_runtime(
                ws,
                discovery_only=True,
                progress=lambda m: emit(m, "stdout"),
            )
    else:
        emit("Rebuilding CLIO's managed Node.js and npm environment...", "stdout")
        with tool_workspace_context(ws):
            inventory = prepare_document_runtime(
                ws,
                discovery_only=True,
                progress=lambda m: emit(m, "stdout"),
            )

    env_dir = document_python_env()
    if not env_dir.is_dir() or _managed_node(env_dir) is None:
        raise PackageOperationError("CLIO's managed Node.js executable is not available")
    js_info = inventory.get("javascript")
    if isinstance(js_info, dict) and js_info.get("status") != "ready":
        raise PackageOperationError(
            str(js_info.get("error") or "Managed Node.js document packages could not be prepared")
        )

    if active_additions:
        prefix = npm_additions_dir()
        for pkg_name, pinned_version in active_additions:
            if _read_npm_version(prefix, pkg_name) is not None:
                continue
            emit(f"Reinstalling npm addition {pkg_name}...", "stdout")
            install_npm_package(pkg_name, pinned_version, restore_default=None, emit=emit)
    return rebuilt_python


def repair_browser_ecosystem(*, emit: LogSink) -> str | None:
    """Repair CLIO's bundled Chromium installation."""
    return install_browser_chromium(emit=emit)
