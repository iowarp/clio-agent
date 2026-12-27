"""Where CLIO runs for a script: :class:`Local`, :class:`Remote` and :func:`connect`.

``Local()``, the default, is a server on this machine: the one already running on CLIO's
port, or one this script starts and owns. ``Remote(url)`` is a server that already runs
elsewhere::

    from clio.deploy import Local, Remote, connect

    with connect(Local(isolated=True)) as client:      # a CLIO of its own, removed after
        print(client.health().overall_status)

    clio.use(Remote("https://clio.lab.example", token=Secret.env("CLIO_TOKEN")))

A server this script starts stops when its last client leaves (with ``linger=``, that many
seconds later); one it attached to is never stopped. ``settings=`` and ``telemetry=`` are
launch settings (:mod:`clio_agent.client.launch`): they hold for a server started with
them, so a target that has any gets a server of its own. :mod:`clio_agent.client.connection` does the attaching and starting.
"""

from __future__ import annotations

import atexit
import os
import re
import socket
import threading
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from clio_agent.client.launch import Telemetry, frozen_settings, key_of, settings_of
from clio_agent.client.launcher import launched_options
from clio_agent.client.options import ClioOptions
from clio_agent.client.secret import Secret
from clio_agent.client.ssh import Ssh, SshLauncher

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient


@dataclass(frozen=True)
class Local:
    """A CLIO server on this machine.

    Attributes:
        port: The port to attach to or start on. Default: CLIO's configured port, or a
            free one for a server with a home of its own.
        home: The folder the server keeps its settings, sessions and plugins in.
            Default: the person's own CLIO home.
        isolated: Give the server a fresh home in a temporary folder, removed at close.
        own_vault: With ``home`` or ``isolated``: start with an empty vault of keys and
            sign-ins instead of reading the person's.
        in_process: Run the server inside this process: no second process and no port.
        launch: Start a server when none is running. ``False`` only attaches.
        settings: Config values for the server this starts, by key, such as
            ``{"limits.lm_call_s": 3600}``. They win over the person's ``config.yaml``,
            which is not changed, and lose to an operator's managed locks.
        telemetry: Where the server this starts sends its spans and metrics.
        linger: Seconds the server this starts stays up after its last client leaves, so
            the next script attaches to it at once.
    """

    port: int | None = None
    home: str | None = None
    isolated: bool = False
    own_vault: bool = False
    in_process: bool = False
    launch: bool = True
    settings: Mapping[str, Any] = field(default_factory=dict)
    telemetry: Telemetry | None = None
    linger: float | None = None

    def __post_init__(self) -> None:
        if self.port is not None and not 1 <= self.port <= 65535:
            raise ValueError(f"Local(port=...) must be between 1 and 65535; got {self.port}")
        if self.home is not None:
            if not self.home.strip():
                raise ValueError("Local(home=...) must name a folder")
            if self.isolated:
                raise ValueError(
                    "Local takes home= or isolated=True, not both: isolated=True makes its "
                    "own temporary home"
                )
            # One spelling per folder: two targets for the same home are the same target.
            home = os.path.abspath(os.path.expanduser(self.home))
            object.__setattr__(self, "home", home)
        if self.own_vault and not self.separate_home:
            raise ValueError(
                "Local(own_vault=True) needs a home of its own: add home=... or isolated=True"
            )
        if self.in_process and self.port is not None:
            raise ValueError("Local(in_process=True) has no port: leave port= out")
        object.__setattr__(self, "settings", frozen_settings(self.settings))
        if self.telemetry is not None:
            if not isinstance(self.telemetry, Telemetry):
                raise TypeError(f"telemetry takes Telemetry(...); got {self.telemetry!r}")
            for key, value in self.telemetry.settings().items():
                if self.settings.get(key, value) != value:
                    raise ValueError(f"telemetry= and settings= give {key} different values")
        if self.linger is not None:
            self._check_linger(self.linger)
        if not self.launch:
            if self.in_process or self.isolated:
                option = "in_process" if self.in_process else "isolated"
                raise ValueError(
                    f"Local({option}=True) always starts a server: leave launch=False out"
                )
            if self.home is not None and self.port is None:
                raise ValueError(
                    "Local(home=..., launch=False) attaches to a running server: give its port="
                )

    def _check_linger(self, linger: object) -> None:
        if isinstance(linger, bool) or not isinstance(linger, int | float):
            raise TypeError(f"Local(linger=...) takes a number of seconds; got {linger!r}")
        if not linger > 0:
            raise ValueError(f"Local(linger=...) must be more than 0 seconds; got {linger!r}")
        for option, why in (
            ("in_process", "runs a server that stops with this script"),
            ("isolated", "removes the server's home when this script ends (use home=...)"),
        ):
            if getattr(self, option):
                raise ValueError(f"Local({option}=True) {why}: leave linger= out")
        if not self.launch:
            raise ValueError("linger= is for a server this starts: leave launch=False out")

    @property
    def separate_home(self) -> bool:
        """Whether the server has a home other than the person's."""

        return self.home is not None or self.isolated

    @property
    def own_server(self) -> bool:
        """Whether this needs a server beside the one on CLIO's own port: one with its own
        home, or with launch settings."""

        return self.separate_home or bool(settings_of(self))


