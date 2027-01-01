"""Attach to a CLIO server or start one, and let go of it: a client's server lifecycle.

Opening a :class:`~clio_agent.client.ClioClient`:

1. **Attach** when a CLIO server answers at ``options.url``.
2. Otherwise **start** one on this machine (``clio_agent.serve.ensure_server``, which
   runs ``clio-agent serve``) when ``options.launch`` is true and the URL is local, or
   inside this process for ``Local(in_process=True)``
   (:mod:`clio_agent.client.inprocess`). A remote URL that does not answer, or
   ``launch=False`` with nothing running, raises :class:`ServerUnavailable` naming the
   URL and the fix.
   A server started for ``Local(settings=..., telemetry=...)`` gets those as launch
   settings; one that already runs must have them (:func:`~clio_agent.client.launch.
   require`), or :class:`SettingRefused` is raised.
3. **Compare versions**: a script runs against a server of its own CLIO version
   (:class:`VersionMismatch` otherwise).
4. **Register** with the server's attached-client count (``/v1/server/clients``), so
   the desktop app and other scripts can share it, and wait until it has started.
5. Print the connection line to stderr.

Whether the server can reach the model a run uses is checked per run, once the model is
known (:mod:`clio_agent.client.model_check`): a server needs no model of its own.

Closing releases the registration. A server this client started is stopped only when
no other client is attached; it then stops itself, and this waits for its process
tree to exit (``clio_agent.serve_exit``). One started with ``Local(linger=...)`` stays up
that long for the next script, and nothing waits for it. An attached server is never
stopped, whoever started it.
"""

from __future__ import annotations

import contextlib
import logging
import os
import shutil
import sys
import tempfile
import threading
import time
import weakref
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from clio_agent.client.errors import ClioSDKError, error_from_response
from clio_agent.runtime.certificates import tls_context

if TYPE_CHECKING:
    from clio_agent.client.client import ClioClient
    from clio_agent.client.deploy import Local
    from clio_agent.client.inprocess import InProcessServer
    from clio_agent.client.launcher import Launcher
    from clio_agent.client.lease import Lease
    from clio_agent.client.options import ClioOptions

logger = logging.getLogger("clio_agent.client")

#: Seconds to wait for the server's own model while it is still being set up.
PROVIDER_SETTLE_S = 60.0
#: Seconds to wait for a server that answers health but is still starting its services.
READY_TIMEOUT_S = 300.0
#: Seconds one provider read may take (it can probe the provider's sign-in).
PROVIDER_READ_TIMEOUT_S = 180.0
#: Seconds a server that takes the connection may be too busy to answer health.
BUSY_ANSWER_S = 30.0
#: Retry a missed connection when the script cannot start a replacement.
HEALTH_RETRY_S = 5.0
#: Seconds between reads of a server that is still starting.
POLL_S = 0.25
#: Seconds an isolated home's files may stay in use after its server has exited.
HOME_REMOVAL_S = 10.0


class ServerSetupError(ClioSDKError):
    """The script's own setup failed: no server, no model, a bad agent. The message
    says what went wrong and what to do."""


class ServerUnavailable(ServerSetupError):
    """No CLIO server can be used at the URL, and none may be started there."""


class ServerStartFailed(ServerSetupError):
    """A local CLIO server could not be started."""


class PolicyNotLoaded(ServerStartFailed):
    """CLIO did not start, because the managed policy of its computer cannot be used. The
    message names the policy and what is wrong with it."""


def start_failed(said: str, otherwise: str) -> ServerStartFailed:
    """The error for a server that stopped after printing ``said``.

    Args:
        said: Its last lines.
        otherwise: The message when they hold no reason with an error of its own.
    """

    from clio_agent.policy.sources import PolicyNoticeReason  # noqa: PLC0415
    from clio_agent.start_refusal import read_refusal  # noqa: PLC0415

    reason, message = read_refusal(said) or ("", "")
    if reason == PolicyNoticeReason.policy_not_loaded:
        return PolicyNotLoaded(message)
    return ServerStartFailed(otherwise)


class VersionMismatch(ServerSetupError):
    """The script and the server run different CLIO versions."""


class MissingModel(ServerSetupError):
    """Neither the script nor the server names a model."""


class ModelNotReachable(ServerSetupError):
    """The server cannot reach the model a run would use."""


