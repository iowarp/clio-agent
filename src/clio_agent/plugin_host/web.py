"""``host.web``: requests to the hosts a plugin may reach, with a sign-in CLIO adds.

The request leaves from the server, so the sign-in is attached here and nowhere earlier: the
plugin's code names it, and never has it. What is attached is

* a connection the person saved (:mod:`clio_agent.vault`), renewed when it is due, or
* a secret the person gave this one plugin (:mod:`clio_agent.plugins.plugin_secrets`).

It goes only to the hosts the plugin's card lists for it, over TLS unless that is this computer,
and is taken out of the answer should the host say it back. A host nobody declared is asked
about at once, as when a page of the plugin tries one; CLIO's own service is never reached.
"""

from __future__ import annotations

import asyncio
import socket
import threading
from collections.abc import Mapping
from typing import Any
from urllib.parse import urljoin, urlsplit

from clio._host_rules import HostAccess, web_method
from clio.host import HostError, HostReason, WebResponse
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.plugin_host._scope import HostScope
from clio_agent.plugins.declaration import SignInPart

#: The most bytes of one answer.
MAX_BYTES = 64 * 1024 * 1024
#: How many redirects are followed.
_MAX_HOPS = 5
_REDIRECTS = frozenset({301, 302, 303, 307, 308})
#: Headers that say who asks or for how long the line stays open: CLIO's to set.
_NOT_ITS_OWN = frozenset({"host", "content-length", "connection", "transfer-encoding"})


