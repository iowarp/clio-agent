"""Per-child network-egress wiring for confined spawns (B4 #978).

Sibling of the :mod:`clio_agent.runtime.sandbox` ladder owner — it holds the B4 egress
attribution glue so the ladder module stays under its file-size ratchet (no accretion). A
confined child gets a PER-CHILD chokepoint channel (:func:`open_child_egress`) whose loopback
port becomes both the srt ``httpProxyPort`` (srt tier — reached via srt's socat bridge) AND
the child's ``HTTP(S)_PROXY``/``ALL_PROXY`` env (floor/Landlock tier). srt refuses to embed a
per-child credential token for an EXTERNAL proxy (``sandbox-manager.js``: ``proxyAuthToken =
httpProxyPort !== undefined ? undefined : …``), so a per-child PORT — not a token — is what
survives srt's composition and lets the listener a connection arrives on deterministically
name the child (no timing heuristic).
"""

from __future__ import annotations

import logging
import os
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Optional

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import SandboxResult

logger = logging.getLogger(__name__)

#: The loopback host every confined child reaches the chokepoint on (clio-private).
_LOOPBACK_HOST = "127.0.0.1"


def net_mechanism_label(state: "SandboxResult") -> str:
    """Map the tier's ``net_enforcement`` to the honest per-edge egress mechanism label."""
    from clio_agent.runtime.net_chokepoint import (  # noqa: PLC0415
        MECHANISM_ENV_COOPERATIVE,
        MECHANISM_PROXY_ENFORCED,
        MECHANISM_PROXY_ENFORCED_EXTERNAL,
    )
    from clio_agent.runtime.sandbox import (  # noqa: PLC0415
        NET_ENFORCEMENT_PROXY,
        NET_ENFORCEMENT_PROXY_EXTERNAL,
    )

    enforcement = (
        state.details.get("net_enforcement", "") if isinstance(state.details, dict) else ""
    )
    if enforcement == NET_ENFORCEMENT_PROXY_EXTERNAL:
        # MXC and Seatbelt refuse what leaves the computer, but permit direct host
        # loopback. Do not claim complete loopback observation.
        return MECHANISM_PROXY_ENFORCED_EXTERNAL
    return (
        MECHANISM_PROXY_ENFORCED
        if enforcement == NET_ENFORCEMENT_PROXY
        else MECHANISM_ENV_COOPERATIVE
    )


def open_child_egress(
    state: "SandboxResult",
    write_roots: Sequence[Path] | Sequence[str],
    *,
    workspace_root: Path | str | None = None,
) -> tuple[str, Optional[int], dict[str, str]]:
    """Open a per-child chokepoint channel for a confined child (B4). Guarded, typed.

    Returns ``(child_id, port, env_overlay)``. ``port`` is ``None`` when no channel could be
    opened — the fence still composes, and ``env_overlay`` is empty, except where the fence
    leaves no way around the proxy: there it names a closed one, so the child stays offline. Otherwise the overlay
    points ``HTTP(S)_PROXY``/``ALL_PROXY`` at the per-child channel (the child's route to the
    chokepoint on the floor/Landlock tier; srt overrides it inside the sandbox but the port
    identity is the per-child one). The channel carries the tier's honest net mechanism and
    the child's workspace (``workspace_root``, else its first write root) so deny mode, approvals
    and the ``used web:domain@time`` join scope by workspace without a timing heuristic. The
    first write root is often a session scratch folder, which belongs to no workspace.
    """
    from clio_agent.runtime.sandbox import (  # noqa: PLC0415
        MECHANISM_LANDLOCK,
        no_way_around_proxy,
    )
    from clio_agent.runtime.windows_containers import Containers  # noqa: PLC0415 - import cycle

    child_id = f"child_{uuid.uuid4().hex[:12]}"
    if workspace_root:
        workspace_root = str(workspace_root)
    else:
        workspace_root = str(write_roots[0]) if write_roots else ""
    port: Optional[int] = None
    try:
        from clio_agent.runtime.net_chokepoint import (  # noqa: PLC0415
            channel_url,
            open_child_channel,
        )

        port = open_child_channel(
            child_id,
            mechanism=net_mechanism_label(state),
            workspace_root=workspace_root,
            own_network=_linux_proxy_fence(state),
        )
    except Exception as exc:  # noqa: BLE001 — recording wiring must never break a spawn
        logger.warning(
            "egress channel open skipped reason=egress_channel_open_failed child=%s error=%r",
            child_id,
            exc,
        )
    if not port:
        return "", None, _closed_upstream(state)
    from clio_agent.runtime import egress_origin  # noqa: PLC0415
    from clio_agent.tools.caller_scope import active_caller  # noqa: PLC0415

    # The conversation whose turn launches the child hears its network questions.
    egress_origin.opened(child_id, *active_caller())
    overlay = _proxy_overlay(channel_url(child_id, port))
    details = state.details if isinstance(state.details, dict) else {}
    alone = details.get("container") == Containers.usable  # its loopback is its own
    firewalled = details.get("codex_net", {}).get("firewalled") and not alone
    if firewalled or (state.mechanism == MECHANISM_LANDLOCK and no_way_around_proxy(state)):
        # Such a child shares this computer's loopback and reaches it directly.
        overlay["NO_PROXY"] = overlay["no_proxy"] = _LOOPBACK_NO_PROXY
    from clio_agent.runtime import net_udp_client  # noqa: PLC0415

    # UDP leaves through the same proxy, in a tunnel the chokepoint answers (see net_udp).
    overlay[net_udp_client.UDP_VARIABLE] = net_udp_client.UDP_AUTHORITY
    overlay[net_udp_client.HELPER_VARIABLE] = str(Path(net_udp_client.__file__).resolve())
    if _linux_proxy_fence(state):
        # Codex's proxy passes only public hosts on; the SSH helper reaches the rest through
        # the relay tunnel CLIO's chokepoint answers itself (see net_connect).
        from clio_agent.runtime.fence_service import FENCE_CHILD_VARIABLE  # noqa: PLC0415
        from clio_agent.runtime.net_connect import RELAY_AUTHORITY, RELAY_VARIABLE  # noqa: PLC0415

        overlay[RELAY_VARIABLE] = RELAY_AUTHORITY
        # The child's own network namespace is found by this mark, to reach a port it declares.
        overlay[FENCE_CHILD_VARIABLE] = child_id
    return child_id, port, overlay


