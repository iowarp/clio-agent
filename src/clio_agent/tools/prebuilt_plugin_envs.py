"""Prebuilt page-plugin MCP environments shipped inside a bundled runtime (owner module).

Building a ``uv run --project`` plugin environment on a user's machine downloads a
managed Python (if not told to reuse the bundled one) and installs 100+ packages into
the user's cache — 50-100+ seconds on Windows before a plugin page's first open.

A bundled runtime instead lays out the environment for every trusted navigation-page
plugin once at build time under ``<runtime>/plugin-envs/<fingerprint[:16]>`` (deduplicated
against permanent core ``runtime/python/Lib/site-packages``, hash-precompiled, and zipped
into ``clio-pure.zip``). At first use, :func:`adopt_prebuilt_env` creates a tiny PEP 405
overlay venv in the user's MCP environment cache (~5 files: ``pyvenv.cfg``, interpreter
launcher, ``clio-prelaid.json``, and a ``clio-prebuilt.pth`` bridging to the read-only
``<runtime>/plugin-envs/<fp>/.../site-packages``) and atomically swaps it into place —
leaving ``<runtime>`` immutable (safe in read-only ``Program Files`` and signed macOS
``.app`` bundles), preserving real ``sys.executable`` subprocesses, and completing in
milliseconds instead of minutes.

Keying by :func:`content_fingerprint` (the project's ``pyproject.toml``, ``uv.lock``,
``.python-version``, and path-independent ``uv sync`` flags) plus the running Python
``major.minor`` version guarantees that an updated plugin, a different lock, or a
different Python falls back cleanly to normal ``uv sync``.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from clio_agent.runtime import trace

#: ``<runtime>/plugin-envs``: prebuilt plugin environments beside ``runtime.json``.
PREBUILT_PLUGIN_ENVS_DIR = "plugin-envs"
#: Stamp written at the root of each prebuilt plugin environment.
PRELAID_STAMP = "clio-prelaid.json"
#: Schema version for :data:`PRELAID_STAMP`.
PRELAID_SCHEMA = 1

_PATH_FLAGS = frozenset({"--project", "--directory"})


def python_minor_version() -> str:
    """``major.minor`` of the running Python interpreter."""

    return f"{sys.version_info.major}.{sys.version_info.minor}"


def normalized_sync_flags(sync_argv: Sequence[str]) -> list[str]:
    """Path-independent ``uv sync`` flags from ``sync_argv``.

    Drops the executable, leading ``"sync"``, and ``--project``/``--directory`` paths
    (which differ between the build host and every user machine), keeping every other
    flag that affects what packages are installed.
    """

    from clio_agent.tools.uv_launcher import _VALUE_FLAGS  # noqa: PLC0415

    tokens = [str(arg) for arg in sync_argv]
    index = 0
    if tokens and tokens[0] != "sync" and not tokens[0].startswith("-"):
        index = 1
    if index < len(tokens) and tokens[index] == "sync":
        index += 1
    kept: list[str] = []
    while index < len(tokens):
        token = tokens[index]
        if token == "--":
            break
        flag, _, inline = token.partition("=")
        takes_value = flag in _VALUE_FLAGS and not inline
        step = 2 if takes_value else 1
        if flag not in _PATH_FLAGS:
            kept.extend(tokens[index : index + step])
        index += step
    return kept


def content_fingerprint(project_dir: Path, sync_argv: Sequence[str]) -> str:
    """Path-independent SHA-256 over ``project_dir``'s lockfiles and sync flags."""

    digest = hashlib.sha256(json.dumps(normalized_sync_flags(sync_argv)).encode("utf-8"))
    for name in ("pyproject.toml", "uv.lock", ".python-version"):
        try:
            digest.update(name.encode() + b"\0" + (project_dir / name).read_bytes())
        except OSError:
            digest.update(name.encode() + b"\0-")
    return digest.hexdigest()


def runtime_prebuilt_plugin_envs_dir() -> Path | None:
    """``<runtime>/plugin-envs`` for the bundled runtime this interpreter belongs to."""

    candidates = [Path(sys.base_prefix).parent]
    executable = Path(sys.executable).resolve()
    candidates += [p for p in executable.parents if (p / "runtime.json").is_file()][:1]
    env_root = os.environ.get("GACT_BUNDLED_RUNTIME_DIR", "").strip()
    if env_root:
        candidates.insert(0, Path(env_root))
    for root in candidates:
        folder = root / PREBUILT_PLUGIN_ENVS_DIR
        if (root / "runtime.json").is_file() and folder.is_dir():
            return folder
    return None