class SettingRefused(ServerSetupError):
    """A setting of the server's process was asked of a server that cannot take it: one
    this script did not start, or one whose operator's policy holds it.

    Attributes:
        key: The config key.
        value: The value asked for.
    """

    def __init__(
        self,
        key: str,
        value: Any,
        url: str,
        has: str = "",
        *,
        who: str = "This script",
        asked: str = "",
    ) -> None:
        self.key, self.value, self._url, self._has = key, value, url, has
        asks = f"{who} asks for {asked or f'{key}={value!r}'}"
        if has:
            text = (
                f"{asks}. The CLIO server at {url} was not started by this script with that "
                f"setting, and {has}. A script can set it only on a server it starts: leave "
                "out on=, or give on=Local()."
            )
        else:
            text = (
                f"{asks}, and the operator's policy on this machine sets {key} to another "
                "value (a managed lock). A script cannot change it: leave the setting out, or "
                "ask whoever manages this machine."
            )
        super().__init__(text)

    def asked_by(self, who: str, asks: Mapping[str, str]) -> SettingRefused:
        """This refusal, naming the agent and the setting as its script wrote it."""

        asked = asks.get(self.key, "")
        return SettingRefused(self.key, self.value, self._url, self._has, who=who, asked=asked)


class _ServerStopping(Exception):
    """The server was on its way out when this script attached."""


#: Deprecated name of :class:`MissingModel`: connecting no longer requires the server to
#: have a model, so nothing raises this for a server without one.
ProviderNotConfigured = MissingModel


@dataclass
class Connection:
    """How this client holds its server.

    Attributes:
        base_url: The server's origin (no server listens there when ``in_process``).
        started: This client started it. ``False``: it was already running, and any
            ``server_env`` given was not used.
        client_id: The registration with the server's attached-client count.
        lease: Renews it, where the server cannot watch this process.
        port: The server's port; 0 when ``in_process``.
        in_process: The server runs inside this process.
        server_env: What a started server was given in its environment by this client.
        isolated_home: The temporary home to remove once the server has exited.
        own_port: The port was picked for this server alone.
        log: The log file of a server inside this process.
        script_started: A script started it and only scripts use it. ``started`` says
            whether it was this one.
        launched_with: The launch settings it is known to have been started with.
        launch_file: The file they are in, when the server runs in this process.
        lm: The server's own model configuration, as read when it was ready.
        launcher: What found or started it, for a target with one (``Remote(Ssh(...))``).
        place: The server as messages name it, when ``base_url`` is only a way to it.
    """

    base_url: str
    started: bool
    client_id: str | None = None
    lease: Lease | None = field(default=None, repr=False)
    port: int = 0
    in_process: bool = False
    server_env: Mapping[str, str] = field(default_factory=dict, repr=False)
    isolated_home: str | None = None
    own_port: bool = False
    log: str = ""
    script_started: bool = False
    launched_with: Mapping[str, Any] = field(default_factory=dict)
    launch_file: str | None = None
    lm: dict[str, Any] = field(default_factory=dict, repr=False)
    launcher: Launcher | None = field(default=None, repr=False)
    place: str = ""


# --------------------------------------------------------------------------- #
# attach or start
# --------------------------------------------------------------------------- #


def _answers(base_url: str, token: str | None, within: float = 0.0) -> bool:
    """Whether a server answers at ``base_url``.

    Raises:
        ServerUnavailable: One answers and refuses this script's token.
    """

    headers = {"Authorization": f"Bearer {token}"} if token else {}
    give_up_at = time.monotonic() + BUSY_ANSWER_S
    deadline = time.monotonic() + within
    while True:
        try:
            response = httpx.get(
                base_url + "/v1/health", headers=headers, timeout=2.0, verify=tls_context()
            )
            if response.status_code in (200, 503, 401, 403) or time.monotonic() >= deadline:
                break
            time.sleep(0.5)
        except httpx.ReadTimeout:  # something took the connection: a busy server, not none
            if time.monotonic() > give_up_at:
                return False
        except httpx.HTTPError:
            if time.monotonic() >= deadline:
                return False
            time.sleep(0.5)
    if response.status_code in (401, 403):
        given = "refused this script's token" if token else "needs a token, and none was given"
        raise ServerUnavailable(
            f"The CLIO server at {base_url} {given}. Give the server's own: "
            "Remote(url, token=Secret.env('CLIO_TOKEN'))."
        )
    return response.status_code in (200, 503)


def _given_env(options: ClioOptions, server_env: Mapping[str, str] | None) -> dict[str, str]:
    provider = options.provider.server_env() if options.provider else {}
    return {**provider, **(server_env or {})}