def wrap_udp_proxy(
    command: str,
    args: Sequence[str],
    net_env: Mapping[str, str],
    *,
    udp: bool = True,
    always: bool = False,
) -> tuple[str, list[str]]:
    """Start a fenced child behind its own in-fence SOCKS5 UDP endpoint (``UDP_PROXY``).

    When the child's proxy carries UDP (``net_env`` names the tunnel), the argv to fence
    becomes ``python -I net_udp_client.py socks5 -- command args``: inside the fence, on an
    ephemeral ``127.0.0.1`` port in the child's own network (the Linux namespace, the Windows
    container), it serves SOCKS5 and runs the program with ``UDP_PROXY`` and
    ``CLIO_UDP_SOCKS5`` naming it. One endpoint per child, ending with it. Each ``UDP
    ASSOCIATE`` opens a tunnel through this child's own proxy, so the chokepoint gates and
    records it as this child, with the same caps as any tunnel. ``ALL_PROXY`` is untouched.
    The same helper serves the child's ``gh`` and Git (:mod:`.net_github`), and does so alone
    for a fence that lets a child make no UDP socket (``udp`` false). ``always`` starts the
    program behind it even with nothing to serve: it gives the program its own ``TMPDIR`` back,
    and a login shell the settings its profiles change (:func:`.net_udp_client.after_profile`).
    """
    from clio_agent.runtime import net_github, net_udp_client  # noqa: PLC0415

    helper = net_env.get(net_udp_client.HELPER_VARIABLE)
    if not udp or not helper or not net_env.get(net_udp_client.UDP_VARIABLE):
        if always or "-lc" in args or net_env.get(net_github.ROUTE_VARIABLE):
            script = str(Path(net_github.__file__).resolve())
            return _own_python(), ["-I", script, "--", command, *args]
        return command, list(args)
    return _own_python(), ["-I", helper, "socks5", "--", command, *args]


def _own_python() -> str:
    """CLIO's interpreter, for a helper of CLIO's that needs only its standard library.

    On a Mac it is the file itself, not the links to it, which a child that reads only what is
    listed cannot always pass (:mod:`.sandbox_macos`). The environment around is of no use here.
    """
    return os.path.realpath(sys.executable) if sys.platform == "darwin" else sys.executable


def _linux_proxy_fence(state: "SandboxResult") -> bool:
    """Whether ``state`` is the Linux fence whose network leaves only through the proxy."""
    from clio_agent.runtime.sandbox import NET_ENFORCEMENT_PROXY  # noqa: PLC0415

    details = state.details if isinstance(state.details, dict) else {}
    return details.get("net_enforcement") == NET_ENFORCEMENT_PROXY and str(
        details.get("platform", "")
    ).startswith("linux")


