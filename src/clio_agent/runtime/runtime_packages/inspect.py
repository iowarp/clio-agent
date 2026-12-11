"""Live state inspection for Python, npm, and browser runtime packages.

Reads actual installed state directly from disk and package tools (``uv pip list``,
``.dist-info/RECORD`` + ``METADATA``, ``npm ls --json``, and the Playwright Chromium
folder). Never relies on a cached mirror of installed packages.
"""

from __future__ import annotations

import csv
import email
import json
import os
import re
import subprocess
from collections import defaultdict
from pathlib import Path
from typing import Any

from clio_agent.runtime import package_preparation
from clio_agent.runtime.document_stack.npm_package import managed_npm
from clio_agent.runtime.runtime_packages.layout import (
    BROWSER_CHROMIUM_IMPACT,
    DefaultPackageSpec,
    document_js_workspace,
    document_python_env,
    document_python_executable,
    format_required_by_impact,
    npm_additions_dir,
    npm_cache_dir,
    python_additions_dir,
    uv_cache_dir,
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
    return {
        "name": name,
        "version": version or None,
        "summary": summary,
        "requires": requires,
        "size_bytes": size_bytes,
        "location": str(base_dir),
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
                rel = row[0]
                if len(row) >= 3 and row[2].isdigit():
                    total += int(row[2])
                    continue
                candidate = base_dir / rel
                try:
                    if candidate.is_file() and not candidate.is_symlink():
                        total += candidate.stat().st_size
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
) -> tuple[EcosystemStatus, list[RuntimePackage]]:
    """Inspect CLIO's managed Python venv and persistent additions overlay."""
    env_dir = document_python_env()
    python = document_python_executable(env_dir)
    additions = python_additions_dir()
    from clio_agent.runtime.document_runtime import _document_uv  # noqa: PLC0415

    uv = _document_uv()
    tool_version: str | None = None
    error: str | None = None

    if uv:
        rc, out, _ = _run_quick([uv, "--version"])
        if rc == 0 and out.strip():
            tool_version = out.strip()

    installed: dict[str, dict[str, Any]] = {}
    site_packages = venv_site_packages(env_dir)
    base_meta = _scan_dist_infos(site_packages)
    overlay_meta = _scan_dist_infos(additions)

    if python.is_file():
        if uv:
            rc, out, err = _run_quick(
                [uv, "pip", "list", "--format", "json", "--python", str(python)],
                env={**os.environ, "UV_CACHE_DIR": str(uv_cache_dir())},
            )
            if rc == 0:
                try:
                    rows = json.loads(out)
                except ValueError as exc:
                    error = f"Could not parse uv pip list output: {exc}"
                    rows = []
                for row in rows:
                    if not isinstance(row, dict) or not row.get("name"):
                        continue
                    name = str(row["name"])
                    key = canonical_name("python", name)
                    meta = base_meta.get(key) or {}
                    installed[key] = {
                        "name": meta.get("name", name),
                        "version": str(row.get("version") or meta.get("version") or ""),
                        "summary": meta.get("summary"),
                        "requires": meta.get("requires", []),
                        "size_bytes": meta.get("size_bytes", 0),
                        "location": meta.get("location", str(site_packages or env_dir)),
                    }
            else:
                error = (err or out).strip()[:400] or "uv pip list failed"
                installed.update(base_meta)
        else:
            installed.update(base_meta)

    # Merge additions overlay (takes precedence for display when installed as an addition).
    for key, info in overlay_meta.items():
        if key not in installed:
            installed[key] = info
        else:
            # Keep overlay version/location if it overrides a base package.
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
                None,
                Actor(kind="default"),
                [],
            )
        else:
            origin, installed_at, installed_by, requested_by = "unknown", None, None, []

        req_by = reverse_deps.get(key, [])
        impact = format_required_by_impact(req_by, default_spec.impact if default_spec else None)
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
                removable=False,
                restorable=True,
            )
        )

    packages.sort(key=lambda item: (item.state != "installed", item.name.casefold()))

    if python.is_file():
        state = "failed" if error and not installed else "ready"
    elif _is_bg_preparing():
        state = "preparing"
    else:
        state = "missing"

    status = EcosystemStatus(
        id="python",
        state=state,
        location=str(env_dir),
        tool_version=tool_version,
        size_bytes=total_size,
        error=error,
    )
    return status, packages


def _resolve_node_and_npm() -> tuple[Path | None, Path | None, str | None]:
    """Locate CLIO's managed Node.js and npm-cli.js without mutating anything if Node is absent."""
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
    rc, out, _ = _run_quick([str(node), str(npm_cli), "--version"])
    ver = f"npm {out.strip()}" if rc == 0 and out.strip() else None
    return node, npm_cli, ver


