"""Which fences hold a fenced server's loopback listeners (for ``fence_loopback``).

One server runs as several launches at once: one for each folder's tool fleet that mounts
it, and one for each child conversation. Each launch gets a fence of its own, a Windows
AppContainer or a Linux network namespace. A host-wide resource of the server, such as
relay's port forward (one per site, shared by every launch), is started by whichever launch
needs it first. It listens in that launch's fence, while another launch may be the one that
prints its address.

So a listener belongs to the server when it is in a fence that a launch of the same server
has had. That covers a running launch's fence. It also covers a fence whose launches have
all gone for up to :data:`KEEP_S`, which is renewed while a listener is found in it or a
published port dials into it. A fence seen under two servers is ambiguous and never makes a
listener anyone's.

A server is its declaration (:func:`server_identity`). A plugin's or the person's own
declaration is the same program and configuration in every folder, so the folder is only
where a launch runs. A workspace's own declaration (and any other) belongs to its folder.
"""

from __future__ import annotations

import ipaddress
import logging
import os
import sys
import threading
import time
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from clio_agent.runtime.fence_appcontainer import container_sid as _container_sid

logger = logging.getLogger(__name__)

#: How long a fence stays its server's once no launch of the server has it, renewed while a
#: listener is found in it or a published port dials into it.
KEEP_S = 120.0
_LINUX = sys.platform.startswith("linux")


def server_identity(source: str, name: str, connector: str, folder: str) -> str:
    """The server a launch is of: its declaration's ``source``, ``name`` and ``connector``.

    A plugin's (``plugin:<id>``) or the person's own (``user``) declaration is host-wide.
    Any other declaration (a workspace's own ``.clio/mcp.yaml``, a stored spec) also includes
    its ``folder``, so it is never widened past the launches its lineage already shares.
    """

    host_wide = source == "user" or source.startswith("plugin:")
    scope = source if host_wide else f"{source}\0{folder}"
    return "\0".join((scope, name, connector))


def is_loopback(ip: str) -> bool:
    try:
        address = ipaddress.ip_address(ip.split("%", 1)[0])
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


def listen_address(conn: Any, port: int) -> str | None:
    """The address to dial when the psutil connection ``conn`` listens on loopback ``port``."""

    import psutil  # noqa: PLC0415

    if conn.status != psutil.CONN_LISTEN or not conn.laddr or conn.laddr.port != port:
        return None
    ip = conn.laddr.ip
    if not is_loopback(ip):
        return None
    if ipaddress.ip_address(ip.split("%", 1)[0]).is_unspecified:
        return "::1" if ":" in ip else "127.0.0.1"
    return ip


def _tree(pid: int) -> set[int]:
    import psutil  # noqa: PLC0415

    try:
        return {pid, *(child.pid for child in psutil.Process(pid).children(recursive=True))}
    except psutil.Error:
        return set()


def connections(*, strict: bool = False) -> list[Any] | None:
    """This host's TCP sockets, or ``None`` when they cannot be read (Linux: not needed).

    ``strict``: raise the error instead, for a caller that must report it.
    """

    import psutil  # noqa: PLC0415

    if _LINUX:
        return []
    try:
        return list(psutil.net_connections(kind="tcp"))
    except (psutil.Error, OSError) as exc:
        logger.warning("fence loopback listeners unreadable reason=net_table_error error=%r", exc)
        if strict:
            raise
        return None


def own_listener(
    pid: int,
    port: int,
    container: str = "",
    table: list[Any] | None = None,
    *,
    quiet: bool = False,
) -> str | None:
    """The address to dial for loopback ``port`` when ``pid``'s own launch listens on it.

    The launch is ``pid``'s process tree, and, given its ``container`` SID, every process in
    that AppContainer: a listener started by a launcher that has since exited (a detached port
    forward) is no longer in the tree but stays in the container. ``table`` is a read of
    :func:`connections` to reuse; without one it is read here. ``quiet`` drops the per-call
    log of a listener found through the container, for the publisher's once-a-second watch.
    On Linux the launch is the network namespace the fence started under the agent ``pid``.
    """

    if _LINUX:
        from clio_agent.runtime.fence_service import launch_listener  # noqa: PLC0415

        found = launch_listener(pid, port)
        return found[1] if found is not None else None
    if table is None:
        table = connections()
        if table is None:
            return None
    tree = _tree(pid)
    for conn in table:
        address = listen_address(conn, port)
        if address is None:
            continue
        if conn.pid in tree or (container and conn.pid and _container_sid(conn.pid) == container):
            if conn.pid not in tree and not quiet:
                logger.info(
                    "fence loopback listener outside tree via=container port=%s pid=%s agent=%s",
                    port,
                    conn.pid,
                    pid,
                )
            return address
    return None


@dataclass
class _Fence:
    identity: str
    seen: float = field(default_factory=time.monotonic)
    #: Processes seen in it (Linux), to join its namespace once its launch has gone.
    pids: set[int] = field(default_factory=set)
    ambiguous: bool = False