def _closed_upstream(state: "SandboxResult") -> dict[str, str]:
    """Without a channel, keep an enforcing fence closed instead of letting Codex dial out.

    Codex's managed proxy connects directly when it has no upstream, which would turn a
    chokepoint failure into unrecorded egress. Pointing it at a port nobody listens on makes
    every tunnel fail instead. Other tiers keep the old behavior (no overlay).
    """
    from clio_agent.runtime.sandbox import no_way_around_proxy  # noqa: PLC0415

    if not no_way_around_proxy(state):
        return {}
    logger.warning("egress channel unavailable: the fence keeps the child offline")
    return _proxy_overlay(f"http://{_LOOPBACK_HOST}:{_CLOSED_PORT}")


#: The TCP discard port: nothing listens on it, so every proxied connection is refused.
_CLOSED_PORT = 9
#: Inside the Windows MXC container only loopback is reached directly.
_LOOPBACK_NO_PROXY = "localhost,127.0.0.1,::1"
#: Tool-specific spellings MXC points at Codex's own proxy (bundler, docker, npm, pip, yarn,
#: websocket and FTP clients). Each names the chokepoint too, so no tool reaches Codex's.
_TOOL_PROXY_KEYS = (
    "BUNDLE_HTTP_PROXY",
    "BUNDLE_HTTPS_PROXY",
    "DOCKER_HTTP_PROXY",
    "DOCKER_HTTPS_PROXY",
    "FTP_PROXY",
    "NPM_CONFIG_HTTP_PROXY",
    "NPM_CONFIG_HTTPS_PROXY",
    "NPM_CONFIG_PROXY",
    "PIP_PROXY",
    "WS_PROXY",
    "WSS_PROXY",
    "YARN_HTTP_PROXY",
    "YARN_HTTPS_PROXY",
)
#: Their bypass lists, which MXC fills with the private ranges.
_TOOL_NO_PROXY_KEYS = ("BUNDLE_NO_PROXY", "NPM_CONFIG_NOPROXY")


def container_proxy_env(net_env: Mapping[str, str]) -> dict[str, str]:
    """The proxy environment a Windows MXC child runs with, inside its container.

    MXC replaces the child's ``HTTP(S)_PROXY``/``ALL_PROXY`` with Codex's managed proxy and
    sets a ``NO_PROXY`` naming every private range, so a client that honours it (relay's ssh
    dialer, pip, curl) dials a LAN host directly, which the container's network fence refuses.
    Inside the container the child names its own chokepoint channel instead (the container
    reaches host loopback), with only loopback direct. A private host then reaches the
    chokepoint, which asks for it or passes it on a rule, as on the other platforms. The
    tool-specific spellings MXC also sets (``PIP_PROXY``, ``NPM_CONFIG_PROXY``…) name the
    channel too. A tool that still reaches Codex's proxy is refused any non-public address
    there (``sandbox_codex_profile``). Empty without a channel, so the managed proxy's
    settings stay.
    """

    proxy = net_env.get("HTTPS_PROXY", "")
    if not proxy:
        return {}
    environment = _proxy_overlay(proxy)
    environment["NO_PROXY"] = environment["no_proxy"] = _LOOPBACK_NO_PROXY
    for key in _TOOL_PROXY_KEYS:
        environment[key] = proxy
    for key in _TOOL_NO_PROXY_KEYS:
        environment[key] = _LOOPBACK_NO_PROXY
    return environment


def with_channel_env(
    command: str,
    args: Sequence[str],
    net_env: Mapping[str, str],
    more: Mapping[str, str] | None = None,
) -> tuple[str, list[str]]:
    """``(command, args)`` started on a Mac with the proxy variables naming its CLIO channel.

    Codex gives the child its own proxy, which passes nothing on there
    (``sandbox_codex_profile``), so they are set again inside the fence, as on Windows.
    Without a channel they are left, and the child stays offline. ``more`` are variables that
    what the child starts must have too.
    """

    environment = container_proxy_env(net_env)
    environment |= {key.lower(): value for key, value in environment.items()}
    environment |= more or {}
    if not environment:
        return command, list(args)
    argv = [command, *args]
    if "=" in command:  # env would take a path with one for another variable
        argv = ["/bin/sh", "-c", 'exec "$@"', "sh", *argv]
    return "/usr/bin/env", [*(f"{key}={value}" for key, value in environment.items()), *argv]


def _proxy_overlay(proxy_url: str) -> dict[str, str]:
    overlay: dict[str, str] = {}
    for key in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY"):
        overlay[key] = proxy_url
        overlay[key.lower()] = proxy_url
    return overlay


__all__ = [
    "container_proxy_env",
    "net_mechanism_label",
    "open_child_egress",
    "with_channel_env",
    "wrap_udp_proxy",
]
