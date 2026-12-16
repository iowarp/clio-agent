"""macOS Seatbelt rung for ACP coding-engine workers (fx).

An ACP worker must reach CLIO's model proxy on one loopback port while every other
CLIO port stays closed. On Linux Landlock ABI >= 4 carves that port; Codex's macOS
fence cannot (its managed network refuses loopback targets or allows all of them),
so a darwin worker runs under this policy instead, through ``sandbox-exec``:

* reads anywhere, as the Codex base policy (deny-by-default otherwise);
* writes only inside the worker's territory (the worktree, its CLIO cache, the
  engine's per-session home) and the per-user temporary directory, with CLIO's
  protected storage roots kept read-only or denied inside it (last match wins);
* TCP only to the named loopback ports: the model proxy, the engine's own listener
  (which it may also bind) and its per-child egress chokepoint. Nothing else, no
  DNS, no other host. Unix sockets only inside the write territory.

Unverified on macOS hardware: profile generation is tested on Linux. The first run
on a Mac should exercise a real fx turn (see docs/PERMISSIONS.md).
"""

from __future__ import annotations

import os
import tempfile
from collections.abc import Collection, Sequence

from clio_agent.runtime.sandbox import (
    MECHANISM_SEATBELT,
    NET_ENFORCEMENT_PROXY,
    REASON_FENCE_ACTIVE,
    SandboxResult,
)
from clio_agent.runtime.sandbox_office_seatbelt import (
    CODEX_BASE_POLICY,
    SANDBOX_EXEC,
    seatbelt_path_variants,
)

#: ``sandbox-exec`` is missing or not executable on this Mac.
REASON_SEATBELT_UNAVAILABLE = "seatbelt_unavailable"
#: The worker named no loopback port, so the rung has nothing to carve.
REASON_SEATBELT_NO_PORTS = "seatbelt_no_ports"
#: The worker named no write territory.
REASON_SEATBELT_NO_TERRITORY = "seatbelt_no_territory"


class SeatbeltPolicyError(ValueError):
    """The ACP Seatbelt policy cannot be composed; ``reason`` is a typed token."""

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(f"{reason}: {message}")
        self.reason = reason


def valid_ports(ports: Collection[object]) -> list[int]:
    """The distinct TCP ports in ``ports``, sorted, dropping anything that is not one."""
    return sorted(
        {p for p in ports if isinstance(p, int) and not isinstance(p, bool) and 0 < p <= 65535}
    )


def seatbelt_state(base: SandboxResult | None) -> SandboxResult:
    """The resolved state an ACP worker on macOS spawns under.

    Raises :class:`SeatbeltPolicyError` when ``sandbox-exec`` is unavailable, so the
    caller fails the spawn rather than running the engine unconfined.
    """
    if not os.access(SANDBOX_EXEC, os.X_OK):
        raise SeatbeltPolicyError(
            REASON_SEATBELT_UNAVAILABLE, f"{SANDBOX_EXEC} is not available on this host"
        )
    details = dict(base.details) if base is not None else {}
    prior = base.mechanism if base is not None else "none"
    return SandboxResult(
        mechanism=MECHANISM_SEATBELT,
        active=True,
        reason=REASON_FENCE_ACTIVE,
        details={
            **details,
            "platform": "darwin",
            "net_enforcement": NET_ENFORCEMENT_PROXY,
            "rung_override": f"{prior}_cannot_carve_loopback_port",
            "hardware_verified": False,
        },
    )


def acp_policy(
    *, writes: int, read_only: int, denied: int, connect: Sequence[int], bind: Sequence[int]
) -> str:
    """The SBPL text; paths arrive as ``W<n>``, ``R<n>`` and ``D<n>`` parameters."""

    def subpaths(prefix: str, count: int) -> str:
        return " ".join(f'(subpath (param "{prefix}{index}"))' for index in range(count))

    def loopback(ports: Sequence[int]) -> str:
        return " ".join(f'(remote ip "localhost:{port}")' for port in ports)

    territory = subpaths("W", writes)
    rules = [
        CODEX_BASE_POLICY.strip(),
        "(allow file-read*)",
        f"(allow file-write* {territory})",
        '(allow file-write* (literal "/dev/stdout") (literal "/dev/stderr") '
        '(regex #"^/dev/fd/[0-9]+$"))',
    ]
    if read_only:
        rules.append(f"(deny file-write* {subpaths('R', read_only)})")
    if denied:
        rules.append(f"(deny file-read* file-write* {subpaths('D', denied)})")
    rules.append(f"(allow network-outbound {loopback(connect)})")
    if bind:
        local = " ".join(f'(local ip "localhost:{port}")' for port in bind)
        rules += [f"(allow network-bind {local})", f"(allow network-inbound {local})"]

    def sockets(side: str) -> str:
        return " ".join(
            f'({side} unix-socket (subpath (param "W{index}")))' for index in range(writes)
        )

    rules += [
        "(allow system-socket (socket-domain AF_UNIX))",
        f"(allow network-outbound {sockets('remote')})",
        f"(allow network-bind {sockets('local')})",
    ]
    return "\n".join(rules) + "\n"


def acp_seatbelt_prefix(
    write_roots: Sequence[str],
    command: str,
    args: Sequence[str],
    *,
    ports: Collection[object],
    egress_port: int | None = None,
    temp_dir: str | None = None,
) -> tuple[str, list[str]]:
    """``sandbox-exec`` argv running ``command`` under the ACP worker policy.

    ``ports`` are the loopback ports the worker named (the model proxy and its own
    listener); ``egress_port`` is its per-child chokepoint, reachable but not bindable.
    ``temp_dir`` defaults to this user's temporary directory.
    """
    from clio_agent.runtime.storage_access import storage_access_roots  # noqa: PLC0415

    if not write_roots:
        raise SeatbeltPolicyError(REASON_SEATBELT_NO_TERRITORY, "an ACP worker needs a worktree")
    bind = valid_ports(ports)
    if not bind:
        raise SeatbeltPolicyError(REASON_SEATBELT_NO_PORTS, "an ACP worker needs a proxy port")
    connect = valid_ports([*bind, *([egress_port] if egress_port else [])])
    territory = [*write_roots, temp_dir or tempfile.gettempdir()]
    writes = list(dict.fromkeys(w for root in territory for w in seatbelt_path_variants(root)))
    read_only, denied = storage_access_roots()
    protected = [r for root in read_only for r in seatbelt_path_variants(str(root))]
    blocked = [d for root in denied for d in seatbelt_path_variants(str(root))]
    params: list[str] = []
    for prefix, paths in (("W", writes), ("R", protected), ("D", blocked)):
        params += [f"-D{prefix}{index}={path}" for index, path in enumerate(paths)]
    policy = acp_policy(
        writes=len(writes),
        read_only=len(protected),
        denied=len(blocked),
        connect=connect,
        bind=bind,
    )
    return SANDBOX_EXEC, ["-p", policy, *params, command, *args]


__all__ = [
    "REASON_SEATBELT_NO_PORTS",
    "REASON_SEATBELT_NO_TERRITORY",
    "REASON_SEATBELT_UNAVAILABLE",
    "SeatbeltPolicyError",
    "acp_policy",
    "acp_seatbelt_prefix",
    "seatbelt_state",
    "valid_ports",
]
