"""Confine every agent-driven child spawn behind one typed backend ladder (#974).

Sibling + stylistic twin of :mod:`clio_agent.runtime.process_tree`: that owns "the child tree
dies with the server", THIS owns "the child writes only inside its territory". The single
composition point every agent-driven ``Popen`` / ``StdioTransport`` routes through —
:func:`wrap_confined` — takes a resolved ``(command, args)`` and returns a :class:`ConfinedSpawn`.

BACKENDS (B-codex-5): **Codex** is the SOLE OS-fence backend on every platform — restricted-token /
dedicated sandbox user + ACLs on native Windows, Seatbelt/bubblewrap on mac/Linux
(:mod:`~clio_agent.runtime.sandbox_codex`). When Codex is not viable the ladder falls, on Linux
only, to the native **Landlock** rung (:mod:`~clio_agent.runtime.sandbox_landlock`), then to
**none** (the honest floor: no OS fence; :mod:`clio_agent.tools.file_policy` is the ADVISORY twin).
The srt backend was deleted here: its native-Windows fence never enforced (proven broken on a clean
box) and Codex is now live-validated on Windows and Linux, making srt redundant. COMPOSITION
(#974.5): fence prefix INNER, ``pdeathsig`` OUTERMOST. DENIAL: an active fence refuses an
out-of-territory write as ``EROFS`` / ``EACCES`` / ``WinError 5``; the floor lets it happen and
#966's ``gap`` node records ``sandbox: none/<reason>`` (fenced tiers upgrade it).
"""

from __future__ import annotations

import json
import logging
import os
import subprocess
import sys
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Literal, Optional

from clio_agent import paths
from clio_agent.runtime import (
    landlock_exec,
    read_rules,
    sandbox_landlock,
    windows_containers,
    windows_own_memory,
    windows_read_access,
)
from clio_agent.runtime.fence_loopback_agent import MXC_LOOPBACK_DETAILS
from clio_agent.runtime.fence_powershell import execution_policy_env
from clio_agent.runtime.sandbox_codex_layers import LayerHold, layer_hold

logger = logging.getLogger(__name__)

MECHANISM_LANDLOCK = "landlock"  # native Linux Landlock fs-fence (B2)
MECHANISM_CODEX = "codex"  # OpenAI Codex sandbox (restricted-token/AppContainer + Seatbelt/bwrap)
MECHANISM_NONE = "none"  # the honest floor: no OS fence

#: All mechanism labels this ladder can ever report (the doctor validates against it).
KNOWN_MECHANISMS: frozenset[str] = frozenset(
    {
        MECHANISM_LANDLOCK,
        MECHANISM_CODEX,
        MECHANISM_NONE,
    }
)

REASON_KERNEL_TOO_OLD = "kernel_too_old"  # Landlock rung (no Landlock)
REASON_LANDLOCK_UNAVAILABLE = "landlock_unavailable"  # Landlock rung (Landlock off / not compiled)
REASON_LANDLOCK_DEFERRED = "landlock_activation_deferred"  # kept for compat
REASON_DISABLED = "disabled_by_config"
REASON_NOT_INSTALLED = "sandbox_not_installed"  # wrap_confined ran before install_sandbox()
#: Positive reason token stamped on an ACTIVE fence (reason is never blank — house rule).
REASON_FENCE_ACTIVE = "fence_active"

# Network-enforcement labels (owner decision #974.3/#974.7 — honest per tier).
#: On a proxy-forcing tier the OS fence FORCES children through the clio proxy → real enforcement
#: (Linux Codex once its probe proves the child's network namespace routes only to the proxy).
NET_ENFORCEMENT_PROXY = "proxy"
#: The same, except that a child reaches this computer's own loopback ports directly: Windows'
#: native MXC, whose qualification saw a direct connection refused
#: (:mod:`~clio_agent.runtime.sandbox_codex_mxc`), and macOS and Linux's Landlock rung once
#: their probes saw the same (:func:`~clio_agent.runtime.sandbox_codex_probe.probe_codex_macos_net`,
#: :func:`~clio_agent.runtime.sandbox_landlock.probe_landlock_net`).
NET_ENFORCEMENT_PROXY_EXTERNAL = "proxy-external"
#: On the floor, and where a probe proved nothing, egress is proxy-ENV cooperation only (raw sockets bypass) — the record says so, per-edge.
NET_ENFORCEMENT_ENV_COOPERATIVE = "env-cooperative"
#: The enforcements under which a child reaches no other computer except through CLIO's proxy.
NET_NO_WAY_AROUND: frozenset[str] = frozenset(
    {NET_ENFORCEMENT_PROXY, NET_ENFORCEMENT_PROXY_EXTERNAL}
)

# Profiles live in the sandbox_roots sibling (the shared-boundary owner); re-exported here.
from clio_agent.runtime.sandbox_roots import (  # noqa: E402
    PROFILE_FLEET,
    PROFILE_SHELL,
    Profile,
    effective_write_roots,
)

#: Network default is ALLOW + RECORD (owner decision #974.3); deny-by-default is an
#: opt-in per-workspace mode wired in B4. Recorded here, enforced later.
NetPolicy = Literal["allow_record", "deny"]
NET_ALLOW_RECORD: NetPolicy = "allow_record"
NET_DENY: NetPolicy = "deny"

# Confinement classification by census kind (#975): makes EXCLUDED seams visible policy (#974.5).
Confinement = Literal["wrapped", "excluded"]
CONFINEMENT_WRAPPED: Confinement = "wrapped"
CONFINEMENT_EXCLUDED: Confinement = "excluded"

#: Census child kinds descending from a wrapped seam (the MCP fleet + python MCP servers).
_WRAPPED_KINDS: frozenset[str] = frozenset({"mcp_stdio", "mcp_launcher", "python_child"})
#: Kinds EXCLUDED from confinement: the clio-core daemon + provider LLM CLI links (own net/cache).
_EXCLUDED_KINDS: frozenset[str] = frozenset({"clio_core_daemon", "sdk_cli", "codex_cli"})


def confinement_for_kind(kind: str) -> Confinement:
    """Classify a census child ``kind`` as ``wrapped`` (via a :func:`wrap_confined` seam: MCP
    fleet / python MCP servers) or ``excluded`` (CTE daemon, provider CLI links, unknown) (#974.5).
    """
    if kind in _WRAPPED_KINDS:
        return CONFINEMENT_WRAPPED
    return CONFINEMENT_EXCLUDED