def _npm_ls_prefix(
    node: Path, npm_cli: Path, prefix: Path
) -> tuple[dict[str, dict[str, Any]], str | None]:
    """Run ``npm ls --json --depth=0`` on ``prefix`` and read local ``package.json`` metadata."""
    modules_dir = prefix / "node_modules"
    if not modules_dir.is_dir():
        return {}, None
    env = {
        **os.environ,
        "PATH": str(node.parent) + os.pathsep + os.environ.get("PATH", ""),
        "npm_config_cache": str(npm_cache_dir()),
    }
    rc, out, err = _run_quick(
        [str(node), str(npm_cli), "ls", "--json", "--depth=0", "--prefix", str(prefix)],
        cwd=prefix,
        env=env,
        accepted_exit_codes=(0, 1),
    )
    error: str | None = None
    deps: dict[str, Any] = {}
    if out.strip():
        try:
            parsed = json.loads(out)
            if isinstance(parsed, dict) and isinstance(parsed.get("dependencies"), dict):
                deps = parsed["dependencies"]
        except ValueError as exc:
            error = f"Could not parse npm ls output: {exc}"
    elif rc not in (0, 1):
        error = err.strip()[:400] or "npm ls failed"

    result: dict[str, dict[str, Any]] = {}
    for name, raw in deps.items():
        if not isinstance(raw, dict) or raw.get("missing"):
            continue
        pkg_dir = modules_dir / Path(*name.split("/"))
        pkg_json_path = pkg_dir / "package.json"
        if not pkg_json_path.is_file():
            continue
        summary: str | None = None
        requires: list[str] = []
        version = str(raw.get("version") or "")
        try:
            meta = json.loads(pkg_json_path.read_text(encoding="utf-8", errors="replace"))
            if isinstance(meta, dict):
                summary = (str(meta.get("description") or "").strip()) or None
                if not version and meta.get("version"):
                    version = str(meta["version"])
                if isinstance(meta.get("dependencies"), dict):
                    requires = [canonical_name("npm", str(dep)) for dep in meta["dependencies"]]
        except (OSError, ValueError):
            pass
        result[canonical_name("npm", name)] = {
            "name": name,
            "version": version or None,
            "summary": summary,
            "requires": requires,
            "size_bytes": _dir_size_bytes(pkg_dir),
            "location": str(pkg_dir),
        }
    return result, error


def inspect_npm(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    provenance: dict[tuple[EcosystemId, str], ProvenanceEntry],
) -> tuple[EcosystemStatus, list[RuntimePackage]]:
    """Inspect CLIO's default document JS packages and CLIO-wide npm additions prefix."""
    node, npm_cli, tool_version = _resolve_node_and_npm()
    prefix = npm_additions_dir()
    js_work = document_js_workspace()
    installed: dict[str, dict[str, Any]] = {}
    errors: list[str] = []

    if node is not None and npm_cli is not None:
        base_pkgs, base_err = _npm_ls_prefix(node, npm_cli, js_work)
        if base_err:
            errors.append(base_err)
        installed.update(base_pkgs)

        extra_pkgs, extra_err = _npm_ls_prefix(node, npm_cli, prefix)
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
                None,
                Actor(kind="default"),
                [],
            )
        else:
            origin, installed_at, installed_by, requested_by = "unknown", None, None, []

        req_by = reverse_deps.get(key, [])
        impact = format_required_by_impact(req_by, default_spec.impact if default_spec else None)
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
                removable=False,
                restorable=True,
            )
        )

    packages.sort(key=lambda item: (item.state != "installed", item.name.casefold()))

    error_text = "; ".join(errors) if errors else None
    if node is not None and npm_cli is not None:
        state = "failed" if error_text and not installed else "ready"
    elif _is_bg_preparing():
        state = "preparing"
    else:
        state = "missing"

    status = EcosystemStatus(
        id="npm",
        state=state,
        location=str(prefix),
        tool_version=tool_version,
        size_bytes=total_size,
        error=error_text,
    )
    return status, packages


def inspect_browser(
    defaults: dict[tuple[EcosystemId, str], DefaultPackageSpec],
    provenance: dict[tuple[EcosystemId, str], ProvenanceEntry],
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

    prov = provenance.get(("browser", "chromium"))
    if prov is not None:
        origin, installed_at, installed_by, requested_by = prov
    else:
        origin, installed_at, installed_by, requested_by = (
            "default",
            None,
            Actor(kind="default"),
            [],
        )

    spec = defaults.get(("browser", "chromium"))
    impact = spec.impact if spec else BROWSER_CHROMIUM_IMPACT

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
        removable=is_installed,
        restorable=not is_installed,
    )

    if is_installed:
        state = "ready"
    elif _is_bg_preparing():
        state = "preparing"
    elif error:
        state = "failed"
    else:
        state = "missing"

    status = EcosystemStatus(
        id="browser",
        state=state,
        location=str(root),
        tool_version=f"playwright {pw_ver}" if pw_ver else None,
        size_bytes=size_bytes,
        error=error,
    )
    return status, [pkg]
