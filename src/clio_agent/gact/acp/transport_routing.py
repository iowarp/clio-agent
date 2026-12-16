"""ACP transport routing for local, Windows WSL2, and remote Linux SSH execution."""

from __future__ import annotations

import os
import re
import shlex
import socket
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlsplit, urlunsplit

from clio_agent.gact.acp.types import AcpError

TransportMode = Literal["local", "wsl2", "ssh"]

_VALID_MODES: frozenset[str] = frozenset({"local", "wsl2", "ssh"})
_WINDOWS_DRIVE_RE = re.compile(r"^([A-Za-z]):(?:[\\/](.*))?$")
_WSL_SHARE_RE = re.compile(r"^[\\/]{2}wsl(?:\$|\.localhost)[\\/]([^\\/]+)(?:[\\/](.*))?$", re.I)
_ENV_KEY_RE = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")


@dataclass(frozen=True)
class AcpTransportTarget:
    """Resolved execution transport target for an ACP engine subprocess."""

    mode: TransportMode = "local"
    wsl_distro: str = ""
    ssh_host: str = ""
    ssh_user: str = ""
    ssh_port: int = 22
    ssh_identity: str = ""
    remote_command: str = ""
    remote_cwd: str = ""


def windows_to_wsl_path(raw_path: str, distro: str = "") -> str:
    """Convert a Windows path to the path a WSL2 distro sees; leave POSIX paths unchanged."""
    text = raw_path.strip()
    if share := _WSL_SHARE_RE.match(text):
        if distro and share.group(1).lower() != distro.lower():
            raise AcpError(
                f"{raw_path!r} is in WSL distro {share.group(1)!r}, not {distro!r}",
                reason="wsl_path_other_distro",
                details={"path": raw_path, "distro": distro},
            )
        return "/" + (share.group(2) or "").replace("\\", "/").strip("/")
    if not text or text.startswith(("\\\\", "//")):
        raise AcpError(
            f"invalid or UNC path for WSL2 transport: {raw_path!r}",
            reason="invalid_wsl_path",
            details={"path": raw_path},
        )
    if text.startswith("/"):
        return text
    if not (match := _WINDOWS_DRIVE_RE.match(text)):
        raise AcpError(
            f"cannot convert path to WSL2 format: {raw_path!r}",
            reason="invalid_wsl_path",
            details={"path": raw_path},
        )
    rest = (match.group(2) or "").replace("\\", "/").lstrip("/")
    return f"/mnt/{match.group(1).lower()}/{rest}" if rest else f"/mnt/{match.group(1).lower()}"


def _validate_port(raw_port: Any) -> int:
    try:
        if isinstance(raw_port, bool) or not 1 <= (port := int(raw_port)) <= 65535:
            raise ValueError
    except (TypeError, ValueError) as exc:
        raise AcpError(f"invalid SSH port: {raw_port!r}", reason="invalid_ssh_port") from exc
    return port


def _validate_field(
    value: str,
    *,
    field_name: str,
    reason: str,
    allow_empty: bool = False,
    forbid_space: bool = False,
    forbid_at: bool = False,
) -> str:
    cleaned = value.strip()
    bad = (
        any(ord(c) < 32 or c == "\x7f" for c in value)
        or (not cleaned and not allow_empty)
        or cleaned.startswith("-")
        or (forbid_space and any(c.isspace() for c in cleaned))
        or (forbid_at and "@" in cleaned)
    )
    if bad:
        raise AcpError(
            f"invalid {field_name}: {value!r}", reason=reason, details={field_name: value}
        )
    return cleaned