def _launch_env(
    on: Local | None, given: Mapping[str, str], connection: Connection
) -> tuple[dict[str, str], tuple[str, ...]]:
    """What a server started for ``on`` gets in its environment, and what it must not
    inherit. Makes the temporary home of an isolated one."""

    from clio_agent.client.deploy import home_environment  # noqa: PLC0415

    if on is None:
        return dict(given), ()
    from clio_agent.client.launch import environment_of  # noqa: PLC0415

    launched, drop = environment_of(on)
    if not on.separate_home:
        return {**given, **launched}, drop
    if on.isolated:
        connection.isolated_home = tempfile.mkdtemp(prefix="clio-home-")
    home = on.home or connection.isolated_home or ""
    env, unset = home_environment(home, own_vault=on.own_vault)
    ephemeral_vault = {"CLIO_SECRET_STORE": "memory"} if (on.isolated and on.own_vault) else {}
    env = {
        **ephemeral_vault,
        **given,
        **env,
        **launched,
    }
    return env, (*unset, *drop)


def _start(
    options: ClioOptions, on: Local | None, env: Mapping[str, str], unset: tuple[str, ...] = ()
) -> bool:
    """Start a local server on the options' port; True when this call spawned it."""

    from clio_agent import serve  # noqa: PLC0415

    host = urlsplit(options.base_url).hostname or "127.0.0.1"
    host = "127.0.0.1" if host == "localhost" else host
    more: dict[str, Any] = {}
    if on is not None:
        from clio_agent.client.launch import key_of, settings_of  # noqa: PLC0415
        from clio_agent.serve_lookup import LAUNCH_KEY, OWN_PORT  # noqa: PLC0415

        more = {
            "launch_settings": settings_of(on),
            "linger_s": on.linger or 0.0,
            "record": {LAUNCH_KEY: key_of(on), OWN_PORT: on.own_server and on.port is None},
        }
    try:
        serve.ensure_server(
            options.port, host, stop_with_last_client=True, env=env or None, unset=unset, **more
        )
    except serve.ServeError as exc:
        payload = exc.payload if isinstance(exc.payload, dict) else {}
        log = payload.get("log")
        raise start_failed(
            str(payload.get("output") or ""),
            f"Could not start a CLIO server on port {options.port} ({exc.reason}): {exc}."
            + (f" Its log is {log}." if log else "")
            + " Check that clio-agent is installed in this Python environment "
            "(pip install clio-agent) and that the port is free, or start CLIO yourself "
            "(clio-agent serve) and attach to it with launch=False.",
        ) from exc
    action = serve.last_action() or {}
    return action.get("reason") == "spawned"


def _check_home(on: Local, port: int) -> None:
    """Refuse a running server that is not on the home ``on`` asks for."""

    if on.isolated:
        raise ServerUnavailable(
            f"A CLIO server already runs on port {port}, and Local(isolated=True) needs one "
            "of its own. Leave port= out to have a free one picked."
        )
    if on.home is None:
        return
    from clio_agent.serve import server_home  # noqa: PLC0415

    found = server_home(port)
    if found is not None and found and os.path.realpath(found) == os.path.realpath(on.home):
        return
    where = (
        "a home that cannot be read"
        if found is None
        else (f"the home {found}" if found else "the person's own home")
    )
    raise ServerUnavailable(
        f"The CLIO server on port {port} uses {where}, not {on.home}. Leave port= out to "
        "start one on that home, or leave home= out to attach to the one that runs."
    )


def _known_settings(on: Local, port: int) -> dict[str, Any]:
    """``on``'s launch settings, when the server on ``port`` was started with them."""

    from clio_agent.client.launch import key_of, required_by  # noqa: PLC0415
    from clio_agent.serve_lookup import launch_key  # noqa: PLC0415

    return required_by(on) if on.own_server and launch_key(port) == key_of(on) else {}