#: Where a CLIO started over SSH listens and lives on its machine.
DEFAULT_PORT = 17800
DEFAULT_INSTALL_ROOT = "~/.clio"


@dataclass(frozen=True)
class Remote:
    """A CLIO server on another machine: one that runs at a URL, or one reached over SSH.

    ``Remote(Ssh("polaris"))`` connects to the CLIO there, and starts one when there is
    none (:mod:`clio_agent.client.ssh`).

    Attributes:
        target: Its URL, such as ``"https://clio.lab.example"``, or an ``Ssh`` machine.
        token: Its bearer token. Default: ``CLIO_GACT_BEARER_TOKEN``. Not used for a server
            started over SSH, which gets one of its own.
        port: With ``Ssh``: the server's port on that machine's loopback.
        install_root: With ``Ssh``: the folder CLIO is installed in there.
        keep: With ``Ssh``: leave a server this script started running.
    """

    target: str | Ssh
    token: Secret | str | None = field(default=None, repr=False)
    port: int = DEFAULT_PORT
    install_root: str = DEFAULT_INSTALL_ROOT
    keep: bool = False

    def __post_init__(self) -> None:
        if isinstance(self.target, Ssh):
            return self._check_ssh()
        if (self.port, self.install_root, self.keep) != (DEFAULT_PORT, DEFAULT_INSTALL_ROOT, False):
            raise ValueError(
                "Remote(url) connects to a server that runs: port=, install_root= and keep= "
                "are for Remote(Ssh(...))"
            )
        if not isinstance(self.target, str):
            raise TypeError(
                f"Remote(...) takes a server's URL or Ssh(...); got {type(self.target).__name__}"
            )
        parts = urlsplit(self.target)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            raise ValueError(
                "Remote(...) takes a server's URL, such as 'https://clio.lab.example'; "
                f"got {self.target!r}"
            )
        if parts.username or parts.password:
            raise ValueError("Remote(...) takes the server's token as token=, not in its URL")
        object.__setattr__(self, "target", self.target.rstrip("/"))

    def _check_ssh(self) -> None:
        if not 1 <= self.port <= 65535:
            raise ValueError(f"Remote(port=...) must be between 1 and 65535; got {self.port}")
        if not re.fullmatch(r"(~|)(/[^\s/]+)+/?", self.install_root):
            raise ValueError(
                "Remote(install_root=...) must be a folder of its own, given from / or ~/ and "
                f"without spaces; got {self.install_root!r}"
            )


