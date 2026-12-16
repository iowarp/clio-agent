"""Install narrowly scoped optional dependencies for provider workflows."""

from __future__ import annotations

import importlib
import importlib.metadata
import importlib.util
import os
import shutil
import subprocess
import sys
import tempfile
import threading
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from packaging.requirements import Requirement

from clio_agent import paths
from clio_agent.runtime import package_overlay, trace
from clio_agent.runtime.import_caches import invalidate_import_caches
from clio_agent.runtime.install_lock import tool_install_lock

#: The distribution CLIO's own extras (``pyproject.toml``
#: ``[project.optional-dependencies]``) are declared under -- the only source
#: a provider's install spec is ever resolved from (never request input).
_DISTRIBUTION_NAME = "clio-agent"

_INSTALL_TIMEOUT_SECONDS = 180
_INSTALL_LOCK = threading.Lock()


class ProviderDependencyInstallError(RuntimeError):
    """Raised when CLIO cannot prepare an optional provider dependency."""


class ProviderExtraNotInstallableError(ProviderDependencyInstallError):
    """Raised for a provider kind with no declared installable extra.

    Distinct from a failed install: this is a typed refusal, never a silent
    no-op, for a provider that simply has nothing CLIO can install for it.
    """


def _module_available(module_name: str) -> bool:
    return importlib.util.find_spec(module_name) is not None


def _resolve_extra_requirements(
    extra_name: str, *, distribution_name: str = _DISTRIBUTION_NAME
) -> list[str]:
    """Read the package specs CLIO itself declared for ``extra_name``.

    Reads ``Requires-Dist`` off the INSTALLED distribution's own metadata
    (``importlib.metadata``, populated from ``pyproject.toml``
    ``[project.optional-dependencies]`` at build time) and keeps only the
    entries whose environment marker names this extra. This is the only
    place a provider's install command gets its package spec from -- never
    a request body, never a caller-supplied string.
    """

    try:
        declared = importlib.metadata.requires(distribution_name) or []
    except importlib.metadata.PackageNotFoundError as exc:
        raise ProviderDependencyInstallError(
            f"could not read {distribution_name}'s own package metadata: {exc}"
        ) from exc
    matches: list[str] = []
    for entry in declared:
        requirement = Requirement(entry)
        if requirement.marker is not None and requirement.marker.evaluate({"extra": extra_name}):
            matches.append(f"{requirement.name}{requirement.specifier}")
    return matches


def _uv_executable(python_executable: str) -> str | None:
    """Find uv beside a bundled runtime or on the backend host's PATH."""

    from clio_agent.gact.infrastructure.native_service_platform import clio_tool  # noqa: PLC0415

    return clio_tool("uv", python_executable)


def _install_command(
    python_executable: str,
    requirements: Sequence[str],
    *,
    target: Path | None = None,
    constraints: Path | None = None,
    uv_flags: Sequence[str] = (),
) -> list[str]:
    """The installer argv: in place, or into ``target`` pinned to ``constraints``.

    ``uv_flags`` are added only to a uv command.
    """
    uv = _uv_executable(python_executable)
    placement: list[str] = []
    if target is not None:
        placement = ["--target", str(target)]
        placement += ["--cache-dir", str(package_overlay.overlay_install_cache())]
        if constraints is not None:
            placement += ["--constraint", str(constraints)]
    if uv:
        if target is not None:
            placement.append("--compile-bytecode")
        placement += uv_flags
        return [uv, "pip", "install", "--python", python_executable, *placement, *requirements]
    if target is not None:
        placement.append("--upgrade")
    return [python_executable, "-m", "pip", "install", *placement, *requirements]


def _overlay_constraints(overlay: Path, requirements: Sequence[str], workdir: Path) -> Path:
    """Pin every runtime distribution except the requested ones, so ``--target``
    adds what the runtime lacks and never a second copy of what it ships."""
    requested = {package_overlay.normalized_name(Requirement(entry).name) for entry in requirements}
    pins = [
        pin
        for pin in package_overlay.runtime_constraints(overlay)
        if pin.split("==", 1)[0] not in requested
    ]
    constraints = workdir / "constraints.txt"
    constraints.write_text("\n".join(pins) + "\n", encoding="utf-8")
    return constraints


