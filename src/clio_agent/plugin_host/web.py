"""``host.web``: requests to the hosts a plugin may reach, with a sign-in CLIO adds.

The request leaves from the server, so the sign-in is attached here and nowhere earlier: the
plugin's code names it, and never has it. What is attached is

* a connection the person saved (:mod:`clio_agent.vault`), renewed when it is due, or
* a secret the person gave this one plugin (:mod:`clio_agent.plugins.plugin_secrets`).

It goes only to the hosts the plugin's card lists for it, over TLS unless that is this computer,
and is taken out of the answer should the host say it back. A sign-in that is not there is asked
for (:mod:`~clio_agent.plugin_host.key_question`). A host nobody declared, another method than
``GET`` or ``HEAD`` from code that only reads, and an NDP endpoint the person neither connected nor
read on the plugin's card are asked about at once (:mod:`~clio_agent.plugin_host.reach`). Two
things are closed and never asked about: CLIO's own service, and a sign-in at a host that is not its own.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

from clio._host_rules import HostAccess
from clio.host import HostError, HostReason, WebResponse
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host import key_question, reach
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugins.declaration import SignInPart
from clio_agent.runtime.certificates import tls_context

#: The most bytes of one answer.
MAX_BYTES = 64 * 1024 * 1024
#: How many redirects are followed.
_MAX_HOPS = 5
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
#: Headers that say who asks or for how long the line stays open: CLIO's to set.
_NOT_ITS_OWN = frozenset({"host", "content-length", "connection", "transfer-encoding"})


class HostWeb:
    """:class:`clio.host.Web`."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def request(
        self,
        url: str,
        *,
        method: str = "GET",
        headers: Mapping[str, str] | None = None,
        body: str | bytes = b"",
        sign_in: str = "",
        timeout: float | None = None,
    ) -> WebResponse:
        """:meth:`clio.host.Web.request`."""

        part = self._sign_in(sign_in) if sign_in else None
        given = {name.lower(): str(value) for name, value in (headers or {}).items()}
        if refused := sorted(_NOT_ITS_OWN & set(given)):
            raise HostError(HostReason.invalid, f"CLIO sets {', '.join(refused)} itself")
        if part is not None and part.header.lower() in given:
            raise HostError(HostReason.invalid, f"CLIO sets {part.header} for {part.name}")
        method = method.upper()
        data = body.encode() if isinstance(body, str) else body
        if part is not None and _entry(url) not in part.hosts:
            raise HostError(
                HostReason.sign_in_unknown,
                f"{part.name} is for {', '.join(part.hosts)}, not for {_entry(url)}",
            )
        if part is not None and part.connection is not None:
            _own_host(part, _entry(url))
        withdrawn = threading.Event()
        try:
            secret = await run_off_loop(self._secret, part, withdrawn) if part is not None else ""
        finally:
            withdrawn.set()  # the run that waited was stopped: its question goes
        return await self._sent(method, url, given, data, part, secret, timeout)

    async def _sent(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        part: SignInPart | None,
        secret: str,
        timeout: float | None,
    ) -> WebResponse:
        """The answer, after redirects. ``timeout`` is for the hosts: how long a person takes to
        answer a question does not count."""

        import httpx  # noqa: PLC0415

        left, first = timeout, _entry(url)
        async with httpx.AsyncClient(
            follow_redirects=False, timeout=None, verify=tls_context()
        ) as client:
            for _ in range(_MAX_HOPS + 1):
                signed = part if part is not None and _entry(url) in part.hosts else None
                if signed is not None and signed.connection is not None:
                    _own_host(signed, _entry(url))
                await self.check(url, method=method, sign_in=signed)
                sent = dict(headers)
                if part is not None and signed is not None:
                    if urlsplit(url).scheme != "https" and not _is_here(url):
                        raise HostError(
                            HostReason.invalid, f"{part.name} is sent over https:// only"
                        )
                    sent[part.header] = f"{part.scheme} {secret}".strip()
                began = time.monotonic()
                try:
                    async with (
                        asyncio.timeout(left),
                        client.stream(method, url, headers=sent, content=body) as answer,
                    ):
                        status, said = answer.status_code, dict(answer.headers)
                        data = await _read(answer)
                except TimeoutError as exc:
                    raise HostError(
                        HostReason.request_failed, f"{first} did not answer in {timeout:g} seconds"
                    ) from exc
                except httpx.HTTPError as exc:
                    # The message of some errors has the address, never a header.
                    raise HostError(
                        HostReason.request_failed, f"{_entry(url)}: {type(exc).__name__}: {exc}"
                    ) from exc
                if left is not None:
                    left = max(0.0, left - (time.monotonic() - began))
                self._note(method, url, status, part)
                to = said.get("location") if status in _REDIRECTS else None
                if not to:
                    return _answer(status, said, data, url, secret)
                url = urljoin(url, to)
                if status == 303 or (status in (301, 302) and method == "POST"):
                    method, body = "GET", b""
                    headers.pop("content-type", None)
        raise HostError(HostReason.request_failed, f"{_entry(url)} redirects without end")

    # ---- where it may go ------------------------------------------------------------

    async def check(
        self,
        url: str,
        withdrawn: threading.Event | None = None,
        *,
        method: str = "",
        sign_in: SignInPart | None = None,
    ) -> None:
        """Raise unless the plugin may send this there; ask about what nobody allowed.

        It is asked for ``host.web`` and for each connection of a plugin's process, whose method
        nobody can see. ``withdrawn`` takes the question away once it is set: the process that
        waits for it is gone.

        Raises:
            HostError: ``host_not_allowed``, ``method_not_allowed``, ``invalid``, or ``stopped`` when the
                question went without an answer.
        """

        from clio_agent.gact.views.hosts import is_clio  # noqa: PLC0415
        from clio_agent.plugins.network_hosts import (  # noqa: PLC0415
            HostPlace,
            check_host,
            place_of,
        )

        entry, scope = _entry(url), self._scope
        if place_of(entry) is HostPlace.internet and urlsplit(url).scheme != "https":
            raise HostError(HostReason.invalid, f"{entry} is reached over https:// only")
        try:
            check_host(entry)
        except ValueError as exc:
            raise HostError(HostReason.invalid, f"{entry} {exc}") from exc
        if is_clio(entry):
            raise HostError(HostReason.host_not_allowed, f"{entry} is CLIO's own service")
        port = _port(url)
        wanted = await run_off_loop(self._beyond, entry, method, sign_in)
        if wanted:
            await run_off_loop(reach.ask, scope, wanted, port, withdrawn or threading.Event())
        # Only an allowed name is looked up: to look one up already tells its owner something.
        if any(map(is_clio, await _addresses(url, port))):
            raise HostError(HostReason.host_not_allowed, f"{entry} leads to CLIO's own service")

    def _beyond(self, entry: str, method: str, sign_in: SignInPart | None) -> reach.Reach:
        """What of a request the card does not have and nobody allowed yet.

        The hosts of ``network`` and of the sign-ins are on the card, so accepting it approved
        them, for a data function too.
        """

        scope = self._scope
        network = scope.declaration.network if scope.declaration is not None else ()
        listed = [*network, *(host for part in self._listed() for host in part.hosts)]
        reads_only = scope.access is not HostAccess.full
        asks = sign_in is not None and self._not_connected(sign_in, entry)
        wanted = reach.Reach(
            entry,
            new_host=entry not in listed,
            method=method if reads_only and method and method not in reach.READS else "",
            sign_in=str(sign_in.connection) if sign_in is not None and asks else "",
        )
        return reach.beyond(scope, wanted) if wanted else wanted

    # ---- the sign-in ----------------------------------------------------------------

    def _listed(self) -> tuple[SignInPart, ...]:
        declared = self._scope.declaration
        return declared.of(SignInPart) if declared is not None else ()

    def _sign_in(self, name: str) -> SignInPart:
        part = next((part for part in self._listed() if part.name == name), None)
        if part is None:
            raise HostError(
                HostReason.sign_in_unknown, f"the plugin's class lists no sign-in {name!r}"
            )
        return part

    def _not_connected(self, part: SignInPart, entry: str) -> bool:
        """Whether a sign-in goes to an endpoint of the person's that they neither connected nor
        read on the plugin's card. Its service has no hosts of its own (:func:`_own_host`)."""

        from clio_agent.gact.agents.resolution import plugin_service  # noqa: PLC0415
        from clio_agent.plugins import seen_cards  # noqa: PLC0415
        from clio_agent.providers.api_hosts import provider_api_hosts  # noqa: PLC0415

        if part.connection is None or provider_api_hosts(part.connection) is not None:
            return False
        scope = self._scope
        state = plugin_service(scope.app).store.view()
        return entry not in self._endpoints() and not seen_cards.was_seen(
            state, scope.marketplace, scope.plugin
        )

    def _endpoints(self) -> set[str]:
        """The NDP endpoints the person connected with their sign-in."""

        storage = getattr(self._scope.app.state, "connected_storage", None)
        if storage is None:
            return set()
        rows = storage.ndp_endpoints.connections(self._scope.workspace_id, include_hidden=True)
        return {_entry(row.url) for row in rows if row.authentication == "ndp"}

    def _secret(self, part: SignInPart, withdrawn: threading.Event) -> str:
        """The sign-in's value. The person is asked for one that is not there, and waited for."""

        try:
            return self._saved(part)
        except HostError as missing:
            if missing.reason is not HostReason.sign_in_missing:
                raise
            key_question.ask(self._scope, part, missing, withdrawn)
        return self._saved(part)

    def _saved(self, part: SignInPart) -> str:
        from clio_schemas.vault import ApiKey, Bearer, VaultError  # noqa: PLC0415

        from clio_agent.plugins.plugin_secrets import plugin_secret  # noqa: PLC0415
        from clio_agent.vault import get_vault  # noqa: PLC0415

        scope = self._scope
        if part.connection is None:
            value = plugin_secret(scope.marketplace, scope.plugin, part.name)
            if not value:
                raise key_question.not_given(scope, part)
            return value
        try:
            found = get_vault().get(part.connection)
        except VaultError as exc:
            raise HostError(HostReason.sign_in_missing, str(exc)) from exc
        if isinstance(found.secret, Bearer):
            return str(found.secret.token).strip()
        if isinstance(found.secret, ApiKey):
            return str(found.secret.key).strip()
        raise HostError(
            HostReason.sign_in_missing,
            f"the saved {part.connection} connection has no token a request can carry",
        )

    def _note(self, method: str, url: str, status: int, part: SignInPart | None) -> None:
        """Keep that the plugin sent a request: where to and as whom, not what."""

        from clio_agent.gact.runtime.globals import _emit_semantic_event  # noqa: PLC0415

        scope, entry = self._scope, _entry(url)
        if not scope.session_id:
            return
        _emit_semantic_event(
            scope.app,
            scope.session_id,
            EVENT_TYPE,
            turn_id=scope.turn,
            status="completed",
            summary=f"{scope.plugin} sent a request to {entry}.",
            actor={"role": "plugin", "plugin": scope.plugin},
            subject={"host": entry, "call": scope.call},
            payload={
                "plugin": scope.plugin,
                "host": entry,
                "method": method,
                "status": status,
                "sign_in": part.name if part is not None else "",
                "call": scope.call,
            },
        )


