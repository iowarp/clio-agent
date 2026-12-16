"""Windows → WSL2 fx route: path mapping, MCP entries, the engine home, and discovery.

The Windows CLIO server launches fx inside a WSL2 distro. Pinned here: Windows and
``\\\\wsl.localhost`` paths map into the distro, a CLIO-side MCP server runs through
interop with its entry variables shared by ``WSLENV``, fx's home lives on the distro
filesystem (drvfs refuses fx's session-store rename), and every probe outcome carries a
typed reason with its fix. Probes are fed canned ``wsl.exe`` output.
"""

from __future__ import annotations

import subprocess
from pathlib import Path, PureWindowsPath
from typing import Any

import pytest

from clio_agent.gact.acp import wsl_discovery
from clio_agent.gact.acp.fx_packaging import FX_RELEASE_MANIFEST
from clio_agent.gact.acp.transport_routing import (
    AcpTransportTarget,
    engine_cwd,
    engine_mcp_servers,
    transport_env,
    windows_to_wsl_path,
)
from clio_agent.gact.acp.types import AcpError

_WSL = AcpTransportTarget(mode="wsl2", wsl_distro="Ubuntu-24.04")


def _done(stdout: str = "", returncode: int = 0, stderr: str = "") -> Any:
    return subprocess.CompletedProcess([], returncode, stdout.encode(), stderr.encode())


def test_wsl_share_paths_map_into_their_own_distro() -> None:
    share = r"\\wsl.localhost\Ubuntu-24.04\home\dev\repo"
    assert windows_to_wsl_path(share, "Ubuntu-24.04") == "/home/dev/repo"
    assert windows_to_wsl_path(r"\\wsl$\Ubuntu-24.04", "") == "/"
    with pytest.raises(AcpError) as other:
        windows_to_wsl_path(r"\\wsl.localhost\Debian\home", "Ubuntu-24.04")
    assert other.value.reason == "wsl_path_other_distro"


def test_engine_cwd_is_the_distro_path() -> None:
    assert engine_cwd(r"C:\Users\dev\proj", _WSL) == "/mnt/c/Users/dev/proj"
    assert engine_cwd("/srv/x", AcpTransportTarget(mode="local")) == "/srv/x"
    pinned = AcpTransportTarget(mode="wsl2", wsl_distro="Ubuntu-24.04", remote_cwd="/w")
    assert engine_cwd(r"C:\ignored", pinned) == "/w"


def test_clio_mcp_server_runs_through_interop_with_its_variables_shared() -> None:
    server = {
        "name": "clio",
        "command": r"C:\clio\venv\Scripts\python.exe",
        "args": ["-m", "clio_agent.gact.acp.bridge_mcp"],
        "env": [
            {"name": "CLIO_BRIDGE_URL", "value": "http://127.0.0.1:8871"},
            {"name": "CLIO_BRIDGE_HOME", "value": r"\\wsl.localhost\Ubuntu-24.04\state"},
        ],
    }
    (mapped,) = engine_mcp_servers([server], _WSL)

    assert mapped["command"] == "/mnt/c/clio/venv/Scripts/python.exe"
    assert mapped["args"] == server["args"]
    env = {e["name"]: e["value"] for e in mapped["env"]}
    # Values pass unchanged: the Windows program reads the UNC path itself.
    assert env["CLIO_BRIDGE_HOME"] == r"\\wsl.localhost\Ubuntu-24.04\state"
    assert env["WSLENV"] == "CLIO_BRIDGE_URL:CLIO_BRIDGE_HOME"
    assert engine_mcp_servers([server], AcpTransportTarget(mode="local")) == [server]


def test_engine_env_translates_share_paths(monkeypatch: Any) -> None:
    monkeypatch.delenv("WSLENV", raising=False)
    env = {"FX_HOME": r"\\wsl.localhost\Ubuntu-24.04\st\fx", "TOKEN": "t"}
    assert transport_env(env, _WSL)["WSLENV"] == "FX_HOME/p:TOKEN"


