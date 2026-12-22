"""Attach to a CLIO server or start one, and let go of it: a client's server lifecycle.

Opening a :class:`~clio_agent.client.ClioClient`:

1. **Attach** when a server answers ``GET /v1/health`` at ``options.url``.
2. Otherwise **start** one on this machine (``clio_agent.serve.ensure_server``, which
   runs ``clio-agent serve`` on the configured port) when ``options.launch`` is true
   and the URL is local. A remote URL that does not answer, or ``launch=False`` with
   nothing running, raises :class:`ServerUnavailable` naming the URL and the fix.
3. **Register** with the server's attached-client count (``/v1/server/clients``), so
   the desktop app and other scripts can share it.
4. Check a model provider is configured (:class:`ProviderNotConfigured` otherwise). A
   server this client starts gets ``options.provider`` (with its key) in its environment.
5. Print one banner to stderr.

Closing releases the registration. A server this client started is stopped only when
no other client is attached; it then stops itself, and this waits for its process
tree to exit (``clio_agent.serve_exit``). An attached server is never stopped.
"""

from __future__ import annotations

import os
import sys
import time
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

import httpx

from clio_agent.client.errors import ClioSDKError

if TYPE_CHECKING:
    from clio_agent.client.options import ClioOptions

#: Seconds to wait for a provider that is still configuring before calling it missing.
PROVIDER_SETTLE_S = 60.0
#: Seconds to wait for a server that answers health but is still starting its services.
READY_TIMEOUT_S = 300.0
#: Seconds one provider read may take (it can probe the provider's sign-in).
PROVIDER_READ_TIMEOUT_S = 180.0


class ServerSetupError(ClioSDKError):
    """The script's own setup failed: no server, no provider, a bad agent. The message
    says what went wrong and what to do."""


class ServerUnavailable(ServerSetupError):
    """No CLIO server answers at the URL, and none may be started there."""


class ServerStartFailed(ServerSetupError):
    """A local CLIO server could not be started."""


class ProviderNotConfigured(ServerSetupError):
    """The server has no model provider configured."""


@dataclass
class Connection:
    """How this client holds its server."""

    base_url: str
    started: bool
    client_id: str | None = None
    port: int = 0


def _answers(base_url: str, token: str | None) -> bool:
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    try:
        response = httpx.get(base_url + "/v1/health", headers=headers, timeout=2.0)
    except httpx.HTTPError:
        return False
    return response.status_code in (200, 503)


def _start(options: ClioOptions) -> bool:
    """Start a local server on the options' port; True when this call spawned it."""

    from clio_agent import serve  # noqa: PLC0415

    host = urlsplit(options.base_url).hostname or "127.0.0.1"
    host = "127.0.0.1" if host == "localhost" else host
    try:
        serve.ensure_server(
            options.port,
            host,
            stop_with_last_client=True,
            env=options.provider.server_env() if options.provider else None,
        )
    except serve.ServeError as exc:
        payload = exc.payload if isinstance(exc.payload, dict) else {}
        log = payload.get("log")
        raise ServerStartFailed(
            f"Could not start a CLIO server on port {options.port} ({exc.reason}): {exc}."
            + (f" Its log is {log}." if log else "")
            + " Check that clio-agent is installed in this Python environment "
            "(pip install clio-agent) and that the port is free, or start CLIO yourself "
            "(clio-agent serve) and open the client with launch=False."
        ) from exc
    action = serve.last_action() or {}
    return action.get("reason") == "spawned"


def _register(http: httpx.Client) -> str | None:
    """Register with the attached-client count, once the server's services are up.

    ``/v1/health`` answers as soon as the process serves, before its task runtime
    (and so every session route) is ready: a 503 that says so is waited out, bounded
    by :data:`READY_TIMEOUT_S`, and the wait is announced once on stderr.
    """

    deadline = time.monotonic() + READY_TIMEOUT_S
    announced = False
    while True:
        response = http.post(
            "/v1/server/clients",
            json={"kind": "sdk", "pid": os.getpid(), "label": " ".join(sys.argv)[:200]},
        )
        if response.status_code != 503 or time.monotonic() > deadline:
            break
        if not announced:
            print("clio: waiting for the CLIO server to finish starting...", file=sys.stderr)
            announced = True
        time.sleep(1.0)
    if response.status_code == 404:
        return None  # an older server without the count: attach only, never stop it
    if not response.is_success:
        from clio_agent.client.errors import error_from_response  # noqa: PLC0415

        raise error_from_response(response)
    return str(response.json()["client_id"])


def _check_provider(http: httpx.Client) -> dict[str, Any]:
    """The server's model provider, once it is configured.

    The provider route answers 503 until the server's agent is ready, which can be after
    registration succeeds: that is waited out (bounded by :data:`READY_TIMEOUT_S`) and,
    past the bound, raised as the server's own reason, never as a missing provider.
    """

    ready_by = time.monotonic() + READY_TIMEOUT_S
    deadline = time.monotonic() + PROVIDER_SETTLE_S
    while True:
        # A fresh home's first read re-probes the provider's sign-in: allow it time.
        response = http.get("/v1/providers/lm", timeout=PROVIDER_READ_TIMEOUT_S)
        if response.status_code == 503:
            if time.monotonic() > ready_by:
                from clio_agent.client.errors import error_from_response  # noqa: PLC0415

                raise error_from_response(response)
            time.sleep(1.0)
            deadline = time.monotonic() + PROVIDER_SETTLE_S
            continue
        body = response.json()
        if body.get("configured"):
            return body
        if body.get("state") != "configuring" or time.monotonic() > deadline:
            raise ProviderNotConfigured(_provider_problem(body))
        time.sleep(1.0)