@dataclass(frozen=True)
class SandboxResult:
    """Outcome of resolving the confinement backend (a typed, loggable reason).

    ``mechanism`` is one of :data:`KNOWN_MECHANISMS` (:data:`MECHANISM_NONE` on the floor);
    ``active`` is ``True`` only for a live Codex / Landlock backend; ``reason`` is a
    machine-stable token (e.g. :data:`REASON_FENCE_ACTIVE`); ``details`` is structured evidence.
    """

    mechanism: str
    active: bool
    reason: str
    details: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ConfinedSpawn:
    """A resolved spawn plan under confinement — what to actually launch (#975).

    ``command``/``args`` are the (possibly wrapped) argv; ``env_overlay`` are env keys the fence
    adds; ``popen_kwargs`` are extra ``subprocess`` kwargs; ``result`` is the :class:`SandboxResult`.
    """

    command: str
    args: list[str]
    env_overlay: dict[str, str]
    popen_kwargs: dict[str, Any]
    result: SandboxResult
    codex_layer: LayerHold | None = None  # the spawn's Codex ``-p`` layer, dropped on release
    opened: windows_read_access.OpenedReads | None = None  # closed again on release (Windows)

    @property
    def reads_enforced(self) -> bool:
        """Whether this spawn's fence applies its read rules, a :class:`ReadProfile` included.

        False is :data:`~clio_agent.runtime.read_rules.REASON_READ_RULE_UNENFORCED` in
        ``result.details["read_rule"]``: the child would read with the person's own access,
        and the caller decides whether to start it.
        """
        return self.result.details.get("read_rule") == read_rules.READ_RULE_ENFORCED

    def launch_env(self, env: Mapping[str, str]) -> dict[str, str]:
        """Add fence launcher inputs to a filtered environment, applying policy last."""
        result = dict(env)
        if self.codex_layer is not None:
            from clio_agent.runtime.sandbox_codex_probe import codex_home_dir

            # An explicit CODEX_HOME in the parent may have been filtered out.
            result["CODEX_HOME"] = str(codex_home_dir().absolute())
            if _is_mxc(self.result):
                # MXC needs the host paths before it installs the private child profile.
                for key in ("SYSTEMDRIVE", "SYSTEMROOT", *MXC_CONTAINER_ENV_KEYS):
                    if value := os.environ.get(key):
                        result[key] = value
        result.update(self.env_overlay)
        if _is_bubblewrap(self.result):
            # Codex closes ``.git`` and the like in every folder a child writes. Where one is
            # missing it makes it, and removes it again when the last child that closes it has
            # ended, by a list in its temporary folder. With a folder per conversation each had
            # a list of its own, and one child's end took another's away as it started. So all
            # use the computer's; the helper inside gives the child its own back.
            from clio_agent.runtime.net_connect import TMPDIR_VARIABLE  # noqa: PLC0415

            result[TMPDIR_VARIABLE] = result.get("TMPDIR", "")
            result["TMPDIR"] = _SHARED_TMPDIR
        return result

    def release(self) -> None:
        """Close this spawn's per-child egress channel once its child has exited (idempotent).

        Each active spawn opens a loopback listener and an accept thread. A one-shot child (a
        shell command, a document helper) releases them when it exits, or they pile up to the
        channel cap and every later child's egress loses its attribution. The
        spawn's layer in the person's Codex home goes too, and what Windows let it read.
        """
        if self.codex_layer is not None:
            self.codex_layer.release()
        if self.opened is not None:
            self.opened.release()
        child = str(self.result.details.get("net_child_id") or "")
        if child:
            from clio_agent.runtime import github_forward  # noqa: PLC0415
            from clio_agent.runtime.net_chokepoint import close_child_channel  # noqa: PLC0415

            github_forward.forget(child)

            close_child_channel(child)


#: Where every Codex on a Linux computer looks unless told otherwise, the person's included.
_SHARED_TMPDIR = "/tmp"  # noqa: S108 - a shared place is what is wanted


def _is_bubblewrap(state: SandboxResult) -> bool:
    """Whether this is Codex's Linux fence."""
    return state.active and state.mechanism == MECHANISM_CODEX and sys.platform.startswith("linux")


def no_way_around_proxy(state: SandboxResult | None) -> bool:
    """Whether a child of this fence reaches other computers only through CLIO's proxy, whatever
    it does with the proxy variables."""
    return (
        state is not None
        and state.active
        and state.details.get("net_enforcement") in NET_NO_WAY_AROUND
    )


def _sandbox_enabled(env: Optional[Mapping[str, str]] = None) -> bool:
    """Whether confinement resolution is enabled (config ``sandbox.enabled``).

    ``false`` stamps :data:`REASON_DISABLED` on the floor result (no fence resolves).
    """
    from clio_agent import conf  # noqa: PLC0415 - avoid import cycle at module load

    if env is not None:
        raw = env.get("CLIO_SANDBOX_ENABLED", "")
        if raw.strip():
            try:
                return conf.as_bool(raw)
            except ValueError:
                return True
        return True
    return conf.resolve(
        "sandbox.enabled", env="CLIO_SANDBOX_ENABLED", default=True, cast=conf.as_bool
    )


def _target_mechanism_for_platform(platform: str) -> str:
    """The mechanism that WOULD govern this platform when the primary (Codex) backend activates.

    Codex is the SOLE OS-fence backend on every platform (Seatbelt/bubblewrap on mac/Linux, a
    restricted-token/ACL fence on native Windows), so the target is always :data:`MECHANISM_CODEX`.
    """
    return MECHANISM_CODEX


def _resolve_backend(
    *,
    env: Optional[Mapping[str, str]] = None,
    platform: str = sys.platform,
    codex_detection: Any = None,
    codex_provisioned_probe: Any = None,
    landlock: Any = None,
    codex_linux_probe: Any = None,
) -> SandboxResult:
    """Resolve + ACTIVATE the confinement backend down the typed ladder (codex-primary, B-codex-5).

    Codex is the SOLE OS-fence backend and resolves FIRST on every platform (via injectable
    ``codex_detection``; win32 additionally gates on the cached ``codex_provisioned_probe`` —
    provisioned + enforcement-verified, #1026 no-false-green). When Codex is not viable the ladder
    falls, on **Linux** only, to the native **Landlock** rung → the honest **floor**; on
    win32/darwin it floors directly with the typed ``codex_*`` reason
    (``codex_not_installed`` / ``codex_version_unsupported`` / ``codex_windows_unprovisioned`` /
    ``codex_enforcement_unverified``). Every rung carries a typed reason; all probes are injectable
    so the whole selection matrix is unit-pinnable without a real fence.

    On Linux a detected codex must also launch a confined child (``codex_linux_probe``, default
    :func:`~clio_agent.runtime.sandbox_codex_probe.probe_codex_linux_fence` when detection is
    real): bubblewrap needs unprivileged user namespaces, which containers and hardened hosts
    often refuse. A refusal is ``codex_linux_fence_unavailable`` with codex's own explanation in
    ``details["codex_probe"]``, and the ladder continues to Landlock. On macOS the probe
    (:func:`~clio_agent.runtime.sandbox_codex_probe.probe_codex_macos_net`) only decides what is
    said about the network.
    """
    from clio_agent.runtime import sandbox_codex as scx  # noqa: PLC0415

    base_details: dict[str, Any] = {
        "platform": platform,
        "target_mechanism": _target_mechanism_for_platform(platform),
    }

    def floor(reason: str, **extra: Any) -> SandboxResult:
        return SandboxResult(
            mechanism=MECHANISM_NONE, active=False, reason=reason, details={**base_details, **extra}
        )

    if not _sandbox_enabled(env):
        return floor(REASON_DISABLED)

    cdet = codex_detection if codex_detection is not None else scx.detect_codex(platform=platform)
    base_details["codex"] = {
        "installed": cdet.installed,
        "binary_path": cdet.binary_path,
        "version": cdet.version,
        "source": cdet.source,
        "bundled_codex_absent": cdet.bundled_codex_absent,
    }
    codex_viable = cdet.installed and cdet.reason == scx.REASON_CODEX_DETECTED
    codex_probe_failure: dict[str, str] = {}
    if codex_viable:
        if platform.startswith("win"):  # gate on cached provision + verify (#1026 no-false-green)
            ready, creason = (
                codex_provisioned_probe()
                if codex_provisioned_probe is not None
                else scx.codex_windows_gate(
                    platform=platform, binary=cdet.binary_path, version=cdet.version
                )
            )
            if ready:
                from clio_agent.runtime.sandbox_codex_mxc import mxc_ready  # noqa: PLC0415

                base_details["codex"]["implementation"] = (
                    "mxc" if mxc_ready(cdet.binary_path, version=cdet.version) else "elevated"
                )
                if base_details["codex"]["implementation"] == "elevated":
                    base_details["codex_net"] = scx.codex_windows_net()
                return _activate_codex(cdet, base_details)
            return floor(creason)  # codex_windows_unprovisioned / codex_enforcement_unverified
        fence_probe = codex_linux_probe
        if fence_probe is None and codex_detection is None:
            from clio_agent.runtime import sandbox_codex_probe as probes  # noqa: PLC0415

            if platform.startswith("linux"):
                fence_probe = probes.probe_codex_linux_fence
            elif platform == "darwin":
                fence_probe = probes.probe_codex_macos_net
        verdict = fence_probe(cdet.binary_path) if fence_probe is not None else (True, "")
        if verdict[0]:
            # Only the real probes report a network verdict.
            if isinstance(isolated := getattr(verdict, "net_isolated", None), bool):
                base_details["codex_net"] = {"isolated": isolated, "reason": verdict[1]}
            return _activate_codex(cdet, base_details)
        codex_probe_failure = {"reason": verdict[1], "detail": getattr(verdict, "detail", "")}
        base_details["codex_probe"] = codex_probe_failure
        logger.warning(
            "codex fence unusable on this host reason=%s detail=%s",
            verdict[1],
            codex_probe_failure["detail"],
        )

    # Codex not viable → the typed skip reason (codex_not_installed / codex_version_unsupported,
    # or codex_linux_fence_unavailable when it is installed but cannot confine a child here).
    codex_skip = codex_probe_failure["reason"] if codex_probe_failure else cdet.reason
    base_details["codex_skip_reason"] = codex_skip

    # Linux fallback: the native Landlock rung → floor. (win32/darwin have no fallback rung.)
    if platform.startswith("linux"):
        probe = (
            landlock if landlock is not None else sandbox_landlock.probe_landlock(platform=platform)
        )
        base_details["landlock"] = {
            "available": probe.available,
            "abi": probe.abi,
            "reason": probe.reason,
        }
        if probe.available:
            return landlock_state(probe, base_details)
        if codex_probe_failure:
            return floor(codex_skip)
        return floor(probe.reason or codex_skip)

    return floor(codex_skip)