#: The semantic event of a request a plugin sent.
EVENT_TYPE = "plugin.web.request"


def _own_host(part: SignInPart, entry: str) -> None:
    """Raise when a connection is one to a service whose hosts CLIO knows, and ``entry`` is
    none of them. A stored sign-in is not sent elsewhere, whoever would allow it."""

    from clio_agent.providers.api_hosts import provider_api_hosts  # noqa: PLC0415

    assert part.connection is not None
    known = provider_api_hosts(part.connection)
    if known is not None and entry not in known:
        raise HostError(
            HostReason.host_not_allowed,
            f"the {part.connection} sign-in goes to {', '.join(sorted(known))} only, not to "
            f"{entry}. To ask a model, use host.models",
        )


def _port(url: str) -> int:
    parts = urlsplit(url)
    return parts.port or (443 if parts.scheme == "https" else 80)


def _entry(url: str) -> str:
    """The host of an address, written as in ``network``.

    Raises:
        HostError: ``invalid`` when the text is no address of a web service.
    """

    from clio_agent.plugins.network_hosts import HostPlace, place_of  # noqa: PLC0415

    try:
        parts = urlsplit(url)
        host, port = (parts.hostname or "").lower(), _port(url)
    except ValueError:
        host = ""
    if not host or parts.scheme not in ("http", "https") or parts.username is not None:
        raise HostError(HostReason.invalid, f"{url!r} is no http:// or https:// address")
    usual = {443} if place_of(host) is HostPlace.internet else {80, 443}
    return host if port in usual else f"{host}:{port}"