def _run_installer(
    executable: str, requirements: Sequence[str], display_name: str
) -> subprocess.CompletedProcess[str]:
    """Install in place, or into the package overlay of a sealed desktop runtime."""
    overlay = package_overlay.overlay_for(executable)
    if overlay is None:
        return _run_install_command(_install_command(executable, requirements))
    overlay.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="clio-agent-overlay-") as tmp:
        constraints = _overlay_constraints(overlay, requirements, Path(tmp))
        result = _install_runtime_gaps(executable, requirements, overlay, constraints, display_name)
        if result is None:
            result = _install_into_overlay(
                executable, requirements, overlay, constraints, display_name
            )
    if result.returncode == 0:
        package_overlay.prune_stale(overlay)
        package_overlay.prepend(overlay)
    return result


def _install_into_overlay(
    executable: str,
    requirements: Sequence[str],
    overlay: Path,
    constraints: Path,
    display_name: str,
    *,
    no_deps: bool = False,
    supersedes: Sequence[str] = (),
) -> subprocess.CompletedProcess[str]:
    """Install ``requirements`` into a staging directory, then publish it into ``overlay``."""
    staging = package_overlay.staging_dir(overlay)
    try:
        command = _install_command(
            executable,
            requirements,
            target=staging,
            constraints=constraints,
            uv_flags=["--no-deps"] if no_deps else (),
        )
        result = _run_install_command(command)
        if result.returncode == 0:
            try:
                package_overlay.publish(staging, overlay, supersedes=supersedes)
            except OSError as exc:
                return subprocess.CompletedProcess(
                    command, 1, result.stdout, f"could not publish {display_name}: {exc}"
                )
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    return result


def _dry_run_pins(output: str) -> list[str] | None:
    """The ``name==version`` lines of a uv ``--dry-run``, or ``None`` if one is not a pin."""
    pins: list[str] = []
    for line in output.splitlines():
        if not line.startswith(" + "):
            continue
        name, separator, version = line[3:].strip().partition("==")
        if not separator or not name or not version or " " in name + version:
            return None
        pins.append(f"{name}=={version}")
    return pins or None


