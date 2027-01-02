"""Prepare Clio's isolated, locked document stack on the execution host."""

from __future__ import annotations

import contextvars
import hashlib
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import sysconfig
import tarfile
import tempfile
import time
import tomllib
from collections.abc import Callable, Sequence
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from functools import partial
from pathlib import Path
from typing import Any

from filelock import FileLock

from clio_agent.runtime.document_helper_contract import (
    CONVERTIBLE_SUFFIXES,
    DocumentHelperError,
    SheetPages,
)
from clio_agent.runtime.document_stack.node_paths import node_path
from clio_agent.runtime.document_stack.npm_package import managed_npm
from clio_agent.runtime.document_stack.npm_package import unpack_package as _unpack_package
from clio_agent.runtime.document_stack.process import (
    DocumentCancelled,
    DocumentError,
    inherit_parent_access,
    scratch_root,
    wait_process,
)
from clio_agent.runtime.document_venv import (
    _document_uv_cache,
    _set_environment_home,
    mark_checked,
    was_checked,
)
from clio_agent.runtime.document_wheels import bundled_wheel_requirements
from clio_agent.runtime.execution_environment import (
    bundled_root,
    publish_environment,
)
from clio_agent.runtime.package_preparation import (
    document_runtime_cache_root,
    ensure_recorded,
    record_javascript_failure,
)
from clio_agent.runtime.runtime_packages.layout import ensure_python_additions_pth
from clio_agent.runtime.uv_environments import (
    built_for_this_interpreter,
    clio_uv,
    environment_python,
    no_window,
    pinned_install_command,
    venv_command,
)

STACK_ROOT = Path(__file__).resolve().parent / "document_stack"
PNPM_VERSION = "12.9.1"
# pnpm 12 is a JavaScript wrapper that runs a native binary from its per-host
# `@pnpm/exe.*` package. These are the SHA-256 digests of their registry tarballs,
# so the installer's concurrent download of them can stand in for `npm install`
# (install.sh and install.ps1 list them in the release's install plan).
PNPM_PACKAGES = {
    "pnpm": "44c80447645c2a1d8da9308d3efedcec6ca2db4579183abcb15d8a90a88277d4",
    "@pnpm/exe.darwin-arm64": "456316d4cfa8b50b86224613f7f4eca591d970b07ab2f3b6d479724460845d94",
    "@pnpm/exe.linux-x64": "9581c9b2571491f9e00c841cb29864cc3bf96e66f82d55ef5bad70f8f06d1808",
    "@pnpm/exe.linux-arm64": "90530afe00c62fefd1f09d1a9b0aea058d28fd0862eeb2231de9151ffa36d291",
    "@pnpm/exe.win32-x64": "12c4d01cb418cc7e15a155f4d467545bd161b4b2bfe57022f155a5537dfe7c33",
}


def pnpm_tarball(name: str) -> str:
    """The registry's file name for one pinned pnpm package tarball."""
    return f"{name.rsplit('/', 1)[-1]}-{PNPM_VERSION}.tgz"


def _pnpm_host_package() -> str:
    machine = platform.machine().lower()
    architecture = {"aarch64": "arm64", "x86_64": "x64", "amd64": "x64"}.get(machine, machine)
    return f"@pnpm/exe.{sys.platform}-{architecture}"


class DocumentRuntimeError(RuntimeError):
    """The prepared runtime could not be installed or verified."""


#: Package installs and their verification commands are infrastructure steps with a
#: bound. The probes and helpers that answer an agent's document action have none.
INSTALL_STEP_TIMEOUT_S = 180.0


def _run(
    command: list[str],
    *,
    cwd: Path,
    env: dict[str, str] | None = None,
    timeout: float | None = INSTALL_STEP_TIMEOUT_S,
    accepted_exit_codes: tuple[int, ...] = (0,),
) -> str:
    try:
        process = subprocess.Popen(
            command,
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            **no_window(),
        )
    except OSError as exc:
        raise DocumentRuntimeError(f"Could not launch {Path(command[0]).name}: {exc}") from exc
    try:
        stdout, stderr = wait_process(process, name=Path(command[0]).name, timeout=timeout)
    except DocumentCancelled:
        raise
    except DocumentError as exc:
        raise DocumentRuntimeError(str(exc)) from exc
    # A nonzero exit with no output is a launch failure (e.g. a sandbox wrapper that could not
    # start the child), not a reported result: surface its stderr instead of an empty parse.
    if process.returncode not in accepted_exit_codes or (process.returncode and not stdout.strip()):
        raise DocumentRuntimeError(f"{Path(command[0]).name} failed: {(stderr or stdout)[-4000:]}")
    return stdout