class Fences:
    """The fences each server's launches have had: ``sid:<AppContainer SID>`` on Windows,
    ``netns:<inode>`` on Linux."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._fences: dict[str, _Fence] = {}

    def note(self, fence: str, identity: str, pids: Iterable[int] = ()) -> None:
        """Record that a launch of ``identity`` has ``fence`` now."""

        if not fence or not identity:
            return
        with self._lock:
            record = self._fences.get(fence)
            if record is None:
                self._fences[fence] = _Fence(identity, pids=set(pids))
                return
            record.seen = time.monotonic()
            record.pids.update(pids)
            if record.identity == identity or record.ambiguous:
                return
            record.ambiguous = True
        logger.warning("fence loopback fence shared reason=ambiguous_fence fence=%s", fence)

    def note_launch(self, identity: str, pid: int, container: str) -> None:
        """Record the fence of the launch whose loopback agent is ``pid``.

        On Windows that is its AppContainer ``container``; on Linux, the network namespaces
        of the agent's descendants (the agent runs outside, around the fence).
        """

        if not _LINUX:
            self.note(f"sid:{container}" if container else "", identity)
            return
        from clio_agent.runtime.fence_service import _fenced_namespaces  # noqa: PLC0415

        for inode, pids in _fenced_namespaces(pid).items():
            self.note(f"netns:{inode}", identity, pids)

    def owned(self, identity: str, keep: Iterable[str] = ()) -> list[str]:
        """The fences that are ``identity``'s alone, after forgetting expired ones.

        A fence in ``keep`` (one a published port dials into) is not forgotten.
        """

        now = time.monotonic()
        kept = set(keep)
        with self._lock:
            for fence, record in list(self._fences.items()):
                if now - record.seen > KEEP_S and fence not in kept:
                    del self._fences[fence]
            return [
                fence
                for fence, record in self._fences.items()
                if record.identity == identity and not record.ambiguous
            ]

    def _renew(self, fence: str) -> None:
        with self._lock:
            record = self._fences.get(fence)
            if record is not None:
                record.seen = time.monotonic()

    def listener(
        self,
        identity: str,
        port: int,
        table: list[Any] | None,
        *,
        keep: Iterable[str] = (),
    ) -> tuple[str, str] | None:
        """``(fence, address)``: a listener on loopback ``port`` in a fence of ``identity``.

        ``table`` is the host's TCP sockets (Windows); on Linux each fence's namespace is
        read instead.
        """

        fences = self.owned(identity, keep)
        if not fences:
            return None
        if _LINUX:
            from clio_agent.runtime.fence_service import listener_in  # noqa: PLC0415

            for fence in fences:
                target = self.namespace(fence)
                address = listener_in(target.pid, port) if target is not None else None
                if address is not None:
                    self._renew(fence)
                    return fence, address
            return None
        for conn in table or ():
            address = listen_address(conn, port)
            if address is None or not conn.pid:
                continue
            fence = f"sid:{_container_sid(conn.pid)}"
            if fence in fences:
                self._renew(fence)
                return fence, address
        return None

    def namespace(self, fence: str) -> Any:
        """A ``FencedNamespace`` to join the Linux network namespace ``fence``, or ``None``.

        It names a process seen in it if one still is, else any process now in it (a
        detached forward whose launch has gone).
        """

        from clio_agent.runtime.fence_service import FencedNamespace, _net_inode  # noqa: PLC0415

        kind, _, number = fence.partition(":")
        with self._lock:
            record = self._fences.get(fence)
            pids = sorted(record.pids) if record is not None else []
        if kind != "netns" or not number.isdigit() or record is None:
            return None
        inode = int(number)
        alive = [pid for pid in pids if _net_inode(pid) == inode]
        if not alive:
            try:
                entries = list(os.scandir("/proc"))
            except OSError:
                entries = []
            alive = [
                int(entry.name)
                for entry in entries
                if entry.name.isdigit() and _net_inode(entry.name) == inode
            ][:1]
        with self._lock:
            record.pids = set(alive)
        return FencedNamespace(alive[0], inode) if alive else None


def dial_launch(fence: str, server: Any, servers: Iterable[Any]) -> Any:
    """The launch to dial a listener in ``fence`` through (Windows): one running in it.

    MXC drops loopback connections between containers as well as from the host, so only a
    launch inside ``fence`` reaches the listener. With none (a fenced child dies with its
    launch's job, so its listener should be gone too), ``server`` is returned and the dial
    fails visibly, logged with ``reason=no_launch_in_fence``.
    """

    if not fence:
        return server
    for other in servers:
        if other.identity == server.identity and f"sid:{other.container}" == fence:
            return other
    logger.info(
        "fence loopback dial from another container reason=no_launch_in_fence fence=%s pid=%s",
        fence,
        server.pid,
    )
    return server


__all__ = [
    "KEEP_S",
    "Fences",
    "connections",
    "dial_launch",
    "is_loopback",
    "listen_address",
    "own_listener",
    "server_identity",
]
