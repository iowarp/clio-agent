"""Interim Windows WSL2 launcher, strict readiness probe, and two-way path mapping.

Checks are deliberately strict:
1. ``wsl.exe`` exists and runs -> otherwise ``Needs WSL``.
2. A WSL2 distro exists (respecting ``CLIO_CODER_WSL_DISTRO``) -> otherwise
   ``Needs a WSL2 distro``.
3. ``wslinfo --networking-mode`` returns exactly ``mirrored`` (never treats
   empty or missing output as mirrored) -> otherwise ``Needs mirrored networking``.
4. The pinned Linux ``fx`` binary exists inside that distro and matches its
   pinned SHA-256 -> otherwise ``Needs pinned fx in <distro>``.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PureWindowsPath

from clio_coder.fx_packaging import (
    FX_RELEASE_MANIFEST,
    FX_RELEASE_VERSION,
    UNAVAILABLE_FOR_PLATFORM,
    install_verified_fx_binary,
)
from clio_coder.types import CoderError

WSL_UNAVAILABLE = "wsl_unavailable"
WSL_DISTRO_MISSING = "wsl_distro_missing"
WSL_PROBE_FAILED = "wsl_probe_failed"
WSL_NOT_MIRRORED = "wsl_networking_not_mirrored"
FX_MISSING = "fx_missing_in_wsl"
FX_CHECKSUM = "packaged_checksum_mismatch"
WSL_STATE_UNAVAILABLE = "wsl_state_home_unavailable"

_MIRRORED_FIX = r"Add networkingMode=mirrored under [wsl2] in %UserProfile%\.wslconfig, then run wsl --shutdown."
_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")
_WSL_SHARE_RE = re.compile(r"^[\\/]{2}wsl(?:\$|\.localhost)[\\/]([^\\/]+)(?:[\\/](.*))?$", re.I)
_WSL_MNT_RE = re.compile(r"^/mnt/([a-z])(?:/(.*))?$")
_WSL_LIST_VERBOSE_RE = re.compile(r"^\*?\s*(?P<name>.+?)\s+(?P<state>\S+)\s+(?P<version>\d+)\s*$")
_PROBE_TIMEOUT_S = 20.0

_CACHE = '"${XDG_CACHE_HOME:-$HOME/.cache}/clio-coder/fx/%s/$k"' % FX_RELEASE_VERSION
_KEY = 'case "$(uname -m)" in x86_64|amd64) k=linux-x86_64 ;; aarch64|arm64) k=linux-arm64 ;; *) k= ;; esac'
_PROBE = f"""
printf 'distro=%s\\n' "$WSL_DISTRO_NAME"
printf 'net=%s\\n' "$(wslinfo --networking-mode 2>/dev/null)"
{_KEY}
printf 'key=%s\\n' "$k"
c={_CACHE}/fx
if [ -f "$c" ] && [ -x "$c" ]; then
  printf 'fx=%s\\n' "$c"
  printf 'sha=%s\\n' "$(sha256sum "$c" | cut -d' ' -f1)"
  printf 'version=%s\\n' "$("$c" --version 2>&1 | head -n 1)"
