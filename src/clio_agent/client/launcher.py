"""Launchers: how a script gets to a CLIO that is not simply there at a URL.

:class:`Launcher` is the protocol a target implements to be found, started and stopped:
:class:`~clio_agent.client.ssh.SshLauncher` does, for ``Remote(Ssh(...))``, and a cloud or
container target would. ``Local`` keeps its own code in
:mod:`clio_agent.client.connection`, whose steps are the same three: ``_answers`` and
``_check_home`` claim, ``_start`` launches, and ``close_connection`` stops.

:func:`open_launched` opens a client's connection through a launcher. Nothing in it knows
how the server is reached; the version check, the registration and the wait for the
server's services are the ones every connection goes through.
"""

from __future__ import annotations

import time
from collections.abc import Mapping
from dataclasses import dataclass, field, fields
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx

from clio_agent.client import connection as conn
from clio_agent.client.options import ClioOptions
from clio_agent.client.secret import Secret

#: What a client's HTTP connection points at before its launcher gives an address.
_NOWHERE = "http://127.0.0.1"
#: Seconds a server its launcher just reached gets to answer.
ANSWER_TIMEOUT_S = 60.0


@dataclass(frozen=True)
class Address:
    """Where this script reaches a server.

    Attributes:
        url: Its URL, from this machine.
        token: The bearer to present; ``None`` when none was made for it.
        holder_pid: A process on the server's machine that lives as long as the way to it
            does. Registered as the client's, so a server drops a script that vanished.
    """

    url: str
    token: str | None = field(default=None, repr=False)
    holder_pid: int | None = None


@dataclass(frozen=True)
class Found:
    """A CLIO that already ran, and how to reach it."""

    version: str
    address: Address


class Launcher(Protocol):
    """Finds, starts and stops the CLIO of one target, for one client."""

    @property
    def place(self) -> str:
        """The server as messages name it: ``"polaris, port 17800"``."""

    @property
    def address(self) -> Address | None:
        """Where the server is reached, once :meth:`claim` or :meth:`launch` said so."""

    def claim(self) -> Found | None:
        """The CLIO of this version that already runs at the target, or ``None``.

        Raises:
            ServerClaimFailed: Something else is there.
        """

    def launch(self, launch_settings: Mapping[str, str]) -> Address:
        """Start a CLIO of this version there.

        Args:
            launch_settings: Environment for the server, secrets included.

        Raises:
            ServerStartFailed: It could not be installed or started.
        """

    def stop(self, *, in_use: bool = False) -> dict[str, Any] | None:
        """Let go: stop the server :meth:`launch` started, and end the way to it.

        Called on every close, also when nothing was launched; a second call does nothing.

        Args:
            in_use: Other clients are still attached, so the server stays; it stops
                itself when the last one leaves.

        Returns:
            What became of a launched server, with a ``reason``; ``None`` when this
            launcher started none.
        """


@dataclass(frozen=True)
class LaunchedOptions(ClioOptions):
    """Options of a client whose server a :class:`Launcher` finds or starts.

    Its files are on another machine even when the URL is a forwarded local port.
    """

    launcher: Launcher = field(kw_only=True, repr=False)

    @property
    def base_url(self) -> str:
        """The address the launcher gave, or a placeholder before it gave one."""

        address = self.launcher.address
        return address.url if address is not None else _NOWHERE

    @property
    def is_local(self) -> bool:
        """Never: the server keeps its files on its own machine."""

        return False


def launched_options(
    base: ClioOptions, launcher: Launcher, token: Secret | str | None
) -> LaunchedOptions:
    """``base``, with its server found or started by ``launcher``."""

    kept = {row.name: getattr(base, row.name) for row in fields(ClioOptions)}
    return LaunchedOptions(**{**kept, "url": "", "token": token}, launcher=launcher)


def _await_answer(url: str, token: str | None, place: str) -> None:
    """Wait for the server at ``url``: one that is starting its services can be slow."""

    deadline = time.monotonic() + ANSWER_TIMEOUT_S
    while not conn._answers(url, token):
        if time.monotonic() > deadline:
            raise conn.ServerUnavailable(
                f"The CLIO server on {place} has not answered for {ANSWER_TIMEOUT_S:.0f} s. "
                "Run the script again; if it goes on, read that server's log."
            )
        time.sleep(conn.POLL_S)


def open_launched(
    options: LaunchedOptions, http: httpx.Client, server_env: Mapping[str, str] | None
) -> conn.Connection:
    """Connect to the server the options' launcher finds, or have it started."""

    launcher = options.launcher
    connection = conn.Connection("", started=False, launcher=launcher, place=launcher.place)
    try:
        found = launcher.claim()
        if found is not None:
            address = found.address
        else:
            connection.server_env = conn._given_env(options, server_env)
            address = launcher.launch(connection.server_env)
            connection.started = True
        http.base_url = connection.base_url = address.url
        connection.port = urlsplit(address.url).port or 0
        if address.token:
            http.headers["Authorization"] = f"Bearer {address.token}"
        _await_answer(address.url, address.token or options.resolved_token(), launcher.place)
        conn._check_version(http, connection)
        connection.client_id = str(conn._register(http, pid=address.holder_pid)["client_id"])
        try:
            connection.lm = conn._await_ready(http)
        except httpx.RemoteProtocolError:  # a busy server closed the idle connection it was on
            connection.lm = conn._await_ready(http)
    except httpx.TransportError as exc:
        conn.close_connection(connection, http)
        raise conn.ServerUnavailable(
            f"The connection to the CLIO server on {launcher.place} broke while it was being "
            f"set up ({exc}). Run the script again; if it goes on, read that server's log."
        ) from exc
    except BaseException:
        conn.close_connection(connection, http)
        raise
    return connection


__all__ = [
    "Address",
    "Found",
    "LaunchedOptions",
    "Launcher",
    "launched_options",
    "open_launched",
]
