"""macOS Seatbelt rung for ACP workers (fx): profile generation, exercised on Linux.

Pinned: writes are only the worktree territory plus the user's temporary directory,
CLIO's protected roots win over that territory, TCP reaches only the named loopback
ports (never ``*:*`` or another host), the engine binds only its own ports, and a
darwin ACP spawn picks this rung (or fails typed) instead of an unconfined engine.
Unverified on Mac hardware.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from typing import Any

import pytest

from clio_agent.gact.acp import jsonrpc_client
from clio_agent.gact.acp.types import AcpError
from clio_agent.runtime import sandbox, sandbox_net, storage_access
from clio_agent.runtime import sandbox_acp_seatbelt as acp
from clio_agent.runtime import sandbox_office_seatbelt as office

_CODEX = sandbox.SandboxResult(
    mechanism=sandbox.MECHANISM_CODEX,
    active=True,
    reason=sandbox.REASON_FENCE_ACTIVE,
    details={"platform": "darwin"},
)


def _params(args: list[str]) -> dict[str, str]:
    return dict(a[2:].split("=", 1) for a in args if a.startswith("-D"))


def _no_protected_roots(monkeypatch: Any) -> None:
    monkeypatch.setattr(storage_access, "storage_access_roots", lambda: ((), ()))


def test_policy_allows_only_named_loopback_ports(monkeypatch: Any, tmp_path: Path) -> None:
    _no_protected_roots(monkeypatch)
    command, args = acp.acp_seatbelt_prefix(
        [str(tmp_path)],
        "/opt/fx",
        ["acp", "--port", "41000"],
        ports=(41000, 43210, True, 0, 70000),
        egress_port=45555,
        temp_dir=str(tmp_path / "tmp"),
    )
    policy = args[1]

    assert command == acp.SANDBOX_EXEC
    assert args[0] == "-p"
    assert args[-4:] == ["/opt/fx", "acp", "--port", "41000"]
    assert set(re.findall(r'remote ip "([^"]+)"', policy)) == {
        "localhost:41000",
        "localhost:43210",
        "localhost:45555",
    }
    assert set(re.findall(r'local ip "([^"]+)"', policy)) == {
        "localhost:41000",
        "localhost:43210",
    }
    assert "*:*" not in policy and "localhost:*" not in policy
    assert "(allow network*" not in policy and "(allow network-outbound)" not in policy


def test_writes_are_the_territory_plus_temp(monkeypatch: Any, tmp_path: Path) -> None:
    _no_protected_roots(monkeypatch)
    worktree, temp = tmp_path / "wt", tmp_path / "tmp"
    _, args = acp.acp_seatbelt_prefix(
        [str(worktree)], "/opt/fx", [], ports=(41000,), temp_dir=str(temp)
    )
    policy, params = args[1], _params(args)

    writes = {v for k, v in params.items() if k.startswith("W")}
    assert writes == {str(worktree), str(temp)}
    added = policy.removeprefix(office.CODEX_BASE_POLICY.strip())
    write_rules = [line for line in added.splitlines() if line.startswith("(allow file-write")]
    assert all('(param "W' in rule or "/dev/" in rule for rule in write_rules)
    assert '(subpath "/")' not in policy


def test_protected_roots_come_after_the_territory(monkeypatch: Any, tmp_path: Path) -> None:
    secrets, store = tmp_path / "wt" / "creds", tmp_path / "wt" / "store"
    monkeypatch.setattr(storage_access, "storage_access_roots", lambda: ((store,), (secrets,)))
    _, args = acp.acp_seatbelt_prefix(
        [str(tmp_path / "wt")], "/opt/fx", [], ports=(41000,), temp_dir=str(tmp_path)
    )
    policy, params = args[1], _params(args)

    assert params["R0"] == str(store) and params["D0"] == str(secrets)
    territory = policy.index('(allow file-write* (subpath (param "W0")')
    assert territory < policy.index('(deny file-write* (subpath (param "R0")))')
    assert territory < policy.index('(deny file-read* file-write* (subpath (param "D0")))')


@pytest.mark.parametrize(
    ("roots", "ports", "reason"),
    [
        ([], (41000,), acp.REASON_SEATBELT_NO_TERRITORY),
        (["/wt"], (), acp.REASON_SEATBELT_NO_PORTS),
        (["/wt"], (False, -1), acp.REASON_SEATBELT_NO_PORTS),
    ],
)
def test_policy_refuses_typed(
    monkeypatch: Any, roots: list[str], ports: tuple[object, ...], reason: str
) -> None:
    _no_protected_roots(monkeypatch)
    with pytest.raises(acp.SeatbeltPolicyError) as caught:
        acp.acp_seatbelt_prefix(roots, "/opt/fx", [], ports=ports)
    assert caught.value.reason == reason


def test_darwin_acp_worker_picks_the_seatbelt_rung(monkeypatch: Any) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox, "current_state", lambda: _CODEX)
    monkeypatch.setattr(os, "access", lambda path, mode: path == acp.SANDBOX_EXEC)

    state = jsonrpc_client.port_carving_state((41000,))

    assert state is not None and state.active
    assert state.mechanism == sandbox.MECHANISM_SEATBELT
    assert state.details["net_enforcement"] == sandbox.NET_ENFORCEMENT_PROXY
    assert state.details["rung_override"] == "codex_cannot_carve_loopback_port"
    assert state.details["hardware_verified"] is False


def test_darwin_without_sandbox_exec_fails_typed(monkeypatch: Any) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(sandbox, "current_state", lambda: _CODEX)
    monkeypatch.setattr(os, "access", lambda path, mode: False)

    with pytest.raises(AcpError) as caught:
        jsonrpc_client.port_carving_state((41000,))
    assert caught.value.reason == acp.REASON_SEATBELT_UNAVAILABLE


def test_darwin_disabled_fence_and_portless_spawn_are_untouched(monkeypatch: Any) -> None:
    monkeypatch.setattr(sys, "platform", "darwin")
    disabled = sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_NONE, active=False, reason=sandbox.REASON_DISABLED
    )
    monkeypatch.setattr(sandbox, "current_state", lambda: disabled)
    assert jsonrpc_client.port_carving_state((41000,)) is None
    monkeypatch.setattr(sandbox, "current_state", lambda: _CODEX)
    assert jsonrpc_client.port_carving_state(()) is None


def test_wrap_confined_composes_seatbelt_with_the_egress_port(
    monkeypatch: Any, tmp_path: Path
) -> None:
    _no_protected_roots(monkeypatch)
    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setattr(
        sandbox_net, "open_child_egress", lambda *a, **kw: ("child_x", 45555, {"P": "1"})
    )
    state = acp.seatbelt_state(_CODEX) if os.access(acp.SANDBOX_EXEC, os.X_OK) else None
    state = state or sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_SEATBELT,
        active=True,
        reason=sandbox.REASON_FENCE_ACTIVE,
        details={"platform": "darwin", "net_enforcement": sandbox.NET_ENFORCEMENT_PROXY},
    )

    plan = sandbox.wrap_confined(
        "/opt/fx",
        ["acp"],
        write_roots=[tmp_path],
        profile=sandbox.PROFILE_SHELL,
        state=state,
        allow_connect_ports=(41000,),
    )

    assert plan.command == acp.SANDBOX_EXEC
    assert 'remote ip "localhost:45555"' in plan.args[1]
    assert 'local ip "localhost:45555"' not in plan.args[1]
    assert plan.args[-2:] == ["/opt/fx", "acp"]