def _read_stamp(environment: Path) -> dict[str, Any] | None:
    try:
        data = json.loads((environment / PRELAID_STAMP).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def find_prebuilt_env(
    project_dir: Path,
    sync_argv: Sequence[str],
    *,
    prebuilt_root: Path | None = None,
) -> Path | None:
    """Return the matching prebuilt environment directory for ``project_dir``, or ``None``."""

    from clio_agent.tools.mcp_environment_repair import environment_problem  # noqa: PLC0415

    root = prebuilt_root if prebuilt_root is not None else runtime_prebuilt_plugin_envs_dir()
    if root is None or not root.is_dir():
        return None
    fp = content_fingerprint(project_dir, sync_argv)
    candidate = root / fp[:16]
    if not candidate.is_dir():
        return None
    stamp = _read_stamp(candidate)
    if (
        stamp is None
        or stamp.get("schema") != PRELAID_SCHEMA
        or stamp.get("content_fingerprint") != fp
        or stamp.get("python_version") != python_minor_version()
    ):
        return None
    # On POSIX, the prebuilt tree's bin/python symlink may point to the build path until
    # relocated, so check pyvenv.cfg and the interpreter entry (symlink or file) exist.
    if not (candidate / "pyvenv.cfg").is_file():
        return None
    if os.name == "nt":
        if environment_problem(candidate) is not None:
            return None
    else:
        interp = candidate / "bin" / "python"
        if not (interp.exists() or interp.is_symlink()):
            return None
    return candidate


def console_script_entry(environment: Path, entrypoint: str) -> str | None:
    """Return ``module:attr`` for ``entrypoint`` recorded in ``clio-prelaid.json``, if any."""

    stamp = _read_stamp(environment)
    if stamp is None:
        return None
    scripts = stamp.get("console_scripts")
    if not isinstance(scripts, dict):
        return None
    target = scripts.get(entrypoint)
    return str(target) if isinstance(target, str) and ":" in target else None


def _site_packages_dir(environment: Path) -> Path:
    if os.name == "nt":
        return environment / "Lib" / "site-packages"
    return (
        environment
        / "lib"
        / f"python{sys.version_info.major}.{sys.version_info.minor}"
        / "site-packages"
    )


def _write_overlay_venv(source: Path, staging: Path) -> None:
    """Create a thin PEP 405 overlay venv at ``staging`` backed by ``source``'s site-packages.

    ``site.py`` processes the venv's ``site-packages`` (and its ``.pth`` files) before
    system ``site-packages`` when ``include-system-site-packages = true``, so packages
    and zips inside ``source`` automatically take precedence over core runtime packages,
    and child ``[sys.executable, "-m", ...]`` processes inherit the exact same environment.
    """

    source_site = _site_packages_dir(source).resolve()
    if not source_site.is_dir():
        raise OSError(f"prebuilt site-packages missing: {source_site}")

    base_exe = Path(getattr(sys, "_base_executable", sys.executable)).resolve()
    python_home = base_exe.parent
    staging.mkdir(parents=True, exist_ok=True)
    version = f"{sys.version_info.major}.{sys.version_info.minor}.{sys.version_info.micro}"
    (staging / "pyvenv.cfg").write_text(
        f"home = {python_home}\ninclude-system-site-packages = true\nversion = {version}\n",
        encoding="utf-8",
    )

    if os.name == "nt":
        scripts_dst = staging / "Scripts"
        scripts_dst.mkdir(parents=True, exist_ok=True)
        scripts_src = source / "Scripts"
        for name in ("python.exe", "pythonw.exe"):
            candidate = scripts_src / name
            if candidate.is_file():
                shutil.copy2(candidate, scripts_dst / name)
        if not (scripts_dst / "python.exe").is_file():
            raise OSError(f"prebuilt python.exe missing under {scripts_src}")
    else:
        bin_dst = staging / "bin"
        bin_dst.mkdir(parents=True, exist_ok=True)
        for name in (
            "python",
            "python3",
            f"python{sys.version_info.major}.{sys.version_info.minor}",
        ):
            (bin_dst / name).symlink_to(base_exe)

    overlay_site = _site_packages_dir(staging)
    overlay_site.mkdir(parents=True, exist_ok=True)
    (overlay_site / "clio-prebuilt.pth").write_text(
        f"import site; site.addsitedir({str(source_site)!r})\n",
        encoding="utf-8",
    )

    stamp = _read_stamp(source) or {}
    stamp["prebuilt_site"] = str(source_site)
    (staging / PRELAID_STAMP).write_text(
        json.dumps(stamp, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def adopt_prebuilt_env(source: Path, target: Path, *, namespace: str) -> bool:
    """Create a thin overlay venv at ``target`` backed by read-only ``source``.

    Caller must hold ``target``'s cross-process environment lock. Leaves ``source``
    untouched so read-only / signed runtime trees remain immutable.
    """

    from clio_agent.tools.mcp_environment_repair import (  # noqa: PLC0415
        environment_problem,
        remove_environment,
    )

    started = time.monotonic()
    target.parent.mkdir(parents=True, exist_ok=True)
    staging = target.with_name(f".{target.name}.prebuilt-{os.getpid()}-{time.monotonic_ns()}")
    try:
        _write_overlay_venv(source, staging)
        problem = environment_problem(staging)
        if problem is not None:
            raise OSError(f"adopted prebuilt environment invalid: {problem}")
        if target.exists():
            remove_environment(target)
        os.replace(staging, target)
    except OSError as exc:
        shutil.rmtree(staging, ignore_errors=True)
        trace.event(
            "TOOLS",
            "mcp_prepare_prebuilt_adopt_failed namespace=%s source=%s error=%r",
            namespace,
            source,
            exc,
        )
        return False
    trace.event(
        "TOOLS",
        "mcp_prepare_adopted_prebuilt namespace=%s source=%s target=%s seconds=%.2f",
        namespace,
        source.name,
        target,
        time.monotonic() - started,
    )
    return True


def has_prebuilt_or_cached_env(spec: Any) -> bool:
    """Whether ``spec`` can be provisioned without running ``uv sync`` (cached or prebuilt)."""

    from clio_agent.tools import mcp_prepare  # noqa: PLC0415
    from clio_agent.tools.uv_launcher import parse_uv_run_launcher  # noqa: PLC0415

    if getattr(spec, "transport", "") != "stdio" or not getattr(spec, "command", ""):
        return False
    command = str(spec.command)
    args = [str(arg) for arg in getattr(spec, "args", ())]
    launcher = parse_uv_run_launcher(command, args)
    if launcher is None or launcher.sync_disabled:
        return False
    plan = mcp_prepare.provision_plan(spec, command)
    if isinstance(plan, str):
        return False
    if mcp_prepare._marker_matches(plan):
        return True
    return find_prebuilt_env(Path(launcher.project_dir), plan.argv) is not None
