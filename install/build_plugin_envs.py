"""Prebuild trusted navigation-page plugin MCP environments inside a bundled runtime.

Runs during ``install/build-gact-runtime.ps1`` and ``install/build-gact-runtime.sh``
**after** ``pack_site_extras.py`` and **before** ``zip_site_packages.py`` +
``trim_runtime.py`` so:

1. Deduplication only removes distributions that permanently remain in foreground
   ``runtime/python/Lib/site-packages`` (never packages moved into
   ``optional/site-extras.tar``), so a plugin page never blocks on extracting
   ``site-extras.tar``.
2. ``zip_site_packages.py`` and ``trim_runtime.py`` then compact each prebuilt plugin
   environment into a single ``clio-pure.zip`` (~50-150 files total) with hash-checked
   bytecode, making first-run adoption a ~0.1 s copy instead of a 50-100+ s ``uv sync``.

Run with the runtime's own interpreter::

    <runtime>\\python\\python.exe -I -B install/build_plugin_envs.py \\
        --runtime <runtime> --uv <uv-exe>
"""

from __future__ import annotations

import argparse
import compileall
import configparser
import csv
import importlib.metadata
import json
import os
import py_compile
import shutil
import subprocess
import sys
import tempfile
import zipfile
from collections.abc import Mapping
from pathlib import Path, PurePosixPath
from typing import Any

from clio_agent.plugins.prebuilt import PREBUILT_ARCHIVE, PREBUILT_DIR
from clio_agent.tools.mcp_prepare import _sync_argv
from clio_agent.tools.prebuilt_plugin_envs import (
    PREBUILT_PLUGIN_ENVS_DIR,
    PRELAID_SCHEMA,
    PRELAID_STAMP,
    content_fingerprint,
    python_minor_version,
)
from clio_agent.tools.uv_launcher import parse_uv_run_launcher


def _run(command: list[str], *, cwd: Path, env: dict[str, str]) -> None:
    print("[plugin-envs]", " ".join(command), flush=True)
    subprocess.run(command, cwd=cwd, env=env, check=True)


def _normalize_dist_name(name: str) -> str:
    return name.strip().lower().replace("_", "-")


def _site_packages(env_root: Path) -> Path:
    if os.name == "nt":
        return env_root / "Lib" / "site-packages"
    return (
        env_root
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )


