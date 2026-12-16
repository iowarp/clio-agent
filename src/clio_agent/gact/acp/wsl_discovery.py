"""Finding the fx a Windows CLIO runs inside WSL2, and provisioning it there."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from functools import cache
from pathlib import Path, PureWindowsPath

from clio_agent.gact.acp.fx_packaging import (
    FX_RELEASE_MANIFEST,
    FX_RELEASE_VERSION,
    UNAVAILABLE_FOR_PLATFORM,
    install_verified_fx_binary,
)
from clio_agent.gact.acp.transport_routing import AcpTransportTarget, parse_transport_target
from clio_agent.gact.acp.types import AcpEngineSpec, AcpEngineStatus, AcpError
from clio_agent.gact.code_mode import start_timeout_s

WSL_UNAVAILABLE = "wsl_unavailable"
WSL_DISTRO_MISSING = "wsl_distro_missing"
WSL_PROBE_FAILED = "wsl_probe_failed"
WSL_NOT_MIRRORED = "wsl_networking_not_mirrored"
FX_MISSING = "fx_missing_in_wsl"
FX_CHECKSUM = "packaged_checksum_mismatch"
WSL_STATE_UNAVAILABLE = "wsl_state_home_unavailable"
_MIRRORED_FIX = (
    r"add networkingMode=mirrored under [wsl2] in %UserProfile%\.wslconfig, then run wsl --shutdown"
)
_CACHE = '"${XDG_CACHE_HOME:-$HOME/.cache}/clio-agent/fx/%s/$k"' % FX_RELEASE_VERSION
_KEY = 'case "$(uname -m)" in x86_64|amd64) k=linux-x86_64 ;; aarch64|arm64) k=linux-arm64 ;; *) k= ;; esac'
_PROBE = f"""
printf 'distro=%s\\n' "$WSL_DISTRO_NAME"
printf 'net=%s\\n' "$(wslinfo --networking-mode 2>/dev/null)"
{_KEY}
printf 'key=%s\\n' "$k"
c={_CACHE}/fx
p="$("${{SHELL:-/bin/sh}}" -lc 'command -v fx' </dev/null 2>/dev/null | tail -n 1)"
for f in "$c" "$p" "$HOME/.local/bin/fx"; do
  if [ -n "$f" ] && [ -f "$f" ] && [ -x "$f" ]; then
    printf 'fx=%s\\n' "$f"
    [ "$f" = "$c" ] && printf 'sha=%s\\n' "$(sha256sum "$f" | cut -d' ' -f1)"
    printf 'version=%s\\n' "$("$f" --version 2>&1 | head -n 1)"
    break
  fi
done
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
    detail: str = ""
    fix: str = ""

    @property
    def route(self) -> str:
        return f"wsl:{self.distro}" if self.distro else "wsl"


def wsl_executable() -> str | None:
    if system_root := os.environ.get("SystemRoot") or os.environ.get("WINDIR"):
        executable = Path(system_root) / "System32" / "wsl.exe"
        if executable.is_file():
            return str(executable)
    return shutil.which("wsl.exe")


def provision_command(distro: str) -> str:
    return f'"{sys.executable}" -m clio_agent.gact.acp --wsl{f" {distro}" if distro else ""}'


