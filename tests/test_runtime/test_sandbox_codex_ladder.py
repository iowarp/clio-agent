"""B-codex (#974): the Codex backend wired into the sandbox ladder (resolve/compose/doctor).

Host-agnostic unit coverage — no real codex/node spawn. Every probe is INJECTED
(``codex_detection`` / ``landlock`` on :func:`sandbox._resolve_backend`, explicit ``platform``
strings, a ``tmp_path`` codex home). After B-codex-5 Codex is the SOLE OS-fence backend (srt is
deleted); the Linux fallback is Landlock, elsewhere the honest floor. Pinned:

* selection matrix — viable codex → MECHANISM_CODEX active (all platforms; win32 additionally
  gates on provisioning); absent/old codex → typed floor (Landlock on Linux, else the codex reason);
* :func:`sandbox_codex.compose_codex_spawn` argv shape, the win32-only elevated layer gate
  (asserted via the written layer file), and the empty-write-roots typed raise;
* the doctor row — a codex-active result is READY; a codex floor reason is DEGRADED with the
  install-codex next_action.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import pytest

from clio_agent.runtime import sandbox
from clio_agent.runtime import sandbox_codex as sc
from clio_agent.runtime.sandbox_codex_probe import (
    REASON_CODEX_LINUX_FENCE_UNAVAILABLE,
    REASON_CODEX_LINUX_NET_UNISOLATED,
    EnforcementVerdict,
)
from clio_agent.runtime.sandbox_landlock import LandlockProbe
from clio_agent.runtime.status import IntegrationState

# --------------------------------------------------------------------------- #
# Injected detection fakes — never a real probe.                               #
# --------------------------------------------------------------------------- #


def _codex(reason: str, *, installed: bool = False, version: str = "") -> sc.CodexDetection:
    return sc.CodexDetection(
        installed=installed,
        binary_path="/usr/bin/codex" if installed else "",
        version=version,
        reason=reason,
    )


def _codex_ok() -> sc.CodexDetection:
    return _codex(sc.REASON_CODEX_DETECTED, installed=True, version="0.145.0")


def _ll(ok: bool) -> LandlockProbe:
    return LandlockProbe(
        available=ok,
        abi=1 if ok else 0,
        refer_supported=False,
        reason="" if ok else sandbox.REASON_LANDLOCK_UNAVAILABLE,
    )


# --------------------------------------------------------------------------- #
# Selection matrix — Codex is the primary backend on ALL platforms.             #
# --------------------------------------------------------------------------- #


@pytest.mark.parametrize("platform", ["linux", "darwin", "win32"])
def test_codex_viable_activates_codex(platform: str) -> None:
    """A viable codex detection → MECHANISM_CODEX active on every platform.

    On win32 (B-codex-3, #1026) activation ADDITIONALLY requires a provisioned +
    enforcement-verified probe — injected here — so the win32 rung is honest; off-win32 codex
    activates from ``detect_codex`` viability alone (no gate).
    """
    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "true"},
        platform=platform,
        codex_detection=_codex_ok(),
        # win32 gate: a provisioned + enforcement-verified probe (ignored off-win32).
        codex_provisioned_probe=lambda: (True, sc.REASON_CODEX_WINDOWS_PROVISIONED),
    )
    assert result.mechanism == sandbox.MECHANISM_CODEX
    assert result.active is True
    assert result.reason == sandbox.REASON_FENCE_ACTIVE
    assert result.details["codex_binary"] == "/usr/bin/codex"
    assert result.details["codex_version"] == "0.145.0"
    # Network egress is RECORDED via clio's upstream chokepoint (Recipe A). On macOS codex's
    # managed proxy is not enabled, so only proxy-aware clients reach it: env-cooperative.
    expected = (
        sandbox.NET_ENFORCEMENT_ENV_COOPERATIVE
        if platform == "darwin"
        else sandbox.NET_ENFORCEMENT_PROXY
    )
    assert result.details["net_enforcement"] == expected


def test_macos_codex_egress_is_labelled_env_cooperative() -> None:
    """A direct dial bypasses the macOS chokepoint, so recorded edges never claim enforcement."""
    from clio_agent.runtime import sandbox_net  # noqa: PLC0415

    result = sandbox._resolve_backend(platform="darwin", codex_detection=_codex_ok())
    assert result.mechanism == sandbox.MECHANISM_CODEX and result.active is True
    assert sandbox_net.net_mechanism_label(result) == "env-cooperative"


@pytest.mark.parametrize(
    ("verdict", "label"),
    [
        (EnforcementVerdict(True, "codex_linux_fence_verified", net_isolated=True), "proxy"),
        (
            EnforcementVerdict(True, REASON_CODEX_LINUX_NET_UNISOLATED, "reached the host"),
            "env-cooperative",
        ),
    ],
)
def test_linux_codex_claims_proxy_enforcement_only_when_isolated(
    verdict: EnforcementVerdict, label: str
) -> None:
    """The fence still confines writes either way; only the network claim follows the probe."""
    from clio_agent.runtime import sandbox_net  # noqa: PLC0415

    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "true"},
        platform="linux",
        codex_detection=_codex_ok(),
        codex_linux_probe=lambda _binary: verdict,
    )
    assert result.mechanism == sandbox.MECHANISM_CODEX and result.active is True
    assert result.details["net_enforcement"] == label
    assert result.details["codex_net"] == {
        "isolated": verdict.net_isolated,
        "reason": verdict[1],
    }
    expected = "proxy-enforced" if verdict.net_isolated else "env-cooperative"
    assert sandbox_net.net_mechanism_label(result) == expected


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_linux_fence_without_a_chokepoint_channel_stays_offline(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """No per-child channel must not let Codex's proxy dial out directly on enforcing Linux."""
    from clio_agent.runtime import net_chokepoint, sandbox_net  # noqa: PLC0415

    monkeypatch.setattr(net_chokepoint, "open_child_channel", lambda *_a, **_k: None)
    state = sandbox._resolve_backend(platform=platform, codex_detection=_codex_ok())
    child, port, overlay = sandbox_net.open_child_egress(state, ["/ws"])
    assert (child, port) == ("", None)
    if platform == "linux":
        assert overlay["HTTPS_PROXY"] == overlay["all_proxy"] == "http://127.0.0.1:9"
    else:
        assert overlay == {}


@pytest.mark.parametrize(("given", "recorded"), [(None, "/scratch"), ("/ws", "/ws")])
def test_egress_channel_belongs_to_the_childs_workspace(
    given: str | None, recorded: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Deny mode looks the workspace up from the channel, not from a leading scratch root."""
    from clio_agent.runtime import net_chokepoint, sandbox_net  # noqa: PLC0415

    opened: dict[str, str] = {}

    def channel(child_id: str, *, mechanism: str = "", workspace_root: str = "") -> int:
        opened["root"] = workspace_root
        return 4321

    monkeypatch.setattr(net_chokepoint, "open_child_channel", channel)
    state = sandbox._resolve_backend(platform="linux", codex_detection=_codex_ok())
    sandbox_net.open_child_egress(state, ["/scratch", "/ws"], workspace_root=given)
    assert opened["root"] == recorded


@pytest.mark.parametrize("platform", ["linux", "darwin"])
def test_only_the_linux_proxy_fence_names_the_relay_tunnel(
    platform: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Codex's Linux proxy passes only public hosts on, so the SSH helper needs the relay."""
    from clio_agent.runtime import (  # noqa: PLC0415
        fence_service,
        net_chokepoint,
        net_connect,
        net_udp_client,
        sandbox_net,
    )

    monkeypatch.setattr(net_chokepoint, "open_child_channel", lambda *_a, **_k: 4321)
    state = sandbox._resolve_backend(platform=platform, codex_detection=_codex_ok())
    child, port, overlay = sandbox_net.open_child_egress(state, ["/ws"])
    assert port == 4321
    assert overlay["HTTPS_PROXY"] == "http://127.0.0.1:4321"
    # UDP rides the same proxy on every OS (net_udp), not only behind the Linux relay.
    assert overlay[net_udp_client.UDP_VARIABLE] == "[2001:db8::c111]:443"
    assert Path(overlay[net_udp_client.HELPER_VARIABLE]).name == "net_udp_client.py"
    if platform == "linux":
        assert overlay[net_connect.RELAY_VARIABLE] == "[2001:db8::c110]:443"
        assert overlay[fence_service.FENCE_CHILD_VARIABLE] == child
    else:
        assert net_connect.RELAY_VARIABLE not in overlay
        assert fence_service.FENCE_CHILD_VARIABLE not in overlay


@pytest.mark.parametrize(
    ("cdet", "reason"),
    [
        (_codex(sc.REASON_CODEX_NOT_INSTALLED), sc.REASON_CODEX_NOT_INSTALLED),
        (
            _codex(sc.REASON_CODEX_VERSION_UNSUPPORTED, installed=True, version="0.100.0"),
            sc.REASON_CODEX_VERSION_UNSUPPORTED,
        ),
    ],
)
def test_codex_not_viable_floors_typed(cdet: sc.CodexDetection, reason: str) -> None:
    """codex absent / below the floor on win32 → the honest floor with a typed reason."""
    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "true"},
        platform="win32",
        codex_detection=cdet,
    )
    assert result.mechanism == sandbox.MECHANISM_NONE
    assert result.active is False
    assert result.reason == reason