def _deduplicate_against_runtime(runtime: Path, plugin_site: Path) -> int:
    """Remove distributions already present at the exact same version in core runtime."""

    core_site = _site_packages(runtime / "python")
    search_paths = [str(core_site)]
    pure_zip = core_site / "clio-pure.zip"
    if pure_zip.is_file():
        search_paths.append(str(pure_zip))
    core_dists = {
        _normalize_dist_name(dist.metadata["Name"] or ""): dist.version
        for dist in importlib.metadata.distributions(path=search_paths)
        if dist.metadata["Name"]
    }
    removed_files = 0
    removed_dists = 0
    for info in sorted(plugin_site.glob("*.dist-info")):
        dist = importlib.metadata.PathDistribution(info)
        name = _normalize_dist_name(dist.metadata["Name"] or "")
        if not name or core_dists.get(name) != dist.version:
            continue
        record = info / "RECORD"
        if not record.is_file():
            continue
        with record.open(encoding="utf-8", newline="") as handle:
            entries = [PurePosixPath(row[0]) for row in csv.reader(handle) if row]
        for rel in entries:
            if rel.is_absolute() or ".." in rel.parts:
                continue
            target = plugin_site.joinpath(*rel.parts)
            if target.is_file() or target.is_symlink():
                target.unlink()
                removed_files += 1
        if info.is_dir():
            shutil.rmtree(info)
        removed_dists += 1
    for directory in sorted((p for p in plugin_site.rglob("*") if p.is_dir()), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            pass
    print(
        f"[plugin-envs] deduplicated {removed_dists} exact-match distributions "
        f"({removed_files} files) against core runtime",
        flush=True,
    )
    return removed_files


def _collect_console_scripts(plugin_site: Path) -> dict[str, str]:
    """Read ``[console_scripts]`` entry points from every installed dist-info."""

    scripts: dict[str, str] = {}
    for info in sorted(plugin_site.glob("*.dist-info")):
        ep_file = info / "entry_points.txt"
        if not ep_file.is_file():
            continue
        parser = configparser.ConfigParser()
        parser.optionxform = str  # type: ignore[assignment]
        try:
            parser.read(ep_file, encoding="utf-8")
        except (OSError, configparser.Error):
            continue
        if parser.has_section("console_scripts"):
            for name, target in parser.items("console_scripts"):
                clean = target.strip()
                if clean and ":" in clean:
                    scripts[name.strip()] = clean
    return scripts


def _prune_tainted_scripts(environment: Path) -> None:
    """Remove build-host-path-tainted console script launchers, keeping Python itself."""

    if os.name == "nt":
        scripts_dir = environment / "Scripts"
        if not scripts_dir.is_dir():
            return
        for entry in list(scripts_dir.iterdir()):
            low = entry.name.lower()
            if low.startswith("python") or low.endswith(".dll"):
                continue
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
    else:
        bin_dir = environment / "bin"
        if not bin_dir.is_dir():
            return
        for entry in list(bin_dir.iterdir()):
            if entry.name.startswith("python"):
                continue
            if entry.is_dir() and not entry.is_symlink():
                shutil.rmtree(entry)
            else:
                entry.unlink()


def _expand_plugin_root(value: str, plugin_root: Path) -> str:
    root_str = str(plugin_root)
    return (
        value.replace("${PLUGIN_ROOT}", root_str)
        .replace("${CLIO_PLUGIN_ROOT}", root_str)
        .replace("${CLAUDE_PLUGIN_ROOT}", root_str)
    )


def _discover_page_plugin_servers(
    marketplace_dir: Path, extract_root: Path
) -> list[tuple[str, str, Path, list[str]]]:
    """Return ``[(plugin_id, server_name, project_dir, sync_argv)]`` from ``bundle.zip``."""

    archive = marketplace_dir / PREBUILT_ARCHIVE
    if archive.is_file():
        with zipfile.ZipFile(archive, "r") as zf:
            zf.extractall(extract_root)
        root = extract_root
    else:
        root = marketplace_dir
    state_file = root / "state.json"
    if not state_file.is_file():
        return []
    state = json.loads(state_file.read_text(encoding="utf-8"))
    marketplaces = state.get("marketplaces") or {}
    trusted_markets = {
        name
        for name, entry in marketplaces.items()
        if isinstance(entry, Mapping) and entry.get("trusted")
    }

    from clio_agent.plugins.store_relocation import recorded_store_root  # noqa: PLC0415

    old_root = recorded_store_root(state)
    results: list[tuple[str, str, Path, list[str]]] = []
    for key, entry in sorted((state.get("plugins") or {}).items()):
        if not isinstance(entry, Mapping):
            continue
        market = str(entry.get("marketplace") or key.split("/", 1)[0])
        if market not in trusted_markets:
            continue
        host = entry.get("host") or {}
        if not isinstance(host, Mapping) or not host.get("navigation"):
            continue
        raw_root = str(entry.get("root") or "")
        if not raw_root:
            continue
        if old_root and raw_root.startswith(old_root):
            rel = raw_root[len(old_root) :].lstrip("/\\")
            plugin_root = root / Path(rel.replace("\\", "/"))
        else:
            plugin_root = Path(raw_root)
        if not plugin_root.is_dir():
            continue
        plugin_id = str(entry.get("id") or key.split("/", 1)[-1])
        mcp_servers = entry.get("mcp_servers") or {}
        if not isinstance(mcp_servers, Mapping):
            continue
        for server_name, server_spec in sorted(mcp_servers.items()):
            if not isinstance(server_spec, Mapping):
                continue
            if server_spec.get("type") == "clio-connection":
                continue
            command = _expand_plugin_root(str(server_spec.get("command") or ""), plugin_root)
            raw_args = server_spec.get("args") or []
            if not command or not isinstance(raw_args, list):
                continue
            args = [_expand_plugin_root(str(a), plugin_root) for a in raw_args]
            launcher = parse_uv_run_launcher(command, args)
            if launcher is None or launcher.sync_disabled:
                continue
            project_dir = Path(launcher.project_dir)
            if not (project_dir / "pyproject.toml").is_file():
                continue
            sync_argv = _sync_argv("uv", args)
            results.append((plugin_id, str(server_name), project_dir, sync_argv))
    return results


def _build_one(
    runtime: Path,
    uv: str,
    work: Path,
    *,
    plugin_id: str,
    server_name: str,
    project_dir: Path,
    sync_argv: list[str],
) -> Path:
    fp = content_fingerprint(project_dir, sync_argv)
    out_root = runtime / PREBUILT_PLUGIN_ENVS_DIR
    out_root.mkdir(parents=True, exist_ok=True)
    environment = out_root / fp[:16]
    if environment.exists():
        shutil.rmtree(environment)

    env = {
        **os.environ,
        "UV_CACHE_DIR": str(work / "uv-cache"),
        "UV_LINK_MODE": "copy",
        "UV_PROJECT_ENVIRONMENT": str(environment),
        "VIRTUAL_ENV": str(environment),
        "UV_NO_MANAGED_PYTHON": "1",
        "UV_PYTHON_DOWNLOADS": "never",
    }
    _run(
        [
            uv,
            "venv",
            "--relocatable",
            "--no-managed-python",
            "--system-site-packages",
            "--python",
            sys.executable,
            str(environment),
        ],
        cwd=project_dir,
        env=env,
    )
    sync_cmd = [uv, *sync_argv[1:], "--active", "--no-managed-python"]
    if "--no-editable" not in sync_cmd:
        sync_cmd.append("--no-editable")
    if not any(
        tok in ("--python", "-p") or tok.startswith(("--python=", "-p=")) for tok in sync_cmd
    ):
        sync_cmd.extend(["--python", sys.executable])
    _run(sync_cmd, cwd=project_dir, env=env)

    site_packages = _site_packages(environment)
    console_scripts = _collect_console_scripts(site_packages)
    _prune_tainted_scripts(environment)
    _deduplicate_against_runtime(runtime, site_packages)
    compileall.compile_dir(
        site_packages,
        quiet=1,
        workers=0,
        invalidation_mode=py_compile.PycInvalidationMode.CHECKED_HASH,
    )
    stamp: dict[str, Any] = {
        "schema": PRELAID_SCHEMA,
        "content_fingerprint": fp,
        "python_version": python_minor_version(),
        "plugin": plugin_id,
        "server": server_name,
        "console_scripts": console_scripts,
    }
    (environment / PRELAID_STAMP).write_text(
        json.dumps(stamp, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(
        f"[plugin-envs] built {plugin_id}/{server_name} -> {environment} "
        f"(scripts={sorted(console_scripts)})",
        flush=True,
    )
    return environment


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runtime", type=Path, required=True)
    parser.add_argument("--uv", required=True)
    args = parser.parse_args()
    runtime = args.runtime.resolve()
    marketplace_dir = runtime / PREBUILT_DIR
    if not marketplace_dir.is_dir():
        print(
            f"[plugin-envs] no prebuilt marketplace under {marketplace_dir}; skipping", flush=True
        )
        return 0
    with tempfile.TemporaryDirectory(prefix="clio-plugin-envs-") as raw_work:
        work = Path(raw_work)
        targets = _discover_page_plugin_servers(marketplace_dir, work / "marketplace")
        if not targets:
            print("[plugin-envs] no trusted navigation-page uv plugins found", flush=True)
            return 0
        seen: set[str] = set()
        for plugin_id, server_name, project_dir, sync_argv in targets:
            fp = content_fingerprint(project_dir, sync_argv)
            if fp in seen:
                continue
            seen.add(fp)
            _build_one(
                runtime,
                args.uv,
                work,
                plugin_id=plugin_id,
                server_name=server_name,
                project_dir=project_dir,
                sync_argv=sync_argv,
            )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