def _attach_or_start(
    options: ClioOptions,
    http: httpx.Client,
    on: Local | None,
    server_env: Mapping[str, str] | None,
) -> Connection:
    base_url = options.base_url
    connection = Connection(base_url, started=False, port=options.port)
    within = 0.0 if options.is_local and options.launch else HEALTH_RETRY_S
    if _answers(base_url, options.resolved_token(), within):
        if on is not None:
            _check_home(on, options.port)
            connection.launched_with = _known_settings(on, options.port)
        return connection
    if not options.is_local:
        raise ServerUnavailable(
            f"No CLIO server answers at {base_url}. A client starts servers only on "
            "this machine: deploy CLIO there and check the URL, or use a local url."
        )
    if not options.launch:
        raise ServerUnavailable(
            f"No CLIO server answers at {base_url}, and none may be started there "
            "(launch=False). Start CLIO (open the desktop app, or run clio-agent serve), "
            "check the address, or use Local() to have one started."
        )
    given = _given_env(options, server_env)
    env, unset = _launch_env(on, given, connection)
    connection.own_port = on is not None and on.own_server and on.port is None
    try:
        connection.started = _start(options, on, env, unset)
    except BaseException:
        _remove_home(connection)
        raise
    if connection.started:
        connection.server_env = given
    if on is not None:  # one another script started a moment earlier is attached to
        connection.launched_with = _known_settings(on, options.port)
    token = options.resolved_token()  # the started server's own record
    if token:
        http.headers["Authorization"] = f"Bearer {token}"
    return connection


def _launch_file(on: Local, connection: Connection) -> dict[str, str]:
    """Write ``on``'s launch settings for a server in this process; the variable naming
    the file. ``serve.ensure_server`` does it for one in a process of its own."""

    from clio_agent import launch_settings  # noqa: PLC0415
    from clio_agent.client.launch import required_by, settings_of  # noqa: PLC0415

    connection.launched_with = required_by(on)
    settings = settings_of(on)
    if not settings:
        return {launch_settings.LAUNCH_SETTINGS_ENV: ""}  # not one inherited from outside
    handle, path = tempfile.mkstemp(prefix="clio-launch-", suffix=".json")
    os.close(handle)
    connection.launch_file = path
    launch_settings.write(Path(path), settings)
    return {launch_settings.LAUNCH_SETTINGS_ENV: path}


def _check_launched(view: Mapping[str, Any], on: Local | None, connection: Connection) -> None:
    """Refuse a server this script started when a managed lock overrode what it was given.

    Raises:
        SettingRefused: The lock holds a launch setting at another value.
    """

    locked = (view.get("launch_settings") or {}).get("locked") or []
    if on is None or not connection.started or not locked:
        return
    from clio_agent.client.launch import settings_of  # noqa: PLC0415

    raise SettingRefused(locked[0], settings_of(on).get(locked[0]), connection.base_url)


def _start_in_process(
    server: InProcessServer,
    on: Local,
    options: ClioOptions,
    http: httpx.Client,
    server_env: Mapping[str, str] | None,
) -> Connection:
    """Start ``server`` in this process on the home ``on`` asks for, and wait for it."""

    from clio_agent.client.inprocess import InProcessUnavailable  # noqa: PLC0415

    given = _given_env(options, server_env)
    connection = Connection(options.base_url, started=True, in_process=True, server_env=given)
    env, unset = _launch_env(on, given, connection)
    try:
        server.start(env={**env, **_launch_file(on, connection)}, unset=unset)
        connection.log = server.log_path
        connection.lm = _await_ready(http)
        _check_launched(http.get("/v1/server/clients").json(), on, connection)
    except InProcessUnavailable as exc:
        close_connection(connection, http)
        raise ServerStartFailed(f"Could not start CLIO inside this process: {exc}.") from exc
    except ClioSDKError:
        close_connection(connection, http)
        raise
    except Exception as exc:
        kept = server.log_path if connection.isolated_home is None else ""
        close_connection(connection, http)
        raise ServerStartFailed(
            f"Could not start CLIO inside this process: {type(exc).__name__}: {exc}."
            + (f" Its log is {kept}." if kept else "")
            + " Leave "
            "in_process=True out to run the server in a process of its own."
        ) from exc
    except BaseException:  # an interrupt: nothing stays running, and the home goes
        close_connection(connection, http)
        raise
    return connection


# --------------------------------------------------------------------------- #
# the same version, registered, ready
# --------------------------------------------------------------------------- #


def read(http: httpx.Client, path: str, *, timeout: float | None = None) -> httpx.Response:
    """``GET path``, asked once more when the server closed the idle connection it was on.

    A server busy with its own start can close a kept connection just as a request goes out
    on it. Nothing was answered, and a read can be repeated; the retry gets a new connection.
    """

    given = httpx.USE_CLIENT_DEFAULT if timeout is None else timeout
    try:
        return http.get(path, timeout=given)
    except (httpx.RemoteProtocolError, httpx.ReadError, httpx.WriteError) as exc:
        logger.debug("reading %s again reason=idle_connection_closed error=%s", path, exc)
        return http.get(path, timeout=given)