def _is_here(url: str) -> bool:
    from clio_agent.plugins.network_hosts import HostPlace, place_of  # noqa: PLC0415

    return place_of(_entry(url)) is HostPlace.this_computer


async def _addresses(url: str, port: int) -> list[str]:
    """What a name stands for, so that no name for this computer hides CLIO's own service."""

    try:
        found = await asyncio.get_running_loop().getaddrinfo(
            urlsplit(url).hostname, port, type=socket.SOCK_STREAM
        )
    except OSError:
        return []  # a proxy may know it; otherwise the request says that nobody does
    # This computer has one name here: no entry is an IPv6 address.
    hosts = {"127.0.0.1" if str(row[4][0]) == "::1" else str(row[4][0]) for row in found}
    return [f"{host}:{port}" for host in hosts if ":" not in host]


async def _read(answer: Any) -> bytes:
    parts, size = [], 0
    async for part in answer.aiter_bytes():
        size += len(part)
        if size > MAX_BYTES:
            raise HostError(
                HostReason.request_failed, f"the answer is larger than {MAX_BYTES >> 20} MB"
            )
        parts.append(part)
    return b"".join(parts)


def _answer(
    status: int, headers: dict[str, str], body: bytes, url: str, secret: str
) -> WebResponse:
    """The answer as the plugin gets it: a sign-in a host says back is taken out."""

    # The body is decoded already, so what said how to is no longer true of it.
    headers = {
        name: value
        for name, value in headers.items()
        if name.lower() not in ("content-encoding", "content-length", "transfer-encoding")
    }
    if secret:
        body = body.replace(secret.encode(), b"[sign-in]")
        headers = {name: value.replace(secret, "[sign-in]") for name, value in headers.items()}
        url = url.replace(secret, "[sign-in]")
    return WebResponse(status, {name.lower(): value for name, value in headers.items()}, body, url)


__all__ = ["EVENT_TYPE", "HostWeb"]