def _install_runtime_gaps(
    executable: str,
    requirements: Sequence[str],
    overlay: Path,
    constraints: Path,
    display_name: str,
) -> subprocess.CompletedProcess[str] | None:
    """Install only the resolved distributions the runtime lacks, without dependencies.

    The full ``--target`` install stages the whole closure (every runtime dependency,
    bytecode-compiled) and :func:`package_overlay.publish` then prunes all but the
    distributions the runtime lacks. Resolving with ``--dry-run`` first and installing
    just those, with ``--no-deps``, publishes the same distributions at the same
    versions. The resolved closure is passed to ``publish`` so it supersedes the same
    overlay copies the full install would. Returns ``None`` when this cannot be done
    (no uv, a failed or unparsable resolve, a failed install), for the full install.
    """
    if not _uv_executable(executable):
        return None
    staging = package_overlay.staging_dir(overlay)
    try:
        dry_run = _run_install_command(
            _install_command(
                executable,
                requirements,
                target=staging,
                constraints=constraints,
                uv_flags=["--dry-run"],
            )
        )
    except (OSError, subprocess.SubprocessError):
        return None
    finally:
        shutil.rmtree(staging, ignore_errors=True)
    if dry_run.returncode != 0:
        return None
    resolved = _dry_run_pins(f"{dry_run.stdout}\n{dry_run.stderr}")
    if resolved is None:
        return None
    lacking = package_overlay.runtime_lacks(resolved, overlay)
    if not lacking:
        return None
    try:
        result = _install_into_overlay(
            executable,
            lacking,
            overlay,
            constraints,
            display_name,
            no_deps=True,
            supersedes=[pin.split("==", 1)[0] for pin in resolved],
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result if result.returncode == 0 else None


def _bounded_install_error(result: subprocess.CompletedProcess[str]) -> str:
    detail = (result.stderr or result.stdout or "installer returned no diagnostic").strip()
    return detail[-1200:]


#: The real installer invocation, factored out so tests can substitute a fake
#: runner (``monkeypatch.setattr(dependencies, "_run_install_command", ...)``)
#: instead of ever spawning a real ``pip``/``uv`` process.
def _run_install_command(command: list[str]) -> subprocess.CompletedProcess[str]:
    from clio_agent.runtime.tool_isolation import uv_process_env  # noqa: PLC0415

    env = uv_process_env()
    if os.name == "nt":
        return subprocess.run(  # noqa: S603
            command,
            capture_output=True,
            text=True,
            timeout=_INSTALL_TIMEOUT_SECONDS,
            check=False,
            env=env,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    return subprocess.run(  # noqa: S603
        command,
        capture_output=True,
        text=True,
        timeout=_INSTALL_TIMEOUT_SECONDS,
        check=False,
        env=env,
    )


def _ensure_dependency(
    *,
    module_name: str,
    requirements: Sequence[str],
    display_name: str,
    python_executable: str | None,
) -> bool:
    """Install one or more fixed optional dependencies into the active backend runtime."""

    executable = python_executable or sys.executable
    overlay = package_overlay.overlay_for(executable)
    if _module_available(module_name):
        return False
    if overlay is not None and overlay.is_dir():
        package_overlay.prepend(overlay)
        invalidate_import_caches()
        if _module_available(module_name):
            return False

    lock_dir = paths.user_cache_dir() / "provider-support"
    trace.event("PROVIDER", "preparing %s support (acquiring install lock)", display_name)
    with tool_install_lock(lock_dir, thread_lock=_INSTALL_LOCK, name=f".{module_name}.lock"):
        if overlay is not None and overlay.is_dir():
            package_overlay.prepend(overlay)
        invalidate_import_caches()
        if _module_available(module_name):
            trace.event("PROVIDER", "%s support already ready after lock wait", display_name)
            return False

        trace.event(
            "PROVIDER",
            "tool_install_download provider=%s requirements=%s",
            display_name,
            ",".join(requirements),
        )
        try:
            result = _run_installer(executable, requirements, display_name)
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise ProviderDependencyInstallError(
                f"could not start the {display_name} installer: {exc}"
            ) from exc

        if result.returncode != 0:
            raise ProviderDependencyInstallError(
                f"{display_name} installation failed: " + _bounded_install_error(result)
            )

        invalidate_import_caches()
        if not _module_available(module_name):
            raise ProviderDependencyInstallError(
                f"{display_name} installation completed, but {', '.join(requirements)} is "
                f"still unavailable to {executable}."
            )
        return True


def ensure_provider_extra(
    *,
    extra_name: str,
    module_name: str,
    display_name: str,
    python_executable: str | None = None,
) -> bool:
    """Ensure the active backend has the package(s) CLIO declared under ``extra_name``.

    The install command's package spec comes ONLY from CLIO's own
    ``pyproject.toml`` extra (resolved fresh via :func:`_resolve_extra_requirements`
    on every call) -- never a request body, never a caller-supplied string. A
    provider extra CLIO never declared is a typed refusal
    (:class:`ProviderExtraNotInstallableError`), not a silent no-op.
    """

    requirements = _resolve_extra_requirements(extra_name)
    if not requirements:
        raise ProviderExtraNotInstallableError(
            f"clio-agent declares no packages under the '{extra_name}' extra"
        )
    return _ensure_dependency(
        module_name=module_name,
        requirements=requirements,
        display_name=display_name,
        python_executable=python_executable,
    )


@dataclass(frozen=True)
class ProviderSupport:
    """What one installable provider support consists of.

    Attributes:
        provider_kind: The provider kind (``argonne``, ``claude_code``).
        module: The import name whose presence means the support is installed.
        distributions: The PyPI distributions that provide ``module``.
        display_name: How the support is named to a person.
    """

    provider_kind: str
    module: str
    distributions: tuple[str, ...]
    display_name: str


#: Every provider support CLIO can install into its backend environment. The
#: restore at startup (:mod:`clio_agent.providers.support_restore`) covers
#: exactly these kinds plus the user-updatable components.
PROVIDER_SUPPORT: Mapping[str, ProviderSupport] = {
    "argonne": ProviderSupport("argonne", "globus_sdk", ("globus-sdk",), "ALCF sign-in"),
    "claude_code": ProviderSupport(
        "claude_code", "claude_agent_sdk", ("claude-agent-sdk",), "Claude Code"
    ),
    "copilot": ProviderSupport("copilot", "copilot", ("github-copilot-sdk",), "GitHub Copilot"),
}


def support_installed(provider_kind: str) -> bool:
    """Whether ``provider_kind``'s support module is importable in this environment."""
    return _module_available(PROVIDER_SUPPORT[provider_kind].module)


def _recorded(provider_kind: str, installed: bool) -> bool:
    """Record a support this call installed, so a runtime change cannot lose it.

    It also forgets every cached client selection, so the CLI the install just
    provided is found without a restart.

    Only an install CLIO just performed is recorded -- support the runtime
    already carried (the desktop bundles ALCF sign-in) is not the person's
    install. A failed record is logged and reported by
    :mod:`clio_agent.providers.support_record`; the install itself stands.
    """
    if installed:
        from clio_agent.providers.components.client_binary import (  # noqa: PLC0415
            reset_client_cache,
        )
        from clio_agent.providers.support_record import record_support  # noqa: PLC0415

        # A client selection cached before the install (``claude_no_cli``,
        # ``copilot_no_runtime``) must not outlive it, or sign-in and model
        # discovery keep reporting the support missing until a restart.
        reset_client_cache()
        record_support(provider_kind)
    return installed


def ensure_argonne_support(*, python_executable: str | None = None) -> bool:
    """Ensure the active backend can run ALCF's Globus authentication.

    Returns ``True`` when support was installed during this call and ``False``
    when it was already present. The package spec is resolved from CLIO's own
    ``argonne`` extra (see :func:`ensure_provider_extra`), never hardcoded here.
    """

    installed = ensure_provider_extra(
        extra_name="argonne",
        module_name=PROVIDER_SUPPORT["argonne"].module,
        display_name="ALCF support",
        python_executable=python_executable,
    )
    return _recorded("argonne", installed)


def claude_code_requirement() -> str:
    """The exact Claude Agent SDK release to install: the newest one installable HERE.

    Not the ``claude-code`` extra's open floor: "newest on PyPI" can be a
    release with no wheel for this platform (0.2.157 and 0.2.160 shipped none
    for Windows), whose sdist installs WITHOUT the bundled ``claude`` CLI the
    transport runs. The user-updatable component lookup
    (:mod:`clio_agent.providers.components.pypi`) only counts releases with a
    compatible wheel, so the first install tracks the latest usable release,
    exactly like a later in-place update does.
    """
    from clio_agent.providers.components.pypi import RELEASES, PyPILookupError  # noqa: PLC0415

    try:
        latest = RELEASES.releases("claude-agent-sdk").latest
    except PyPILookupError as exc:
        raise ProviderDependencyInstallError(
            f"could not look up an installable Claude Agent SDK release: {exc}"
        ) from exc
    if not latest:
        raise ProviderDependencyInstallError(
            "no Claude Agent SDK release ships a wheel for this computer"
        )
    return f"claude-agent-sdk=={latest}"


def ensure_claude_code_support(*, python_executable: str | None = None) -> bool:
    """Ensure the active backend contains the Claude Agent SDK.

    Returns ``True`` when this call installed the SDK and ``False`` when it was
    already available. The release is the newest one with a wheel for this
    platform (:func:`claude_code_requirement`), never an open floor.
    """

    if _module_available(PROVIDER_SUPPORT["claude_code"].module):
        return False
    installed = _ensure_dependency(
        module_name=PROVIDER_SUPPORT["claude_code"].module,
        requirements=[claude_code_requirement()],
        display_name="Claude Code support",
        python_executable=python_executable,
    )
    return _recorded("claude_code", installed)


def ensure_copilot_support(*, python_executable: str | None = None) -> bool:
    """Ensure the backend has the GitHub Copilot SDK and its staged runtime.

    The SDK release comes from CLIO's own ``copilot`` extra. The runtime the
    SDK pins is staged here, on the person's Install action, so a turn never
    downloads it (``COPILOT_SKIP_CLI_DOWNLOAD`` is set for every client).
    Returns ``True`` when this call installed the SDK or staged the runtime.
    """
    target = python_executable or sys.executable
    installed = ensure_provider_extra(
        extra_name="copilot",
        module_name=PROVIDER_SUPPORT["copilot"].module,
        display_name="GitHub Copilot support",
        python_executable=target,
    )
    from clio_agent.providers.copilot.runtime import staged_runtime_path  # noqa: PLC0415

    if target == sys.executable and staged_runtime_path():
        return _recorded("copilot", installed)
    from clio_agent.providers import staged_downloads  # noqa: PLC0415

    runtime_root = staged_downloads.copilot_runtime_root()
    staged_before = staged_downloads.staged_versions(runtime_root)
    overlay = package_overlay.overlay_for(target)
    download = (
        package_overlay.module_command(target, overlay, "copilot", "download-runtime")
        if overlay is not None
        else [target, "-m", "copilot", "download-runtime"]
    )
    try:
        result = _run_install_command(download)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ProviderDependencyInstallError(
            f"GitHub Copilot runtime could not be staged: {exc}"
        ) from exc
    if result.returncode != 0:
        raise ProviderDependencyInstallError(
            f"GitHub Copilot runtime could not be staged: {_bounded_install_error(result)}"
        )
    # Only a version folder this download created is CLIO's to remove on purge.
    staged_downloads.record_new_copilot_runtimes(runtime_root, staged_before)
    return _recorded("copilot", True)


#: Provider kind -> its installer. The single generic seam the route dispatches
#: through (``ensure_provider_support``) so adding a new installable provider
#: is a registry entry here, never a new route-level special case.
_PROVIDER_INSTALLERS: Mapping[str, Callable[..., bool]] = {
    "argonne": ensure_argonne_support,
    "claude_code": ensure_claude_code_support,
    "copilot": ensure_copilot_support,
}


def provider_support_installable(provider_kind: str) -> bool:
    """Whether CLIO has an installer for ``provider_kind``'s runtime support."""
    return provider_kind in _PROVIDER_INSTALLERS


def ensure_provider_support(provider_kind: str, *, python_executable: str | None = None) -> bool:
    """Install the optional runtime support ``provider_kind`` declares, if any.

    Raises :class:`ProviderExtraNotInstallableError` for a provider kind with
    no registered installer -- the route's 405 for "nothing to install" comes
    from this typed refusal, not a hardcoded provider-name check.
    """

    installer = _PROVIDER_INSTALLERS.get(provider_kind)
    if installer is None:
        raise ProviderExtraNotInstallableError(
            f"provider '{provider_kind}' has no installable runtime support"
        )
    return installer(python_executable=python_executable)


def _copilot_support_status() -> dict[str, Any]:
    from clio_agent.providers.copilot.support_status import support_status  # noqa: PLC0415

    return support_status()


#: Provider kind -> what its installed support is right now. A kind without an
#: entry reports only what its last install job did.
_PROVIDER_SUPPORT_STATUS: Mapping[str, Callable[[], dict[str, Any]]] = {
    "copilot": _copilot_support_status,
}


def provider_support_status(provider_kind: str) -> dict[str, Any] | None:
    """``provider_kind``'s current support facts (``installed``, ``summary``, ...), if read."""
    reader = _PROVIDER_SUPPORT_STATUS.get(provider_kind)
    return reader() if reader is not None else None