def _provider_problem(body: dict[str, Any]) -> str:
    """What is missing from the server's model configuration, and how to supply it.

    A provider named without a model (``CLIO_LM_PROVIDER`` alone on a fresh machine or
    a CI runner) is reported as exactly that, not as a missing provider.
    """

    detail = body.get("error") or body.get("status_message") or ""
    provider = str(body.get("provider_id") or body.get("provider") or "")
    if provider and not str(body.get("model") or "").strip():
        return (
            f"The CLIO server's model provider is {provider}, but no model is selected"
            + (f" ({detail})" if detail else "")
            + ". Name one in the script, ClioOptions(provider=Provider("
            f"{provider!r}, model=...)), set CLIO_LM_MODEL before the server starts, or "
            "choose a model in CLIO."
        )
    return (
        f"The CLIO server has no model provider ({detail or 'none is configured'}). Name "
        "one in the script, ClioOptions(provider=Provider('anthropic', "
        "model='claude-sonnet-5-5')) with ANTHROPIC_API_KEY set, set CLIO_LM_PROVIDER, "
        "CLIO_LM_MODEL and the provider's key before the server starts, or sign in to a "
        "provider in CLIO."
    )


def open_connection(options: ClioOptions, http: httpx.Client) -> Connection:
    """Attach or start, register and check the provider (see the module docstring)."""

    base_url = options.base_url
    started = False
    if not _answers(base_url, options.resolved_token()):
        if not options.is_local:
            raise ServerUnavailable(
                f"No CLIO server answers at {base_url}. A client starts servers only on "
                "this machine: deploy CLIO there and check the URL, or use a local url."
            )
        if not options.launch:
            raise ServerUnavailable(
                f"No CLIO server answers at {base_url}, and launch=False. Start CLIO "
                "(open the desktop app, or run clio-agent serve), or allow launch=True."
            )
        started = _start(options)
        token = options.resolved_token()  # the started server's own record
        if token:
            http.headers["Authorization"] = f"Bearer {token}"
    connection = Connection(base_url, started, port=options.port)
    try:
        connection.client_id = _register(http)
        provider = _check_provider(http)
    except BaseException:
        close_connection(connection, http)
        raise
    if options.banner:
        print_banner(connection, options, provider)
    return connection


def close_connection(connection: Connection, http: httpx.Client) -> dict[str, Any]:
    """Release this client; stop a server it started once no one else is attached.

    Returns what happened: ``{"released", "attached", "stopped"}``.
    """

    remaining: int | None = None
    if connection.client_id is not None:
        try:
            response = http.delete(f"/v1/server/clients/{connection.client_id}")
            if response.is_success:
                remaining = int(response.json().get("attached", 0))
        except httpx.HTTPError:
            remaining = None  # the server is gone: there is nothing left to release
        connection.client_id = None
    outcome: dict[str, Any] = {"released": True, "attached": remaining, "stopped": None}
    if connection.started and remaining == 0:
        from clio_agent.serve_exit import await_server_exit  # noqa: PLC0415

        # The server stops itself when its last client leaves; wait for its tree.
        outcome["stopped"] = await_server_exit(connection.port)
    elif connection.started and remaining is None:
        from clio_agent import serve  # noqa: PLC0415

        # The release was not acknowledged: stop the server we started ourselves.
        outcome["stopped"] = serve.stop_server(connection.port)
    return outcome


def print_banner(connection: Connection, options: ClioOptions, provider: dict[str, Any]) -> None:
    """The one startup banner, on stderr."""

    how = (
        f"started a CLIO server on port {connection.port}"
        if connection.started
        else f"attached to the CLIO server at {connection.base_url}"
    )
    model = provider.get("model") or "the session default"
    print(
        f"clio: {how} (model provider: {provider.get('provider') or 'configured'}, "
        f"{model}).\n"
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


def print_trusted(plugin: str, settings: list[dict[str, Any]] | None = None) -> None:
    """Announce a plugin trusted during a run, and what each of its settings is, on stderr."""

    from clio_agent.plugins.settings_report import describe  # noqa: PLC0415

    lines = [f"clio: trusted plugin {plugin} for this run."]
    lines += [f"clio:   {row['plugin']}: {describe(row)}" for row in settings or []]
    print("\n".join(lines), file=sys.stderr, flush=True)


__all__ = [
    "Connection",
    "ProviderNotConfigured",
    "ServerSetupError",
    "ServerStartFailed",
    "ServerUnavailable",
    "close_connection",
    "open_connection",
    "print_banner",
    "print_approved",
    "print_refused",
    "print_trusted",
]