#: What points a server at a home, a store or a daemon other than ``CLIO_AGENT_HOME``'s.
#: A server given a home of its own must not inherit them.
_HOME_OVERRIDES = (
    "CLIO_USER_DIR",
    "CLIO_AGENT_CONFIG_DIR",
    "CLIO_AGENT_DATA_DIR",
    "CLIO_AGENT_STATE_DIR",
    "CLIO_AGENT_CACHE_DIR",
    "CLIO_RUNTIME_STATE_DIR",
    "CLIO_ARC_CTE_DIR",
    "CLIO_ARC_STORE_CONFIG",
    "CLIO_SERVER_CONF",
    "CLIO_CORE_PORT",
    "CLIO_CORE_USER",
    "CLIO_DESKTOP_MANAGED",
)
#: The person's vault for a server with a home of its own, and a site's vault.
_HOME_VAULT_ENV = "CLIO_HOME_VAULT_DIR"
_SITE_VAULT_ENV = "CLIO_VAULT_DIR"


def home_environment(home: str, *, own_vault: bool) -> tuple[dict[str, str], tuple[str, ...]]:
    """What a server living in ``home`` gets in its environment, and what it must not.

    Without ``own_vault`` it reads the person's keys and sign-ins, from the vault folder
    this process resolves.
    """

    if own_vault:
        return (
            {"CLIO_AGENT_HOME": home},
            (*_HOME_OVERRIDES, _HOME_VAULT_ENV, _SITE_VAULT_ENV),
        )
    from clio_agent.vault.paths_internal import default_home_vault_dir  # noqa: PLC0415

    vault = os.environ.get(_HOME_VAULT_ENV, "").strip() or str(default_home_vault_dir())
    return {"CLIO_AGENT_HOME": home, _HOME_VAULT_ENV: vault}, _HOME_OVERRIDES


#: A temporary home is gone before CLIO's optional packages (Office, a browser) would have
#: finished downloading into it. ``server_env`` can turn them back on.
TEMPORARY_HOME_ENV = {
    "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
    "CLIO_BROWSER_PREPARE_AT_START": "0",
}


def free_port() -> int:
    """A port on this machine nothing listens on now."""

    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _own_port(on: Local) -> int:
    """The port of a server beside the person's: that of one an earlier script left up
    with the same settings, else a free one."""

    if on.linger is not None:
        from clio_agent.serve_lookup import server_with  # noqa: PLC0415 - server code, lazy

        found = server_with(key_of(on))
        if found is not None:
            return found
    return free_port()  # never the person's server on CLIO's own port


def target_options(on: Local | Remote, base: ClioOptions) -> ClioOptions:
    """``base`` pointed at the server ``on`` names."""

    if isinstance(on, Remote) and isinstance(on.target, Ssh):
        launcher = SshLauncher(on.target, port=on.port, install_root=on.install_root, keep=on.keep)
        return launched_options(base, launcher, on.token)
    if isinstance(on, Remote):
        return replace(base, url=str(on.target), token=on.token, launch=False)
    if on.in_process:
        return replace(base, url="http://127.0.0.1", token=None, launch=True)
    port = on.port
    if port is None and on.own_server and on.launch:
        port = _own_port(on)
    url = "" if port is None else f"http://127.0.0.1:{port}"
    return replace(base, url=url, token=None, launch=on.launch)


_lock = threading.RLock()
_default: Local | Remote | None = None
_shared: dict[Local | Remote, ClioClient] = {}
_shared_pid = 0
_exit_hooks: set[str] = set()


def use(on: Local | Remote) -> None:
    """Make ``on`` the server every agent in this process runs on by default."""

    global _default  # noqa: PLW0603 - the process-wide default is what this sets
    if not isinstance(on, (Local, Remote)):
        raise TypeError(f"use(...) takes Local(...) or Remote(...); got {type(on).__name__}")
    with _lock:
        _default = on


def default_target() -> Local | Remote:
    """What :func:`use` set, else ``Local()``."""

    with _lock:
        return _default if _default is not None else Local()