def landlock_state(
    probe: sandbox_landlock.LandlockProbe, base_details: Mapping[str, Any]
) -> SandboxResult:
    """The ACTIVE Landlock fence, saying what a probe child could do about the network."""
    held, reason, detail = sandbox_landlock.probe_landlock_net()
    return SandboxResult(
        mechanism=MECHANISM_LANDLOCK,
        active=True,
        reason=REASON_FENCE_ACTIVE,
        details={
            **base_details,
            "net_enforcement": (
                NET_ENFORCEMENT_PROXY_EXTERNAL if held else NET_ENFORCEMENT_ENV_COOPERATIVE
            ),
            "landlock_abi": probe.abi,
            "landlock_net": {"held": held, "reason": reason, "detail": detail},
        },
    )


def _activate_codex(det: Any, base_details: dict[str, Any]) -> SandboxResult:
    """Stamp an ACTIVE Codex write-fence result with RECORDED egress (Recipe A).

    Egress is recorded through clio's upstream chokepoint: codex's managed proxy forces the
    confined child's traffic through it, then chains to clio's per-child loopback listener
    (``allow_upstream_proxy``). MXC permits direct host loopback, so its narrower
    external-egress guarantee is recorded separately rather than claiming all
    local connections are observed.

    On macOS Seatbelt refuses every connection that leaves the computer, and the child shares
    its loopback, so that tier is ``proxy-external`` too once the probe saw the refusal. So
    are Windows' restricted accounts where setup saw a program of theirs refused both a
    connection and a name (:func:`~.sandbox_codex_probe.probe_codex_windows_net`). Linux claims ``proxy`` only when the probe proved the child's
    network namespace has no route but the managed proxy. Without that proof each is
    ``env-cooperative``.
    """
    implementation = base_details.get("codex", {}).get("implementation")
    mxc = implementation == "mxc"
    shares_loopback = base_details.get("platform") == "darwin" or implementation == "elevated"
    isolated = base_details.get("codex_net", {}).get("isolated", not shares_loopback)
    if mxc or (shares_loopback and isolated):
        net_enforcement = NET_ENFORCEMENT_PROXY_EXTERNAL
    elif not isolated:
        net_enforcement = NET_ENFORCEMENT_ENV_COOPERATIVE
    else:
        net_enforcement = NET_ENFORCEMENT_PROXY
    return SandboxResult(
        mechanism=MECHANISM_CODEX,
        active=True,
        reason=REASON_FENCE_ACTIVE,
        details={
            **base_details,
            "codex_binary": det.binary_path,
            "codex_version": det.version,
            "net_enforcement": net_enforcement,
            **(MXC_LOOPBACK_DETAILS if mxc else {}),
        },
    )


#: Per-child cache dir name under the child's write territory (write_roots[0]) when a fence is
#: ACTIVE. A real python/fastmcp MCP server writes a per-user profile cache at import time; under
#: the read-only OS fence its default location is out-of-territory, so the server would crash
#: PermissionError before serving. We redirect its cache/temp env into this dir (already-writable
#: territory — NOT a new grant), proven live for the released web MCP server (python/httpx/fastmcp).
CHILD_CACHE_DIRNAME = ".clio-child-cache"

#: The env keys whose value we point at the per-child cache dir under an active fence. General
#: (platformdirs/tempfile-based libs) PLUS the two fastmcp-specific vars: fastmcp writes
#: ``version_cache.json`` to ``settings.home`` via platformdirs' Windows API, which ``LOCALAPPDATA``
#: does NOT redirect — only ``FASTMCP_HOME`` does (proven live). ``FASTMCP_CHECK_FOR_UPDATES=off`` is
#: belt-and-suspenders (no update check → no cache write attempt at all). Set ONLY on an active
#: fence with write territory; NEVER on the floor (floor env_overlay stays byte-identical).
CHILD_CACHE_DIR_ENV_KEYS: tuple[str, ...] = (
    "LOCALAPPDATA",
    "APPDATA",
    "XDG_CACHE_HOME",
    "TEMP",
    "TMP",
    "FASTMCP_HOME",
)


