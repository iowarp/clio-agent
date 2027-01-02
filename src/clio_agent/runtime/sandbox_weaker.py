"""Where the sandbox is weaker than it could be on this computer, and why.

The ladder (:mod:`clio_agent.runtime.sandbox`) goes on with less when a check fails: a second
fence in place of the first, a network that only programs which honour the proxy variables obey,
plugins outside their containers. Every such step is a :class:`Weaker` here. One whose check
failed, or that leaves less than an earlier start of this home had, is a warning: in the log, in
the doctor's and the health row, and in the app. One this computer has no better for (no user
namespaces, no Codex) is a note in the details.
"""

from __future__ import annotations

import json
import logging
import socket
from collections.abc import Mapping
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from clio_agent import paths
from clio_agent.platform_paths import atomic_write_text

if TYPE_CHECKING:
    from clio_agent.runtime.sandbox import SandboxResult

logger = logging.getLogger(__name__)

#: Where the sandbox's state keeps them.
KEY = "weaker"
#: A check of something stronger failed, where nothing says this computer cannot have it.
REASON_CHECK_FAILED = "sandbox_check_failed"
#: This computer has no stronger one now, and an earlier start of this home used one.
REASON_LESS_THAN_BEFORE = "sandbox_weaker_than_before"
#: This computer has no stronger one.
REASON_UNAVAILABLE = "sandbox_stronger_unavailable"
#: The proxy that programs reach the network through could not open a port for one.
REASON_PROXY_FAILED = "sandbox_proxy_failed"

Part = Literal["fence", "network", "plugins", "own_memory", "proxy"]

#: What a part that is weaker means for the person.
MEANS: Mapping[Part, str] = {
    "fence": "CLIO runs programs in a weaker sandbox than this computer can have.",
    "network": "The sandbox does not stop a program that goes around CLIO's network rules.",
    "plugins": "Plugins' programs run outside the containers that separate them from your files.",
    "own_memory": "Commands can read the memory of the running CLIO, with the keys it holds.",
    "proxy": "Programs CLIO starts have no network, or CLIO cannot hold them to its rules.",
}
NO_STRONGER = "This computer has no stronger sandbox."
BEFORE = "The sandbox CLIO used before could not be started."

#: How strong a fence and a network are, to compare this start with an earlier one.
_FENCES = {"none": 0, "landlock": 1, "codex": 3, "codex/elevated": 2, "codex/mxc": 3}
_NETWORKS = {"none": 0, "env-cooperative": 1, "proxy-external": 2, "proxy": 3}


@dataclass(frozen=True)
class Weaker:
    """One part that is weaker than it could be.

    Attributes:
        reason: One of the reasons of this module.
        part: What is weaker.
        check: The typed reason of the check that settled it.
        detail: What that check said.
        before: What an earlier start of this home used, when that was stronger.
    """

    reason: str
    part: Part
    check: str
    detail: str = ""
    before: str = ""

    @property
    def warns(self) -> bool:
        return self.reason != REASON_UNAVAILABLE

    def text(self) -> str:
        """One line for the log, the doctor and the terminal."""
        said = MEANS[self.part]
        if self.part == "fence":
            said = BEFORE if self.before else said if self.warns else NO_STRONGER
        return f"{said} Check: {self.check}{f': {self.detail}' if self.detail else ''}."

    def to_dict(self) -> dict[str, Any]:
        return {**asdict(self), "warns": self.warns, "text": self.text()}


def fence_of(state: SandboxResult) -> str:
    """The fence of ``state`` as the record of earlier starts names it."""
    implementation = (state.details.get("codex") or {}).get("implementation")
    return f"{state.mechanism}/{implementation}" if implementation else state.mechanism


def find(state: SandboxResult) -> list[Weaker]:
    """Every part of ``state`` that is weaker than it could be. Off by choice is none."""
    from clio_agent.runtime.sandbox import REASON_DISABLED  # noqa: PLC0415 - import cycle

    if state.reason == REASON_DISABLED:
        return []
    before = _earlier().get(socket.gethostname(), {})
    fence, had = fence_of(state), str(before.get("fence") or "")
    lost = had if _FENCES.get(had, 0) > _FENCES.get(fence, 0) else ""
    found: list[Weaker] = []
    if of_fence := _fence(state, lost):
        found.append(of_fence)
    if state.active:
        had = str(before.get("network") or "") if before.get("fence") == fence else ""
        now = str(state.details.get("net_enforcement") or "none")
        found += _network(state, had if _NETWORKS.get(had, 0) > _NETWORKS.get(now, 0) else "")
        found += _windows(state)
    return found


def _settled(check: str, failed: bool, before: str) -> str:
    if failed:
        return REASON_CHECK_FAILED
    return REASON_LESS_THAN_BEFORE if before else REASON_UNAVAILABLE