def _run(argv: list[str], data: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    return subprocess.run(
        argv,
        input=data,
        capture_output=True,
        timeout=start_timeout_s(),
        env={**os.environ, "WSL_UTF8": "1"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        check=False,
    )


def _wsl(
    wsl: str, distro: str, script: str, *args: str, data: bytes | None = None
) -> subprocess.CompletedProcess[bytes]:
    return _run(
        [wsl, *(["-d", distro] if distro else []), "-e", "sh", "-c", script, "sh", *args], data
    )


def _text(raw: bytes) -> str:
    return raw.decode("utf-8", "replace").replace("\x00", "").strip()


def _missing(reason: str, detail: str, fix: str, distro: str = "", key: str = "") -> WslFxProbe:
    return WslFxProbe(
        distro=distro, platform_key=key, reason=reason, detail=f"{detail}; fix: {fix}", fix=fix
    )


def probe_wsl_fx(distro: str = "") -> WslFxProbe:
    if (wsl := wsl_executable()) is None:
        return _missing(WSL_UNAVAILABLE, "wsl.exe was not found", "wsl --install")
    try:
        proc = _wsl(wsl, distro, _PROBE)
    except OSError as exc:
        return _missing(WSL_UNAVAILABLE, f"wsl.exe failed to start: {exc}", "wsl --install")
    except subprocess.TimeoutExpired as exc:
        return _missing(
            WSL_PROBE_FAILED,
            f"WSL did not answer within {exc.timeout:g}s",
            "wsl --shutdown",
            distro,
        )
    fields = dict(line.split("=", 1) for line in _text(proc.stdout).splitlines() if "=" in line)
    if proc.returncode != 0 or not fields.get("distro"):
        failure = _text(proc.stderr) or f"exit {proc.returncode}"
        try:
            listed = _run([wsl, "-l", "-q"])
        except (OSError, subprocess.TimeoutExpired) as exc:
            return _missing(WSL_UNAVAILABLE, f"wsl.exe failed: {exc}", "wsl --install")
        if listed.returncode != 0:
            return _missing(
                WSL_UNAVAILABLE,
                f"WSL is not ready: {_text(listed.stderr or listed.stdout)}",
                "wsl --install",
            )
        names = [line.strip() for line in _text(listed.stdout).splitlines() if line.strip()]
        if not names:
            return _missing(
                WSL_DISTRO_MISSING,
                "no WSL distro is installed",
                f"wsl --install -d {distro}" if distro else "wsl --install",
            )
        if distro and distro.lower() not in (n.lower() for n in names):
            return _missing(
                WSL_DISTRO_MISSING,
                f"WSL distro {distro!r} is not installed (installed: {', '.join(names)})",
                f"wsl --install -d {distro}",
                distro,
            )
        return _missing(
            WSL_PROBE_FAILED, f"WSL could not run the fx probe: {failure}", "wsl --shutdown"
        )
    name, key, binary = fields["distro"], fields.get("key", ""), fields.get("fx", "")
    if fields.get("net", "") not in ("mirrored", ""):
        return _missing(
            WSL_NOT_MIRRORED,
            f"fx in {name} cannot reach CLIO's model proxy over {fields['net']} networking",
            _MIRRORED_FIX,
            name,
            key,
        )
    if not binary:
        return _missing(
            FX_MISSING,
            f"fx is not installed in WSL distro {name}",
            provision_command(name),
            name,
            key,
        )
    asset = FX_RELEASE_MANIFEST.get(key)
    if "sha" in fields and (asset is None or fields["sha"] != asset.binary_sha256):
        return _missing(
            FX_CHECKSUM,
            f"CLIO's fx copy in {name} does not match the pinned release: {binary}",
            provision_command(name),
            name,
            key,
        )
    return WslFxProbe(name, binary, fields.get("version", ""), key)


def provision_wsl_fx(distro: str = "") -> str:
    probe = probe_wsl_fx(distro)
    if probe.reason not in ("", FX_MISSING, FX_CHECKSUM):
        raise AcpError(probe.detail, reason=probe.reason, fix=probe.fix)
    if probe.platform_key not in FX_RELEASE_MANIFEST:
        msg = f"fx {FX_RELEASE_VERSION} publishes no build for {probe.distro}'s CPU"
        raise AcpError(msg, reason=UNAVAILABLE_FOR_PLATFORM, distro=probe.distro)
    asset = FX_RELEASE_MANIFEST[probe.platform_key]
    with tempfile.TemporaryDirectory(prefix="clio-fx-wsl.") as scratch:
        data = install_verified_fx_binary(
            Path(scratch), platform_key=probe.platform_key
        ).read_bytes()
    assert (wsl := wsl_executable()) is not None
    proc = _wsl(wsl, probe.distro, _STORE, asset.binary_sha256, data=data)
    if proc.returncode != 0:
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise AcpError(
            f"storing fx in WSL distro {probe.distro} failed: {err}",
            reason="fx_wsl_store_failed",
            distro=probe.distro,
        )
    return _text(proc.stdout).splitlines()[-1]


@cache
def _distro_state_dir(distro: str) -> str:
    if (wsl := wsl_executable()) is None:
        raise AcpError("wsl.exe is not available", reason=WSL_UNAVAILABLE)
    try:
        proc = _wsl(wsl, distro, 'printf "%s/clio-agent" "${XDG_STATE_HOME:-$HOME/.local/state}"')
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise AcpError(f"wsl.exe failed: {exc}", reason=WSL_STATE_UNAVAILABLE) from exc
    state = _text(proc.stdout)
    if proc.returncode != 0 or not state.startswith("/"):
        err = _text(proc.stderr) or f"exit {proc.returncode}"
        raise AcpError(
            f"cannot read the state directory of WSL distro {distro}: {err}",
            reason=WSL_STATE_UNAVAILABLE,
            distro=distro,
        )
    return state


def engine_state_home(instance_home: Path, target: AcpTransportTarget) -> Path:
    if target.mode != "wsl2" or not target.wsl_distro:
        return instance_home
    state, inst = (
        _distro_state_dir(target.wsl_distro),
        hashlib.sha256(str(instance_home).encode()).hexdigest()[:16],
    )
    base = PureWindowsPath(f"//wsl.localhost/{target.wsl_distro}/")
    return Path(base.joinpath(*state.strip("/").split("/"), "instances", inst))


def wsl_fx_status(spec: AcpEngineSpec) -> AcpEngineStatus | None:
    if spec.id != "fx" or spec.command != "fx":
        return None
    try:
        target = parse_transport_target(None, engine_id=spec.id)
    except AcpError as exc:
        return AcpEngineStatus(spec, False, unavailable_reason=str(exc), reason_code=exc.reason)
    if target.mode != "wsl2":
        return None
    p = probe_wsl_fx(target.wsl_distro)
    return AcpEngineStatus(
        spec,
        not p.reason,
        p.binary or None,
        p.detail,
        route=p.route,
        version=p.version,
        reason_code=p.reason,
        fix=p.fix,
    )
