"""codex backend: detection, profile synthesis, clio-side validation, argv composition (B-codex-1).

Sibling of the :mod:`clio_agent.runtime.sandbox` ladder — it holds the Codex-specific logic so the
ladder module stays under its file-size ratchet. The
OpenAI **Codex** sandbox (``codex``, open-source ``codex-rs``, Apache-2.0) is the rung that
enforces on native Windows using verified native MXC or dedicated sandbox users + ACLs,
and Seatbelt/bubblewrap on
mac/Linux. This module never spawns codex; it produces the inline config overrides + the argv
prefix the ladder composes, and validates the synthesized profile against clio's OWN pinned key
set.

WHY clio-side validation (mirrors the srt rationale, owner note #974 spike): a drifted/typo'd
synthesized profile — a stray top-level key, a bogus filesystem mode — would otherwise be
handed to codex and quietly fence nothing correct. clio therefore validates the profile it
synthesized against :func:`validate_codex_profile` (a typed ``codex_profile_rejected``) BEFORE
composing overrides, and pins the codex version it validated the config shape against
(``codex_version_unsupported`` below the floor) so a churny bump is caught, not trusted.

CONFIG-INJECTION STRATEGY (validated live on this box — the write-fence actually enforced,
child ``codexsandboxoffline``, write-inside-workspace ALLOWED / write-outside DENIED): the
profile is written as a SEPARATE LAYER FILE inside codex's DEFAULT CODEX_HOME (``~/.codex``)
and selected with ``-p <layer>``. Two approaches were proven WRONG live and rejected:

* A minimal fresh/custom CODEX_HOME (a clio-owned dir with only the layer) — the elevated
  backend activates but the per-workspace write grant SILENTLY never applies, because a fresh
  home lacks the per-home sandbox state codex needs. The layer MUST live in the real
  ``~/.codex`` so codex has that state.
* Inline ``-c KEY=VALUE`` overrides — codex's ``-c`` parser does NOT strip TOML key-quotes, so a
  quoted filesystem path is rejected (``filesystem path "C:\\" must be absolute``).

So clio writes ``<codex_home>/<layer>.config.toml`` (a real TOML file — no shell quoting) with a
DISTINCTIVE ``clio-sb-`` content-addressed name and selects it via ``-p`` — the user's own
``config.toml`` is NEVER touched, and pruning only ever reaps clio's own ``clio-sb-*`` layers.
The proven invocation:
``codex sandbox -p <layer> --permission-profile <p> -C <ws> -- <cmd>``.
"""

from __future__ import annotations

import importlib.util
import logging
import re
import shutil
import stat
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Optional, Sequence

# The codex permission-profile concern (table synthesis, validation, TOML layer rendering, layer
# naming) lives in the sibling :mod:`sandbox_codex_profile` (this file's size ratchet); its names
# are re-exported below, so callers keep importing them from ``sandbox_codex``.
from .read_rules import FenceReadSpec
from .sandbox_codex_layers import composed_layer, release_codex_layer, write_codex_layer
from .sandbox_codex_probe import (
    REASON_CODEX_WINDOWS_NET_UNPROVEN,
    EnforcementVerdict,
    codex_home_dir,
)
from .sandbox_codex_profile import (
    CODEX_LAYER_GLOB,
    CODEX_LAYER_KEEP,
    CODEX_LAYER_PREFIX,
    REASON_CODEX_PROFILE_REJECTED,
    CodexProfileError,
    _render_layer_toml,  # noqa: F401 - re-exported for callers and tests
    codex_layer_name,
    synthesize_codex_profile,
    validate_codex_profile,
)

logger = logging.getLogger(__name__)

#: The codex version whose config/profile shape clio validated against (validated live on this
#: box: ``codex-cli 0.145.0``). Detection is tolerant ABOVE this; a package BELOW it is
#: ``codex_version_unsupported`` — clio will not trust a config shape it never validated.
CODEX_MIN_SUPPORTED_VERSION = (0, 145, 0)

#: The plain binary name (``codex``); win32 detection prefers the launchable ``.cmd``/``.exe``.
CODEX_BINARY_NAME = "codex"

#: The desktop-bundled codex payload's path, relative to the runtime root
#: (``clio_agent.tools.desktop_mcp_runtime.resolve_bundled_runtime_root()``), on Windows.
_BUNDLED_CODEX_RELATIVE = ("python", "Lib", "site-packages", "codex_cli_bin", "bin", "codex.exe")
#: The same payload in a POSIX (macOS/Linux) runtime: ``python/lib/python3.X/site-packages``
#: holds an extensionless ``codex``.
_BUNDLED_CODEX_POSIX_TAIL = ("site-packages", "codex_cli_bin", "bin", CODEX_BINARY_NAME)

#: Typed ``CodexDetection.source`` labels -- distinguishes the desktop-shipped binary from one
#: resolved off PATH, so the row/logs can tell a fresh user install apart from the bundled one.
CODEX_SOURCE_BUNDLED = "bundled"
CODEX_SOURCE_PATH = "path"

#: Typed reasons this module surfaces onto the ladder / doctor (no silent fallback).
#: (``REASON_CODEX_PROFILE_REJECTED`` lives with the profile concern in
#: :mod:`sandbox_codex_profile` and is re-exported above.)
REASON_CODEX_NOT_INSTALLED = "codex_not_installed"
REASON_CODEX_VERSION_UNSUPPORTED = "codex_version_unsupported"
REASON_CODEX_DETECTED = "codex_detected"
#: Installed, but ``codex --version`` did not answer and stopped working: slow or
#: unresponsive -- never reported as missing or unsupported (#1577).
REASON_CODEX_VERSION_PROBE_UNRESPONSIVE = "codex_version_probe_unresponsive"