@contextlib.contextmanager
def setting_up(place: Callable[[], str]) -> Iterator[None]:
    """Name the server and what to do when the connection to it breaks during set-up.

    Raises:
        ServerUnavailable: In place of the transport's own error.
    """

    try:
        yield
    except httpx.TransportError as exc:
        raise ServerUnavailable(
            f"The connection to the CLIO server {place()} broke while it was being set up "
            f"({exc or type(exc).__name__}). Run the script again; if it goes on, read that "
            "server's log."
        ) from exc


def _check_version(http: httpx.Client, connection: Connection) -> None:
    """Fail unless the server's CLIO version is this package's.

    Versions are the same when their version strings are identical. A development build
    carries the version of the release it is built from, so two builds of one checkout
    match; which commit or marketplace revision each has is not compared.
    """

    from clio_agent import __version__  # noqa: PLC0415

    # /v1/health carries no version once the server is up; capabilities always does.
    response = read(http, "/v1/capabilities")
    if not response.is_success:
        raise error_from_response(response)
    try:
        body = response.json()
    except ValueError:
        body = None
    if not isinstance(body, dict) or "capabilities" not in body:
        raise ServerUnavailable(
            f"What answers at {connection.base_url} is not a CLIO server. Check the URL, or "
            "choose another port."
        )
    found = str((body.get("versions") or {}).get("clio_agent") or "")
    if found == __version__:
        return
    running = f"CLIO {found}" if found else "a CLIO that does not report its version"
    fix = (
        f"Install the server's version here (pip install clio-agent=={found})"
        if found
        else "Update that server"
    )
    raise VersionMismatch(
        f"This script runs on CLIO {__version__}, and the server at {connection.base_url} is "
        f"{running}. A script needs a server of its own version. {fix}, update the server to "
        f"{__version__}, or start one of this version beside it: Local(port=...)."
    )


def _error_tag(response: httpx.Response) -> str:
    try:
        return str(response.json()["error"]["error"])
    except (ValueError, KeyError, TypeError):
        return ""


def _start_failure(response: httpx.Response) -> str | None:
    """Why the server's services will never start, from a 503 that says so."""

    try:
        error = response.json()["error"]
    except (ValueError, KeyError, TypeError):
        return None
    if not isinstance(error, dict) or error.get("error") != "task_runtime_unavailable":
        return None
    return str(error.get("message") or "no reason given")


def _until_started(http: httpx.Client, send: Any) -> httpx.Response:
    """``send()``'s response once the server stops answering that it is starting.

    ``/v1/health`` answers as soon as the process serves, before its task runtime (and
    so every session route) and its agent are ready: a 503 that says so is waited out,
    bounded by :data:`READY_TIMEOUT_S`, and the wait is announced once on stderr.
    """

    deadline = time.monotonic() + READY_TIMEOUT_S
    announce_at = time.monotonic() + 1.0
    announced = False
    while True:
        response: httpx.Response = send()
        if response.status_code != 503 or _error_tag(response) == "server_stopping":
            return response
        failure = _start_failure(response)
        if failure is not None:
            raise ServerStartFailed(
                f"The CLIO server at {str(http.base_url).rstrip('/')} is up but could not "
                f"start its services: {failure}"
            )
        if time.monotonic() > deadline:
            raise error_from_response(response)
        if not announced and time.monotonic() > announce_at:
            print("clio: waiting for the CLIO server to finish starting...", file=sys.stderr)
            announced = True
        time.sleep(POLL_S)


def _register(http: httpx.Client, *, pid: int | None = None) -> dict[str, Any]:
    """Register with the attached-client count, once the server's services are up.

    ``pid`` stands for this script on the server's machine, when that is another one.

    Raises:
        _ServerStopping: Its last client just left, and it is on its way out.
    """

    body: dict[str, Any] = {"kind": "sdk", "label": " ".join(sys.argv)[:200]}
    here = {**body, "pid": pid or os.getpid()}  # looked up on the server's machine
    local = http.base_url.host in ("127.0.0.1", "localhost", "::1")

    def attach(row: dict[str, Any]) -> httpx.Response:
        return _until_started(http, lambda: http.post("/v1/server/clients", json=row))

    response = attach(here if local else body)
    if response.status_code == 422:  # a forwarded port: this process runs elsewhere
        response = attach(body)
    if _error_tag(response) == "server_stopping":
        raise _ServerStopping
    if not response.is_success:
        raise error_from_response(response)
    return dict(response.json())