def _fence(state: SandboxResult, lost: str) -> Weaker | None:
    from clio_agent.runtime import sandbox_codex as scx  # noqa: PLC0415 - import cycle
    from clio_agent.runtime import sandbox_codex_mxc as mxc  # noqa: PLC0415
    from clio_agent.runtime.sandbox_codex_probe import (  # noqa: PLC0415
        REASON_CODEX_LINUX_CHECK_FAILED,
    )

    details = state.details
    codex = details.get("codex") or {}
    if codex.get("implementation") == "elevated":
        said = mxc.last_outcome(str(codex.get("binary_path") or ""), str(codex["version"] or ""))
        check = str(said.get("reason") or "codex_mxc_version_unsupported")
        return Weaker(
            _settled(check, check in mxc.CHECKS_THAT_FAILED, lost),
            *("fence", check, str(said.get("detail") or ""), lost),
        )
    if state.active and state.mechanism == "codex":
        return None
    probe = details.get("codex_probe") or {}
    check = str(details.get("codex_skip_reason") or state.reason)
    failed = check in (REASON_CODEX_LINUX_CHECK_FAILED, scx.REASON_CODEX_VERSION_PROBE_UNRESPONSIVE)
    return Weaker(
        _settled(check, failed, lost), "fence", check, str(probe.get("detail") or ""), lost
    )


def _network(state: SandboxResult, lost: str) -> list[Weaker]:
    from clio_agent.runtime import sandbox_landlock  # noqa: PLC0415
    from clio_agent.runtime.sandbox import NET_NO_WAY_AROUND  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.sandbox_codex_probe import (  # noqa: PLC0415
        REASON_CODEX_WINDOWS_NAMES_OPEN,
    )

    if state.details.get("net_enforcement") in NET_NO_WAY_AROUND:
        return []
    said = state.details.get("landlock_net") or state.details.get("codex_net") or {}
    check = str(said.get("reason") or "network_unchecked")
    # The two a computer can do nothing about: an old kernel, and Windows' own name service.
    limits = (sandbox_landlock.REASON_NET_UNSUPPORTED, REASON_CODEX_WINDOWS_NAMES_OPEN)
    reason = _settled(check, check not in limits, lost)
    return [Weaker(reason, "network", check, str(said.get("detail") or ""), lost)]


def _windows(state: SandboxResult) -> list[Weaker]:
    from clio_agent.runtime import windows_containers, windows_own_memory  # noqa: PLC0415

    found: list[Weaker] = []
    containers = state.details.get(windows_containers.KEY)
    if containers and not windows_containers.usable(state.details):
        found.append(
            Weaker(
                *(REASON_CHECK_FAILED, "plugins", str(containers.get("state"))),
                detail=str(containers.get("detail") or ""),
            )
        )
    if windows_own_memory.is_open(state.details):
        said = state.details[windows_own_memory.KEY]
        found.append(
            Weaker(REASON_CHECK_FAILED, "own_memory", str(said["state"]), str(said["detail"]))
        )
    return found


def of(details: Mapping[str, Any]) -> list[Weaker]:
    """Those of a resolved sandbox's ``details``, with a proxy that fails now."""
    from clio_agent.runtime import net_chokepoint  # noqa: PLC0415 - import cycle

    found = [Weaker(**row) for row in details.get(KEY) or ()]
    if failure := net_chokepoint.channel_failure():
        found.append(Weaker(REASON_PROXY_FAILED, "proxy", *failure))
    return found


def announce(state: SandboxResult) -> None:
    """At a server's start: log what is weaker, and remember the strongest it had."""
    for one in (Weaker(**row) for row in state.details.get(KEY) or ()):
        logger.log(
            logging.WARNING if one.warns else logging.INFO,
            "sandbox weaker reason=%s part=%s check=%s before=%s detail=%s",
            *(one.reason, one.part, one.check, one.before or "-", one.detail or "-"),
        )
    if not state.active:
        return
    kept = _earlier()
    host = socket.gethostname()
    before, fence = kept.get(host, {}), fence_of(state)
    network = str(state.details.get("net_enforcement") or "none")
    had = str(before.get("fence") or "none")
    if _FENCES.get(fence, 0) < _FENCES.get(had, 0):
        return
    if fence == had and _NETWORKS.get(network, 0) <= _NETWORKS.get(str(before.get("network")), -1):
        return
    try:
        text = json.dumps({**kept, host: {"fence": fence, "network": network}})
        atomic_write_text(_record(), text)
    except OSError as exc:
        logger.warning("sandbox record not kept reason=sandbox_record_unwritable: %s", exc)


def _record() -> Path:
    """What the strongest sandbox of this home's starts was, for each computer that uses it."""
    return paths.user_state_dir() / "sandbox-strongest.json"


def _earlier() -> dict[str, dict[str, str]]:
    try:
        kept = json.loads(_record().read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as exc:
        logger.warning("sandbox record not read reason=sandbox_record_unreadable: %s", exc)
        return {}
    return {k: v for k, v in kept.items() if isinstance(v, dict)} if isinstance(kept, dict) else {}


__all__ = [
    "BEFORE",
    "KEY",
    "MEANS",
    "REASON_CHECK_FAILED",
    "REASON_LESS_THAN_BEFORE",
    "REASON_PROXY_FAILED",
    "REASON_UNAVAILABLE",
    "Weaker",
    "announce",
    "fence_of",
    "find",
    "of",
]
