"""Which Copilot runtime the SDK transport spawns: the user's ``copilot`` or the staged one.

``github-copilot-sdk`` pins a runtime release (``copilot._cli_version.CLI_VERSION``)
and stages it in a per-user cache on ``python -m copilot download-runtime``
(CLIO runs that on Install, :func:`clio_agent.providers.dependencies
.ensure_copilot_support`). The user's own ``copilot`` CLI is preferred only when
it is a native executable reporting a NEWER version. A turn never downloads:
with neither candidate the selection says so with a typed reason and the
transport raises :class:`~clio_agent.providers.copilot.errors.CopilotRuntimeMissingError`.

A newer ``copilot`` can speak a protocol the installed SDK refuses ("SDK protocol
version mismatch"). :func:`start_client` then marks that CLI and starts the staged
runtime instead, with the same token from the host's login, and records the typed
reason ``copilot_installed_protocol_mismatch``.
"""

from __future__ import annotations

import logging
import os
import shutil
import sys
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

from clio_agent.providers.components.client_binary import (
    ClientBinary,
    ClientSelection,
    _cached,
    forget_client,
    is_native_executable,
    probe_version,
    version_key,
)
from clio_agent.providers.copilot.errors import (
    COPILOT_RUNTIME_MISSING_MESSAGE,
    CopilotRuntimeMissingError,
)
from clio_agent.runtime import trace
from clio_agent.runtime.progress import ProbeUnresponsiveError

logger = logging.getLogger(__name__)

#: Ambient credentials the runtime would otherwise pick up instead of CLIO's
#: GitHub sign-in, and the path override that would bypass the selection.
SCRUBBED_ENV = ("GH_TOKEN", "GITHUB_TOKEN", "COPILOT_GITHUB_TOKEN", "COPILOT_CLI_PATH")

#: The SDK's own refusal when the runtime speaks a protocol it does not.
PROTOCOL_MISMATCH = "SDK protocol version mismatch"

#: Installed CLIs ``(path, version)`` whose protocol the SDK refused this process.
_PROTOCOL_REFUSED: set[tuple[str, str]] = set()
_REFUSED_LOCK = threading.Lock()


def _wrapper_name() -> str:
    return "copilot-runtime.exe" if sys.platform == "win32" else "copilot-runtime"


def staged_runtime_path() -> str | None:
    """The staged runtime wrapper when the pinned bundle is complete, or ``None``.

    Checks the per-user cache first (so an in-place SDK update takes precedence) and
    then the runtime-bundled ``<runtime>/copilot-runtime`` staged at build time.
    ``python -m copilot download-runtime`` stages the wrapper, ``runtime.node`` and the
    assets marker but not the ``copilot`` alias ``get_cached_cli_path`` also requires,
    so completeness is the SDK's own bundle rule for the wrapper it spawns.
    """
    try:
        from copilot._cli_download import (  # noqa: PLC0415
            _runtime_bundle_is_complete,
            get_cache_dir,
        )
        from copilot._cli_version import CLI_VERSION, get_runtime_platform  # noqa: PLC0415
    except ImportError:
        return None
    if not CLI_VERSION:
        return None
    try:
        platform_name = get_runtime_platform()
    except RuntimeError:
        return None
    wrapper = _wrapper_name()
    candidates: list[Path] = []
    try:
        candidates.append(get_cache_dir(CLI_VERSION) / "prebuilds" / platform_name)
    except RuntimeError:
        pass
    bundled_roots: list[Path] = []
    for root in (
        Path(sys.prefix) / "copilot-runtime",
        Path(sys.executable).resolve().parent.parent / "copilot-runtime",
        Path(sys.prefix).parent / "copilot-runtime",
    ):
        if root not in bundled_roots:
            bundled_roots.append(root)
    for bundled_root in bundled_roots:
        candidates.extend(
            (
                bundled_root / "prebuilds" / platform_name,
                bundled_root / CLI_VERSION / "prebuilds" / platform_name,
                bundled_root / "cli" / CLI_VERSION / "prebuilds" / platform_name,
            )
        )
    for pair_dir in candidates:
        if _runtime_bundle_is_complete(pair_dir, wrapper):
            return str(pair_dir / wrapper)
    from clio_agent.runtime.bundled_archives import ensure_bundled_archive  # noqa: PLC0415

    try:
        extracted = ensure_bundled_archive("copilot-runtime")
    except Exception:  # noqa: BLE001
        extracted = None
    if extracted is not None:
        for pair_dir in (
            extracted / "prebuilds" / platform_name,
            extracted / CLI_VERSION / "prebuilds" / platform_name,
            extracted / "cli" / CLI_VERSION / "prebuilds" / platform_name,
        ):
            if _runtime_bundle_is_complete(pair_dir, wrapper):
                return str(pair_dir / wrapper)
    return None


def pinned_runtime_version() -> str:
    """The runtime release the installed SDK was built against (``""`` without the SDK)."""
    try:
        from copilot._cli_version import CLI_VERSION  # noqa: PLC0415
    except ImportError:
        return ""
    return str(CLI_VERSION or "")