def _child_cache_env(
    write_roots: Sequence[Path] | Sequence[str],
    *,
    state: SandboxResult,
    profile: Profile,
    own: Path | None = None,
) -> dict[str, str]:
    """Cache/temp env redirect for a confined child (active fence + write territory only).

    Points the child's profile-cache / temp env vars (:data:`CHILD_CACHE_DIR_ENV_KEYS`) at a
    per-child cache dir under ``write_roots[0]`` — the child's ALREADY-writable territory, never a
    new grant — plus ``FASTMCP_CHECK_FOR_UPDATES=off``. Without it a real python/fastmcp MCP server
    crashes ``PermissionError`` writing its profile cache under the read-only fence (proven live).
    ``own`` is the folder of a child that may not write the workspace's cache dir.

    Returns an empty overlay when there is no write territory. Dir creation is best-effort: an
    ``OSError`` is logged with a typed reason and the redirect is skipped (never breaks the spawn —
    the child may still crash, but loudly at its own layer, never silently swallowed here).
    """
    if not write_roots:
        return {}
    # Landlock ABI 1 cannot grant REFER. Redirecting TMP/XDG_CACHE_HOME into one
    # synthetic child directory makes uv stage packages in one subdirectory and
    # atomically rename them into another; the kernel then rejects that legitimate
    # in-territory rename with EXDEV. This is the common Ubuntu 22.04 / HPC-kernel
    # case (including Ares). Fleet territory already grants /tmp, CLIO's cache,
    # and the uv/clio-kit platform cache directories, so keep their native paths
    # on ABI 1 and redirect only FastMCP's otherwise-uncovered home into CLIO's
    # granted cache. The write fence remains active; no new writable root is added.
    if (
        own is None
        and state.mechanism == MECHANISM_LANDLOCK
        and int(state.details.get("landlock_abi") or 0) < 2
        and profile == PROFILE_FLEET
    ):
        fastmcp_home = paths.user_cache_dir() / "fastmcp-child"
        try:
            fastmcp_home.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "sandbox child-cache redirect skipped reason=child_cache_dir_create_failed "
                "dir=%s error=%s: %s",
                fastmcp_home,
                type(exc).__name__,
                exc,
            )
            return {"FASTMCP_CHECK_FOR_UPDATES": "off"}
        return {
            "FASTMCP_HOME": str(fastmcp_home),
            "FASTMCP_CHECK_FOR_UPDATES": "off",
        }
    cache_dir = own or paths.workspace_cache_dir(str(write_roots[0]))
    try:
        cache_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        logger.warning(
            "sandbox child-cache redirect skipped reason=child_cache_dir_create_failed "
            "dir=%s error=%s: %s",
            cache_dir,
            type(exc).__name__,
            exc,
        )
        return {}
    target = str(cache_dir)
    redirected = CHILD_CACHE_DIR_ENV_KEYS
    if _is_mxc(state):
        # MXC creates its own package profile and private TEMP. Repointing
        # LOCALAPPDATA before that bootstrap leaves Packages/.../AC/Temp absent,
        # breaking nested uv workers with Windows errors 3 and 267. They are set
        # inside the container instead (_mxc_container_env).
        redirected = tuple(
            key for key in redirected if key not in {"LOCALAPPDATA", "APPDATA", "TEMP", "TMP"}
        )
    overlay: dict[str, str] = dict.fromkeys(redirected, target)
    if own is not None and not _is_mxc(state):
        overlay["TMPDIR"] = target  # the person's own, which this child may not write
    overlay["XDG_DATA_HOME"] = str(cache_dir / "xdg" / "data")
    overlay["XDG_STATE_HOME"] = str(cache_dir / "xdg" / "state")
    overlay["FASTMCP_CHECK_FOR_UPDATES"] = "off"
    # A deep cache dir leaves no room for a unix socket under TEMP/TMP (ssh ControlMaster,
    # munge, multiprocessing); a short /tmp alias leads to the same folder.
    from clio_agent.runtime.session_scratch import socket_safe_temp  # noqa: PLC0415

    overlay.update(socket_safe_temp(overlay))
    return overlay


#: The variables Codex's MXC container replaces with its per-launch ``AC`` profile, which the
#: fence does not grant and which is discarded on the next launch. ``APPDATA`` and
#: ``USERPROFILE`` are not among them: MXC keeps the real roaming folder and user profile so
#: confined children read existing home configs and sign-ins without writing.
MXC_CONTAINER_ENV_KEYS: tuple[str, ...] = ("LOCALAPPDATA", "TEMP", "TMP")
MXC_HOME_STATE_ENV = "CLIO_FENCE_HOME_STATE"
MXC_HOME_EXCLUDED_ENV = "CLIO_FENCE_HOME_EXCLUDED"
_CONTAINER_ENV_SHIM = Path(__file__).with_name("fence_container_env.py")


def _is_mxc(state: SandboxResult) -> bool:
    return (
        state.mechanism == MECHANISM_CODEX
        and state.details.get("codex", {}).get("implementation") == "mxc"
    )


def _mxc_container_env(
    write_roots: Sequence[Path] | Sequence[str],
    *,
    state: SandboxResult,
    chosen: Optional[Mapping[str, str]] = None,
    own: Path | None = None,
) -> dict[str, str]:
    """``LOCALAPPDATA``/``TEMP``/``TMP``, ``CLIO_FENCE_HOME_STATE``,
    ``CLIO_FENCE_HOME_EXCLUDED``, and the person's PowerShell policy (:mod:`fence_powershell`)
    for inside the MXC container, else empty.

    They point at the child's cache folder (``own``, or ``paths.workspace_cache_dir`` of its
    first root): granted, under ``CLIO_AGENT_HOME`` and the same on every launch. ``USERPROFILE`` stays on
    the real user profile while ``CLIO_FENCE_HOME_STATE`` backs dot-folder runtime state for
    Python tools via :mod:`_fence_site`, with secret/blocked exclusions passed in
    ``CLIO_FENCE_HOME_EXCLUDED`` from :func:`read_rules.overlay_excluded_paths`. ``chosen``
    carries values the caller picked in granted territory (the shell's session scratch
    ``TEMP``), which win. Empty when the cache folder is not in the child's write territory
    (MXC's profile stays).
    """

    if not write_roots or not _is_mxc(state):
        return {}
    cache_dir = own or paths.workspace_cache_dir(str(write_roots[0]))

    def _key(path: Path | str) -> str:
        return os.path.normcase(os.path.abspath(str(path)))

    target = _key(cache_dir)
    granted = any(
        target == root or target.startswith(root.rstrip("\\/") + os.sep)
        for root in (_key(item) for item in write_roots)
    )
    if not granted:
        logger.warning(
            "sandbox container env skipped reason=cache_dir_not_granted dir=%s", cache_dir
        )
        return {}
    temp = cache_dir / "Temp"
    home_state = cache_dir / "home-state"
    for folder in (temp, home_state):
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            logger.warning(
                "sandbox container env skipped reason=child_cache_dir_create_failed "
                "dir=%s error=%s: %s",
                folder,
                type(exc).__name__,
                exc,
            )
            return {}
    excluded = [str(path) for path in read_rules.overlay_excluded_paths()]
    environment = {
        "LOCALAPPDATA": str(cache_dir),
        "TEMP": str(temp),
        "TMP": str(temp),
        MXC_HOME_STATE_ENV: str(home_state),
        MXC_HOME_EXCLUDED_ENV: json.dumps(excluded, separators=(",", ":")),
    }
    environment.update(
        {key: value for key, value in (chosen or {}).items() if key in MXC_CONTAINER_ENV_KEYS}
    )
    return environment | execution_policy_env()


def _with_container_env(
    command: str, args: Sequence[str], environment: Mapping[str, str]
) -> tuple[str, list[str]]:
    """``(command, args)`` run through :mod:`fence_container_env` with ``environment`` set.

    The child gets the command line ``subprocess`` would give it unfenced.
    """

    line = subprocess.list2cmdline([command, *args])
    return sys.executable, [
        "-I",
        "-S",
        "-B",
        str(_CONTAINER_ENV_SHIM),
        json.dumps(dict(environment), separators=(",", ":")),
        line,
    ]


class SandboxCompositionError(RuntimeError):
    """A fence prefix could not be composed at spawn time — typed, loud (no silent hole)."""


class SignInNotAloneError(SandboxCompositionError):
    """A plugin's program reads a sign-in, and here others could read it with it."""

    def __init__(self, message: str, state: SandboxResult) -> None:
        super().__init__(message)
        self.state = state