def parse_transport_target(
    raw: Mapping[str, Any] | None,
    *,
    env: Mapping[str, str] | None = None,
    platform: str | None = None,
    engine_id: str = "fx",
    route: str = "",
) -> AcpTransportTarget:
    """Parse an ``AcpTransportTarget`` from an explicit mapping and/or environment variables."""
    data, environ, plat = (
        raw or {},
        os.environ if env is None else env,
        sys.platform if platform is None else platform,
    )

    def pick(key: str, env_key: str) -> str:
        return str(data.get(key) or environ.get(env_key) or "").strip()

    wsl_distro = pick("wsl_distro", "CLIO_ACP_WSL_DISTRO") or route.removeprefix(
        "wsl:"
    ) * route.startswith("wsl:")
    ssh_host, ssh_user = (
        pick("ssh_host", "CLIO_ACP_SSH_HOST"),
        pick("ssh_user", "CLIO_ACP_SSH_USER"),
    )
    raw_port = data.get("ssh_port")
    ssh_port = _validate_port(
        environ.get("CLIO_ACP_SSH_PORT", "").strip() or 22 if raw_port in (None, "") else raw_port
    )
    explicit = (
        str(data.get("mode") or data.get("transport") or environ.get("CLIO_ACP_TRANSPORT") or "")
        .strip()
        .lower()
    )
    win_fx = plat == "win32" and engine_id == "fx" and not environ.get("CLIO_FX_BIN", "").strip()
    if explicit:
        if explicit not in _VALID_MODES:
            raise AcpError(
                f"unsupported ACP transport mode: {explicit!r}",
                reason="invalid_transport_mode",
                mode=explicit,
            )
        mode: TransportMode = explicit  # type: ignore[assignment]
        if mode == "local" and win_fx:
            raise AcpError(
                "Windows fx requires WSL2 or SSH transport unless CLIO_FX_BIN is set",
                reason="windows_requires_wsl2_or_ssh",
                platform=plat,
                engine_id=engine_id,
            )
    else:
        mode = "ssh" if ssh_host else "wsl2" if (wsl_distro or win_fx) else "local"
    return AcpTransportTarget(
        mode,
        wsl_distro,
        ssh_host,
        ssh_user,
        ssh_port,
        pick("ssh_identity", "CLIO_ACP_SSH_IDENTITY"),
        pick("remote_command", "CLIO_ACP_REMOTE_COMMAND"),
        pick("remote_cwd", "CLIO_ACP_REMOTE_CWD"),
    )


def build_transport_command(
    command: str,
    args: Sequence[str],
    *,
    cwd: str | None,
    env: Mapping[str, str] | None = None,
    target: AcpTransportTarget,
    platform: str | None = None,
    allow_native_windows: bool = False,
    secret_env: Sequence[str] = (),
    forward_ports: Sequence[tuple[int, int]] = (),
    mirror_files: Sequence[Path] = (),
) -> tuple[str, list[str], str | None]:
    """Build ``(exec_cmd, exec_args, local_cwd)`` for local, WSL2, or SSH execution."""
    plat = sys.platform if platform is None else platform
    if target.mode == "local":
        if plat == "win32" and not allow_native_windows:
            raise AcpError(
                "Windows local ACP execution requires WSL2 or SSH transport",
                reason="windows_requires_wsl2_or_ssh",
                platform=plat,
                command=command,
            )
        return command, list(args), cwd
    secrets = _secret_keys(env, secret_env)
    public = {k: v for k, v in (env or {}).items() if k not in secrets}
    _check_env_keys(public)
    remote_cmd = _validate_field(
        target.remote_command or command,
        field_name="remote_command",
        reason="invalid_remote_command",
    )
    if target.mode == "wsl2":
        distro = _validate_field(
            target.wsl_distro,
            field_name="wsl_distro",
            reason="invalid_wsl_distro",
            allow_empty=True,
            forbid_space=True,
        )
        ecwd = engine_cwd(cwd, target)
        return (
            "wsl.exe",
            [*("-d", distro) * bool(distro), *("--cd", ecwd) * bool(ecwd), "--", remote_cmd, *args],
            None,
        )
    if target.mode == "ssh":
        host = _validate_field(
            target.ssh_host,
            field_name="ssh_host",
            reason="invalid_ssh_host",
            forbid_space=True,
            forbid_at=True,
        )
        user = _validate_field(
            target.ssh_user,
            field_name="ssh_user",
            reason="invalid_ssh_user",
            allow_empty=True,
            forbid_space=True,
            forbid_at=True,
        )
        port, identity = _validate_port(target.ssh_port), target.ssh_identity.strip()
        if identity.startswith("-"):
            raise AcpError(
                f"invalid ssh_identity: {identity!r}",
                reason="invalid_ssh_identity",
                ssh_identity=identity,
            )
        ssh_args = [
            "-T",
            "-o",
            "BatchMode=yes",
            "-p",
            str(port),
            *(["-i", identity] if identity else []),
            *(["-o", "ExitOnForwardFailure=yes"] if forward_ports else []),
            *(
                t
                for r, loc in forward_ports
                for t in ("-R", f"127.0.0.1:{int(r)}:127.0.0.1:{int(loc)}")
            ),
        ]
        env_tokens = ["env", *(f"{k}={v}" for k, v in public.items())] if public else []
        quoted_cmd = " ".join(shlex.quote(tok) for tok in [*env_tokens, remote_cmd, *args])
        rcwd = engine_cwd(cwd, target)
        steps = [
            *(f"IFS= read -r {k} && export {k}" for k in secrets),
            *(
                f"mkdir -p {shlex.quote(str(p.parent))} && printf '%s' {shlex.quote(p.read_text(encoding='utf-8'))} > {shlex.quote(str(p))}"
                for p in mirror_files
            ),
            *([f"cd {shlex.quote(rcwd)}"] if rcwd else []),
            f"exec {quoted_cmd}",
        ]
        return "ssh", [*ssh_args, f"{user}@{host}" if user else host, " && ".join(steps)], None
    raise AcpError(
        f"unsupported ACP transport mode: {target.mode!r}",
        reason="invalid_transport_mode",
        mode=target.mode,
    )