def _await_ready(http: httpx.Client) -> dict[str, Any]:
    """Wait until the server has started, and return its own model configuration.

    A server that is still building the agent for its own model (``configuring``) would
    refuse a run that names none, so that is waited out too, bounded by
    :data:`PROVIDER_SETTLE_S`. Having no model at all is not an error here.
    """

    deadline = time.monotonic() + PROVIDER_SETTLE_S
    while True:
        # A fresh home's first read re-probes the provider's sign-in: allow it time.
        response = _until_started(
            http, lambda: read(http, "/v1/providers/lm", timeout=PROVIDER_READ_TIMEOUT_S)
        )
        if not response.is_success:
            raise error_from_response(response)
        body: dict[str, Any] = response.json()
        if body.get("configured") or body.get("state") != "configuring":
            return body
        if time.monotonic() > deadline:
            logger.warning(
                "the server's own model is still being set up reason=server_model_unsettled "
                "waited_s=%g",
                PROVIDER_SETTLE_S,
            )
            return body
        time.sleep(POLL_S)


def hold(connection: Connection, http: httpx.Client, view: dict[str, Any]) -> None:
    """Keep the registration ``view`` answers, renewing it when it is a lease."""

    connection.client_id = str(view["client_id"])
    if view.get("lease_s"):
        from clio_agent.client.lease import Lease  # noqa: PLC0415

        connection.lease = Lease(http, view, lambda: _register(http))


def open_connection(
    options: ClioOptions,
    http: httpx.Client,
    *,
    on: Local | None = None,
    server_env: Mapping[str, str] | None = None,
    server: InProcessServer | None = None,
) -> Connection:
    """Attach or start, compare versions, register and wait (see the module docstring).

    Args:
        options: Where the server is.
        http: The client's HTTP connection.
        on: The local target, for its home; ``None`` for a remote one.
        server_env: Environment for a server this call starts.
        server: The server to start inside this process instead (``http`` talks to it).
    """

    from clio_agent.client.launcher import LaunchedOptions, open_launched  # noqa: PLC0415

    if isinstance(options, LaunchedOptions):
        return open_launched(options, http, server_env)
    if server is not None and on is not None:
        return _start_in_process(server, on, options, http, server_env)
    try:
        with setting_up(lambda: f"at {options.base_url}"):
            return _open(options, http, on, server_env)
    except _ServerStopping:
        if not options.is_local or not options.launch:
            raise ServerUnavailable(
                f"The CLIO server at {options.base_url} is stopping. Run this again once it "
                "has stopped, or start CLIO there."
            ) from None
    from clio_agent.serve_exit import await_server_exit  # noqa: PLC0415

    await_server_exit(options.port)  # it writes out what it holds; then start a new one
    try:
        with setting_up(lambda: f"at {options.base_url}"):
            return _open(options, http, on, server_env)
    except _ServerStopping:
        raise ServerUnavailable(
            f"The CLIO server at {options.base_url} is still stopping. Run this again."
        ) from None


def _open(
    options: ClioOptions,
    http: httpx.Client,
    on: Local | None,
    server_env: Mapping[str, str] | None,
) -> Connection:
    connection = _attach_or_start(options, http, on, server_env)
    try:
        try:
            _check_version(http, connection)
            view = _register(http)
        except httpx.ConnectError:
            if connection.started:
                raise
            raise _ServerStopping from None  # it answered a moment ago
        hold(connection, http, view)
        connection.script_started = bool(view.get("script_started"))
        connection.lm = _await_ready(http)
        _check_launched(view, on, connection)
        if on is not None:
            from clio_agent.client.launch import require, required_by  # noqa: PLC0415

            require(connection, http, required_by(on))
    except BaseException:
        close_connection(connection, http)
        raise
    return connection


# --------------------------------------------------------------------------- #
# letting go
# --------------------------------------------------------------------------- #


