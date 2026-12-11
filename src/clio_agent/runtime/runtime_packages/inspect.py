"""Live state inspection for Python, npm, and browser runtime packages."""

from __future__ import annotations

import csv
import email
import json
import os
import re
import stat
import subprocess
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from clio_agent.runtime import package_preparation
from clio_agent.runtime.document_stack.npm_package import managed_npm
from clio_agent.runtime.runtime_packages.layout import (
    BROWSER_CHROMIUM_IMPACT,
    BROWSER_CHROMIUM_IMPACT_KEY,
    DefaultPackageSpec,
    document_js_workspace,
    document_python_env,
    document_python_executable,
    npm_additions_dir,
    python_additions_dir,
    venv_site_packages,
)
from clio_agent.runtime.runtime_packages.models import (
    Actor,
    EcosystemId,
    EcosystemStatus,
    PackageOrigin,
    RuntimePackage,
)
from clio_agent.runtime.runtime_packages.validation import canonical_name

_REQ_NAME = re.compile(r"^\s*([A-Za-z0-9][A-Za-z0-9._-]*)")
_SUBPROCESS_TIMEOUT_S = 30.0
ProvenanceEntry = tuple[PackageOrigin, str | None, Actor | None, list[Actor]]
_UV_VERSION_CACHE: dict[tuple[str, int], str | None] = {}