def _check_env_keys(env: Mapping[str, str]) -> None:
    for key in env:
        if not _ENV_KEY_RE.fullmatch(key):
            raise AcpError(
                f"invalid environment variable name: {key!r}",
                reason="invalid_env_key",
                details={"key": key},
            )


def _secret_keys(env: Mapping[str, str] | None, secret_env: Sequence[str]) -> list[str]:
    present = env or {}
    keys = [k for k in secret_env if k in present]
    _check_env_keys(dict.fromkeys(keys, ""))
    for key in keys:
        if "\n" in present[key] or "\r" in present[key]:
            raise AcpError(f"secret {key} spans lines", reason="invalid_env_value")
    return keys


def engine_cwd(cwd: str | None, target: AcpTransportTarget) -> str:
    if target.mode == "local":
        return cwd or ""
    raw = target.remote_cwd.strip()
    if not raw and cwd:
        raw = windows_to_wsl_path(cwd, target.wsl_distro) if target.mode == "wsl2" else cwd
    return _validate_field(
        raw, field_name="remote_cwd", reason="invalid_remote_cwd", allow_empty=True
    )


def engine_mcp_servers(
    servers: Sequence[Mapping[str, Any]], target: AcpTransportTarget
) -> list[dict[str, Any]]:
    if target.mode != "wsl2":
        return [dict(s) for s in servers]
    out: list[dict[str, Any]] = []
    for server in servers:
        env = [dict(e) for e in server.get("env") or () if isinstance(e, Mapping)]
        if names := [str(e["name"]) for e in env if e.get("name")]:
            env.append({"name": "WSLENV", "value": ":".join(names)})
        out.append(
            {
                **server,
                "command": windows_to_wsl_path(str(server.get("command") or ""), target.wsl_distro),
                "env": env,
            }
        )
    return out


def engine_proxy_endpoint(
    target: AcpTransportTarget, base_url: str
) -> tuple[str, tuple[tuple[int, int], ...]]:
    if target.mode != "ssh":
        return base_url, ()
    parts = urlsplit(base_url)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        tunnel = probe.getsockname()[1]
    return urlunsplit(parts._replace(netloc=f"127.0.0.1:{tunnel}")), (
        (tunnel, int(parts.port or 80)),
    )


def transport_env(
    env: Mapping[str, str] | None, target: AcpTransportTarget
) -> dict[str, str] | None:
    if target.mode == "ssh" or not env:
        return None
    if target.mode == "local":
        return dict(env)
    _check_env_keys(env)
    shared = [
        f"{k}/p" if _WINDOWS_DRIVE_RE.match(v) or _WSL_SHARE_RE.match(v) else k
        for k, v in env.items()
    ]
    inherited = os.environ.get("WSLENV", "")
    return {**env, "WSLENV": ":".join([*([inherited] if inherited else []), *shared])}


def transport_stdin_preamble(
    env: Mapping[str, str] | None, target: AcpTransportTarget, secret_env: Sequence[str]
) -> bytes:
    if target.mode != "ssh":
        return b""
    present = env or {}
    return "".join(f"{present[k]}\n" for k in _secret_keys(env, secret_env)).encode()