def _landlock_reads(
    spec: read_rules.FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], *, own: bool
) -> tuple[landlock_exec.Reads, bool]:
    """What the Landlock shim is told to let a child read, and whether that is all of ``spec``.

    Landlock cannot deny a folder under an allowed one, so a write territory that holds a
    protected folder is allowed entry by entry, and what the child then creates at its top
    is not readable. A child with a profile of its own (``own``) takes that; an ordinary one
    keeps reading what it may write, the rest stays closed, and its record says so. A socket
    is not read but connected to, which the network's side closes.
    """
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    writes = [Path(root).expanduser().resolve() for root in write_roots]
    denied = list(dict.fromkeys((*spec.denied, *spec.closes(storage_access_roots()[1]))))
    denied = [path for path in denied if not path.is_socket()]
    left = [] if own else [p for p in denied if any(p.is_relative_to(root) for root in writes)]
    denied = [path for path in denied if path not in left]
    roots = [
        root
        for root in (*spec.roots, *(str(root) for root in writes))
        if not any(Path(root).resolve().is_relative_to(path) for path in denied)
        or any(Path(root).resolve().is_relative_to(path) for path in spec.reopened)
    ]
    return landlock_exec.Reads(
        denied=tuple(str(path) for path in denied),
        roots=tuple(dict.fromkeys((*roots, *spec.reopened))),
        strict=not spec.anywhere,
        names=not own and spec.anywhere,
    ), not left


def _without_open_keys(spec: read_rules.FenceReadSpec) -> read_rules.FenceReadSpec:
    """``spec`` with each sign-in folder that has a readable file in it, such as
    ``~/.ssh/config``, closed entry by entry.

    Codex on Linux cannot open one file in a closed folder, and Landlock inside it would also
    keep a long-running child from every new folder beside the closed one, in the home folder.
    So a key made while a child runs is closed to the next one.
    """
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415

    opened = [Path(path) for path in spec.reopened]
    files = [path for path in opened if not path.is_dir()]
    denied: list[Path] = []
    split: list[Path] = []
    for folder in spec.denied:
        if any(f.is_relative_to(folder) for f in files) and sign_in_at(folder) is not None:
            inside = [str(path) for path in opened if path.is_relative_to(folder)]
            denied += read_rules.closed_entries(folder, inside)
            split.append(folder)
        else:
            denied.append(folder)
    kept = [p for p in opened if not any(p.is_relative_to(folder) for folder in split)]
    return replace(spec, denied=tuple(denied), reopened=tuple(map(str, kept)))


def _linux_reads(
    spec: read_rules.FenceReadSpec, write_roots: Sequence[Path] | Sequence[str], *, own: bool
) -> tuple[read_rules.FenceReadSpec, list[str], bool]:
    """``(spec, prefix, enforced)`` of a Codex spawn on Linux that reopens a denied folder.

    Codex denies a folder whole, which holds while CLIO replaces the files in it, but can
    only bind a folder reopened inside as writable. ``prefix`` runs the child behind Landlock
    in Codex's fence, which allows writing the child's own territory and nothing else. A
    child with a :class:`ReadProfile` (``own``) also gets its read list there.

    A single file cannot be bound that way: the folder that holds it is then left to
    Landlock's read list alone. Where the writable territory holds the denied folder, that list
    cannot be applied: the folder with the opened file is denied entry by entry, and only that
    one. Without a Landlock that lets files move between folders, every folder with something
    open in it is. A file CLIO then replaces in such a folder is readable, so the spawn is not
    ``enforced``.

    The program Codex starts a child with is reopened too when the Codex home is closed
    (:func:`.sandbox_codex_probe.codex_helper_folders`). The home stays closed as a folder,
    not by the names of its secrets: Codex replaces ``auth.json`` and adds files.
    """
    from clio_agent.runtime.sandbox_codex_probe import codex_helper_folders  # noqa: PLC0415

    helper = [
        str(folder)
        for folder in codex_helper_folders()
        if any(folder.is_relative_to(path) for path in spec.denied)
    ]
    if not own:
        spec = _without_open_keys(spec)
    spec = replace(spec, reopened=(*spec.reopened, *helper))
    if not spec.reopened:
        return spec, [], True
    probe = sandbox_landlock.probe_landlock()
    opened = [Path(path) for path in spec.reopened]
    files = [path for path in opened if not path.is_dir()]
    if probe.available and (probe.refer_supported or own):
        reads, whole = _landlock_reads(spec, write_roots, own=own)
        if whole or not files:
            denied = [d for d in spec.denied if not any(file.is_relative_to(d) for file in files)]
            return (
                replace(spec, denied=tuple(denied)),
                sandbox_landlock.landlock_shim_prefix(
                    write_roots, reads=reads if own or files else None
                ),
                True,
            )
        holding = [d for d in spec.denied if any(file.is_relative_to(d) for file in files)]
        others = [d for d in spec.denied if d not in holding]
        entries = [e for d in holding for e in read_rules.closed_entries(d, spec.reopened)]
        return (
            replace(
                spec,
                denied=tuple(dict.fromkeys((*others, *entries))),
                reopened=tuple(
                    str(path) for path in opened if any(path.is_relative_to(d) for d in others)
                ),
                handed=(*spec.handed, *holding),
            ),
            sandbox_landlock.landlock_shim_prefix(write_roots),
            False,
        )
    if own:
        # The caller is told; what it asked to keep readable stays so.
        asked = [path for path in opened if str(path) not in helper]
        denied = [d for d in spec.denied if not any(path.is_relative_to(d) for path in asked)]
        inside: Sequence[str] = helper
    else:
        denied, inside = list(spec.denied), spec.reopened
    entries = [entry for path in denied for entry in read_rules.closed_entries(path, inside)]
    # A Block rule closes its folder in Codex's profile too, where it would hide the opened one.
    split = [d for d in denied if any(Path(path).is_relative_to(d) for path in inside)]
    handed = (*spec.handed, *split)
    return replace(spec, denied=tuple(entries), reopened=(), handed=handed), [], False


def _compose_fence_prefix(
    state: SandboxResult,
    profile: Profile,
    command: str,
    args: list[str],
    write_roots: Sequence[Path] | Sequence[str],
    *,
    proxy_port: Optional[int] = None,
    cwd: Path | str | None = None,
    reads: read_rules.FenceReadSpec,
    own_reads: bool = False,
) -> tuple[str, list[str], bool]:
    """Compose the active fence's argv prefix around ``(command, args)`` (B-codex / Landlock).

    Per active mechanism: Codex delegates to :func:`sandbox_codex.compose_codex_spawn`; Landlock
    prepends its ``landlock_exec`` shim. Any failure raises :class:`SandboxCompositionError` so the
    spawn fails loud, never unconfined. ``profile``/``proxy_port`` are accepted for seam parity but
    are not consumed by the surviving backends (Codex/Landlock derive everything from the roots).
    ``reads`` is what the child may read, ``own_reads`` whether a :class:`ReadProfile` said so.
    The last value returned is whether this composition applies it.
    """
    mechanism = state.mechanism
    roots: list[str] = [str(r) for r in write_roots]
    try:
        if mechanism == MECHANISM_CODEX:
            from clio_agent.runtime import sandbox_codex  # noqa: PLC0415

            enforced = True
            if sys.platform.startswith("linux"):
                reads, inner, enforced = _linux_reads(reads, roots, own=own_reads)
                if inner:
                    command, args = inner[0], [*inner[1:], command, *args]
            binary = str(state.details.get("codex_binary") or sandbox_codex.CODEX_BINARY_NAME)
            fenced = sandbox_codex.compose_codex_spawn(
                roots,
                command,
                args,
                binary=binary,
                version=str(state.details.get("codex_version", "")),
                cwd=cwd,
                windows_sandbox=str(state.details.get("codex", {}).get("implementation", "")),
                read_spec=reads,
            )
            return *fenced, enforced
        if mechanism == MECHANISM_LANDLOCK:
            allowed, whole = _landlock_reads(reads, roots, own=own_reads)
            held = no_way_around_proxy(state)
            network = (
                sandbox_landlock.network_policy(roots, reads.denied, reads.reopened)
                if held
                else None
            )
            prefix = sandbox_landlock.landlock_shim_prefix(roots, network=network, reads=allowed)
            return prefix[0], [*prefix[1:], command, *args], whole
    except Exception as exc:  # noqa: BLE001 — re-raised typed; a fence hole must never be silent
        raise SandboxCompositionError(
            f"fence composition failed mechanism={mechanism} reason={type(exc).__name__}: {exc}"
        ) from exc
    raise SandboxCompositionError(f"unknown active mechanism for composition: {mechanism}")