def _fingerprint() -> str:
    digest = hashlib.sha256()
    digest.update(f"{sys.implementation.cache_tag}:{sysconfig.get_platform()}".encode())
    for name in ("pyproject.toml", "uv.lock", "package.json", "pnpm-lock.yaml"):
        digest.update((STACK_ROOT / name).read_bytes())
    return digest.hexdigest()[:8]


def _probe(python: Path, *, discovery_only: bool = False) -> dict[str, Any]:
    result = json.loads(
        _run(
            [
                str(python),
                "-B",
                str(STACK_ROOT / "inventory.py"),
                *(["--execution-only"] if discovery_only else []),
            ],
            cwd=STACK_ROOT,
            env={
                **os.environ,
                "PYTHONDONTWRITEBYTECODE": "1",
                # The inventory imports matplotlib, which otherwise creates the user's
                # ~/.config/matplotlib; it belongs to this environment, inside CLIO's cache.
                "MPLCONFIGDIR": str(python.parents[1] / ".matplotlib"),
            },
            # The first load of freshly installed files can take minutes on a busy computer.
            timeout=None,
        )
    )
    if not isinstance(result, dict):
        raise DocumentRuntimeError("Document inventory was not a JSON object")
    lock = tomllib.loads((STACK_ROOT / "uv.lock").read_text(encoding="utf-8"))
    expected = {package["name"]: package.get("version") for package in lock["package"]}
    for name, package in result.get("packages", {}).items():
        if package["version"] != expected.get(name):
            raise DocumentRuntimeError(f"Prepared package {name} differs from its locked version")
    return result


def managed_node(environment: Path) -> Path | None:
    """The managed Node.js executable in ``environment``, located without starting it.

    The layouts ``inventory.py`` accepts, under the environment's ``site-packages``.
    ``None`` (no such file, or a layout this does not know) leaves it to the probe.
    """
    base = str(environment)
    try:
        purelib = sysconfig.get_path("purelib", "venv", vars={"base": base, "platbase": base})
    except KeyError:
        return None
    root = Path(purelib) / "nodejs_wheel"
    return next(
        (
            candidate
            for candidate in (root / "bin" / "node", root / "node.exe", root / "bin" / "node.exe")
            if candidate.is_file()
        ),
        None,
    )