fi
"""

_STORE = f"""set -e
{_KEY}
d={_CACHE}
mkdir -p "$d"
cat > "$d/.fx.part"
printf '%s  %s\\n' "$1" "$d/.fx.part" | sha256sum -c --status
chmod 755 "$d/.fx.part"
mv -f "$d/.fx.part" "$d/fx"
printf '%s\\n' "$d/fx"
"""


@dataclass(frozen=True)
class WslFxProbe:
    distro: str = ""
    binary: str = ""
    version: str = ""
    platform_key: str = ""
    reason: str = ""
    message: str = ""
    detail: str = ""
    fix: str = ""

    @property
    def available(self) -> bool:
        return not self.reason and bool(self.binary)

    @property
    def route(self) -> str:
        return f"wsl:{self.distro}" if self.distro else "wsl"


def configured_wsl_distro(explicit: str = "") -> str:
    return (
        explicit.strip()
        or os.environ.get("CLIO_CODER_WSL_DISTRO", "").strip()
        or os.environ.get("CLIO_ACP_WSL_DISTRO", "").strip()
    )


def wsl_executable() -> str | None:
    if system_root := os.environ.get("SystemRoot") or os.environ.get("WINDIR"):
        executable = Path(system_root) / "System32" / "wsl.exe"
        if executable.is_file():
            return str(executable)
    return shutil.which("wsl.exe")


def provision_command(distro: str) -> str:
    suffix = f" {distro}" if distro else ""
    return f'"{sys.executable}" -m clio_coder.fx_packaging --wsl{suffix}'


def _run(argv: list[str], data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        input=data,
        capture_output=True,
        timeout=_PROBE_TIMEOUT_S,
        env={**os.environ, "WSL_UTF8": "1"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


def _wsl(
    wsl: str, distro: str, script: str, *args: str, data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    return _run(
        [wsl, *(["-d", distro] if distro else []), "-e", "sh", "-c", script, "sh", *args],
        data,
    )


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").replace("\x00", "").strip()


def _wsl_distro_versions(wsl: str) -> dict[str, int]:
    """Read authoritative distro VERSION (1 or 2) from ``wsl.exe -l -v``."""
    try:
        proc = _run([wsl, "-l", "-v"])
    except (OSError, subprocess.TimeoutExpired):
        return {}
    if proc.returncode != 0:
        return {}
    versions: dict[str, int] = {}
    for raw_line in _text(proc.stdout).splitlines():
        line = raw_line.strip()
        if not line:
            continue
        match = _WSL_LIST_VERBOSE_RE.match(line)
        if match is None:
            continue
        versions[match.group("name").strip().lower()] = int(match.group("version"))
    return versions


def _missing(
    reason: str,
    message: str,
    detail: str,
    fix: str,
    *,
    distro: str = "",
    key: str = "",
) -> WslFxProbe:
    return WslFxProbe(
        distro=distro,
        platform_key=key,
        reason=reason,
        message=message,
        detail=detail,
        fix=fix,
    )


def probe_wsl_fx(distro: str = "") -> WslFxProbe:
    """Strictly verify WSL2, mirrored networking, and the pinned Linux ``fx`` binary."""
    target = configured_wsl_distro(distro)
    wsl = wsl_executable()
    if wsl is None:
        return _missing(WSL_UNAVAILABLE, "Needs WSL", "wsl.exe was not found.", "wsl --install")
    try:
        proc = _wsl(wsl, target, _PROBE)
    except OSError as exc:
        return _missing(
            WSL_UNAVAILABLE,
            "Needs WSL",
            f"wsl.exe failed to start: {exc}",
            "wsl --install",
        )
    except subprocess.TimeoutExpired as exc:
        return _missing(
            WSL_PROBE_FAILED,
            "Needs WSL",
            f"WSL did not answer within {exc.timeout:g}s.",
            "wsl --shutdown",
            distro=target,
        )

    fields = dict(line.split("=", 1) for line in _text(proc.stdout).splitlines() if "=" in line)
    if proc.returncode != 0 or not fields.get("distro"):
        failure = _text(proc.stderr) or f"exit {proc.returncode}"
        try:
            listed = _run([wsl, "-l", "-q"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _missing(WSL_UNAVAILABLE, "Needs WSL", f"wsl.exe failed: {exc}", "wsl --install")
        if listed.returncode != 0:
            return _missing(
                WSL_UNAVAILABLE,
                "Needs WSL",
                f"WSL is not ready: {_text(listed.stderr or listed.stdout)}",
                "wsl --install",
            )
        names = [line.strip() for line in _text(listed.stdout).splitlines() if line.strip()]
        if not names:
            return _missing(
                WSL_DISTRO_MISSING,
                "Needs a WSL2 distro",
                "No WSL2 distro is installed.",
                f"wsl --install -d {target}" if target else "wsl --install",
            )
        if target and target.lower() not in (n.lower() for n in names):
            return _missing(
                WSL_DISTRO_MISSING,
                "Needs a WSL2 distro",
                f"WSL distro {target!r} is not installed (installed: {', '.join(names)}).",
                f"wsl --install -d {target}",
                distro=target,
            )
        return _missing(
            WSL_PROBE_FAILED,
            "Needs a WSL2 distro",
            f"WSL probe failed: {failure}",
            "wsl --shutdown",
            distro=target,
        )

    name = fields["distro"].strip()
    key = fields.get("key", "").strip()
    net_mode = fields.get("net", "").strip().lower()
    binary = fields.get("fx", "").strip()

    versions = _wsl_distro_versions(wsl)
    wsl_ver = versions.get(name.lower())
    if wsl_ver != 2:
        detail = (
            f"Distro {name!r} is running WSL{wsl_ver} (VERSION {wsl_ver} in wsl -l -v)."
            if wsl_ver is not None
            else f"Could not verify WSL2 VERSION for distro {name!r} from wsl -l -v."
        )
        return _missing(
            WSL_DISTRO_MISSING,
            "Needs a WSL2 distro",
            detail,
            f"wsl --set-version {name} 2",
            distro=name,
            key=key,
        )

    # Strict check: empty/missing output from wslinfo is NOT mirrored networking.
    if net_mode != "mirrored":
        return _missing(
            WSL_NOT_MIRRORED,
            "Needs mirrored networking",
            f"WSL2 distro {name!r} is using {net_mode or 'unconfirmed'} networking; "
            "mirrored networking is required to reach CLIO's loopback model proxy.",
            _MIRRORED_FIX,
            distro=name,
            key=key,
        )

    asset = FX_RELEASE_MANIFEST.get(key)
    if not binary:
        return _missing(
            FX_MISSING,
            f"Needs pinned fx in {name}",
            f"Pinned fx v{FX_RELEASE_VERSION} is not installed in WSL2 distro {name!r}.",
            provision_command(name),
            distro=name,
            key=key,
        )

    if asset is None or fields.get("sha", "").strip().lower() != asset.binary_sha256:
        return _missing(
            FX_CHECKSUM,
            f"Needs pinned fx in {name}",
            f"Cached fx in {name!r} does not match pinned v{FX_RELEASE_VERSION} SHA-256.",
            provision_command(name),
            distro=name,
            key=key,
        )

    return WslFxProbe(
        distro=name,
        binary=binary,
        version=fields.get("version", "").strip(),
        platform_key=key,
    )


def provision_wsl_fx(distro: str = "") -> str:
    """Download the verified pinned Linux ``fx`` binary and install it inside WSL2."""
    probe = probe_wsl_fx(distro)
    if probe.reason not in ("", FX_MISSING, FX_CHECKSUM):
        raise CoderError(probe.detail or probe.message, reason=probe.reason, fix=probe.fix)
    if probe.platform_key not in FX_RELEASE_MANIFEST:
        raise CoderError(
            f"fx {FX_RELEASE_VERSION} has no Linux build for {probe.distro}'s CPU ({probe.platform_key})",
            reason=UNAVAILABLE_FOR_PLATFORM,
            distro=probe.distro,
        )
    asset = FX_RELEASE_MANIFEST[probe.platform_key]
    scratch_base = Path(os.environ.get("CLIO_CODER_SCRATCH_DIR") or tempfile.gettempdir())
    scratch_base.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=scratch_base, prefix="clio-fx-wsl.") as scratch:
        data = install_verified_fx_binary(
            Path(scratch), platform_key=probe.platform_key
        ).read_bytes()
    wsl = wsl_executable()
    assert wsl is not None
    proc = _wsl(wsl, probe.distro, _STORE, asset.binary_sha256, data=data)
    if proc.returncode != 0:
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise CoderError(
            f"Storing fx in WSL distro {probe.distro} failed: {err}",
            reason="fx_wsl_store_failed",
            distro=probe.distro,
        )
    return _text(proc.stdout).splitlines()[-1]


def windows_to_wsl_path(raw_path: str, distro: str = "") -> str:
    """Map a Windows path (``D:\\a\\b`` or ``\\\\wsl.localhost\\<distro>\\...``) to WSL POSIX."""
    text = raw_path.strip()
    if not text:
        return ""
    if share := _WSL_SHARE_RE.match(text):
        if distro and share.group(1).lower() != distro.lower():
            raise CoderError(
                f"{raw_path!r} belongs to WSL distro {share.group(1)!r}, not {distro!r}",
                reason="wsl_path_other_distro",
                path=raw_path,
                distro=distro,
            )
        return "/" + (share.group(2) or "").replace("\\", "/").strip("/")
    if text.startswith("/"):
        return text
    if text.startswith(("\\\\", "//")):
        raise CoderError(
            f"Unsupported UNC path for WSL2 transport: {raw_path!r}",
            reason="invalid_wsl_path",
            path=raw_path,
        )
    match = _WINDOWS_DRIVE_RE.match(text)
    if not match:
        raise CoderError(
            f"Cannot map path to WSL2: {raw_path!r}",
            reason="invalid_wsl_path",
            path=raw_path,
        )
    rest = (match.group(2) or "").replace("\\", "/").lstrip("/")
    drive = match.group(1).lower()
    return f"/mnt/{drive}/{rest}" if rest else f"/mnt/{drive}"


def wsl_to_windows_path(raw_path: str, distro: str = "") -> str:
    """Map a WSL POSIX path back to its Windows path for CLIO UI / diffs / permissions."""
    text = raw_path.strip()
    if not text:
        return ""
    if _WINDOWS_DRIVE_RE.match(text) or _WSL_SHARE_RE.match(text):
        return text
    if mnt := _WSL_MNT_RE.match(text):
        drive = mnt.group(1).upper()
        rest = (mnt.group(2) or "").replace("/", "\\").lstrip("\\")
        return f"{drive}:\\{rest}" if rest else f"{drive}:\\"
    if text.startswith("/") and distro:
        rel = text.lstrip("/").replace("/", "\\")
        return f"\\\\wsl.localhost\\{distro}\\{rel}" if rel else f"\\\\wsl.localhost\\{distro}"
    return text


@cache
def _distro_state_dir(distro: str) -> str:
    wsl = wsl_executable()
    if wsl is None:
        raise CoderError("wsl.exe is not available", reason=WSL_UNAVAILABLE)
    try:
        proc = _wsl(wsl, distro, 'printf "%s/clio-coder" "${XDG_STATE_HOME:-$HOME/.local/state}"')
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise CoderError(f"wsl.exe failed: {exc}", reason=WSL_STATE_UNAVAILABLE) from exc
    state = _text(proc.stdout)
    if proc.returncode != 0 or not state.startswith("/"):
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise CoderError(
            f"Cannot read state directory of WSL distro {distro}: {err}",
            reason=WSL_STATE_UNAVAILABLE,
            distro=distro,
        )
    return state


def wsl_session_home_paths(distro: str, session_id: str) -> tuple[Path, str]:
    """Return ``(windows_unc_path, wsl_posix_path)`` for a session's ``FX_HOME`` in WSL."""
    safe = hashlib.sha256(session_id.encode("utf-8")).hexdigest()[:20]
    state = _distro_state_dir(distro).rstrip("/")
    posix = f"{state}/sessions/{safe}"
    unc = Path(PureWindowsPath(f"//wsl.localhost/{distro}/").joinpath(*posix.strip("/").split("/")))
    return unc, posix