#: Why a plugin's program that needs a sign-in was not started.
REASON_SIGN_IN_NEEDS_CONTAINER = "sign_in_needs_container"


def _keep_sign_ins_apart(
    state: SandboxResult,
    command: str,
    handed: Sequence[Path],
    profile: read_rules.ReadProfile | None,
) -> None:
    """Refuse to start a plugin's program with a sign-in under Windows' sandbox accounts.

    What is opened to one program there is open to every other of them, the agent's commands
    among them. Only a container reads alone, and this program does not run in one.
    """
    from clio_agent.runtime.clear_secrets import plugin_data_root  # noqa: PLC0415 - cycle
    from clio_agent.runtime.sign_ins import sign_in_at  # noqa: PLC0415 - import cycle

    data = plugin_data_root().resolve()
    given = [Path(path).resolve() for path in handed]
    for root in profile.roots if profile else ():  # a worker is given its data as a root
        if (path := Path(root).resolve()).is_relative_to(data):
            given.append(path)
    secrets = [Path(root).resolve() for root in read_rules.secret_roots()]
    held = [
        path
        for path in given
        if path.exists()
        and (
            sign_in_at(path) is not None
            or any(path.is_relative_to(s) or s.is_relative_to(path) for s in secrets if s.exists())
        )
    ]
    if held:
        why = str(state.details.get("container_detail") or state.details.get("container") or "")
        raise SignInNotAloneError(
            f"{Path(command).name} was not started: it reads a sign-in, which on this computer "
            "only a program in a Windows container of its own may, and it does not run in one "
            f"({why}). reason={REASON_SIGN_IN_NEEDS_CONTAINER}",
            state,
        )


def _contained(
    state: SandboxResult,
    profile: read_rules.ReadProfile,
    roots: Sequence[str],
    command: str,
    args: Sequence[str],
    handed: Sequence[Path],
    reads: read_rules.FenceReadSpec,
    cache: Path,
) -> tuple[SandboxResult, windows_containers.Plan | None, read_rules.FenceReadSpec]:
    """``state`` as this child's, what its container is given, and what it then reads.

    Without a plan the child stays in Codex's fence; ``container`` in its record says why.
    ``cache`` is where its temporary and profile folders are (:func:`_child_cache_env`). Only a
    folder that is there can be opened to it, so it is made first.
    """
    if not windows_containers.usable(state.details):
        reason = str((state.details.get(windows_containers.KEY) or {}).get("state") or "")
        return replace(state, details={**state.details, "container": reason}), None, reads
    if profile.writes is not None:
        roots = [str(root) for root in profile.writes]
    try:
        cache.mkdir(parents=True, exist_ok=True)
        roots = [*roots, str(cache)]
    except OSError as exc:
        logger.warning("sandbox container without a cache folder dir=%s error=%r", cache, exc)
    listed = read_rules.profile_read_spec(replace(profile, strict=True), roots, command)
    # What is handed to it is closed to all others, and a sign-in it keeps in its data as well.
    its = [Path(folder).resolve() for folder in handed if Path(folder).exists()]
    listed = replace(
        listed,
        roots=(*listed.roots, *map(str, its)),
        denied=tuple(p for p in listed.denied if not any(p.is_relative_to(one) for one in its)),
    )
    try:
        wanted = windows_containers.plan(listed, roots)
        windows_containers.give(wanted, tuple(dict.fromkeys((*listed.handed, *handed))))
        line = profile.line or (command, *args)
        settings = windows_containers.settings_for(line, wanted.capabilities)
    except windows_containers.NotExpressible as exc:
        logger.warning("plugin process not in a container reason=%s: %s", exc.reason, exc)
        kept = {**state.details, "container": str(exc.reason), "container_detail": str(exc)}
        return replace(state, details=kept), None, reads
    # Windows gives it no network, so its one way out is the pipe to its channel.
    own = {"container": str(windows_containers.Containers.usable)}
    own["net_enforcement"] = NET_ENFORCEMENT_PROXY
    wanted = replace(wanted, settings=settings)
    return replace(state, details={**state.details, **own}), wanted, listed