_ASKING_LOCK = threading.Lock()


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
        method = web_method(self._scope.access, method)
        data = body.encode() if isinstance(body, str) else body
        if part is not None and _entry(url) not in part.hosts:
            raise HostError(
                HostReason.sign_in_unknown,
                f"{part.name} is for {', '.join(part.hosts)}, not for {_entry(url)}",
            )
        if part is not None and part.connection is not None:
            await run_off_loop(self._own_host, part, _entry(url))
        secret = await run_off_loop(self._secret, part) if part is not None else ""
        try:
            async with asyncio.timeout(timeout):
                return await self._sent(method, url, given, data, part, secret)
        except TimeoutError as exc:
            raise HostError(
                HostReason.request_failed, f"{_entry(url)} did not answer in {timeout:g} seconds"
            ) from exc

    async def _sent(
        self,
        method: str,
        url: str,
        headers: dict[str, str],
        body: bytes,
        part: SignInPart | None,
        secret: str,
    ) -> WebResponse:
        import httpx  # noqa: PLC0415

        async with httpx.AsyncClient(follow_redirects=False, timeout=None) as client:
            for _ in range(_MAX_HOPS + 1):
                await self.check(url)
                sent = dict(headers)
                if part is not None and _entry(url) in part.hosts:
                    if part.connection is not None:
                        await run_off_loop(self._own_host, part, _entry(url))
                    if urlsplit(url).scheme != "https" and not _is_here(url):
                        raise HostError(
                            HostReason.invalid, f"{part.name} is sent over https:// only"
                        )
                    sent[part.header] = f"{part.scheme} {secret}".strip()
                try:
                    async with client.stream(method, url, headers=sent, content=body) as answer:
                        status, said = answer.status_code, dict(answer.headers)
                        data = await _read(answer)
                except httpx.HTTPError as exc:
                    # The message of some errors has the address, never a header.
                    raise HostError(
                        HostReason.request_failed, f"{_entry(url)}: {type(exc).__name__}: {exc}"
                    ) from exc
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

    async def check(self, url: str, withdrawn: threading.Event | None = None) -> None:
        """Raise unless the plugin may connect there; ask about a host nobody declared.

        It is asked for ``host.web`` and for each connection of a plugin's process. ``withdrawn``
        takes the question away once it is set: the process that waits for it is gone.

        Raises:
            HostError: ``host_not_allowed``, ``invalid``, or ``stopped`` when the question went
                without an answer.
        """

        from clio_agent.gact.views.hosts import is_clio, reachable_hosts  # noqa: PLC0415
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
        network = scope.declaration.network if scope.declaration is not None else ()
        own = [host for part in self._listed() for host in part.hosts]
        port = _port(url)
        if scope.access is HostAccess.data:
            if entry not in own:
                raise HostError(
                    HostReason.host_not_allowed,
                    f"a data function reaches the hosts of the plugin's sign_ins only, not "
                    f"{entry}: list it there, or let the page or a tool ask it",
                )
        elif entry not in await run_off_loop(
            reachable_hosts, scope.app, scope.marketplace, scope.plugin, [*network, *own]
        ) and not await run_off_loop(self._asked, entry, port, withdrawn or threading.Event()):
            raise HostError(
                HostReason.host_not_allowed,
                f"{scope.plugin} does not list {entry} in network, and it was not added",
            )
        # Only an allowed name is looked up: to look one up already tells its owner something.
        if any(map(is_clio, await _addresses(url, port))):
            raise HostError(HostReason.host_not_allowed, f"{entry} leads to CLIO's own service")

    def _asked(self, entry: str, port: int, withdrawn: threading.Event) -> bool:
        """Ask the person whether to add a host, as for a page of the plugin. Once: a "no"
        holds for the plugin in this conversation while the server runs, and what tries the
        host while the question waits has the same answer."""

        scope = self._scope
        with _asking(scope.app, (scope.plugin, entry, scope.session_id)):
            return self._answered(entry, port, withdrawn)

    def _answered(self, entry: str, port: int, withdrawn: threading.Event) -> bool:

        from clio_agent.gact import permission_gate as gate  # noqa: PLC0415
        from clio_agent.gact.runtime.grants import _host_action_for  # noqa: PLC0415
        from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415
        from clio_agent.gact.views.hosts import approve_host, approved_hosts  # noqa: PLC0415
        from clio_agent.plugins.network_hosts import place_of, split_host  # noqa: PLC0415

        scope, sid = self._scope, self._scope.session_id
        host = split_host(entry)[0]
        rule = _host_action_for(scope.app, workspace_id=scope.workspace_id, host=host, port=port)
        refused = _refused(scope.app)
        key = (scope.plugin, entry, sid)
        if rule == "deny" or not sid or key in refused or is_unattended(scope.app, sid):
            return False
        if entry in approved_hosts(scope.app, scope.marketplace, scope.plugin):
            return True  # while this waited
        title = (scope.declaration.title if scope.declaration is not None else "") or scope.plugin
        card = {
            "kind": "native",
            "permission_title": f"Let {title} connect to {entry}",
            "summary": f"{title} wants to connect to {entry}, which the plugin does not list. "
            f"Allowing adds it to what {title} may reach.",
            "answers": ["allow", "deny"],
            "consent": {"scope": "plugin_host", "plugin": title, "host": entry, "lasting": True},
        }
        answer = gate._ask_person(
            scope.app,
            sid,
            "plugin_view_host",
            {"host": entry, "place": place_of(entry).value, "plugin": scope.plugin, "view": ""},
            card,
            entry,
            gate.script_grants.approval_mode(scope.state.sessions.get(sid)),
            "ask",
            withdrawn,
        )
        if answer == "allow":
            approve_host(scope.app, scope.marketplace, scope.plugin, entry)
            return True
        if getattr(answer, "outcome", "") == "cancelled":
            raise HostError(HostReason.stopped, "the turn was stopped before the person's answer")
        refused.add(key)
        return False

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

    def _own_host(self, part: SignInPart, entry: str) -> None:
        """Raise unless the connection may be used at a host: one of its own service, or an
        endpoint of the person's.

        The person was asked about an endpoint when they set it up in CLIO, or on the plugin's
        card, which names it with the connection. A run nobody attends trusts its plugins with
        no question, so there only one that was set up counts.
        """

        from clio_agent.gact.unattended import is_unattended  # noqa: PLC0415
        from clio_agent.providers.api_hosts import provider_api_hosts  # noqa: PLC0415

        scope = self._scope
        assert part.connection is not None
        known = provider_api_hosts(part.connection)
        if known is not None:
            if entry not in known:
                raise HostError(
                    HostReason.host_not_allowed,
                    f"the {part.connection} sign-in goes to {', '.join(sorted(known))} only, not "
                    f"to {entry}. To ask a model, use host.models",
                )
        elif is_unattended(scope.app, scope.session_id) and entry not in self._endpoints():
            raise HostError(
                HostReason.host_not_allowed,
                f"nobody was asked about using the {part.connection} sign-in at {entry}: connect "
                "that endpoint in CLIO first",
            )

    def _endpoints(self) -> set[str]:
        """The NDP endpoints the person connected with their sign-in."""

        storage = getattr(self._scope.app.state, "connected_storage", None)
        if storage is None:
            return set()
        rows = storage.ndp_endpoints.connections(self._scope.workspace_id, include_hidden=True)
        return {_entry(row.url) for row in rows if row.authentication == "ndp"}

    def _secret(self, part: SignInPart) -> str:
        from clio_schemas.vault import ApiKey, Bearer, VaultError  # noqa: PLC0415

        from clio_agent.plugins.plugin_secrets import plugin_secret  # noqa: PLC0415
        from clio_agent.vault import get_vault  # noqa: PLC0415

        scope = self._scope
        if part.connection is None:
            value = plugin_secret(scope.marketplace, scope.plugin, part.name)
            if not value:
                raise HostError(
                    HostReason.sign_in_missing,
                    f"the person has not given {scope.plugin} its {part.title}: they give it "
                    "where CLIO shows the plugin",
                )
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


def _asking(app: Any, key: tuple[str, str, str]) -> threading.Lock:
    """One question at a time about a host, for a plugin in a conversation."""

    with _ASKING_LOCK:
        locks = getattr(app.state, "plugin_host_questions", None)
        if locks is None:
            locks = app.state.plugin_host_questions = {}
        return locks.setdefault(key, threading.Lock())  # type: ignore[no-any-return]


def _refused(app: Any) -> set[tuple[str, str, str]]:
    found = getattr(app.state, "plugin_refused_hosts", None)
    if found is None:
        found = app.state.plugin_refused_hosts = set()
    return found  # type: ignore[no-any-return]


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