def _installed_copilot() -> tuple[ClientBinary | None, str]:
    hit = shutil.which("copilot")
    if not hit:
        return None, "copilot_installed_not_found"
    candidate = Path(hit)
    if not is_native_executable(candidate):
        # npm's copilot.ps1/.cmd shim: the SDK spawns the path directly.
        return None, "copilot_installed_not_native"
    try:
        version = probe_version(str(candidate))
    except ProbeUnresponsiveError:
        return None, "copilot_installed_version_unresponsive"
    if not version:
        return None, "copilot_installed_version_unreadable"
    return ClientBinary(path=str(candidate), version=version, source="installed"), ""


def _select_copilot() -> ClientSelection:
    staged_path = staged_runtime_path()
    staged = (
        ClientBinary(path=staged_path, version=pinned_runtime_version(), source="bundled")
        if staged_path
        else None
    )
    installed, installed_reason = _installed_copilot()
    if installed is None:
        if staged is None:
            return ClientSelection(None, "copilot_no_runtime", None, None)
        return ClientSelection(staged, installed_reason, None, staged)
    if staged is None:
        return ClientSelection(installed, "copilot_runtime_not_staged", installed, None)
    with _REFUSED_LOCK:
        refused = (installed.path, installed.version) in _PROTOCOL_REFUSED
    if refused:
        return ClientSelection(staged, "copilot_installed_protocol_mismatch", installed, staged)
    installed_key, staged_key = version_key(installed.version), version_key(staged.version)
    if staged_key is None or (installed_key is not None and installed_key > staged_key):
        return ClientSelection(installed, "copilot_installed_newer", installed, staged)
    return ClientSelection(staged, "copilot_staged_not_older", installed, staged)


def copilot_client() -> ClientSelection:
    """The runtime the Copilot SDK transport spawns (cached until reset)."""
    return _cached("copilot", _select_copilot)


def runtime_path() -> str:
    """The selected runtime's path; raises when neither candidate exists."""
    selection = copilot_client()
    if selection.path is None:
        raise CopilotRuntimeMissingError(COPILOT_RUNTIME_MISSING_MESSAGE, detail=selection.reason)
    return selection.path


def _protocol_mismatch_message(installed: ClientBinary) -> str:
    return (
        f"The installed GitHub Copilot CLI ({installed.version}) speaks a protocol CLIO's "
        "Copilot support does not, and no matching runtime is staged. "
        "Install GitHub Copilot support from Settings > Providers."
    )


async def start_client(
    copilot: Any,
    *,
    github_token: str,
    working_directory: str,
    start: Callable[[Any], Awaitable[None]] | None = None,
) -> Any:
    """A started ``CopilotClient`` on the selected runtime.

    When the installed ``copilot`` fails the SDK's protocol check, it is marked for this
    process and the client starts once more on the staged runtime with the same token.

    Raises:
        CopilotRuntimeMissingError: no runtime, or only an installed one the SDK refuses.
    """
    from clio_agent.providers.copilot.options import client_kwargs  # noqa: PLC0415

    async def connect() -> Any:
        client = copilot.CopilotClient(
            **client_kwargs(
                github_token=github_token,
                runtime_path=runtime_path(),
                working_directory=working_directory,
            )
        )
        if start is None:
            await client.start()
        else:
            await start(client)
        return client

    selection = copilot_client()
    try:
        return await connect()
    except RuntimeError as exc:
        installed = selection.client
        if PROTOCOL_MISMATCH not in str(exc) or installed is None:
            raise
        if installed.source != "installed":
            raise
        with _REFUSED_LOCK:
            _PROTOCOL_REFUSED.add((installed.path, installed.version))
        forget_client("copilot")
        logger.warning(
            "copilot runtime fallback reason=copilot_installed_protocol_mismatch "
            "installed=%s version=%s sdk_runtime=%s detail=%s",
            installed.path,
            installed.version,
            pinned_runtime_version(),
            exc,
        )
        trace.event(
            "PROVIDER-RUNTIME",
            "copilot runtime fallback reason=copilot_installed_protocol_mismatch "
            "installed_version=%s staged=%s",
            installed.version,
            bool(selection.bundled),
        )
        if selection.bundled is None:
            raise CopilotRuntimeMissingError(
                _protocol_mismatch_message(installed), detail=str(exc)
            ) from exc
    return await connect()


def runtime_env() -> dict[str, str]:
    """The child environment: ambient GitHub credentials removed, downloads and telemetry off."""
    env = {key: value for key, value in os.environ.items() if key not in SCRUBBED_ENV}
    env["COPILOT_SKIP_CLI_DOWNLOAD"] = "1"
    env["COPILOT_GITHUB_TELEMETRY_DISABLED"] = "true"
    return env


__all__ = [
    "PROTOCOL_MISMATCH",
    "SCRUBBED_ENV",
    "copilot_client",
    "pinned_runtime_version",
    "runtime_env",
    "runtime_path",
    "staged_runtime_path",
    "start_client",
]