def close_connection(connection: Connection, http: httpx.Client) -> dict[str, Any]:
    """Release this client; stop a server it started once no one else is attached.

    Returns what happened: ``{"released", "attached", "stopped", "lingers_s"}``.
    """

    outcome: dict[str, Any] = {
        "released": True,
        "attached": None,
        "stopped": None,
        "lingers_s": None,
    }
    if connection.in_process:
        http.close()  # runs the server's shutdown: its transport is the server
        if connection.launch_file is not None:
            Path(connection.launch_file).unlink(missing_ok=True)
            connection.launch_file = None
        _remove_home(connection)
        return outcome
    remaining: int | None = None
    if connection.lease is not None:
        connection.client_id = connection.lease.stop()
        connection.lease = None
    if connection.client_id is not None:
        try:
            response = http.delete(f"/v1/server/clients/{connection.client_id}")
            if response.is_success:
                body = response.json()
                remaining = int(body.get("attached", 0))
                if remaining == 0 and not body.get("stopping") and body.get("linger_s"):
                    outcome["lingers_s"] = float(body["linger_s"])
        except httpx.HTTPError:
            remaining = None  # the server is gone: there is nothing left to release
        connection.client_id = None
    outcome["attached"] = remaining
    if connection.launcher is not None:
        http.close()  # ssh waits for a connection still open through its forward
        outcome["stopped"] = connection.launcher.stop(in_use=bool(remaining))
        return outcome
    if outcome["lingers_s"] is not None:
        return outcome  # it stops by itself once that has passed without a client
    if connection.started and remaining == 0:
        from clio_agent.serve_exit import await_server_exit  # noqa: PLC0415

        # The server stops itself when its last client leaves; wait for its tree.
        outcome["stopped"] = await_server_exit(connection.port)
    elif connection.started and remaining is None:
        from clio_agent import serve  # noqa: PLC0415

        # The release was not acknowledged: stop the server we started ourselves.
        outcome["stopped"] = serve.stop_server(connection.port)
    if outcome["stopped"] is not None:
        _remove_home(connection)
        if connection.own_port and outcome["stopped"].get("reason") == "stopped":
            from clio_agent import serve  # noqa: PLC0415

            serve.forget_server(connection.port)
    elif connection.isolated_home is not None:
        logger.warning(
            "the isolated home %s was kept reason=isolated_home_in_use attached=%s: another "
            "client still uses its server",
            connection.isolated_home,
            remaining,
        )
    return outcome


def _end_processes_of(home: str) -> None:
    """End what an isolated home's server left running detached (a package download).

    Every process that server started carries the home's unique path in its environment,
    and one that goes on would write the folder again.
    """

    import psutil  # noqa: PLC0415

    left: list[psutil.Process] = []
    for process in psutil.process_iter():
        try:
            if process.pid != os.getpid() and process.environ().get("CLIO_AGENT_HOME") == home:
                process.terminate()
                left.append(process)
        except (psutil.Error, OSError):  # gone, or another user's
            continue
    if not left:
        return
    logger.info("ended %d detached processes of the isolated home %s", len(left), home)
    for process in psutil.wait_procs(left, timeout=HOME_REMOVAL_S)[1]:
        with contextlib.suppress(psutil.Error):
            process.kill()


def _remove_home(connection: Connection) -> None:
    """Remove an isolated home, once its server has exited."""

    home, connection.isolated_home = connection.isolated_home, None
    if home is None:
        return
    _end_processes_of(home)
    deadline = time.monotonic() + HOME_REMOVAL_S
    while True:
        try:
            shutil.rmtree(home)
            return
        except FileNotFoundError:
            if not os.path.exists(home):
                return
        except OSError as exc:
            if time.monotonic() > deadline:
                logger.warning(
                    "the isolated home %s was not removed reason=isolated_home_not_removed "
                    "error=%r; delete it yourself",
                    home,
                    exc,
                )
                return
        time.sleep(POLL_S)


# --------------------------------------------------------------------------- #
# the banner
# --------------------------------------------------------------------------- #


@dataclass(frozen=True)
class ConnectionFacts:
    """What the banner's first line says about a client's server.

    Attributes:
        started: This script started it, and so owns it.
        script_started: An earlier script did, and only scripts use it.
        in_process: It runs inside this process.
        url: Where it answers; empty when ``in_process``.
        port: Its port; 0 when ``in_process``.
        ready_s: Seconds from the server's launch until it could run a turn, from its own
            start-up record. ``None`` for an attached server, or when it kept no record.
        place: The machine and port of a server reached through a launcher, else empty.
        log: The log file of a server inside this process.
    """

    started: bool
    in_process: bool
    url: str
    port: int
    ready_s: float | None
    place: str = ""
    log: str = ""
    script_started: bool = False

    def __str__(self) -> str:
        took = f" in {self.ready_s:.1f} s" if self.ready_s is not None else ""
        if self.in_process:
            log = f"; its log is {self.log}" if self.log else ""
            return f"started CLIO inside this process{took}{log}"
        if self.place:
            did = "started a" if self.started else "attached to the"
            owns = "owns it" if self.started else "does not own it"
            return f"{did} CLIO server on {self.place} (this script {owns}){took}"
        if self.started:
            return f"started a CLIO server on port {self.port} (this script owns it){took}"
        whose = (
            "an earlier script started it" if self.script_started else "this script does not own it"
        )
        return f"attached to the CLIO server at {self.url} ({whose})"