def test_codex_absent_on_linux_falls_to_landlock() -> None:
    """codex absent on Linux → the Landlock fallback rung (codex is not the only Linux option)."""
    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "true"},
        platform="linux",
        codex_detection=_codex(sc.REASON_CODEX_NOT_INSTALLED),
        landlock=_ll(True),
    )
    assert result.mechanism == sandbox.MECHANISM_LANDLOCK
    assert result.active is True
    assert result.details["codex_skip_reason"] == sc.REASON_CODEX_NOT_INSTALLED


@pytest.mark.parametrize("landlock_ok", [True, False])
def test_linux_codex_that_cannot_confine_is_not_claimed(landlock_ok: bool) -> None:
    """bubblewrap refused (no user namespaces) → Landlock if present, else a typed floor."""
    bwrap = "codex exited 1: bwrap: No permissions to create a new namespace"
    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "true"},
        platform="linux",
        codex_detection=_codex_ok(),
        codex_linux_probe=lambda _binary: EnforcementVerdict(
            False, REASON_CODEX_LINUX_FENCE_UNAVAILABLE, bwrap
        ),
        landlock=_ll(landlock_ok),
    )
    expected = sandbox.MECHANISM_LANDLOCK if landlock_ok else sandbox.MECHANISM_NONE
    assert result.mechanism == expected
    assert result.active is landlock_ok
    assert result.details["codex_skip_reason"] == REASON_CODEX_LINUX_FENCE_UNAVAILABLE
    assert result.details["codex_probe"]["detail"] == bwrap
    if not landlock_ok:
        assert result.reason == REASON_CODEX_LINUX_FENCE_UNAVAILABLE