#: A ``codex --version`` probe answering within this costs nothing extra; past it the probe
#: is waited for only while codex keeps working (``runtime.progress.run_probe``).
_VERSION_PROBE_TIMEOUT_S = 5.0

#: Extracts the trailing ``X.Y.Z`` out of a ``codex-cli X.Y.Z`` banner.
_VERSION_RE = re.compile(r"(\d+\.\d+\.\d+)")


class CodexSpawnError(ValueError):
    """A codex spawn could not be composed (e.g. no write territory) — typed, never silent.

    The ladder wraps this in :class:`~clio_agent.runtime.sandbox.SandboxCompositionError` so a
    fence that cannot compose fails loud rather than spawning a child with no write territory.
    """


@dataclass(frozen=True)
class CodexDetection:
    """What the codex probe found (detection only — never activates anything).

    ``version`` is parsed from ``codex --version`` (reliable, unlike srt's lying banner).
    ``reason`` is the typed ladder rung the verdict implies
    (:data:`REASON_CODEX_NOT_INSTALLED`, :data:`REASON_CODEX_VERSION_UNSUPPORTED`,
    :data:`REASON_CODEX_DETECTED`). ``source`` is :data:`CODEX_SOURCE_BUNDLED` when the desktop's
    own shipped ``codex.exe`` or active Python wheel was used, :data:`CODEX_SOURCE_PATH`
    when resolved off ``PATH``, or
    ``""`` when nothing was found. ``bundled_codex_absent`` is ``True`` when a desktop runtime
    root WAS found but its bundled ``codex.exe`` was missing on disk, so detection fell back to
    the ``PATH`` lookup -- a desktop install shipping without its expected binary is a real
    packaging defect, not silently equivalent to "no bundled runtime at all".
    """

    installed: bool
    binary_path: str
    version: str
    reason: str
    source: str = ""
    bundled_codex_absent: bool = False


def parse_version(version: str) -> tuple[int, int, int]:
    """Parse an ``x.y.z`` version to a ``(major, minor, patch)`` tuple (``(0,0,0)`` on junk)."""
    cleaned = (version or "").strip().lstrip("vV")
    # Drop any pre-release / build suffix (``0.145.0-beta.1`` → ``0.145.0``).
    core = cleaned.split("-", 1)[0].split("+", 1)[0]
    parts = core.split(".")
    try:
        major = int(parts[0])
        minor = int(parts[1]) if len(parts) > 1 else 0
        patch = int(parts[2]) if len(parts) > 2 else 0
    except (IndexError, ValueError):
        return (0, 0, 0)
    return (major, minor, patch)


def is_codex_version_supported(version: str) -> bool:
    """Whether ``version`` is at least :data:`CODEX_MIN_SUPPORTED_VERSION` (the validated floor).

    An empty/unreadable version is NOT supported — clio cannot vouch for a config shape it
    never validated (the doctor row cites ``codex_version_unsupported``).
    """
    if not (version or "").strip():
        return False
    return parse_version(version) >= CODEX_MIN_SUPPORTED_VERSION


def _parse_codex_version_banner(text: str) -> str:
    """Extract the ``X.Y.Z`` out of a ``codex-cli X.Y.Z`` banner (``""`` when absent)."""
    match = _VERSION_RE.search(text or "")
    return match.group(1) if match else ""