def connect(
    on: Local | Remote | None = None,
    *,
    workspace: str | os.PathLike[str] = ".",
    banner: bool = True,
    server_env: Mapping[str, str] | None = None,
) -> ClioClient:
    """Attach to the server ``on`` names, or start it, and return an open client.

    Close the client when done, or use it as a context manager.

    Args:
        on: Where CLIO runs. Default: :func:`default_target`.
        workspace: The folder the client's runs work in, on the server's machine.
            Default: the one the script runs from.
        banner: Print the connection line to stderr, once per server however many clients
            and agents this process has.
        server_env: Environment for a server this call starts (a model provider's key,
            for example). Ignored when the server already runs:
            ``client.connection.started`` says which happened.

    Raises:
        ServerSetupError: No server, one that could not start, or one of another CLIO
            version. The message names the problem and the fix.
    """

    from clio_agent.client.client import ClioClient  # noqa: PLC0415 - client imports this

    folder = os.fspath(workspace)
    if not folder.strip():
        raise ValueError("connect(workspace=...) must name a folder")
    client = ClioClient(
        ClioOptions(banner=banner, workspace=folder),
        on=on if on is not None else default_target(),
        server_env=server_env,
    )
    try:
        return client.open()
    except BaseException:
        client.close()
        raise


def _identity(on: Local | Remote) -> Local | Remote:
    """``on`` with CLIO's configured port filled in: ``Local()`` and ``Local(port=17800)``
    are one server."""

    if isinstance(on, Local) and on.port is None and not on.own_server and not on.in_process:
        from clio_agent.server_port import configured_port  # noqa: PLC0415 - light, lazy

        return replace(on, port=configured_port())
    return on


def _close_shared(*, in_process: bool) -> None:
    """Close this process's shared clients at exit (a forked child owns none of them)."""

    with _lock:
        if _shared_pid != os.getpid():
            return
        chosen = [on for on in _shared if (isinstance(on, Local) and on.in_process) == in_process]
        clients = [_shared.pop(on) for on in chosen]
    for client in clients:
        client.close()


def _close_at_exit(on: Local | Remote) -> None:
    """Register the exit hook the client for ``on`` needs, once.

    A server inside this process still needs worker threads to shut down, and Python
    refuses new thread-pool work before ``atexit`` hooks run. ``threading``'s own exit
    hooks run in reverse order, so one registered after the pools' runs before it.
    """

    in_process = isinstance(on, Local) and on.in_process
    kind = "in_process" if in_process else "process"
    if kind in _exit_hooks:
        return
    _exit_hooks.add(kind)
    if in_process:
        import concurrent.futures.thread  # noqa: F401, PLC0415 - its hook must come first

        register = getattr(threading, "_register_atexit", atexit.register)
    else:
        register = atexit.register
    register(_close_shared, in_process=in_process)


def shared_client(
    on: Local | Remote | None = None,
    *,
    banner: bool = True,
    server_env: Mapping[str, str] | None = None,
) -> ClioClient:
    """This process's one open client for ``on``, closed when the process exits.

    ``banner`` and ``server_env`` matter only on the call that opens it; do not close the
    client yourself (one that was closed is replaced on the next call).
    """

    global _shared_pid  # noqa: PLW0603 - which process the shared clients belong to
    target = _identity(on if on is not None else default_target())
    with _lock:
        if _shared_pid != os.getpid():  # a forked child: these connections are the parent's
            _shared.clear()
            _exit_hooks.clear()
            _shared_pid = os.getpid()
        client = _shared.get(target)
        if client is None or client.closed:
            client = connect(target, banner=banner, server_env=server_env)
            _shared[target] = client
            _close_at_exit(target)
        return client


__all__ = [
    "Local",
    "Remote",
    "Ssh",
    "Telemetry",
    "connect",
    "default_target",
    "shared_client",
    "use",
]