def _iso_from_mtime(mtime: float) -> str:
    return datetime.fromtimestamp(mtime, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _uv_version(uv: str) -> str | None:
    """Return ``uv --version`` keyed by binary path and mtime so static binary info isn't re-spawned."""
    try:
        mtime_ns = os.stat(uv).st_mtime_ns
    except OSError:
        mtime_ns = 0
    cache_key = (uv, mtime_ns)
    if cache_key in _UV_VERSION_CACHE:
        return _UV_VERSION_CACHE[cache_key]
    rc, out, _ = _run_quick([uv, "--version"])
    ver = out.strip() if rc == 0 and out.strip() else None
    _UV_VERSION_CACHE[cache_key] = ver
    return ver


def _npm_version(npm_cli: Path) -> str | None:
    """Read managed npm's version directly from its ``package.json`` without spawning Node."""
    try:
        meta = json.loads(
            (npm_cli.parent.parent / "package.json").read_text(encoding="utf-8", errors="replace")
        )
        return f"npm {meta['version']}" if isinstance(meta, dict) and meta.get("version") else None
    except (OSError, ValueError):
        return None


def _dir_size_bytes(root: Path) -> int:
    """Fast recursive file-size sum without following symlinks."""
    total = 0
    if not root.exists():
        return 0
    stack = [root]
    while stack:
        current = stack.pop()
        try:
            with os.scandir(current) as entries:
                for entry in entries:
                    try:
                        if entry.is_symlink():
                            continue
                        if entry.is_dir(follow_symlinks=False):
                            stack.append(Path(entry.path))
                        elif entry.is_file(follow_symlinks=False):
                            total += entry.stat(follow_symlinks=False).st_size
                    except OSError:
                        continue
        except OSError:
            continue
    return total


def _run_quick(
    command: list[str],
    *,
    cwd: Path | None = None,
    env: dict[str, str] | None = None,
    accepted_exit_codes: tuple[int, ...] = (0,),
) -> tuple[int, str, str]:
    flags: dict[str, Any] = {}
    if os.name == "nt":
        flags["creationflags"] = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
    try:
        completed = subprocess.run(
            command,
            cwd=str(cwd) if cwd else None,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=_SUBPROCESS_TIMEOUT_S,
            **flags,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return -1, "", str(exc)
    if completed.returncode not in accepted_exit_codes:
        return completed.returncode, completed.stdout, completed.stderr
    return completed.returncode, completed.stdout, completed.stderr


def _is_bg_preparing() -> bool:
    active = package_preparation.current()
    return active is not None and active.get("state") == "preparing"


def _dist_info_metadata(dist_info: Path, base_dir: Path) -> dict[str, Any] | None:
    """Read Name, Version, Summary, Requires-Dist, and RECORD size from one ``.dist-info``."""
    meta_file = dist_info / "METADATA"
    if not meta_file.is_file():
        return None
    try:
        msg = email.message_from_string(meta_file.read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return None
    name = (msg.get("Name") or "").strip()
    version = (msg.get("Version") or "").strip()
    if not name:
        return None
    summary = (msg.get("Summary") or "").strip() or None
    if summary and summary.upper() == "UNKNOWN":
        summary = None

    requires: list[str] = []
    for raw_req in msg.get_all("Requires-Dist") or ():
        # Ignore optional extra-only dependencies (e.g. ``; extra == "dev"``).
        parts = raw_req.split(";", 1)
        if len(parts) > 1 and "extra" in parts[1]:
            continue
        match = _REQ_NAME.match(parts[0])
        if match:
            requires.append(canonical_name("python", match.group(1)))

    size_bytes = _record_size_bytes(dist_info, base_dir)
    installed_at: str | None = None
    record_file = dist_info / "RECORD"
    try:
        st = record_file.stat() if record_file.is_file() else dist_info.stat()
        installed_at = _iso_from_mtime(st.st_mtime)
    except OSError:
        installed_at = None
    return {
        "name": name,
        "version": version or None,
        "summary": summary,
        "requires": requires,
        "size_bytes": size_bytes,
        "location": str(base_dir),
        "installed_at": installed_at,
    }


def _record_size_bytes(dist_info: Path, base_dir: Path) -> int:
    """Sum installed file sizes listed in ``RECORD`` (fallback: ``.dist-info`` dir size)."""
    record = dist_info / "RECORD"
    if not record.is_file():
        return _dir_size_bytes(dist_info)
    total = 0
    try:
        with record.open("r", encoding="utf-8", errors="replace", newline="") as stream:
            for row in csv.reader(stream):
                if not row or not row[0]:
                    continue
                if len(row) >= 3 and row[2].isdigit():
                    total += int(row[2])
                    continue
                try:
                    st = os.lstat(base_dir / row[0])
                    if stat.S_ISREG(st.st_mode):
                        total += st.st_size
                except OSError:
                    continue
    except OSError:
        return _dir_size_bytes(dist_info)
    return total


def _scan_dist_infos(base_dir: Path | None) -> dict[str, dict[str, Any]]:
    """Scan ``*.dist-info`` directories directly under ``base_dir``."""
    found: dict[str, dict[str, Any]] = {}
    if base_dir is None or not base_dir.is_dir():
        return found
    try:
        entries = list(base_dir.iterdir())
    except OSError:
        return found
    for entry in entries:
        if entry.is_dir() and entry.name.endswith(".dist-info"):
            info = _dist_info_metadata(entry, base_dir)
            if info is not None:
                found[canonical_name("python", info["name"])] = info
    return found


def inspect_python(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    provenance: dict[tuple[EcosystemId, str], ProvenanceEntry],
    *,
    active_ecosystems: frozenset[EcosystemId] = frozenset(),
) -> tuple[EcosystemStatus, list[RuntimePackage]]:
    """Inspect CLIO's managed Python venv and persistent additions overlay."""
    env_dir = document_python_env()
    python = document_python_executable(env_dir)
    additions = python_additions_dir()
    from clio_agent.runtime.document_runtime import _document_uv  # noqa: PLC0415

    uv = _document_uv()
    tool_version = _uv_version(uv) if uv else None
    error: str | None = None
    doc_state = package_preparation.document_runtime_state()

    installed: dict[str, dict[str, Any]] = {}
    site_packages = venv_site_packages(env_dir)
    if python.is_file():
        installed.update(_scan_dist_infos(site_packages))

    overlay_meta = _scan_dist_infos(additions)

    # Merge additions overlay (takes precedence for display when installed as an addition).
    for key, info in overlay_meta.items():
        if key not in installed:
            installed[key] = info
        else:
            installed[key] = {
                **installed[key],
                "version": info.get("version") or installed[key].get("version"),
                "location": info.get("location") or installed[key].get("location"),
                "size_bytes": (installed[key].get("size_bytes") or 0)
                + (info.get("size_bytes") or 0),
            }

    # Build reverse dependency map from live installed packages.
    reverse_deps: dict[str, list[str]] = defaultdict(list)
    for key, info in installed.items():
        display_name = info["name"]
        for req_key in info.get("requires", []):
            if req_key != key and display_name not in reverse_deps[req_key]:
                reverse_deps[req_key].append(display_name)
    for deps in reverse_deps.values():
        deps.sort(key=str.casefold)

    packages: list[RuntimePackage] = []
    seen_keys: set[str] = set()
    total_size = 0

    for key, info in installed.items():
        seen_keys.add(key)
        default_spec = defaults.get(("python", key))
        prov = provenance.get(("python", key))
        if prov is not None:
            origin, installed_at, installed_by, requested_by = prov
        elif default_spec is not None:
            origin, installed_at, installed_by, requested_by = (
                "default",
                info.get("installed_at"),
                Actor(kind="default"),
                [],
            )
        else:
            origin, installed_at, installed_by, requested_by = (
                "unknown",
                info.get("installed_at"),
                None,
                [],
            )

        req_by = reverse_deps.get(key, [])
        impact = default_spec.impact if default_spec else None
        impact_key = default_spec.impact_key if default_spec else None
        size = int(info.get("size_bytes") or 0)
        total_size += size
        packages.append(
            RuntimePackage(
                id=f"python:{key}",
                ecosystem="python",
                name=key,
                display_name=info["name"],
                version=info.get("version") or None,
                state="installed",
                size_bytes=size,
                location=info.get("location"),
                origin=origin,
                installed_at=installed_at,
                installed_by=installed_by,
                requested_by=requested_by,
                summary=info.get("summary"),
                required_by=req_by,
                impact=impact,
                impact_key=impact_key,
                removable=True,
                restorable=False,
            )
        )

    # Include missing pinned defaults so the person can see and restore them.
    for (eco, key), spec in defaults.items():
        if eco != "python" or key in seen_keys:
            continue
        packages.append(
            RuntimePackage(
                id=f"python:{key}",
                ecosystem="python",
                name=key,
                display_name=spec.name,
                version=None,
                state="missing",
                size_bytes=0,
                location=str(site_packages or env_dir),
                origin="default",
                installed_at=None,
                installed_by=None,
                requested_by=[],
                summary=f"Default package (pinned {spec.version})",
                required_by=reverse_deps.get(key, []),
                impact=spec.impact,
                impact_key=spec.impact_key,
                removable=False,
                restorable=True,
            )
        )

    packages.sort(key=lambda item: (item.state != "installed", item.name.casefold()))

    reason: str | None = None
    if python.is_file():
        state = "failed" if error and not installed else "ready"
    elif "python" in active_ecosystems or "npm" in active_ecosystems:
        state = "preparing"
        reason = package_preparation.REASON_PREPARING
    else:
        state = doc_state.state
        reason = doc_state.reason
        if doc_state.error and not error:
            error = doc_state.error

    status = EcosystemStatus(
        id="python",
        state=state,
        reason=reason,
        location=str(env_dir),
        tool_version=tool_version,
        size_bytes=total_size,
        error=error,
    )
    return status, packages


def _resolve_node_and_npm() -> tuple[Path | None, Path | None, str | None]:
    """Locate CLIO's managed Node.js and npm-cli.js without spawning Node."""
    env_dir = document_python_env()
    from clio_agent.runtime.document_runtime import _managed_node  # noqa: PLC0415

    node = _managed_node(env_dir) if env_dir.is_dir() else None
    if node is None:
        return None, None, None
    node_root = node.parent.parent if node.parent.name == "bin" else node.parent
    try:
        npm_cli = managed_npm(node_root)
    except OSError:
        return node, None, None
    if not npm_cli.is_file():
        return node, None, None
    return node, npm_cli, _npm_version(npm_cli)


def _top_level_npm_names(prefix: Path, modules_dir: Path) -> list[str]:
    """Return top-level npm package names (``--depth=0`` semantics) directly from disk."""
    root_pkg = prefix / "package.json"
    if root_pkg.is_file():
        try:
            parsed = json.loads(root_pkg.read_text(encoding="utf-8", errors="replace"))
            if isinstance(parsed, dict) and isinstance(parsed.get("dependencies"), dict):
                return [str(name) for name in parsed["dependencies"]]
        except (OSError, ValueError):
            pass

    names: list[str] = []
    try:
        with os.scandir(modules_dir) as entries:
            for entry in entries:
                if entry.name.startswith("."):
                    continue
                if entry.name.startswith("@"):
                    try:
                        with os.scandir(entry.path) as scoped:
                            for sub in scoped:
                                if not sub.name.startswith("."):
                                    names.append(f"{entry.name}/{sub.name}")
                    except OSError:
                        continue
                else:
                    names.append(entry.name)
    except OSError:
        return []
    return names


def _scan_npm_prefix(prefix: Path) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Read live ``--depth=0`` npm packages directly from ``package.json`` + ``node_modules``."""
    modules_dir = prefix / "node_modules"
    if not modules_dir.is_dir():
        return {}, None

    result: dict[str, dict[str, Any]] = {}
    for name in _top_level_npm_names(prefix, modules_dir):
        pkg_dir = modules_dir / Path(*name.split("/"))
        pkg_json_path = pkg_dir / "package.json"
        if not pkg_json_path.is_file():
            continue
        summary: str | None = None
        requires: list[str] = []
        version = ""
        try:
            meta = json.loads(pkg_json_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(meta, dict):
                summary = (str(meta.get("description") or "").strip()) or None
                if meta.get("version"):
                    version = str(meta["version"])
                if isinstance(meta.get("dependencies"), dict):
                    requires = [canonical_name("npm", str(dep)) for dep in meta["dependencies"]]
        except (OSError, ValueError):
            pass
        installed_at: str | None = None
        try:
            installed_at = _iso_from_mtime(os.lstat(pkg_dir).st_mtime)
        except OSError:
            installed_at = None
        result[canonical_name("npm", name)] = {
            "name": name,
            "version": version or None,
            "summary": summary,
            "requires": requires,
            "size_bytes": _dir_size_bytes(pkg_dir),
            "location": str(pkg_dir),
            "installed_at": installed_at,
        }
    return result, None


def inspect_npm(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    provenance: dict[tuple[EcosystemId, str], ProvenanceEntry],
    *,
    active_ecosystems: frozenset[EcosystemId] = frozenset(),
) -> tuple[EcosystemStatus, list[RuntimePackage]]:
    """Inspect CLIO's default document JS packages and CLIO-wide npm additions prefix."""
    doc_state = package_preparation.document_runtime_state()
    node, npm_cli, tool_version = _resolve_node_and_npm()
    prefix = npm_additions_dir()
    js_work = document_js_workspace()
    installed: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    if node is not None and npm_cli is not None:
        base_pkgs, base_err = _scan_npm_prefix(js_work)
        if base_err:
            errors.append(base_err)
        installed.update(base_pkgs)

        extra_pkgs, extra_err = _scan_npm_prefix(prefix)
        if extra_err:
            errors.append(extra_err)
        installed.update(extra_pkgs)

    reverse_deps: dict[str, list[str]] = defaultdict(list)
    for key, info in installed.items():
        display_name = info["name"]
        for req_key in info.get("requires", []):
            if req_key != key and display_name not in reverse_deps[req_key]:
                reverse_deps[req_key].append(display_name)
    for deps in reverse_deps.values():
        deps.sort(key=str.casefold)

    packages: list[RuntimePackage] = []
    seen_keys: set[str] = set()
    total_size = 0

    for key, info in installed.items():
        seen_keys.add(key)
        default_spec = defaults.get(("npm", key))
        prov = provenance.get(("npm", key))
        if prov is not None:
            origin, installed_at, installed_by, requested_by = prov
        elif default_spec is not None:
            origin, installed_at, installed_by, requested_by = (
                "default",
                info.get("installed_at"),
                Actor(kind="default"),
                [],
            )
        else:
            origin, installed_at, installed_by, requested_by = (
                "unknown",
                info.get("installed_at"),
                None,
                [],
            )

        req_by = reverse_deps.get(key, [])
        impact = default_spec.impact if default_spec else None
        impact_key = default_spec.impact_key if default_spec else None
        size = int(info.get("size_bytes") or 0)
        total_size += size
        packages.append(
            RuntimePackage(
                id=f"npm:{key}",
                ecosystem="npm",
                name=key,
                display_name=info["name"],
                version=info.get("version"),
                state="installed",
                size_bytes=size,
                location=info.get("location"),
                origin=origin,
                installed_at=installed_at,
                installed_by=installed_by,
                requested_by=requested_by,
                summary=info.get("summary"),
                required_by=req_by,
                impact=impact,
                impact_key=impact_key,
                removable=True,
                restorable=False,
            )
        )

    for (eco, key), spec in defaults.items():
        if eco != "npm" or key in seen_keys:
            continue
        packages.append(
            RuntimePackage(
                id=f"npm:{key}",
                ecosystem="npm",
                name=key,
                display_name=spec.name,
                version=None,
                state="missing",
                size_bytes=0,
                location=str(js_work / "node_modules" / spec.name),
                origin="default",
                installed_at=None,
                installed_by=None,
                requested_by=[],
                summary=f"Default package (pinned {spec.version})",
                required_by=reverse_deps.get(key, []),
                impact=spec.impact,
                impact_key=spec.impact_key,
                removable=False,
                restorable=True,
            )
        )

    packages.sort(key=lambda item: (item.state != "installed", item.name.casefold()))

    error_text = "; ".join(errors) if errors else None
    reason: str | None = None
    if node is not None and npm_cli is not None:
        state = "failed" if error_text and not installed else "ready"
    elif "npm" in active_ecosystems or "python" in active_ecosystems:
        state = "preparing"
        reason = package_preparation.REASON_PREPARING
    elif doc_state.state == "ready":
        # Managed Python exists, but managed Node.js/npm is absent -> needs repair.
        state = "needs_repair"
        reason = package_preparation.REASON_PYTHON_MISSING
    else:
        state = doc_state.state
        reason = doc_state.reason
        if doc_state.error and not error_text:
            error_text = doc_state.error

    status = EcosystemStatus(
        id="npm",
        state=state,
        reason=reason,
        location=str(prefix),
        tool_version=tool_version,
        size_bytes=total_size,
        error=error_text,
    )
    return status, packages


def inspect_browser(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    provenance: dict[tuple[EcosystemId, str], ProvenanceEntry],
    *,
    active_ecosystems: frozenset[EcosystemId] = frozenset(),
) -> tuple[EcosystemStatus, list[RuntimePackage]]:
    """Inspect CLIO's bundled Playwright Chromium installation."""
    from clio_agent.gact.browser import install as browser_install  # noqa: PLC0415

    pw_ver = browser_install.playwright_version()
    root = browser_install.browsers_root()
    revision = ""
    error: str | None = None
    try:
        revision = browser_install.chromium_revision()
    except Exception as exc:
        error = str(exc)

    folder = root / f"chromium-{revision}" if revision else root
    executable = browser_install.chromium_executable()
    is_installed = executable is not None
    size_bytes = _dir_size_bytes(folder) if is_installed and folder.is_dir() else 0
    disk_installed_at: str | None = None
    if is_installed and folder.is_dir():
        marker = folder / "INSTALLATION_COMPLETE"
        try:
            st = marker.stat() if marker.is_file() else folder.stat()
            disk_installed_at = _iso_from_mtime(st.st_mtime)
        except OSError:
            disk_installed_at = None

    prov = provenance.get(("browser", "chromium"))
    if prov is not None:
        origin, installed_at, installed_by, requested_by = prov
    else:
        origin, installed_at, installed_by, requested_by = (
            "default",
            disk_installed_at,
            Actor(kind="default"),
            [],
        )

    spec = defaults.get(("browser", "chromium"))
    impact = spec.impact if spec else BROWSER_CHROMIUM_IMPACT
    impact_key = spec.impact_key if spec else BROWSER_CHROMIUM_IMPACT_KEY

    pkg = RuntimePackage(
        id="browser:chromium",
        ecosystem="browser",
        name="chromium",
        display_name="Chromium",
        version=revision if is_installed and revision else None,
        state="installed" if is_installed else "missing",
        size_bytes=size_bytes,
        location=str(folder),
        origin=origin if is_installed else "default",
        installed_at=installed_at if is_installed else None,
        installed_by=installed_by if is_installed else None,
        requested_by=requested_by if is_installed else [],
        summary=f"Bundled Chromium browser (Playwright {pw_ver})"
        if pw_ver
        else "Bundled Chromium browser",
        required_by=[],
        impact=impact,
        impact_key=impact_key,
        removable=is_installed,
        restorable=not is_installed,
    )

    reason: str | None = None
    if is_installed:
        state = "ready"
    elif "browser" in active_ecosystems or _is_bg_preparing():
        state = "preparing"
        reason = package_preparation.REASON_PREPARING
    elif error:
        state = "failed"
    else:
        state = "missing"

    status = EcosystemStatus(
        id="browser",
        state=state,
        reason=reason,
        location=str(root),
        tool_version=f"playwright {pw_ver}" if pw_ver else None,
        size_bytes=size_bytes,
        error=error,
    )
    return status, [pkg]


def installed_defaults_on_disk(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    *,
    skip_keys: set[tuple[EcosystemId, str]] | None = None,
) -> dict[tuple[EcosystemId, str], tuple[str | None, str]]:
    """Return ``(version, installed_at_iso)`` for pinned defaults actually installed on disk.

    Skips keys already present in ``skip_keys`` so steady-state reads do zero disk I/O.
    """
    skip = skip_keys or set()
    needed = [key for key in defaults if key not in skip]
    if not needed:
        return {}

    found: dict[tuple[EcosystemId, str], tuple[str | None, str]] = {}

    need_py = {key for eco, key in needed if eco == "python"}
    if need_py:
        env_dir = document_python_env()
        site_packages = (
            venv_site_packages(env_dir) if document_python_executable(env_dir).is_file() else None
        )
        if site_packages is not None and site_packages.is_dir():
            try:
                with os.scandir(site_packages) as entries:
                    for entry in entries:
                        if not entry.name.endswith(".dist-info") or not entry.is_dir():
                            continue
                        raw_name, _, raw_ver = entry.name[:-10].rpartition("-")
                        key = canonical_name("python", raw_name) if raw_name else ""
                        if key not in need_py:
                            continue
                        dist_path = Path(entry.path)
                        record_file = dist_path / "RECORD"
                        try:
                            st = record_file.stat() if record_file.is_file() else dist_path.stat()
                            spec = defaults.get(("python", key))
                            found[("python", key)] = (
                                raw_ver or (spec.version if spec else None),
                                _iso_from_mtime(st.st_mtime),
                            )
                        except OSError:
                            continue
            except OSError:
                pass

    need_npm = {key for eco, key in needed if eco == "npm"}
    if need_npm:
        for base in (document_js_workspace(), npm_additions_dir()):
            modules_dir = base / "node_modules"
            if not modules_dir.is_dir():
                continue
            for key in list(need_npm):
                if ("npm", key) in found:
                    continue
                spec = defaults[("npm", key)]
                pkg_dir = modules_dir / Path(*spec.name.split("/"))
                pkg_json_path = pkg_dir / "package.json"
                if not pkg_json_path.is_file():
                    continue
                version: str | None = spec.version or None
                try:
                    meta = json.loads(pkg_json_path.read_text(encoding="utf-8", errors="replace"))
                    if isinstance(meta, dict) and meta.get("version"):
                        version = str(meta["version"])
                except (OSError, ValueError):
                    pass
                try:
                    found[("npm", key)] = (version, _iso_from_mtime(os.lstat(pkg_dir).st_mtime))
                except OSError:
                    continue

    if ("browser", "chromium") in needed:
        from clio_agent.gact.browser import install as browser_install  # noqa: PLC0415

        if browser_install.chromium_executable() is not None:
            try:
                revision = browser_install.chromium_revision()
            except Exception:
                revision = ""
            folder = (
                browser_install.browsers_root() / f"chromium-{revision}"
                if revision
                else browser_install.browsers_root()
            )
            marker = folder / "INSTALLATION_COMPLETE"
            try:
                st = marker.stat() if marker.is_file() else folder.stat()
                found[("browser", "chromium")] = (revision or None, _iso_from_mtime(st.st_mtime))
            except OSError:
                pass

    return found