def _ready_seconds(client: ClioClient) -> float | None:
    """When the started server could first run a turn, from ``GET /v1/health``'s ``boot``."""

    try:
        boot = client._request("GET", "/v1/health", ok_statuses=(503,)).json().get("boot") or {}
    except ClioSDKError as exc:
        logger.warning("no start-up time reason=boot_record_unreadable error=%s", exc)
        return None
    marks = boot.get("marks") or {}
    ready = [marks[name] for name in ("task_runtime_ready", "agent_ready") if name in marks]
    return float(max(ready)) if ready else None


def connection_facts(client: ClioClient) -> ConnectionFacts:
    """How ``client`` holds its server, opening it when it is not open yet."""

    client.open()
    connection = client.connection
    if connection is None:  # a transport the caller supplied: nothing was attached
        return ConnectionFacts(False, True, "", 0, None)
    return ConnectionFacts(
        started=connection.started,
        in_process=connection.in_process,
        url="" if connection.in_process else connection.base_url,
        port=connection.port,
        ready_s=_ready_seconds(client) if connection.started else None,
        place=connection.place,
        log=connection.log,
        script_started=connection.script_started and not connection.started,
    )


_print_lock = threading.Lock()
#: The open clients whose server's line was printed.
_printed: weakref.WeakSet[ClioClient] = weakref.WeakSet()


def print_connection(client: ClioClient) -> None:
    """The banner's first line, on stderr: how this script holds ``client``'s server.

    Once per server, whoever connected first, for as long as the script holds it.
    """

    with _print_lock:
        url = client.options.base_url
        if any(not known.closed and known.options.base_url == url for known in _printed):
            return
        _printed.add(client)
    print(f"clio: {connection_facts(client)}.", file=sys.stderr, flush=True)


def print_banner(client: ClioClient) -> None:
    """The whole banner of a client opened with ``ClioOptions`` alone, on stderr."""

    print_connection(client)
    lm = client.connection.lm if client.connection is not None else {}
    model = client.options.session_model or (
        f"{lm.get('provider_id') or lm.get('provider')}/{lm.get('model')}"
        if lm.get("configured") and lm.get("model")
        else "the server has none set yet"
    )
    print(
        f"clio: model      {model}\n"
        "clio: nothing will be asked: every permission is granted (your deny rules still "
        "apply), plugins are trusted, tools take their defaults and questions are answered "
        "'the user is not available'.",
        file=sys.stderr,
        flush=True,
    )


def print_approved(question: str, answer: dict[str, Any]) -> None:
    """Announce a tool's input request approved with its defaults, on stderr."""

    chosen = ", ".join(str(value) for value in answer.values()) or "its default"
    print(f"clio: approved for this run: {question} ({chosen}).", file=sys.stderr, flush=True)


def print_refused(what: str, why: str) -> None:
    """Announce an offer refused because nobody was there to answer it, on stderr."""

    print(f"clio: not done in this run: {what}. {why}", file=sys.stderr, flush=True)


def print_unattended(row: dict[str, Any]) -> None:
    """Announce a question of trust the run's setting answered with nobody there, on stderr."""

    said = "accepted" if row.get("answer") == "accept" else "refused"
    what = str(row.get("question") or row.get("subject") or "")
    print(f"clio: {said} for this run, with nobody there: {what}", file=sys.stderr, flush=True)


def print_trusted(plugin: str, settings: list[dict[str, Any]] | None = None) -> None:
    """Announce a plugin trusted during a run, and what each of its settings is, on stderr."""

    from clio_agent.plugins.settings_report import describe  # noqa: PLC0415

    lines = [f"clio: trusted plugin {plugin} for this run."]
    lines += [f"clio:   {row['plugin']}: {describe(row)}" for row in settings or []]
    print("\n".join(lines), file=sys.stderr, flush=True)


__all__ = [
    "Connection",
    "ConnectionFacts",
    "MissingModel",
    "ModelNotReachable",
    "ProviderNotConfigured",
    "PolicyNotLoaded",
    "ServerSetupError",
    "ServerStartFailed",
    "ServerUnavailable",
    "SettingRefused",
    "VersionMismatch",
    "close_connection",
    "connection_facts",
    "open_connection",
    "print_approved",
    "print_banner",
    "print_connection",
    "print_refused",
    "print_trusted",
    "print_unattended",
    "read",
    "setting_up",
]