def test_engine_home_lives_on_the_distro_filesystem(monkeypatch: Any) -> None:
    calls: list[str] = []

    def state_dir(distro: str) -> str:
        calls.append(distro)
        return "/home/dev/.local/state/clio-agent"

    monkeypatch.setattr(wsl_discovery, "_distro_state_dir", state_dir)
    instance = Path("C:/Users/dev/AppData/Local/clio/instances/a")

    home = wsl_discovery.engine_state_home(instance, _WSL)
    other = wsl_discovery.engine_state_home(Path("C:/other"), _WSL)

    parts = PureWindowsPath(str(home)).parts
    assert parts[0].lower() == "\\\\wsl.localhost\\ubuntu-24.04\\"
    assert parts[1:-1] == ("home", "dev", ".local", "state", "clio-agent", "instances")
    assert len(parts[-1]) == 16 and home != other
    assert windows_to_wsl_path(str(home), "Ubuntu-24.04").startswith(
        "/home/dev/.local/state/clio-agent/instances/"
    )
    assert wsl_discovery.engine_state_home(instance, AcpTransportTarget(mode="local")) == instance
    assert calls == ["Ubuntu-24.04", "Ubuntu-24.04"]


def test_distro_state_dir_fails_typed(monkeypatch: Any) -> None:
    wsl_discovery._distro_state_dir.cache_clear()
    monkeypatch.setattr(wsl_discovery, "wsl_executable", lambda: "wsl.exe")
    monkeypatch.setattr(wsl_discovery, "_run", lambda argv, data=None: _done("", 1, "boom"))
    with pytest.raises(AcpError) as caught:
        wsl_discovery._distro_state_dir("Ubuntu-24.04")
    assert caught.value.reason == wsl_discovery.WSL_STATE_UNAVAILABLE
    wsl_discovery._distro_state_dir.cache_clear()


def _probe(monkeypatch: Any, *, probe: Any, listing: Any = None) -> wsl_discovery.WslFxProbe:
    monkeypatch.setattr(wsl_discovery, "wsl_executable", lambda: "wsl.exe")

    def run(argv: list[str], data: bytes | None = None) -> Any:
        return listing if "-l" in argv else probe

    monkeypatch.setattr(wsl_discovery, "_run", run)
    return wsl_discovery.probe_wsl_fx("Ubuntu-24.04")


def test_probe_finds_the_verified_fx(monkeypatch: Any) -> None:
    key = "linux-x86_64"
    sha = FX_RELEASE_MANIFEST[key].binary_sha256
    out = f"distro=Ubuntu-24.04\nnet=mirrored\nkey={key}\nfx=/c/fx\nsha={sha}\nversion=fx 1\n"
    probe = _probe(monkeypatch, probe=_done(out))
    assert (probe.reason, probe.binary, probe.version) == ("", "/c/fx", "fx 1")


@pytest.mark.parametrize(
    ("stdout", "listing", "reason", "fix"),
    [
        ("distro=U\nnet=nat\nkey=linux-x86_64\n", None, wsl_discovery.WSL_NOT_MIRRORED, "mirrored"),
        ("distro=U\nnet=mirrored\nkey=linux-x86_64\n", None, wsl_discovery.FX_MISSING, "--wsl U"),
        (
            "distro=U\nnet=mirrored\nkey=linux-x86_64\nfx=/c/fx\nsha=bad\n",
            None,
            wsl_discovery.FX_CHECKSUM,
            "--wsl U",
        ),
        ("", _done(""), wsl_discovery.WSL_DISTRO_MISSING, "wsl --install -d"),
        ("", _done("Debian\n"), wsl_discovery.WSL_DISTRO_MISSING, "wsl --install -d Ubuntu"),
        ("", _done("", 1, "not ready"), wsl_discovery.WSL_UNAVAILABLE, "wsl --install"),
        ("", _done("Ubuntu-24.04\n"), wsl_discovery.WSL_PROBE_FAILED, "wsl --shutdown"),
    ],
)
def test_probe_reasons_carry_their_fix(
    monkeypatch: Any, stdout: str, listing: Any, reason: str, fix: str
) -> None:
    probe = _probe(monkeypatch, probe=_done(stdout, 0 if stdout else 1), listing=listing)
    assert probe.reason == reason
    assert fix in probe.fix and fix in probe.detail