def test_codex_still_honors_disabled_knob() -> None:
    """The ladder never runs when confinement is disabled — the floor stays REASON_DISABLED."""
    result = sandbox._resolve_backend(
        env={"CLIO_SANDBOX_ENABLED": "false"},
        platform="linux",
        codex_detection=_codex_ok(),
    )
    assert result.mechanism == sandbox.MECHANISM_NONE
    assert result.reason == sandbox.REASON_DISABLED


# --------------------------------------------------------------------------- #
# compose_codex_spawn — argv shape, elevated gate, empty-roots raise.           #
# --------------------------------------------------------------------------- #


def test_compose_codex_spawn_argv_shape(tmp_path: Path) -> None:
    """The composed argv is ``[binary, sandbox, -p <layer>, --permission-profile clio, -C r0, --, …]``."""
    cmd, args = sc.compose_codex_spawn(
        ["D:\\ws"],
        "python",
        ["-c", "print(1)"],
        binary="C:\\tools\\codex.cmd",
        platform="win32",
        codex_home=tmp_path,
    )
    assert cmd == "C:\\tools\\codex.cmd"
    assert args[0] == "sandbox"
    assert args[1] == "-p"
    layer = args[2]
    assert layer.startswith("clio-sb-")  # the content-addressed -p layer
    assert args[3:8] == ["--permission-profile", "clio", "-C", "D:\\ws", "--"]
    assert args[8:] == ["python", "-c", "print(1)"]  # the wrapped child argv, verbatim


def test_compose_codex_spawn_elevated_layer_only_on_win32(tmp_path: Path) -> None:
    """The written -p layer carries ``[windows] sandbox = "elevated"`` ONLY on win32."""
    win_home = tmp_path / "win"
    nix_home = tmp_path / "nix"
    sc.compose_codex_spawn(
        ["D:\\ws"], "cmd", [], binary="codex.cmd", platform="win32", codex_home=win_home
    )
    sc.compose_codex_spawn(["/ws"], "sh", [], binary="codex", platform="linux", codex_home=nix_home)
    win_layer = next(win_home.glob(sc.CODEX_LAYER_GLOB)).read_text(encoding="utf-8")
    nix_layer = next(nix_home.glob(sc.CODEX_LAYER_GLOB)).read_text(encoding="utf-8")
    assert "[windows]" in win_layer and 'sandbox = "elevated"' in win_layer
    assert "[windows]" not in nix_layer  # off-win32 the elevated gate is omitted


def test_explicit_cwd_is_independent_of_writable_state_and_cache(tmp_path: Path) -> None:
    state, cache, workspace = tmp_path / "state", tmp_path / "cache", tmp_path / "workspace"
    nested = workspace / "nested"
    _, args = sc.compose_codex_spawn(
        [state, cache, workspace],
        "python",
        ["-c", "print('cwd')"],
        binary="codex",
        platform="linux",
        codex_home=tmp_path,
        cwd=nested,
    )
    assert args[args.index("-C") + 1] == str(nested)
    layer = args[args.index("-p") + 1]
    profile = tomllib.loads((tmp_path / f"{layer}.config.toml").read_text())
    grants = profile["permissions"]["clio"]["filesystem"]
    assert grants[str(state)] == grants[str(cache)] == grants[str(workspace)] == "write"
    assert str(nested) not in grants  # Choosing cwd never widens writable territory.