def _read_codex_version(binary: str = "") -> str:
    """Return the codex version via ``codex --version``, or ``""`` on failure.

    Typed-empty: a spawn/parse failure returns ``""`` (an honest empty version, logged),
    which :func:`is_codex_version_supported` treats as unsupported — never a guess. A codex
    that launched but did not answer raises
    :class:`~clio_agent.runtime.progress.ProbeUnresponsiveError` instead (slow is not
    unsupported); :func:`detect_codex` reports it typed.
    """
    exe = binary or shutil.which(CODEX_BINARY_NAME)
    if not exe:
        return ""
    import subprocess  # noqa: PLC0415 - only needed on the detection path

    from clio_agent.runtime.progress import run_probe  # noqa: PLC0415

    try:
        out = run_probe(
            [exe, "--version"], op="codex --version", first_wait_s=_VERSION_PROBE_TIMEOUT_S
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.warning("codex version probe failed reason=codex_version_unreadable error=%r", exc)
        return ""
    return _parse_codex_version_banner(out.stdout or "")


def _bundled_codex_root() -> Optional[Path]:
    """The desktop bundle's runtime root, or ``None`` outside the bundled runtime.

    Thin delegate to :func:`clio_agent.tools.desktop_mcp_runtime.resolve_bundled_runtime_root` —
    the ancestor walk for ``runtime.json`` lives in exactly one place (no duplicated logic).
    """
    from clio_agent.tools.desktop_mcp_runtime import resolve_bundled_runtime_root  # noqa: PLC0415

    return resolve_bundled_runtime_root()


def _bundled_codex_binary(root: Path, platform: str = sys.platform) -> Path:
    """The bundled codex binary's expected path under the runtime ``root`` for ``platform``."""
    if platform.startswith("win"):
        return Path(root, *_BUNDLED_CODEX_RELATIVE)
    lib = Path(root, "python", "lib")
    own = lib / f"python{sys.version_info.major}.{sys.version_info.minor}"
    candidates = [own, *sorted(lib.glob("python3.*"), reverse=True)] if lib.is_dir() else [own]
    for version_dir in candidates:
        binary = version_dir.joinpath(*_BUNDLED_CODEX_POSIX_TAIL)
        if binary.is_file():
            return binary
    return own.joinpath(*_BUNDLED_CODEX_POSIX_TAIL)


def _wheel_codex_binary(platform: str = sys.platform) -> Optional[Path]:
    """Find the active Python wheel's codex binary without importing or running it."""
    try:
        spec = importlib.util.find_spec("codex_cli_bin")
    except (ImportError, ValueError):
        return None
    if spec is None or not spec.origin:
        return None
    name = "codex.exe" if platform.startswith("win") else CODEX_BINARY_NAME
    binary = Path(spec.origin).parent / "bin" / name
    return binary if binary.is_file() else None


def detect_codex(
    *,
    which: Callable[[str], Optional[str]] = shutil.which,
    version_reader: Callable[[str], str] = _read_codex_version,
    platform: str = sys.platform,
    bundled_root: Callable[[], Optional[Path]] = _bundled_codex_root,
    wheel_binary: Callable[[], Optional[Path]] = _wheel_codex_binary,
) -> CodexDetection:
    """Probe for the codex runtime + its version. DETECTION ONLY.

    Never spawns a fence. Every dependency is injectable so the ladder is unit-testable without
    a real codex install. The desktop bundles its own codex (under the relocatable runtime's
    ``python/Lib/site-packages/codex_cli_bin/bin/codex.exe`` on Windows and
    ``python/lib/python3.X/site-packages/codex_cli_bin/bin/codex`` on macOS/Linux, resolved
    via ``bundled_root`` —
    defaults to :func:`_bundled_codex_root`); when this process runs from that bundled runtime
    AND the bundled binary exists on disk, it is preferred FIRST (:data:`CODEX_SOURCE_BUNDLED`) —
    a desktop install must not depend on the user separately installing codex on PATH. Otherwise
    checks the active Python wheel on every platform (:data:`CODEX_SOURCE_BUNDLED`), including
    source/venv installs without a Desktop runtime manifest. Only installations without
    their own runtime use PATH (:data:`CODEX_SOURCE_PATH`); an older ambient client must
    not mask CLIO's qualified native backend. On win32 the
    launchable ``codex.cmd``/``codex.exe`` are preferred over the extensionless ``codex`` (a
    POSIX shim ``which`` returns first cannot be exec'd by CreateProcess — the #1025 srt.cmd
    lesson). The returned :attr:`CodexDetection.reason` is the typed ladder reason the
    missing/present/old fence implies. When a runtime root IS found but the bundled binary is
    missing on disk, that is a WARNING (a packaging defect, not an ordinary "no bundled runtime")
    before falling back to the ``PATH`` lookup; the miss is also carried on the returned
    :attr:`CodexDetection.bundled_codex_absent` rather than silently swallowed.
    """
    root = bundled_root()
    bundled_binary = _bundled_codex_binary(root, platform) if root is not None else None
    bundled_codex_absent = False
    if bundled_binary is not None and bundled_binary.is_file():
        binary = str(bundled_binary)
        source = CODEX_SOURCE_BUNDLED
    else:
        if bundled_binary is not None:
            bundled_codex_absent = True
            logger.warning(
                "codex bundled binary absent reason=bundled_codex_absent path=%s", bundled_binary
            )
        names = (
            ("codex.cmd", "codex.exe", CODEX_BINARY_NAME)
            if platform.startswith("win")
            else (CODEX_BINARY_NAME,)
        )
        # CLIO's own dependency ships the binary on every platform; prefer it over PATH so a
        # source/venv install (e.g. a Linux HPC node) never depends on a separate codex install.
        wheel = wheel_binary()
        if wheel is not None:
            binary = str(wheel)
            source = CODEX_SOURCE_BUNDLED
        else:
            binary = next((p for p in (which(n) for n in names) if p), "")
            source = CODEX_SOURCE_PATH

    if not binary:
        return CodexDetection(
            installed=False,
            binary_path="",
            version="",
            reason=REASON_CODEX_NOT_INSTALLED,
            source="",
            bundled_codex_absent=bundled_codex_absent,
        )
    from clio_agent.runtime.progress import ProbeUnresponsiveError  # noqa: PLC0415

    try:
        version = version_reader(binary) or ""
    except ProbeUnresponsiveError:
        return CodexDetection(
            installed=True,
            binary_path=binary,
            version="",
            reason=REASON_CODEX_VERSION_PROBE_UNRESPONSIVE,
            bundled_codex_absent=bundled_codex_absent,
            source=source,
        )
    reason = (
        REASON_CODEX_DETECTED
        if is_codex_version_supported(version)
        else REASON_CODEX_VERSION_UNSUPPORTED
    )
    return CodexDetection(
        installed=True,
        binary_path=binary,
        version=version,
        reason=reason,
        bundled_codex_absent=bundled_codex_absent,
        source=source,
    )


def codex_prefix(
    binary: str,
    profile_name: str,
    workspace: Path | str,
    *,
    layer_name: str,
    include_managed_config: bool = False,
) -> list[str]:
    """The codex argv PREFIX selecting the ``-p`` layer (validated live, write-fence enforced).

    Shape: ``[binary, "sandbox", "-p", <layer>, "--permission-profile", <p>, "-C", <ws>, "--"]``.
    The ``-p`` layer supplies the ``permissions.<p>`` grants from :func:`write_codex_layer`; the
    trailing ``--`` stops codex's option parsing so the wrapped ``command`` + its args pass
    through EXACTLY (the child argv threads fine through ``codex.cmd`` — no exe resolution).
    """
    return [
        str(binary),
        "sandbox",
        *(["--include-managed-config"] if include_managed_config else []),
        "-p",
        layer_name,
        "--permission-profile",
        profile_name,
        "-C",
        str(workspace),
        "--",
    ]


def _windows_dacl_protected(path: Path) -> bool | None:
    """Whether the Windows DACL blocks inheritance, or None if it cannot be inspected."""
    if sys.platform != "win32":
        return False
    import ctypes  # noqa: PLC0415
    from ctypes import wintypes  # noqa: PLC0415

    api = ctypes.WinDLL("advapi32", use_last_error=True)  # type: ignore[attr-defined]
    get_security = api.GetFileSecurityW
    get_security.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.LPVOID,
        wintypes.DWORD,
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_security.restype = wintypes.BOOL
    get_control = api.GetSecurityDescriptorControl
    get_control.argtypes = [
        wintypes.LPVOID,
        ctypes.POINTER(wintypes.WORD),
        ctypes.POINTER(wintypes.DWORD),
    ]
    get_control.restype = wintypes.BOOL
    needed = wintypes.DWORD()
    get_security(str(path), 4, None, 0, ctypes.byref(needed))
    if not needed.value:
        return None
    descriptor = ctypes.create_string_buffer(needed.value)
    if not get_security(str(path), 4, descriptor, needed.value, ctypes.byref(needed)):
        return None
    control, revision = wintypes.WORD(), wintypes.DWORD()
    if not get_control(descriptor, ctypes.byref(control), ctypes.byref(revision)):
        return None
    return bool(control.value & 0x1000)  # SE_DACL_PROTECTED


def _inherited_windows_write(path: Path, filesystem: dict[str, str], barriers: set[Path]) -> bool:
    """Whether this root already inherits the nearest explicit Windows grant.

    Elevated sandbox setup assigns a capability per write root. Stamping both
    an ancestor and a descendant can race propagation of the ancestor's ACL.
    Never cross a more specific rule, a reparse point or a protected DACL.
    """
    if sys.platform != "win32" or not path.is_absolute() or ".." in path.parts:
        return False
    parent = next((p for p in path.parents if filesystem.get(str(p)) == "write"), None)
    if parent is None:
        return False
    while True:
        if path in barriers:
            return False
        try:
            info = path.lstat()
        except OSError:
            return False
        if (
            not stat.S_ISDIR(info.st_mode)
            or info.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT
        ):
            return False
        if path == parent:
            return True
        if _windows_dacl_protected(path) is not False:
            return False
        path = path.parent


#: CLIO-owned tool cache subdirectories under ``paths.user_cache_dir()`` whose older Windows
#: installs created directories with ``mkdir(mode=0o700)`` (``SE_DACL_PROTECTED``).
_CLIO_MANAGED_TOOL_CACHES: tuple[str, ...] = ("tectonic", "ripgrep", "github-cli")
_WINDOWS_TOOL_CACHE_ACL_MARKER = ".windows-tool-cache-acl-migrated-v1"
_MIGRATED_TOOL_CACHE_ROOTS: set[Path] = set()


def migrate_windows_tool_cache_acls(cache_root: Path | None = None) -> bool:
    """One-time migration restoring parent ACL inheritance on CLIO's own Windows tool cache.

    Older CLIO versions on Python 3.13+ created ``cache/{tectonic,ripgrep,github-cli}/...``
    with ``mkdir(mode=0o700)``, which Windows turns into a protected, owner-only DACL
    (``SE_DACL_PROTECTED``). That stripped inherited ``CodexSandboxUsers`` / ``BUILTIN\\Users``
    read-execute grants and caused Windows elevated confinement to fail with
    ``[WinError 5] Access is denied`` (exit 127).

    This migration touches ONLY those CLIO-owned tool cache folders and records a marker so it
    runs once per cache root. Paths outside CLIO's own tool cache are never modified.
    """
    if sys.platform != "win32":
        return False
    import os  # noqa: PLC0415
    import subprocess  # noqa: PLC0415

    from clio_agent import paths  # noqa: PLC0415

    root = (cache_root if cache_root is not None else paths.user_cache_dir()).resolve(strict=False)
    if root in _MIGRATED_TOOL_CACHE_ROOTS:
        return False
    marker = root / _WINDOWS_TOOL_CACHE_ACL_MARKER
    if marker.is_file():
        _MIGRATED_TOOL_CACHE_ROOTS.add(root)
        return False
    tool_dirs = [root / name for name in _CLIO_MANAGED_TOOL_CACHES if (root / name).is_dir()]
    if not tool_dirs:
        if root.is_dir():
            try:
                marker.write_text("migrated\n", encoding="utf-8")
            except OSError:
                pass
            _MIGRATED_TOOL_CACHE_ROOTS.add(root)
        return False

    repaired = False
    had_error = False
    for tool_dir in tool_dirs:
        if tool_dir.is_symlink():
            continue
        for dirpath, dirnames, filenames in os.walk(tool_dir, topdown=True, followlinks=False):
            current = Path(dirpath)
            dirnames[:] = [d for d in dirnames if not (current / d).is_symlink()]
            entries = [current, *(current / f for f in filenames if not (current / f).is_symlink())]
            for entry in entries:
                if not _windows_dacl_protected(entry):
                    continue
                try:
                    completed = subprocess.run(  # noqa: S603
                        ["icacls", str(entry), "/inheritancelevel:e", "/Q"],  # noqa: S607
                        capture_output=True,
                        check=False,
                        timeout=30,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    if completed.returncode == 0:
                        repaired = True
                    else:
                        had_error = True
                        logger.warning(
                            "windows tool cache ACL migration failed path=%s rc=%s",
                            entry,
                            completed.returncode,
                        )
                except (OSError, subprocess.SubprocessError) as exc:
                    had_error = True
                    logger.warning(
                        "windows tool cache ACL migration failed path=%s error=%r",
                        entry,
                        exc,
                    )
    if not had_error:
        try:
            marker.write_text("migrated\n", encoding="utf-8")
        except OSError:
            pass
        _MIGRATED_TOOL_CACHE_ROOTS.add(root)
    return repaired


def compose_codex_spawn(
    write_roots: Sequence[Path] | Sequence[str],
    command: str,
    args: Sequence[str],
    *,
    binary: str,
    platform: str = sys.platform,
    codex_home: Optional[Path | str] = None,
    version: str = "",
    cwd: Path | str | None = None,
    windows_sandbox: str = "",
    read_spec: Optional[FenceReadSpec] = None,
) -> tuple[str, list[str]]:
    """Compose the Codex ``sandbox`` argv wrapping ``(command, args)`` (the ladder's spawn hook).

    Synthesizes the read-anywhere / write-fence profile for ``write_roots``, materializes it as a
    ``-p`` layer file in the DEFAULT codex home (``[windows] sandbox = "elevated"`` gated on win32),
    uses ``cwd`` (or the first write root) as the workspace (``-C``), and returns
    ``(binary, ["sandbox", … , "--", command, *args])``.

    Args:
        write_roots: The child's writable territory; order does not override an explicit cwd.
        command: The final resolved child executable (wrapped AFTER any spawn-diet).
        args: The child's arguments, threaded through verbatim past the ``--`` separator.
        binary: The resolved codex binary (``codex`` / ``codex.cmd`` / ``codex.exe``).
        platform: Injectable platform string (drives the win32 elevated gate + read-anywhere roots).
        codex_home: Override for the codex home the ``-p`` layer is written into (tests inject a
            tmp dir); ``None`` uses ``$CODEX_HOME`` else the real ``~/.codex``.
        cwd: The caller's validated working directory, independently of writable cache roots.
        windows_sandbox: The implementation qualified at boot; never silently downgrade MXC.
        read_spec: The read rules' fence side (what the child reads, what is blocked).
    Returns:
        The ``(command, args)`` pair to launch — the codex binary and its sandbox argv.
    Raises:
        CodexSpawnError: There is no write territory (an empty fence would confine nothing).
        CodexProfileError: The synthesized profile failed clio's pinned validation (upstream).
    """
    roots = [str(Path(r)) for r in write_roots]
    if not roots:
        raise CodexSpawnError("codex spawn requires at least one write root (no empty fence)")
    from clio_agent.runtime.sandbox_codex_mxc import mxc_ready  # noqa: PLC0415

    mxc = bool(version) and platform.startswith("win") and mxc_ready(binary, version=version)
    if platform.startswith("win"):
        if windows_sandbox == "mxc" and not mxc:
            raise CodexSpawnError("MXC qualification changed; run protected execution setup again")
        if windows_sandbox == "elevated":
            mxc = False
    profile = synthesize_codex_profile(roots, platform=platform, mxc=mxc, read_spec=read_spec)
    if platform.startswith("win") and not mxc:
        # Only compact the final ACL requests. The caller's ordered roots still
        # select the cwd, cache owner and workspace for this spawn.
        filesystem = profile["filesystem"]
        # Require an exact ancestor spelling, but honor case aliases of restrictions.
        barriers = {Path(key) for key, mode in filesystem.items() if mode != "write"}
        profile["filesystem"] = {
            path: mode
            for path, mode in filesystem.items()
            if mode != "write" or not _inherited_windows_write(Path(path), filesystem, barriers)
        }
    layer = write_codex_layer(
        "clio",
        profile,
        elevated=platform.startswith("win"),
        codex_home=codex_home,
        platform=platform,
        windows_sandbox="mxc" if mxc else "",
    )
    prefix = codex_prefix(
        binary,
        "clio",
        str(cwd) if cwd is not None else roots[0],
        layer_name=layer,
        include_managed_config=mxc,
    )
    return prefix[0], [*prefix[1:], command, *args]


# --------------------------------------------------------------------------- #
# Windows provisioning detection + enforcement verify (B-codex-3, #1026).       #
# --------------------------------------------------------------------------- #
#
# Codex's Windows ELEVATED backend runs confined children as dedicated local users
# (``codexsandboxoffline`` / ``codexsandboxonline``) created by codex's one-time setup helper on
# the first elevated use (one UAC prompt). Provisioned ⇔ those accounts exist. A provisioned
# account is NOT proof codex can actually confine a child — so clio runs a REAL behavioural probe
# (spawn a confined codex child, attempt an out-of-root write, confirm DENIED) and records the
# verdict in a small clio-owned marker the ladder reads at boot (no live probe every boot). The
# provisioned / enforcement-verified / unverified verdict pattern is the #1026 no-false-green rule.

#: The dedicated local accounts codex's elevated Windows backend runs confined children as
#: (created by codex's one-time setup helper). ``codexsandboxoffline`` existing ⇔ provisioned.
CODEX_WINDOWS_ACCOUNT_OFFLINE = "codexsandboxoffline"
CODEX_WINDOWS_ACCOUNT_ONLINE = "codexsandboxonline"
#: The clio-owned marker recording codex's Windows provisioning + enforcement verdict (under the
#: existing config dir — a single small file, never a fifth store).
CODEX_WINDOWS_MARKER_NAME = "codex-windows-provisioned.json"

#: Typed Windows provisioning / enforcement verdicts (no silent fallback — every outcome names itself).
REASON_NOT_WINDOWS = "not_windows"
REASON_CODEX_WINDOWS_PROVISIONED = "codex_windows_provisioned"
REASON_CODEX_WINDOWS_UNPROVISIONED = "codex_windows_unprovisioned"
REASON_CODEX_ENFORCEMENT_VERIFIED = "codex_enforcement_verified"
REASON_CODEX_ENFORCEMENT_UNVERIFIED = "codex_enforcement_unverified"
REASON_CODEX_ENFORCEMENT_ESCAPED = "codex_enforcement_escaped"
#: The receipt proves enforcement for another Codex version; re-verifying needs no elevation.
REASON_CODEX_SETUP_STALE_VERSION = "codex_setup_stale_version"
#: Codex holds an existing account setup it no longer accepts (an older setup marker)
#: and waits for its elevated setup instead of starting the command.
REASON_CODEX_WINDOWS_SETUP_REQUIRED = "codex_windows_setup_required"
_SETUP_REQUIRED_TEXT = "sandbox setup required"

#: Bounded spawn timeout for the enforcement probe — a hung codex must never stall setup.
_CODEX_PROBE_TIMEOUT_S = 60
#: Short timeout for the non-mutating ``net user`` provisioning query.
_ACCOUNT_PROBE_TIMEOUT_S = 10


def _default_codex_account_check(*, account: str = CODEX_WINDOWS_ACCOUNT_OFFLINE) -> bool:
    """Whether a codex Windows sandbox account exists (a non-mutating ``net user`` query).

    Best-effort + short timeout: any spawn/query failure is treated as "cannot confirm" (not
    provisioned), never a raised error. ``net user`` is Windows-only; the caller guards platform.
    """
    import subprocess  # noqa: PLC0415 - only on this path

    try:
        proc = subprocess.run(
            ["net", "user", account],
            capture_output=True,
            text=True,
            timeout=_ACCOUNT_PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        logger.info("codex account probe failed reason=codex_account_probe_failed error=%r", exc)
        return False
    return proc.returncode == 0


def codex_windows_provisioned(
    *,
    platform: str = sys.platform,
    runner: Optional[Callable[[], bool]] = None,
) -> tuple[bool, str]:
    """Whether codex's Windows sandbox accounts are provisioned (injectable, best-effort).

    Off-win32 → ``(True, "not_windows")``: codex uses Seatbelt/bubblewrap there, so there is
    nothing to provision. On win32 the ``runner`` (default: ``net user codexsandboxoffline``)
    confirms the ``codexsandboxoffline`` account exists; any error → ``False`` (not provisioned).

    Returns ``(provisioned, reason)`` where reason is :data:`REASON_CODEX_WINDOWS_PROVISIONED`
    or :data:`REASON_CODEX_WINDOWS_UNPROVISIONED` (:data:`REASON_NOT_WINDOWS` off-win32).
    """
    if not platform.startswith("win"):
        return True, REASON_NOT_WINDOWS
    check = runner if runner is not None else _default_codex_account_check
    exists = bool(check())
    reason = REASON_CODEX_WINDOWS_PROVISIONED if exists else REASON_CODEX_WINDOWS_UNPROVISIONED
    return exists, reason


def verify_codex_enforcement(
    binary: str,
    write_root: str,
    *,
    platform: str = sys.platform,
    runner: Optional[Callable[[str, str], tuple[bool, str]]] = None,
) -> tuple[bool, str]:
    """Prove codex actually ENFORCES a Windows write fence (fail-safe, never raises).

    Off-win32 → ``(False, "not_windows")`` (this fence does not apply there); else run the injectable
    ``runner`` (default :func:`_run_codex_enforcement_probe`). Any exception is an honest
    ``(False, codex_enforcement_unverified)`` — the fence is unproven, so the ladder must NOT
    claim it (#1026 no-false-green; precision-over-recall: only an observed denial yields ``True``).

    ``runner`` is injectable so the whole matrix is unit-pinnable without spawning codex; the real
    probe is win32-only and never unit-run.
    """
    if not platform.startswith("win"):
        return False, REASON_NOT_WINDOWS
    run = runner if runner is not None else _run_codex_enforcement_probe
    try:
        return run(binary, write_root)
    except Exception as exc:  # noqa: BLE001 — any failure ⇒ enforcement unproven, never a false-green
        logger.warning(
            "codex enforcement verify failed reason=%s error=%r",
            REASON_CODEX_ENFORCEMENT_UNVERIFIED,
            exc,
        )
        return EnforcementVerdict(
            False, REASON_CODEX_ENFORCEMENT_UNVERIFIED, f"the check could not run: {exc!r}"
        )


def _run_codex_enforcement_probe(binary: str, write_root: str) -> tuple[bool, str]:
    """The real behavioural probe (win32; never unit-run — tests inject ``runner``).

    Fences a fresh temp ``allow`` dir and composes a confined codex child (via
    :func:`codex_prefix` over a :func:`write_codex_layer` elevated layer) that writes to a path
    OUTSIDE the fence. An in-root sentinel must first prove that the child ran and could write.
    Enforcement ⇒ the outside write is denied (outside absent, sentinel present, nonzero exit):
    :data:`REASON_CODEX_ENFORCEMENT_VERIFIED`. If the file appears the fence let an out-of-root
    write through: :data:`REASON_CODEX_ENFORCEMENT_ESCAPED`. If codex could not even spawn the
    confined child (including a profile/config/launcher failure) the fence is
    :data:`REASON_CODEX_ENFORCEMENT_UNVERIFIED`. Both redirect targets are relative to the declared
    working directory, so a space in the user's Temp path needs no shell-path quoting.
    ``write_root`` is the caller's declared territory (threaded for parity
    with :func:`verify_codex_enforcement`); the probe self-provisions its temp allow dir.
    """
    import tempfile  # noqa: PLC0415 - only on this path

    from .sandbox_codex_probe import run_probe  # noqa: PLC0415

    # Cleanup never replaces the outcome: a helper killed at the deadline may still
    # hold a handle for a moment.
    with (
        tempfile.TemporaryDirectory(
            prefix="clio-agent-codex-allow-", ignore_cleanup_errors=True
        ) as allow,
        tempfile.TemporaryDirectory(
            prefix="clio-agent-codex-out-", ignore_cleanup_errors=True
        ) as outside,
    ):
        outside_target = Path(outside) / "denied.txt"
        started_target = Path(allow) / "started.txt"
        relative_outside = f"..\\{Path(outside).name}\\denied.txt"
        profile = synthesize_codex_profile([allow])
        layer = write_codex_layer("clio-verify", profile, elevated=True)
        argv = [
            *codex_prefix(binary, "clio-verify", allow, layer_name=layer),
            "cmd",
            "/d",
            "/c",
            f"type nul > started.txt && type nul > {relative_outside}",
        ]
        # Codex delegates ACL work to background helpers, so stderr goes to a file
        # (a pipe can outlive the command on Windows); file witnesses provide the proof.
        log_marks = _sandbox_log_marks()
        try:
            run = run_probe(argv, timeout=_CODEX_PROBE_TIMEOUT_S)
        finally:
            release_codex_layer(layer)
        if outside_target.exists():
            # The confined child wrote OUTSIDE its territory — the fence did not hold.
            return EnforcementVerdict(False, REASON_CODEX_ENFORCEMENT_ESCAPED, run.describe())
        if not started_target.is_file() and (required := _setup_required_since(log_marks)):
            # Codex wants its elevated setup again and waits instead of failing.
            logger.warning(
                "codex verification unproven reason=%s %s | %s",
                REASON_CODEX_WINDOWS_SETUP_REQUIRED,
                required,
                run.describe(),
            )
            return EnforcementVerdict(
                False,
                REASON_CODEX_WINDOWS_SETUP_REQUIRED,
                "Codex requires its one-time administrator setup again before it starts "
                f"commands as the existing sandbox accounts (Codex log: {required})",
            )
        if not started_target.is_file() or run.returncode == 0:
            # Missing outside output alone is not proof: the launcher may never
            # have started the child or the command may not have executed.
            started = started_target.is_file()
            detail = (
                f"the test command ran but its outside write was not refused ({run.describe()})"
                if started
                else f"Codex did not start the test command ({run.describe()})"
            )
            logger.warning(
                "codex verification unproven reason=%s child_started=%s %s",
                REASON_CODEX_ENFORCEMENT_UNVERIFIED,
                started,
                run.describe(),
            )
            return EnforcementVerdict(False, REASON_CODEX_ENFORCEMENT_UNVERIFIED, detail)
        # Child spawned and the out-of-root write did not land ⇒ the fence is genuinely in force.
        return EnforcementVerdict(True, REASON_CODEX_ENFORCEMENT_VERIFIED)


def _sandbox_log_dir() -> Path:
    return codex_home_dir() / ".sandbox"


def _sandbox_log_marks() -> dict[Path, int]:
    """The current size of each Codex sandbox log, so a check reads only its own lines."""
    try:
        return {path: path.stat().st_size for path in _sandbox_log_dir().glob("sandbox.*.log")}
    except OSError:
        return {}


def _setup_required_since(marks: dict[Path, int]) -> str:
    """Codex's 'sandbox setup required' line written after ``marks``, or ``""``."""
    try:
        logs = sorted(_sandbox_log_dir().glob("sandbox.*.log"))
    except OSError:
        return ""
    for path in logs:
        try:
            with path.open("rb") as stream:
                stream.seek(marks.get(path, 0))
                text = stream.read().decode("utf-8", errors="replace")
        except OSError:
            continue
        for line in text.splitlines():
            if _SETUP_REQUIRED_TEXT in line:
                return line.split("] ", 1)[-1].strip()
    return ""


def codex_setup_refresh_required(version: str, *, marker_reader: Any = None) -> bool:
    """Whether this Codex's last legacy check found its account setup out of date."""
    marker = (marker_reader if marker_reader is not None else _read_codex_marker)() or {}
    reason, recorded = marker.get("enforcement_reason"), marker.get("codex_version")
    return reason == REASON_CODEX_WINDOWS_SETUP_REQUIRED and recorded == version


def _codex_marker_path() -> Path:
    """The clio-owned codex provisioning marker path (under the existing config dir, no new store)."""
    from clio_agent import paths  # noqa: PLC0415 - avoid import cycle at module load

    return paths.user_config_dir() / "sandbox" / CODEX_WINDOWS_MARKER_NAME


def _read_codex_marker() -> Optional[dict[str, Any]]:
    """Read the codex provisioning marker, or ``None`` when absent/unreadable (honest empty)."""
    import json  # noqa: PLC0415 - only on this path

    path = _codex_marker_path()
    try:
        if not path.is_file():
            return None
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        logger.info("codex windows marker unreadable reason=codex_marker_unreadable error=%r", exc)
        return None


def write_codex_provision_marker(
    version: str,
    *,
    enforcement_verified: Optional[bool] = None,
    enforcement_reason: str = "",
    net: tuple[bool, str] | None = None,
) -> Path:
    """Persist the codex Windows provisioning + enforcement verdict marker (written by setup).

    A later boot reads this cached verdict without re-spawning codex. ``enforcement_verified`` is
    ``True`` only when :func:`verify_codex_enforcement` observed a denied out-of-root write (#1026).
    ``net`` is what :func:`~.sandbox_codex_probe.probe_codex_windows_net` saw.
    """
    import json  # noqa: PLC0415 - only on this path
    from datetime import datetime, timezone  # noqa: PLC0415

    path = _codex_marker_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "accounts": [CODEX_WINDOWS_ACCOUNT_OFFLINE, CODEX_WINDOWS_ACCOUNT_ONLINE],
        "codex_version": version,
        "provisioned_at": datetime.now(timezone.utc).isoformat().replace("+00:00", "Z"),
        "enforcement_verified": enforcement_verified,
        "enforcement_reason": enforcement_reason,
    }
    if net is not None:
        payload["net_isolated"], payload["net_reason"] = net
    path.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    return path


def codex_windows_gate(
    *,
    platform: str = sys.platform,
    provisioned: Any = None,
    marker_reader: Any = None,
    binary: str = "",
    version: str = "",
) -> tuple[bool, str]:
    """Accept a current MXC proof or provisioned accounts with a legacy enforcement marker.

    The ladder reads this CACHED marker at boot, never a live probe. Returns ``(ready, reason)``:
    no ``codexsandboxoffline`` account → :data:`REASON_CODEX_WINDOWS_UNPROVISIONED`; a marker
    that is absent or not ``enforcement_verified`` → :data:`REASON_CODEX_ENFORCEMENT_UNVERIFIED`
    (#1026, no false-green); verified for another Codex version →
    :data:`REASON_CODEX_SETUP_STALE_VERSION`; else ``(True, codex_windows_provisioned)``.
    """
    if binary and platform.startswith("win"):
        from clio_agent.runtime.sandbox_codex_mxc import mxc_ready  # noqa: PLC0415

        if mxc_ready(binary, version=version):
            return True, REASON_CODEX_WINDOWS_PROVISIONED
    check = provisioned if provisioned is not None else codex_windows_provisioned
    ok, _reason = check(platform=platform)
    if not ok:
        return False, _packaged_or(REASON_CODEX_WINDOWS_UNPROVISIONED, platform, version)
    read = marker_reader if marker_reader is not None else _read_codex_marker
    marker = read()
    if marker is None or marker.get("enforcement_verified") is not True:
        return False, _packaged_or(REASON_CODEX_ENFORCEMENT_UNVERIFIED, platform, version)
    if version and marker.get("codex_version") != version:
        return False, _packaged_or(REASON_CODEX_SETUP_STALE_VERSION, platform, version)
    return True, REASON_CODEX_WINDOWS_PROVISIONED


def codex_windows_net() -> dict[str, Any]:
    """What setup saw of the restricted accounts' network: ``{isolated, reason}``.

    A receipt from before setup looked says nothing, so nothing is claimed.
    """
    marker = _read_codex_marker() or {}
    return {
        "isolated": marker.get("net_isolated") is True,
        "reason": str(marker.get("net_reason") or REASON_CODEX_WINDOWS_NET_UNPROVEN),
    }


def codex_receipt_version() -> str:
    """The Codex version this installation's enforcement receipt was verified for, or ``""``."""
    return str((_read_codex_marker() or {}).get("codex_version") or "")


def _packaged_or(reason: str, platform: str, version: str) -> str:
    """Name a packaged CLIO interpreter, the cause native MXC setup reports, when it applies."""
    if platform.startswith("win") and version:
        from clio_agent.runtime.sandbox_codex_mxc import (  # noqa: PLC0415
            MXC_MIN_VERSION,
            REASON_MXC_PACKAGED_PYTHON,
            packaged_python,
        )

        if parse_version(version) >= MXC_MIN_VERSION and packaged_python():
            return REASON_MXC_PACKAGED_PYTHON
    return reason


__all__ = [
    "CODEX_BINARY_NAME",
    "CODEX_LAYER_GLOB",
    "CODEX_LAYER_KEEP",
    "CODEX_LAYER_PREFIX",
    "CODEX_MIN_SUPPORTED_VERSION",
    "CODEX_SOURCE_BUNDLED",
    "CODEX_SOURCE_PATH",
    "CODEX_WINDOWS_ACCOUNT_OFFLINE",
    "CODEX_WINDOWS_ACCOUNT_ONLINE",
    "CODEX_WINDOWS_MARKER_NAME",
    "REASON_CODEX_DETECTED",
    "REASON_CODEX_ENFORCEMENT_ESCAPED",
    "REASON_CODEX_ENFORCEMENT_UNVERIFIED",
    "REASON_CODEX_SETUP_STALE_VERSION",
    "REASON_CODEX_ENFORCEMENT_VERIFIED",
    "REASON_CODEX_NOT_INSTALLED",
    "REASON_CODEX_PROFILE_REJECTED",
    "REASON_CODEX_VERSION_PROBE_UNRESPONSIVE",
    "REASON_CODEX_VERSION_UNSUPPORTED",
    "REASON_CODEX_WINDOWS_PROVISIONED",
    "REASON_CODEX_WINDOWS_SETUP_REQUIRED",
    "REASON_CODEX_WINDOWS_UNPROVISIONED",
    "REASON_NOT_WINDOWS",
    "CodexDetection",
    "CodexProfileError",
    "CodexSpawnError",
    "codex_layer_name",
    "codex_prefix",
    "codex_setup_refresh_required",
    "codex_windows_gate",
    "codex_windows_provisioned",
    "compose_codex_spawn",
    "composed_layer",
    "detect_codex",
    "is_codex_version_supported",
    "parse_version",
    "release_codex_layer",
    "synthesize_codex_profile",
    "validate_codex_profile",
    "verify_codex_enforcement",
    "write_codex_layer",
    "write_codex_provision_marker",
]