# The single spawn-composition point.
def wrap_confined(
    command: str,
    args: Sequence[str],
    *,
    write_roots: Sequence[Path] | Sequence[str] = (),
    net_policy: NetPolicy = NET_ALLOW_RECORD,
    profile: Profile,
    pdeathsig: bool = False,
    state: Optional[SandboxResult] = None,
    cwd: Path | str | None = None,
    egress_root: Path | str | None = None,
    container_env: Optional[Mapping[str, str]] = None,
    read_profile: read_rules.ReadProfile | None = None,
    forward: Sequence[tuple[str, int]] = (),
    asks: bool = False,
    handed: Sequence[Path] = (),
    cache: Path | None = None,
    runs_from: Sequence[Path] = (),
    github: bool = False,
    of_plugin: bool = False,
    container: read_rules.ReadProfile | None = None,
    ports: Sequence[int] = (),
) -> ConfinedSpawn:
    """Compose the confined spawn plan for a resolved ``(command, args)`` (#975/#976).

    THE single argv-composition owner (#974.5). On the floor the argv is byte-identical to the
    input (only ``pdeathsig`` where requested); on an ACTIVE backend the fence prefix composes
    INNER and ``pdeathsig`` stays OUTERMOST — ``pdeathsig( fence( argv ) )``. ``command``/``args``
    MUST be the FINAL resolved argv (wrap AFTER spawn-diet); ``write_roots`` is the writable
    territory. ``cwd`` preserves a caller's validated directory through the fence wrapper.
    ``state`` defaults to :func:`current_state`, else a :data:`REASON_NOT_INSTALLED`
    floor; a fence that cannot compose RAISES (typed), never spawning unconfined.
    ``cwd`` selects the command directory without adding or reordering permission grants.
    ``egress_root`` is the workspace the child's network egress belongs to (deny mode and
    approvals are per workspace); without it the first write root is used.
    ``container_env`` names ``TEMP``/``TMP``/``LOCALAPPDATA`` values the caller chose in
    granted territory; on Windows' MXC fence they are set inside the container, where MXC
    would otherwise replace them (:func:`_mxc_container_env`). Elsewhere it is unused.
    ``read_profile`` limits what the child reads beyond the person's read rules
    (:mod:`.read_profiles`). A spawn whose fence cannot apply it is still returned, with
    ``reads_enforced`` false: the caller decides whether such a child may run.
    ``forward`` names services on this computer or its network, by host and port, that this
    child reaches at their own address (:mod:`.fence_forward`); the proxy still decides.
    ``asks`` says that somebody answers for any host this child tries
    (:func:`.net_child_hosts.restrict_child_hosts`): on Linux its clients then reach CLIO's proxy
    for hosts of this computer and its network too, which Codex's would refuse unseen.
    ``handed`` are folders of stored secrets that this child reads and no other
    (:mod:`.clear_secrets`); a child with a ``read_profile`` is given none.
    ``cache`` is a folder inside ``write_roots`` for the child's cache and temporary files, for a
    child whose roots leave out the workspace's cache folder: packages look for one as they load.
    ``runs_from`` are the folders the child's program is in. They are readable by the rules
    already; on Windows each is opened to the sandbox's accounts by itself
    (:mod:`.windows_read_access`).
    ``github`` is a child that runs what the agent writes: its ``gh`` and Git use the GitHub
    accounts CLIO keeps (:mod:`.github_forward`). Any other child without a ``read_profile``
    has the person's own ``gh`` sign-in that way, whose file no fence lets it read.
    ``of_plugin`` is a plugin's server or hook: the person's yes to a read of their keys and
    sign-ins (:mod:`.sign_ins`) is about the agent, and opens none to it.
    ``container`` is what such a child reads in a Windows container of its own, and writes beside
    ``handed`` (:mod:`.windows_containers`); ``ports`` are CLIO's it reaches there beside its
    proxy's. Where it does not run in one, and on every other system, they say nothing.
    """
    resolved_state = state or current_state()
    if resolved_state is None:
        resolved_state = SandboxResult(
            mechanism=MECHANISM_NONE,
            active=False,
            reason=REASON_NOT_INSTALLED,
            details={"platform": sys.platform},
        )

    cmd: str = command
    roots = [str(root) for root in write_roots]
    reads = (
        read_rules.profile_read_spec(read_profile, roots, command)
        if read_profile is not None
        else read_rules.fence_read_spec(
            profile, roots, command, args, handed=handed, of_plugin=of_plugin
        )
    )
    contained: windows_containers.Plan | None = None
    if resolved_state.active and windows_read_access.used_by(resolved_state.details):
        inside = read_profile if read_profile and read_profile.contained else container
        if inside is not None:
            resolved_state, contained, reads = _contained(
                *(resolved_state, inside, roots, command, args, handed, reads),
                cache or paths.workspace_cache_dir(roots[0]),
            )
        if contained is None:
            if of_plugin or inside is not None:
                _keep_sign_ins_apart(resolved_state, command, handed, inside)
            reads = windows_read_access.same_for_all(reads)
    reads_enforced = False

    from clio_agent.runtime.storage_access import require_storage_fence  # noqa: PLC0415

    try:
        require_storage_fence(
            resolved_state.mechanism,
            resolved_state.active,
            tuple(Path(root) for root in write_roots),
            reads_enforced=resolved_state.mechanism == MECHANISM_LANDLOCK
            and _landlock_reads(reads, roots, own=read_profile is not None)[1],
        )
    except PermissionError as exc:
        raise SandboxCompositionError(str(exc)) from exc
    arg_list: list[str] = list(args)
    env_overlay: dict[str, str] = {}
    # Distributor OAuth secrets belong only to the trusted setup owner.
    for key in ("CLIO_STORAGE_GOOGLE_CLIENT_SECRET", "CLIO_STORAGE_GLOBUS_CLIENT_SECRET"):
        if key in os.environ:
            env_overlay[key] = ""
    popen_kwargs: dict[str, Any] = {}
    net_child_id = ""
    codex_layer: LayerHold | None = None
    opened: windows_read_access.OpenedReads | None = None
    # Active backend: fence prefix INNER (pdeathsig outermost below). Every active backend opens a
    # per-child egress channel. For codex this is Recipe A: the proxy overlay lands on the spawned
    # process — which IS the codex PARENT — and codex chains its managed child proxy to clio's
    # per-child loopback listener (attribution preserved: one spawn = one child = one port).
    if resolved_state.active and resolved_state.mechanism != MECHANISM_NONE:
        proxy_port: Optional[int] = None
        from clio_agent.runtime import sandbox_net  # noqa: PLC0415 - B4 egress-wiring sibling

        net_child_id, proxy_port, net_env = sandbox_net.open_child_egress(
            resolved_state, write_roots, workspace_root=egress_root
        )
        env_overlay.update(net_env)
        # Redirect the confined child's profile-cache / temp writes into its granted write
        # territory (write_roots[0]) so a real python/fastmcp MCP server does not crash
        # PermissionError writing its cache under the read-only fence. Active fence + write
        # territory ONLY — empty on the floor (env_overlay stays byte-identical there).
        env_overlay.update(
            _child_cache_env(write_roots, state=resolved_state, profile=profile, own=cache)
        )
        if resolved_state.mechanism == MECHANISM_CODEX and contained is None:
            from clio_agent.runtime.sandbox_codex_probe import codex_home_env  # noqa: PLC0415

            # Codex must read its -p layer from the home CLIO wrote it to.
            env_overlay.update(codex_home_env())
        from clio_agent.runtime.fence_forward import wrap_forwarding  # noqa: PLC0415

        if read_profile is None:
            from clio_agent.runtime import github_forward  # noqa: PLC0415 - import cycle

            github_env = github_forward.route(
                net_child_id,
                agent=github,
                own_git=not of_plugin and github_forward.may_use_own_git(),
            )
            env_overlay.update(github_env)
            net_env = {**net_env, **github_env}
        # UDP_PROXY: an in-fence SOCKS5 UDP endpoint. Linux fence: declared raw TCP via the relay.
        # The Landlock rung lets a held child make no UDP socket, so it is given none.
        held = resolved_state.mechanism == MECHANISM_LANDLOCK and no_way_around_proxy(
            resolved_state
        )
        cmd, arg_list = sandbox_net.wrap_udp_proxy(
            cmd, arg_list, net_env, udp=not held, always=_is_bubblewrap(resolved_state)
        )
        cmd, arg_list, forward_env = wrap_forwarding(cmd, arg_list, net_env, forward, asks)
        env_overlay.update(forward_env)
        container_env = _mxc_container_env(
            write_roots, state=resolved_state, chosen=container_env, own=cache
        )
        if _is_mxc(resolved_state):
            container_env = {**container_env, **sandbox_net.container_proxy_env(net_env)}
        firewalled = resolved_state.details.get("codex_net", {}).get("firewalled") is True
        if container_env or (firewalled and contained is None):
            cmd, arg_list = _with_container_env(cmd, arg_list, container_env)
        if resolved_state.mechanism == MECHANISM_CODEX and sys.platform == "darwin":
            cmd, arg_list = sandbox_net.with_channel_env(cmd, arg_list, net_env)
        if contained is not None:
            cmd, arg_list = windows_containers.command(
                contained.capabilities, [cmd, *arg_list], ports=(proxy_port or 0, *ports)
            )
            env_overlay.update(contained.settings)
            reads_enforced = True
        else:
            cmd, arg_list, reads_enforced = _compose_fence_prefix(
                resolved_state,
                profile,
                cmd,
                arg_list,
                write_roots,
                proxy_port=proxy_port,
                cwd=cwd,
                reads=reads,
                own_reads=read_profile is not None,
            )
        if resolved_state.mechanism == MECHANISM_CODEX and contained is None:
            codex_layer = layer_hold(arg_list)
            if windows_read_access.used_by(resolved_state.details):
                opened = windows_read_access.open_for_child(reads, roots, runs_from=runs_from)

    elif github:
        from clio_agent.runtime import github_forward  # noqa: PLC0415 - import cycle

        cmd, arg_list, github_env, net_child_id = github_forward.without_fence(
            cmd, arg_list, egress_root
        )
        env_overlay.update(github_env)

    # pdeathsig OUTERMOST (#974.5): the argv-prefix helper folds in last (passthrough sans setpriv).
    if pdeathsig:
        from clio_agent.tools.mcp_config import pdeathsig_wrapped_command  # noqa: PLC0415 - cycle

        cmd, arg_list = pdeathsig_wrapped_command(cmd, arg_list)

    per_call = replace(
        resolved_state,
        details={
            **resolved_state.details,
            "profile": profile,
            "net_policy": net_policy,
            "pdeathsig": pdeathsig,
            "write_roots": [str(r) for r in (contained.writes if contained else write_roots)],
            # B4: the per-child egress channel id (empty on the floor) — so a caller can close it.
            "net_child_id": net_child_id,
            **read_rules.fence_detail(reads, enforced=reads_enforced),
            # What opening its reads took on Windows, and how many access entries were made.
            **(
                {"reads_opened_ms": opened.ms, "reads_opened": opened.entries}
                if opened is not None
                else {}
            ),
            **(
                {windows_read_access.REASON_READ_NOT_OPENED: list(opened.failed)}
                if opened is not None and opened.failed
                else {}
            ),
        },
    )
    return ConfinedSpawn(
        command=cmd,
        args=arg_list,
        env_overlay=env_overlay,
        popen_kwargs=popen_kwargs,
        result=per_call,
        codex_layer=codex_layer,
        opened=opened,
    )