def test_compose_codex_spawn_empty_roots_raises_typed(tmp_path: Path) -> None:
    """No write territory → a typed CodexSpawnError (an empty fence would confine nothing)."""
    with pytest.raises(sc.CodexSpawnError):
        sc.compose_codex_spawn([], "python", [], binary="codex", codex_home=tmp_path)


def test_compose_codex_spawn_uses_cwd_without_creating_or_changing_grants(tmp_path: Path) -> None:
    """A not-yet-created state grant must not replace the real command directory."""
    state_root = tmp_path / "missing-state"
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    home = tmp_path / "codex"
    roots = [str(state_root), str(workspace)]
    _, args = sc.compose_codex_spawn(
        roots, "sh", ["-c", "pwd"], binary="codex", codex_home=home, cwd=workspace
    )
    assert args[args.index("-C") + 1] == str(workspace)
    assert args[-4:] == ["--", "sh", "-c", "pwd"]
    layer = tomllib.loads(next(home.glob(sc.CODEX_LAYER_GLOB)).read_text(encoding="utf8"))
    filesystem = layer["permissions"]["clio"]["filesystem"]
    assert filesystem[str(state_root)] == filesystem[str(workspace)] == "write"
    assert not state_root.exists()
    # Selecting the command directory changes no permission grants.
    other_home = tmp_path / "legacy-codex"
    sc.compose_codex_spawn(roots, "sh", ["-c", "pwd"], binary="codex", codex_home=other_home)
    assert (
        next(home.glob(sc.CODEX_LAYER_GLOB)).read_bytes()
        == next(other_home.glob(sc.CODEX_LAYER_GLOB)).read_bytes()
    )


def test_compose_codex_spawn_wraps_typed_in_composition_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Via the ladder's _compose_fence_prefix, an empty fence is a typed SandboxCompositionError."""
    state = sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_CODEX,
        active=True,
        reason=sandbox.REASON_FENCE_ACTIVE,
        details={"codex_binary": "codex"},
    )
    with pytest.raises(sandbox.SandboxCompositionError):
        sandbox._compose_fence_prefix(state, sandbox.PROFILE_FLEET, "python", [], write_roots=[])


def test_compose_fence_prefix_codex_composes_layer(tmp_path: Path) -> None:
    """An active codex state composes the codex prefix from the state's recorded binary."""
    state = sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_CODEX,
        active=True,
        reason=sandbox.REASON_FENCE_ACTIVE,
        details={"codex_binary": "codex"},
    )
    import os

    os.environ["CODEX_HOME"] = str(tmp_path)
    try:
        cmd, args = sandbox._compose_fence_prefix(
            state, sandbox.PROFILE_FLEET, "python", ["-V"], write_roots=[str(tmp_path)]
        )
    finally:
        os.environ.pop("CODEX_HOME", None)
    assert cmd == "codex"
    assert args[0] == "sandbox"
    assert args[-3:] == ["--", "python", "-V"]


# --------------------------------------------------------------------------- #
# Doctor row — codex-active READY, codex floor DEGRADED with install action.    #
# --------------------------------------------------------------------------- #


def test_probe_sandbox_codex_active_is_ready() -> None:
    """A codex-active result renders READY (MECHANISM_CODEX is a known OS fence)."""
    state = sandbox.SandboxResult(
        mechanism=sandbox.MECHANISM_CODEX,
        active=True,
        reason=sandbox.REASON_FENCE_ACTIVE,
        details={
            "codex_binary": "/usr/bin/codex",
            "net_enforcement": sandbox.NET_ENFORCEMENT_ENV_COOPERATIVE,
        },
    )
    row = sandbox.probe_sandbox(state=state)
    assert row.state == IntegrationState.READY
    assert "codex" in row.summary
    assert "write-fence" in (row.capabilities or [])


@pytest.mark.parametrize(
    "reason", [sc.REASON_CODEX_NOT_INSTALLED, sc.REASON_CODEX_VERSION_UNSUPPORTED]
)
def test_probe_sandbox_codex_floor_is_degraded_with_install_action(reason: str) -> None:
    """A codex floor reason renders DEGRADED with the guided install-codex next_action."""
    state = sandbox.SandboxResult(mechanism=sandbox.MECHANISM_NONE, active=False, reason=reason)
    row = sandbox.probe_sandbox(state=state)
    assert row.state == IntegrationState.DEGRADED
    assert "npm install -g @openai/codex" in row.next_action