def inspect_python_imports(python: Path, modules: list[str]) -> dict[str, dict[str, str]]:
    """Check requested modules in the managed interpreter without installing anything."""
    names = list(dict.fromkeys(modules))
    if len(names) > 32 or any(
        len(name) > 200 or re.fullmatch(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*", name) is None
        for name in names
    ):
        raise ValueError("required_imports must contain at most 32 Python module names")
    script = str(STACK_ROOT / "import_check.py")
    output = _run([str(python), "-B", script, json.dumps(names)], cwd=python.parent, timeout=None)
    checks = json.loads(output)
    if not isinstance(checks, dict) or set(checks) != set(names):
        raise DocumentRuntimeError("Import checks did not return the requested modules")
    return checks


def inspect_execution_runtime(workspace: Path) -> dict[str, Any]:
    """Inspect existing tools without installing dependencies or creating runtime caches."""
    workspace = workspace.resolve(strict=True)
    inventory = json.loads(
        _run(
            [sys.executable, "-B", str(STACK_ROOT / "inventory.py"), "--execution-host"],
            cwd=workspace,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
            timeout=None,
        )
    )
    if not isinstance(inventory, dict) or inventory.get("inventory_scope") != "execution_host":
        raise DocumentRuntimeError("Execution inventory did not describe the current host")
    uv = clio_uv()
    inventory.update(
        {
            "status": "ready",
            "distribution": "execution-host",
            "python_argv": [inventory["python"], "-B"],
            "uv": uv,
            "uv_argv": [uv] if uv else [],
            "workspace": str(workspace),
            "installs_dependencies": False,
        }
    )
    return inventory


PRELAID_STAMP = "clio-prelaid.json"


def _unpack_bundles_for_document_env() -> None:
    """Unpack the runtime bundles the document environment layers on, in this process.

    The document venv sees the runtime's packages, and the larger ones ship packed in
    ``optional/site-extras.tar``. Unpacking here, before the venv starts, means its
    import probe never has to unpack them itself from inside an import.
    """
    runtime = bundled_root()
    if runtime is None:
        return
    from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415

    for name in ("site-extras", "documents"):
        try:
            ensure_bundled_archive(name, runtime=runtime)
        except Exception as exc:  # noqa: BLE001 - reported to the caller with its cause
            raise DocumentRuntimeError(
                f"could not unpack the runtime's bundled {name} for documents: {exc}"
            ) from exc


def _adopt_prelaid(name: str, target: Path) -> bool:
    """Move a tree the runtime build laid out for this exact stack into ``target``.

    Windows runtime packs carry the document environment and a hoisted ``node_modules``
    (``install/build_document_env.py``), so an installation writes them while it unpacks
    instead of installing tens of thousands of files again. Adoption is one directory
    rename on the same volume; anything else (no tree, another stack, another volume)
    returns ``False`` with nothing changed, and the caller installs as usual.
    """
    runtime = bundled_root()
    if runtime is None or os.path.lexists(target):
        return False
    tree = runtime / "documents" / name
    if not tree.is_dir():
        from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415

        try:
            extracted = ensure_bundled_archive("documents", runtime=runtime)
        except Exception:  # noqa: BLE001 - recorded in the bundle status; installs as usual
            extracted = None
        if extracted is not None:
            tree = extracted / name
    try:
        stamp = json.loads((tree / PRELAID_STAMP).read_text(encoding="utf-8"))
        if not isinstance(stamp, dict) or stamp.get("fingerprint") != _fingerprint():
            return False
        target.parent.mkdir(parents=True, exist_ok=True)
        tree.rename(target)
    except (OSError, ValueError):
        return False
    (target / PRELAID_STAMP).unlink(missing_ok=True)
    return True


def adopt_prelaid_python() -> bool:
    """Adopt a prelaid ``documents/python`` tree into the document cache before parallel workers run.

    Playwright's browser setup reuses ``nodejs_wheel/node.exe`` from the document
    environment. Moving the tree into its permanent cache path before ``browser``
    starts avoids launching ``node.exe`` inside ``documents/python`` while the
    document installer tries to rename that directory on Windows.
    """
    environment = document_runtime_cache_root() / _fingerprint() / "py"
    if os.path.lexists(environment):
        return False
    if _adopt_prelaid("python", environment):
        _set_environment_home(environment)
        return True
    return False


def _python_runtime(
    cache: Path,
    uv: str,
    *,
    discovery_only: bool = False,
    defer_probe: bool = False,
    force_resync: bool = False,
) -> tuple[Path, dict[str, Any]]:
    """The prepared document environment's Python and its probed inventory.

    ``defer_probe`` is for a caller that runs the full import probe itself right after:
    the inventory is then only the managed Node.js path, found without starting a process,
    and the environment is probed here only when that path cannot be found.
    """
    project = cache / "pj"
    project.mkdir(parents=True, exist_ok=True)
    for name in ("pyproject.toml", "uv.lock"):
        shutil.copyfile(STACK_ROOT / name, project / name)
    environment = cache / "py"
    python = environment_python(environment)
    if not os.path.lexists(environment) and _adopt_prelaid("python", environment):
        _set_environment_home(environment)
    repair = python.is_file() and built_for_this_interpreter(environment)
    if not repair and os.path.lexists(environment):
        # A dangling or foreign base cannot be repaired in place: ``uv venv`` refuses an
        # existing directory, and reusing it would keep another installation's Python.
        try:
            shutil.rmtree(environment)
        except OSError as error:
            raise DocumentRuntimeError(
                f"Could not replace the stale document environment at {environment}: {error}"
            ) from error

    def probe() -> dict[str, Any]:
        ensure_python_additions_pth(environment)
        if defer_probe and (node := managed_node(environment)) is not None:
            return {"node": str(node)}
        return _probe(python, discovery_only=True) if discovery_only else _probe(python)

    if repair and not force_resync:
        try:
            return python, probe()
        except (DocumentRuntimeError, ValueError):
            # A damaged cache is repaired by the same locked sync as first use.
            pass
    env = {
        **os.environ,
        "UV_PROJECT_ENVIRONMENT": str(environment),
        "UV_CACHE_DIR": str(
            _document_uv_cache(
                uv,
                cache.parent,
                bundled=bundled_root() is not None,
            )
        ),
    }
    runtime = bundled_root()
    try:
        requirements = bundled_wheel_requirements(runtime, STACK_ROOT, project)
    except (OSError, ValueError, KeyError, TypeError) as error:
        raise DocumentRuntimeError(f"Bundled document packages are invalid: {error}") from error
    if requirements is not None:
        assert runtime is not None  # A verified wheel bundle can only come from a runtime.
        if not repair:
            _run(venv_command(uv, environment), cwd=project, env=env)
        _run(
            pinned_install_command(
                uv,
                environment,
                requirements,
                "--no-index",
                "--find-links",
                str(runtime / "document-wheels"),
                *(["--reinstall"] if repair else []),
            ),
            cwd=project,
            env=env,
        )
        return python, probe()
    _run(
        [
            uv,
            "sync",
            "--frozen",
            "--no-dev",
            "--no-install-project",
            "--no-managed-python",
            "--python",
            sys.executable,
            "--project",
            str(project),
            *(["--reinstall"] if repair else []),
        ],
        cwd=project,
        env=env,
    )
    return python, probe()


def _pnpm_command(package: Path, node: str, env: dict[str, str]) -> Path:
    metadata = json.loads((package / "package.json").read_text(encoding="utf-8"))
    if metadata.get("version") != PNPM_VERSION:
        raise DocumentRuntimeError("Prepared pnpm differs from its pinned version")
    pnpm = (package / metadata["bin"]["pnpm"]).resolve(strict=True)
    if not pnpm.is_relative_to(package.resolve()):
        raise DocumentRuntimeError("Installed pnpm command escapes its package directory")
    if _run([node, str(pnpm), "--version"], cwd=package, env=env).strip() != PNPM_VERSION:
        raise DocumentRuntimeError("Prepared pnpm did not execute its pinned version")
    return pnpm


def _installer_pnpm(package: Path) -> bool:
    """Unpack pnpm and its native binary from the installer's downloads, offline."""
    from clio_agent.runtime.installer_downloads import installer_download

    host = _pnpm_host_package()
    if host not in PNPM_PACKAGES:
        return False
    archives = {
        name: installer_download(pnpm_tarball(name), PNPM_PACKAGES[name]) for name in ("pnpm", host)
    }
    if any(archive is None for archive in archives.values()):
        return False
    modules = package.parent
    for name, archive in archives.items():
        assert archive is not None
        _unpack_package(archive, modules / name)
    return True


def _prepared_pnpm(
    tools: Path,
    node: str,
    env: dict[str, str],
    progress: Callable[[str], None] | None,
    *,
    npm_target: Path | None = None,
) -> Path:
    """The pinned pnpm, from the installer's downloads or else the registry."""
    package = tools / "node_modules" / "pnpm"
    try:
        return _pnpm_command(package, node, env)
    except (DocumentRuntimeError, OSError, ValueError, KeyError, TypeError, AttributeError):
        tools.mkdir(parents=True, exist_ok=True)
        try:
            if _installer_pnpm(package):
                return _pnpm_command(package, node, env)
        except (
            DocumentRuntimeError,
            OSError,
            ValueError,
            KeyError,
            TypeError,
            AttributeError,
            tarfile.TarError,
        ) as exc:
            # The registry install below is the same pinned version; only slower.
            if progress is not None:
                progress(f"The downloaded pnpm could not be used ({exc}); fetching it instead...")
    node_root = Path(node).parent
    if node_root.name == "bin":
        node_root = node_root.parent
    try:
        npm = managed_npm(node_root, target_root=npm_target)
    except (OSError, tarfile.TarError) as exc:
        raise DocumentRuntimeError(f"Managed Node.js could not lay out npm: {exc}") from exc
    if not npm.is_file():
        raise DocumentRuntimeError("Managed Node.js package has no npm entry point") from None
    if progress is not None:
        progress("Installing the pinned pnpm package manager...")
    _run(
        [
            node,
            str(npm),
            "install",
            "--prefix",
            str(tools),
            "--ignore-scripts",
            "--no-audit",
            "--no-fund",
            f"pnpm@{PNPM_VERSION}",
        ],
        cwd=tools,
        env=env,
    )
    try:
        return _pnpm_command(package, node, env)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        raise DocumentRuntimeError(f"Installed pnpm has invalid metadata: {exc}") from exc


def _javascript_runtime(
    cache: Path,
    workspace: Path,
    inventory: dict[str, Any],
    *,
    progress: Callable[[str], None] | None = None,
) -> tuple[Path, Path | None]:
    node = node_path(str(inventory["node"]))
    tools = Path(node_path(str(cache / "js")))
    # Besides its store, pnpm keeps a metadata cache, its state and a global folder in the
    # user's XDG folders (~/.cache/pnpm, ~/.local/state/pnpm, ~/.local/share/pnpm). They are
    # this pnpm's, so they go in CLIO's cache, which uninstall --purge-caches removes. npm,
    # which installs pnpm itself, ignores XDG: its cache is ~/.npm unless named (live, Linux
    # Desktop: 31 MB of pnpm tarballs left in ~/.npm after a full uninstall).
    pnpm_home = Path(node_path(str(cache.parent / "pm")))
    env = {
        **os.environ,
        "PATH": str(Path(node).parent) + os.pathsep + os.environ.get("PATH", ""),
        "XDG_CACHE_HOME": str(pnpm_home / "c"),
        "XDG_STATE_HOME": str(pnpm_home / "s"),
        "XDG_DATA_HOME": str(pnpm_home / "d"),
        "npm_config_cache": str(cache.parent / "nc"),
    }
    work = Path(node_path(str(scratch_root(workspace) / "javascript")))
    store = node_path(str(cache.parent / "ps"))
    # pnpm is needed only to install or repair the packages; when the runtime archive
    # ships prebuilt node_modules that pass both probes, skip installing pnpm entirely.
    pnpm: Path | None = None

    def ensure_pnpm() -> Path:
        nonlocal pnpm
        if pnpm is None:
            pnpm = _prepared_pnpm(tools, node, env, progress, npm_target=cache / "n")
        return pnpm

    with ThreadPoolExecutor(max_workers=2, thread_name_prefix="clio-node") as running:
        work.mkdir(parents=True, exist_ok=True)
        for name in ("package.json", "pnpm-lock.yaml"):
            target = work / name
            expected = (STACK_ROOT / name).read_bytes()
            if target.exists() and target.read_bytes() != expected:
                raise DocumentRuntimeError(
                    f"Prepared workspace manifest was changed: {target}. Preserve task dependencies in a separate project."
                )
            target.write_bytes(expected)
        if not (work / "node_modules").is_dir() and _adopt_prelaid(
            "node_modules", work / "node_modules"
        ):
            # Keep later pnpm commands in this project on the layout it was built with.
            (work / ".npmrc").write_text("node-linker=hoisted\n", encoding="utf-8")
        if not (work / "node_modules").is_dir():
            if progress is not None:
                progress("Installing Word, PowerPoint and image packages for Node.js...")
            _run(
                [
                    node,
                    str(ensure_pnpm()),
                    "install",
                    "--frozen-lockfile",
                    "--ignore-scripts",
                    "--store-dir",
                    store,
                ],
                cwd=work,
                env=env,
            )
        # An interrupted install or damaged package gets one locked repair attempt.
        probe = [
            node,
            "-e",
            "require('docx'); require('pptxgenjs'); require('sharp'); "
            "const fs = require('fs'); const expected = JSON.parse(fs.readFileSync('package.json')).dependencies; "
            "for (const [name, version] of Object.entries(expected)) { "
            "const actual = JSON.parse(fs.readFileSync('node_modules/' + name + '/package.json')).version; "
            "if (actual !== version) throw new Error(name + ' differs from its locked version'); }",
        ]
        module_probe = [
            node,
            "--input-type=module",
            "-e",
            "await import('docx'); await import('pptxgenjs'); await import('sharp');",
        ]
        # The CommonJS and ES module checks are independent node processes.
        modules_checked = running.submit(_run, module_probe, cwd=work, env=env)
        try:
            _run(probe, cwd=work, env=env)
        except DocumentRuntimeError:
            try:
                modules_checked.result()
            except DocumentRuntimeError:
                pass
            _run(
                [
                    node,
                    str(ensure_pnpm()),
                    "install",
                    "--force",
                    "--frozen-lockfile",
                    "--ignore-scripts",
                    "--store-dir",
                    store,
                ],
                cwd=work,
                env=env,
            )
            _run(probe, cwd=work, env=env)
            modules_checked = running.submit(_run, module_probe, cwd=work, env=env)
        modules_checked.result()
    return work, pnpm


def _javascript_or_error(
    cache: Path,
    workspace: Path,
    inventory: dict[str, Any],
    progress: Callable[[str], None] | None,
) -> tuple[Path, Path | None] | DocumentRuntimeError:
    """Prepare Node.js; a failure is returned so the verified Python stack stays usable."""
    try:
        return _javascript_runtime(cache, workspace, inventory, progress=progress)
    except DocumentRuntimeError as exc:
        return exc


def prepare_document_runtime(
    workspace: Path,
    *,
    cache_root: Path | None = None,
    progress: Callable[[str], None] | None = None,
    discovery_only: bool = False,
    force_python_resync: bool = False,
    timings: dict[str, float] | None = None,
) -> dict[str, Any]:
    """Prepare and probe an isolated document runtime without changing Clio's interpreter.

    First use downloads Node.js and the locked package sets using Clio's Python. A failed
    JavaScript setup leaves the independently verified Python stack available.
    Native converters are discovered and reported, never advertised as installed.
    ``discovery_only`` freshly inspects executables and package metadata, without
    importing every package or probing document converters/fonts. Requested imports
    are independently checked by the execution tool; no prior answer is reused.
    ``timings``, when given, receives the seconds of the Python environment, the
    Node.js packages and the Python import probe.
    """

    def lap(key: str, started: float) -> None:
        if timings is not None:
            timings[key] = round(time.monotonic() - started, 1)

    workspace = workspace.resolve(strict=True)
    from clio_agent.tools.file_policy import FileAccessPolicy

    policy = FileAccessPolicy.from_env()
    scratch = scratch_root(workspace, create=False)
    for name in ("output", "javascript"):
        policy.validate_write(str(scratch / name / "manifest.json"), create_parent=True)
    uv = clio_uv()
    if not uv:
        raise DocumentRuntimeError(
            "uv is unavailable on the execution host; install uv or use a Clio runtime bundle that includes it"
        )
    cache = document_runtime_cache_root(cache_root) / _fingerprint()
    cache.mkdir(parents=True, exist_ok=True)
    with (
        FileLock(str(cache / "prepare.lock"), timeout=240),
        ensure_recorded(cache_root, force=force_python_resync),
    ):
        _unpack_bundles_for_document_env()
        if progress is not None:
            progress("Preparing and checking Python document packages...")
        started = time.monotonic()
        # An install skips the lighter discovery probe: the full probe below checks
        # everything it does, and starting both Python and Node.js cold before that
        # held Node and the full probe back (16.5 s of an installer's 97 s prepare).
        python, inventory = _python_runtime(
            cache,
            uv,
            discovery_only=True,
            defer_probe=not discovery_only,
            force_resync=force_python_resync,
        )
        lap("python_environment", started)
        javascript: tuple[Path, Path | None] | DocumentRuntimeError
        if discovery_only:
            if progress is not None:
                progress("Python document packages are ready. Preparing Node.js packages...")
            started = time.monotonic()
            javascript = _javascript_or_error(cache, workspace, inventory, progress)
            lap("node_packages", started)
        else:
            # Node needs only the installed environment, so it is prepared while the
            # full import probe runs. That probe is most of the Python step: the first
            # load of each newly installed native library is checked by the OS.
            if progress is not None:
                progress("Python document packages are installed. Preparing Node.js packages...")
            with ThreadPoolExecutor(max_workers=1, thread_name_prefix="clio-probe") as checking:
                started = time.monotonic()

                def probe() -> dict[str, Any]:
                    try:
                        return _probe(python)
                    finally:
                        lap("python_probe", started)

                probed = checking.submit(contextvars.copy_context().run, probe)
                javascript = _javascript_or_error(cache, workspace, inventory, progress)
                lap("node_packages", started)
                try:
                    inventory = probed.result()
                except (DocumentRuntimeError, ValueError):
                    inventory = {}
            if not inventory:
                # A damaged environment gets the same locked repair as before, now that
                # nothing runs from it. Node.js ran from that environment unchecked, so a
                # failure there gets one more attempt from the repaired one.
                python, inventory = _python_runtime(cache, uv)
                if isinstance(javascript, DocumentRuntimeError):
                    javascript = _javascript_or_error(cache, workspace, inventory, progress)
            if progress is not None:
                progress("Python document packages are ready.")
            mark_checked(cache / "py")
        output = scratch / "output"
        output.mkdir(parents=True, exist_ok=True)
        converter = _converter()
        inventory["native_tools"]["document_helper"] = converter
        inventory.update(
            {
                "status": "ready",
                "runtime_id": cache.name,
                "uv": uv,
                "uv_argv": [uv],
                "distribution": "managed-cache",
                "helper": str(STACK_ROOT / "cli.py"),
                "output_directory": str(output),
                "python_argv": [
                    uv,
                    "run",
                    "--no-project",
                    "--python",
                    str(python),
                    "python",
                ],
                "helper_argv": [str(python), str(STACK_ROOT / "cli.py")],
                "capabilities": {
                    "pdf_extract_render": "ready",
                    "office_create_inspect": "ready",
                    "office_render_recalculate": converter["status"],
                    "ocr": inventory["native_tools"]["tesseract"]["status"],
                },
            }
        )
        if isinstance(javascript, DocumentRuntimeError):
            record_javascript_failure(inventory, str(javascript))
        else:
            work, pnpm = javascript
            inventory["node"] = node_path(str(inventory["node"]))
            js_info: dict[str, Any] = {
                "status": "ready",
                "workspace": str(work),
                "node_argv": [inventory["node"]],
                "script_argv": (
                    [
                        inventory["node"],
                        str(pnpm),
                        "--dir",
                        str(work),
                        "exec",
                        inventory["node"],
                    ]
                    if pnpm is not None
                    else [inventory["node"]]
                ),
                "packages": json.loads((STACK_ROOT / "package.json").read_text())["dependencies"],
            }
            if pnpm is not None:
                js_info["pnpm_argv"] = [inventory["node"], str(pnpm)]
            inventory["javascript"] = js_info
        started = time.monotonic()
        publish_environment(workspace, inventory, cache)
        lap("publish", started)
        if progress is not None and inventory["javascript"]["status"] == "ready":
            progress("Node.js document packages are ready.")
    return inventory


def prepare_checked_runtime(
    workspace: Path, *, progress: Callable[[str], None] | None = None
) -> dict[str, Any]:
    """Prepare the document runtime for one action on a document.

    Importing every package takes most of a preparation, and an installation that has passed it
    passes it again. So it is done once for each installation, whoever did it, and again when the
    installation changes; otherwise the packages are only found and their versions read.
    """
    environment = document_runtime_cache_root() / _fingerprint() / "py"
    if was_checked(environment):
        runtime = prepare_document_runtime(workspace, progress=progress, discovery_only=True)
        if was_checked(environment):
            return runtime
        # Something was missing and it was installed again just now.
    return prepare_document_runtime(workspace, progress=progress)


def _converter() -> dict[str, Any]:
    """The documents helper as the inventory has it."""
    from clio_agent.runtime import document_helper_install as helper  # noqa: PLC0415

    try:
        program = helper.installed_program()
    except DocumentHelperError as exc:
        return {"status": "missing", "path": None, "error": str(exc)}
    return {
        "status": "available",
        "path": str(program),
        "version": helper.program_version(program),
    }


def run_document_action(
    runtime: dict[str, Any],
    action: str,
    source: Path,
    options: list[str],
    *,
    cwd: Path,
    convert: Callable[[Path], dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Inspect or render a document, or recalculate a workbook, for the agent.

    The packages of the document environment read documents and draw pages, in the sandbox of
    the agent's own commands. A conversion or a calculation is made before that, here, by the
    documents helper in its narrower one (:mod:`clio_agent.runtime.document_helper`).

    Args:
        runtime: What :func:`prepare_document_runtime` returned.
        action: ``inspect``, ``render`` or ``recalculate``.
        source: The document.
        options: The other arguments of ``document_stack/cli.py``.
        cwd: The workspace.
        convert: Makes the PDF of a file the documents helper does not convert, in the folder it
            is given, and answers as :func:`helper_conversion` does.
    """
    arguments = [action, str(source), runtime["output_directory"], *options]
    converted = action == "recalculate" or (
        action == "render" and source.suffix.lower() in CONVERTIBLE_SUFFIXES
    )
    if convert is None and converted:
        convert = partial(helper_conversion, action, source)
    if convert is None:
        return _run_document_worker(runtime, arguments, cwd=cwd)
    with tempfile.TemporaryDirectory(prefix="convert-", dir=scratch_root(cwd)) as raw:
        folder = Path(raw)
        # On Windows the worker runs as another user, whom a private folder shuts out.
        inherit_parent_access(folder)
        answer = folder / "conversion.json"
        answer.write_text(
            json.dumps(convert(folder / "output"), ensure_ascii=False), encoding="utf-8"
        )
        return _run_document_worker(runtime, [*arguments, "--conversion", str(answer)], cwd=cwd)


def helper_conversion(action: str, source: Path, folder: Path) -> dict[str, Any]:
    """What the helper made of ``source``, or why it made nothing, for the worker to record."""
    from clio_agent.runtime import document_helper  # noqa: PLC0415
    from clio_agent.runtime.document_fonts import missing_note, missing_scripts  # noqa: PLC0415

    try:
        if action == "render":
            run = document_helper.convert(source, folder)
        else:
            run = document_helper.recalculate(source, folder)
    except DocumentHelperError as exc:
        return {"error": str(exc), "reason": exc.reason.value}
    result = run.result
    return {
        "output": str(result.output),
        "converter": result.converter,
        **({"sheets": _sheet_pages(result.sheets)} if result.sheets else {}),
        "replaced_fonts": [asdict(font) for font in result.replaced_fonts],
        "omitted": [entry.to_json() for entry in result.omitted],
        "missing_characters": list(result.missing_characters),
        "missing_scripts": [asdict(found) for found in missing_scripts(result.missing_characters)],
        # First, since it is the one thing in a result that says text cannot be read.
        "notes": [*filter(None, [missing_note(result.missing_characters)]), *result.notes],
        "sandbox": asdict(run.sandbox),
    }


def _sheet_pages(sheets: Sequence[SheetPages]) -> list[dict[str, str]]:
    """The pages of the PDF each sheet is on, as the ``pages`` of a render names them; empty for
    a sheet that is on none."""
    rows, last = [], 0
    for sheet in sheets:
        first, last = last + 1, last + sheet.pages
        pages = "" if not sheet.pages else str(first) if first == last else f"{first}-{last}"
        rows.append({"name": sheet.name, "pages": pages})
    return rows


def _run_document_worker(runtime: dict[str, Any], args: list[str], *, cwd: Path) -> dict[str, Any]:
    """Run ``document_stack/cli.py`` in the verified environment and parse its result."""
    from clio_agent.runtime import sandbox

    command = [*runtime["helper_argv"], *args]
    environment = {**os.environ, **runtime.get("shell_environment", {})}
    environment["CLIO_DOCUMENT_CONFINED"] = "1"
    confined = sandbox.wrap_confined(
        command[0],
        command[1:],
        write_roots=sandbox.effective_write_roots(sandbox.PROFILE_SHELL, workspace_root=str(cwd)),
        net_policy=sandbox.NET_ALLOW_RECORD,
        profile=sandbox.PROFILE_SHELL,
        pdeathsig=False,
    )
    try:
        result = json.loads(
            _run(
                [confined.command, *confined.args],
                cwd=cwd,
                env={
                    **confined.launch_env(environment),
                    **{key: environment[key] for key in ("TEMP", "TMP") if key in environment},
                },
                accepted_exit_codes=(0, 1),
                # It runs until it finishes or the person stops the turn.
                timeout=None,
            )
        )
    except json.JSONDecodeError as exc:
        raise DocumentRuntimeError("The document worker exited without a result") from exc
    finally:
        confined.release()
    if not isinstance(result, dict):
        raise DocumentRuntimeError("The document worker returned no structured result")
    return result