# The resolved backend for THIS process, cached at install (cf. process_tree.child_reaper_status).
_STATE: SandboxResult | None = None


def install_sandbox(*, env: Optional[Mapping[str, str]] = None) -> SandboxResult:
    """Resolve + cache the confinement backend for this process (call at server boot).

    Mirrors :func:`clio_agent.runtime.process_tree.install_child_reaper`. Recomputes the ladder
    each call (cheap probes) and caches it for :func:`current_state`. Missing/broken host tooling
    never raises (a locked-down host still boots), but a *malformed config value* DOES raise, like
    every config knob (a typo fails boot loud).
    """
    global _STATE
    if sys.platform == "win32":
        from clio_agent.runtime.sandbox_codex import (
            migrate_windows_tool_cache_acls,  # noqa: PLC0415
        )

        migrate_windows_tool_cache_acls()
    result = _resolve_backend(env=env)
    if result.active and windows_read_access.used_by(result.details):
        # The programs of this fence have the person's logon session, which opens CLIO's process.
        own = {
            windows_own_memory.KEY: windows_own_memory.close_own_memory().to_dict(),
            windows_containers.KEY: windows_containers.check(),
        }
        result = replace(result, details={**result.details, **own})
    _STATE = result
    logger.info(
        "sandbox resolved mechanism=%s active=%s reason=%s target=%s",
        result.mechanism,
        result.active,
        result.reason,
        result.details.get("target_mechanism"),
    )
    return result


def fence_enforced() -> bool:
    """Whether this host's sandbox enforces the write fence (an active backend), so a
    child's writes are confined to the territory it is given."""

    state = current_state()
    return state is not None and state.active and state.mechanism != MECHANISM_NONE


def current_state() -> SandboxResult | None:
    """Return the confinement state resolved in THIS process, or ``None`` if never installed."""
    return _STATE


#: Typed reason logged when the ladder is force-re-resolved by a live setup run rather than the
#: normal boot resolve (distinguishes the two call sites in the trace/log).
REASON_RERESOLVED_AFTER_SETUP = "sandbox_reresolved_after_setup"


def reresolve_after_setup(*, env: Optional[Mapping[str, str]] = None) -> SandboxResult:
    """Force a fresh backend resolve after a live ``clio sandbox setup`` run (desktop trigger).

    :func:`install_sandbox` caches ``_STATE`` at boot; the desktop's "Set up protected execution"
    button provisions the Codex Windows fence and then needs the doctor row to reflect that
    IMMEDIATELY, not on the next server restart. This is a thin explicit hook — not a second
    resolve path — around :func:`install_sandbox`, kept as its own named function (rather than
    callers reaching for ``install_sandbox`` directly) so a setup-triggered re-resolve is
    distinguishable from the boot resolve in the log via :data:`REASON_RERESOLVED_AFTER_SETUP`.
    """
    result = install_sandbox(env=env)
    logger.info(
        "sandbox re-resolved reason=%s mechanism=%s active=%s row_reason=%s",
        REASON_RERESOLVED_AFTER_SETUP,
        result.mechanism,
        result.active,
        result.reason,
    )
    return result


#: Typed reason: a fence just activated but an MCP tool fleet already spawned BEFORE that
#: activation is not covered by it until CLIO restarts (desktop setup flow, gact/sandbox_setup.py
#: — the stdio children it already spawned keep running outside the just-provisioned fence).
REASON_FENCE_PENDING_RESTART = "sandbox_fence_pending_restart"

#: Sticky for the process lifetime once set: only a restart actually re-spawns the fleet under a
#: newly active fence, so this is never cleared by a later resolve.
_FENCE_PENDING_RESTART = False


def mark_fence_pending_restart() -> None:
    """Record that a just-activated fence does not cover an already-spawned MCP fleet.

    Called by the desktop's "Set up protected execution" flow (``gact/sandbox_setup.py``) when a
    fence transitions inactive -> active while THIS process already has a live, unfenced tool
    fleet. :func:`~clio_agent.runtime.sandbox_doctor.probe_sandbox` reads this flag so the doctor
    row — and therefore both ``GET /v1/system/sandbox`` and ``GET /v1/health`` — reports the SAME
    honest DEGRADED verdict instead of a false READY (no-silent-fallback).
    """
    global _FENCE_PENDING_RESTART
    _FENCE_PENDING_RESTART = True
    logger.warning(
        "sandbox fence activated with an already-running unfenced MCP fleet reason=%s",
        REASON_FENCE_PENDING_RESTART,
    )


def fence_pending_restart() -> bool:
    """Whether :func:`mark_fence_pending_restart` has fired in this process."""
    return _FENCE_PENDING_RESTART


# Doctor probe: the ``sandbox`` row lives in the sandbox_doctor sibling (ratchet); re-exported
# on first use. Importing the doctor pulls in config, the LM factory and the A2UI schemas
# (about 0.55 s), which a tool server confining its first command paid on the call (2026-11).
_DOCTOR_EXPORTS = frozenset({"emit_boot_state_event", "probe_sandbox"})


def __getattr__(name: str) -> Any:
    if name in _DOCTOR_EXPORTS:
        from clio_agent.runtime import sandbox_doctor  # noqa: PLC0415

        return getattr(sandbox_doctor, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "MECHANISM_LANDLOCK",
    "MECHANISM_CODEX",
    "MECHANISM_NONE",
    "KNOWN_MECHANISMS",
    "REASON_KERNEL_TOO_OLD",
    "REASON_LANDLOCK_UNAVAILABLE",
    "REASON_LANDLOCK_DEFERRED",
    "REASON_DISABLED",
    "REASON_NOT_INSTALLED",
    "REASON_FENCE_ACTIVE",
    "NET_ENFORCEMENT_PROXY",
    "NET_ENFORCEMENT_PROXY_EXTERNAL",
    "NET_ENFORCEMENT_ENV_COOPERATIVE",
    "NET_NO_WAY_AROUND",
    "no_way_around_proxy",
    "CHILD_CACHE_DIRNAME",
    "CHILD_CACHE_DIR_ENV_KEYS",
    "PROFILE_FLEET",
    "PROFILE_SHELL",
    "NET_ALLOW_RECORD",
    "NET_DENY",
    "CONFINEMENT_WRAPPED",
    "CONFINEMENT_EXCLUDED",
    "SandboxResult",
    "ConfinedSpawn",
    "SandboxCompositionError",
    "SignInNotAloneError",
    "confinement_for_kind",
    "effective_write_roots",
    "wrap_confined",
    "install_sandbox",
    "current_state",
    "REASON_RERESOLVED_AFTER_SETUP",
    "reresolve_after_setup",
    "REASON_FENCE_PENDING_RESTART",
    "mark_fence_pending_restart",
    "fence_pending_restart",
]  # emit_boot_state_event and probe_sandbox resolve through __getattr__
