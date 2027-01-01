"""CLIO's side of the agent's ``gh`` and Git: it adds the sign-in, outside the fence.

A child that may use a GitHub account (:func:`route`) starts behind :mod:`.net_github`, which
carries what its ``gh`` and Git say to this module, in a tunnel on the child's own network
channel. Each request is then sent on over TLS that CLIO verifies:

* ``gh`` speaks plain HTTP on its Unix socket, for every host it asks. Its placeholder is
  replaced by the account's token when the host is one of that account's (:meth:`.Account.answers`),
  and is left out for any other host. A sign-in the program brought itself is sent as it is.
* Git speaks TLS, which ends here with a certificate that this Git alone trusts, for these
  hosts alone (:mod:`.github_authority`). Its request has no sign-in, or the placeholder, and
  gets the first of these the repository accepts: the account's, the person's own Git sign-in
  for the host, none. Which one that is shows at the start of each fetch and push. The second
  is the person's for other things too, so it is used for a child that could read it: where
  they have not said yes, Git is told which file to ask for (:attr:`GitHubReason.own_git_asks`).

The token is in no answer, so what runs in the fence can use the account while it runs and
cannot take it along. Every host is put to the network policy first and is recorded, as any
other connection of the child (:meth:`.Chokepoint.reach`).

What goes wrong is said in the answer, with a :class:`GitHubReason`. What concerns the account
is also kept for ``GET /v1/storage/providers`` (:func:`last_problem`) until a request succeeds.
"""

from __future__ import annotations

import base64
import contextlib
import hmac
import http.client
import ipaddress
import json
import logging
import re
import secrets
import socket
import sys
import uuid
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import TYPE_CHECKING, Any

from clio_agent.runtime import github_cli_account, net_github
from clio_agent.runtime.github_cli_account import PLACEHOLDER, Account, Source
from clio_agent.runtime.sign_ins import OWN_GIT_ASKS

if TYPE_CHECKING:
    from clio_agent.runtime.net_chokepoint import Chokepoint

logger = logging.getLogger(__name__)

_CHUNK = 64 * 1024
_HANDSHAKE_S = 30.0
#: How long GitHub may think about one request (a large push is unpacked before the answer).
_ANSWER_S = 900.0
_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "proxy-connection",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_HOST = re.compile(r"([A-Za-z0-9][A-Za-z0-9.-]{0,252})(?::([0-9]{1,5}))?")
#: The request that starts a fetch or a push; what it asks of the repository follows.
_START = re.compile(r"(?P<repository>/.+)/info/refs(?:\?.*)?")
_IN_REPOSITORY = re.compile(r"(?P<repository>/.+?)/(?:git-(?:upload|receive)-pack|info/lfs/.*)")
_NOT_ALLOWED = (401, 403, 404)


class GitHubReason(StrEnum):
    """Why the agent's ``gh`` or Git got no answer from GitHub."""

    unavailable = "github_forwarder_unavailable"
    unreachable = "github_unreachable"
    blocked = "github_blocked_by_network_policy"
    sign_in_refused = "github_sign_in_refused"
    not_for_this_program = "github_not_for_this_program"
    bad_request = "github_request_refused"
    own_git_asks = OWN_GIT_ASKS


@dataclass(frozen=True)
class Problem:
    """What last kept the agent's account from working; never credential material."""

    reason: GitHubReason
    message: str


_PROBLEM: Problem | None = None


def last_problem() -> Problem | None:
    """Why the agent's ``gh`` and Git could not use the account, until they can again."""

    return _PROBLEM


def _note(reason: GitHubReason, message: str, account: Account | None = None) -> None:
    """Log what went wrong, and keep it unless it is about an ``account`` other than the link."""

    global _PROBLEM  # noqa: PLW0603 - one link for the process
    if account is None or account.source is Source.link:
        _PROBLEM = Problem(reason, message)
    logger.warning("agent github reason=%s detail=%s", reason, message)


def _works() -> None:
    global _PROBLEM  # noqa: PLW0603 - one link for the process
    _PROBLEM = None


# --------------------------------------------------------------------------- #
# The children that may use an account, and what each is started with.
# --------------------------------------------------------------------------- #


@dataclass
class _Child:
    """One child: its key, and the sign-in each repository accepted from it."""

    key: str
    agent: bool
    #: Whether it may use what the person's own Git signs in with.
    own_git: bool
    chosen: dict[tuple[str, str], int] = field(default_factory=dict)

    def account(self, host: str) -> Account | None:
        """The account that ``host`` belongs to, as it is now."""

        found = github_cli_account.accounts(agent=self.agent)
        return next((account for account in found if account.answers(host)), None)


_CHILDREN: dict[str, _Child] = {}


def forget(child_id: str) -> None:
    """End what a child may do here, once it has ended."""

    _CHILDREN.pop(child_id, None)


def route(child_id: str, *, agent: bool, own_git: bool, proxy: str = "") -> dict[str, str]:
    """The environment that lets a child use the GitHub accounts CLIO keeps for it.

    Empty for a child with none. ``child_id`` is its network channel, empty when it has none;
    ``proxy`` is that channel's address for a child without a fence, whose own proxy settings
    stay as they are. ``agent`` is as in :func:`.github_cli_account.accounts`; ``own_git`` says
    that the child may use the sign-in of the person's own Git (:func:`may_use_own_git`).
    """

    from clio_agent.runtime import github_authority  # noqa: PLC0415

    found = github_cli_account.accounts(agent=agent)
    own = any(account.source is Source.own_gh for account in found)
    if not found and not (agent and github_cli_account.on_site()):
        return {}
    said: dict[str, Any] = {
        "key": secrets.token_urlsafe(24),
        "proxy": proxy,
        # A site's own ``gh`` settings are never the agent's; with no account it has an empty one.
        "settings": github_cli_account.settings_document(own),
        "hosts": github_cli_account.hosts_document(found),
        "sites": [name for a in found for name in (a.host, f"gist.{a.host}")],
        "placeholder": found[0].placeholder if found else "",
        "certificate": "",
    }
    if found:
        try:
            if not child_id:
                raise OSError("this command has no network channel of CLIO's")
            said["certificate"] = github_authority.certificate_text()
        except OSError as exc:
            _note(GitHubReason.unavailable, f"CLIO cannot carry gh and Git to GitHub: {exc}")
            return {net_github.ROUTE_VARIABLE: json.dumps({"error": str(exc)})}
        _CHILDREN[child_id] = _Child(said["key"], agent, own_git)
    return {net_github.ROUTE_VARIABLE: json.dumps(said, separators=(",", ":"))}


def may_use_own_git() -> bool:
    """Whether the person let the conversation now running read what their Git signs in with.

    The same rule and the same question as for a command that reads the file itself; where
    their Git keeps it in a keyring, the file it would otherwise be in stands for it.
    """

    from clio_agent.runtime import read_rules, sign_ins  # noqa: PLC0415 - import cycle

    decision = read_rules.read_decision(sign_ins.git_sign_ins())
    return decision.action == read_rules.ACTION_ALLOW


def without_fence(
    command: str, args: Sequence[str], workspace: Path | str | None
) -> tuple[str, list[str], dict[str, str], str]:
    """``(command, args, environment, child)`` of a command of the agent's with no fence.

    It keeps its own network, and has the account through CLIO all the same: a token in its
    environment or in a file would outlive the command. Unchanged without an account of
    CLIO's; the person's own ``gh`` then works as it does for them.
    """

    found = github_cli_account.accounts(agent=True)
    if all(account.source is Source.own_gh for account in found) and not (
        github_cli_account.on_site()
    ):
        return command, list(args), {}, ""
    from clio_agent.runtime import egress_origin, net_chokepoint  # noqa: PLC0415
    from clio_agent.tools.caller_scope import active_caller  # noqa: PLC0415

    child, port = f"child_{uuid.uuid4().hex[:12]}", 0
    try:
        port = net_chokepoint.install_chokepoint().open_child_channel(
            child,
            mechanism=net_chokepoint.MECHANISM_ENV_COOPERATIVE,
            workspace_root=str(workspace or ""),
        )
        egress_origin.opened(child, *active_caller())
    except net_chokepoint.ChokepointStartError as exc:
        logger.warning("agent github channel not opened reason=%s", exc.reason)
    proxy = net_chokepoint.channel_url(child, port) if port else ""
    environment = route(child if port else "", agent=True, own_git=True, proxy=proxy)
    helper = str(Path(net_github.__file__).resolve())
    argv = ["-I", helper, "--", command, *args]
    return sys.executable, argv, environment, child if port else ""


# --------------------------------------------------------------------------- #
# One connection of a child.
# --------------------------------------------------------------------------- #


def is_github(target: tuple[str, int]) -> bool:
    """Whether a CONNECT target is the tunnel to this module."""

    host, port = target
    if port != net_github.GITHUB_PORT:
        return False
    try:
        return ipaddress.ip_address(host.strip("[]")) == ipaddress.ip_address(
            net_github.GITHUB_HOST
        )
    except ValueError:
        return False


def serve(chokepoint: Chokepoint, client: socket.socket, child_id: str) -> None:
    """Answer one tunnel of ``child_id`` until it closes (on the connection's own thread)."""

    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    client.settimeout(_HANDSHAKE_S)
    word, _, key = _until(client, b"\n").strip().partition(b" ")
    speaks = word.decode("ascii", "replace")
    child = _CHILDREN.get(child_id)
    # A second handle on the connection says whether the program still waits: TLS hides it.
    with client.dup() as watched:
        alive = _alive(watched)
        if speaks == net_github.SPEAKS_GH:
            if child is None or not hmac.compare_digest(key, child.key.encode("ascii")):
                _until(client, b"\r\n\r\n")
                _answer(client, "403 Forbidden", GitHubReason.not_for_this_program)
                return
            client.settimeout(None)
            _Exchange(client, _Context(chokepoint, child_id, child, alive))
        elif speaks == net_github.SPEAKS_GIT:
            _serve_git(chokepoint, client, child_id, child, alive)


def _serve_git(
    chokepoint: Chokepoint,
    client: socket.socket,
    child_id: str,
    child: _Child | None,
    alive: Callable[[], bool],
) -> None:
    from clio_agent.runtime import github_authority  # noqa: PLC0415
    from clio_agent.runtime.net_chokepoint import _header_value  # noqa: PLC0415
    from clio_agent.runtime.net_targets import _parse_connect_target  # noqa: PLC0415

    head = _until(client, b"\r\n\r\n")
    target = _parse_connect_target(head)
    given = _header_value(head, "proxy-authorization")
    if not given:
        client.sendall(
            b"HTTP/1.1 407 Proxy Authentication Required\r\n"
            b'Proxy-Authenticate: Basic realm="CLIO"\r\nContent-Length: 0\r\n'
            b"Connection: close\r\n\r\n"
        )
        return
    if child is None or not hmac.compare_digest(
        given.encode("latin-1"), _basic(net_github.PROXY_USER, child.key).encode("latin-1")
    ):
        _answer(client, "403 Forbidden", GitHubReason.not_for_this_program)
        return
    host = target[0].lower() if target else ""
    if target is None or target[1] != 443 or child.account(host) is None:
        _answer(client, "403 Forbidden", GitHubReason.bad_request)
        return
    context = github_authority.server_context(host)
    client.sendall(b"HTTP/1.1 200 Connection established\r\n\r\n")
    secured = context.wrap_socket(client, server_side=True)
    try:
        secured.settimeout(None)
        _Exchange(secured, _Context(chokepoint, child_id, child, alive, git_host=host))
    finally:
        with contextlib.suppress(OSError):
            secured.shutdown(socket.SHUT_RDWR)
        secured.close()


def _until(client: socket.socket, end: bytes) -> bytes:
    """What ``client`` sends up to ``end``, and nothing after it: TLS or a request follows."""

    data = b""
    while not data.endswith(end):
        byte = client.recv(1)
        if not byte or len(data) > 16 * 1024:
            raise ValueError("no request")
        data += byte
    return data


_SAID = {
    GitHubReason.not_for_this_program: "This program may not use CLIO's GitHub sign-in.",
    GitHubReason.bad_request: "CLIO's GitHub sign-in is for the hosts it belongs to alone.",
}


#: The command's own diagnosis finds the reason after it, and says what to ask for
#: (:func:`.sign_ins.missed`).
_OWN_GIT_ASKS = (
    "CLIO's GitHub account does not reach this repository. The person's own Git sign-in may, and "
    "they are asked before it is used."
)


def _answer(client: socket.socket, status: str, reason: GitHubReason) -> None:
    body = json.dumps({"message": _SAID[reason], "reason": reason}).encode()
    head = (
        f"HTTP/1.1 {status}\r\nContent-Type: application/json\r\nX-Clio-Reason: {reason}\r\n"
        f"Content-Length: {len(body)}\r\nConnection: close\r\n\r\n"
    )
    client.sendall(head.encode("ascii") + body)


def _alive(watched: socket.socket) -> Callable[[], bool]:
    from clio_agent.runtime.net_chokepoint import _peer_alive  # noqa: PLC0415

    return _peer_alive(watched)


def _basic(user: str, password: str) -> str:
    return "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode("ascii")


def _is_placeholder(authorization: str) -> bool:
    """Whether a program was given no more than the placeholder to sign in with."""

    scheme, _, value = authorization.partition(" ")
    if scheme.lower() == "basic":
        try:
            value = base64.b64decode(value.strip(), validate=True).decode("utf-8")
        except (ValueError, UnicodeDecodeError):
            return False
    return value.strip().endswith(PLACEHOLDER)


@dataclass(frozen=True)
class _Context:
    """What the requests of one connection share."""

    chokepoint: Chokepoint
    child_id: str
    child: _Child
    alive: Callable[[], bool]
    #: The host Git asked for; empty for ``gh``, which names one in each request.
    git_host: str = ""


@dataclass(frozen=True)
class _SignIn:
    """One way to sign a request in: the header to send, and the account it is of."""

    header: Callable[[], str]
    account: Account | None = None
    #: The person is asked before it is used.
    asks: bool = False


class _Exchange(BaseHTTPRequestHandler):
    """The requests of one connection, each sent on to its host with the sign-in."""

    protocol_version = "HTTP/1.1"
    server: Any

    def __init__(self, client: socket.socket, context: _Context) -> None:
        self.context = context
        self.answered = False
        super().__init__(client, ("", 0), None)  # type: ignore[arg-type]

    def log_message(self, format: str, *args: object) -> None:  # noqa: A002
        """The network record names the host; a request line may name a private repository."""

    def _forward(self) -> None:
        self.answered = False
        named = _HOST.fullmatch(self.context.git_host or self.headers.get("Host", ""))
        lengths = self.headers.get_all("Content-Length") or []
        chunked = self.headers.get("Transfer-Encoding", "").strip().lower()
        if (
            named is None
            or not self.path.startswith("/")
            or chunked not in ("", "chunked")
            or len(lengths) > 1
            or (lengths and (chunked or not lengths[0].isdigit()))
        ):
            self._say(400, GitHubReason.bad_request, "CLIO cannot send this request to GitHub.")
            return
        host, port = named.group(1).lower(), int(named.group(2) or 443)
        from clio_agent.runtime.net_chokepoint import EgressRefused  # noqa: PLC0415

        try:
            if self.context.git_host:
                self._for_git(host, port)
            else:
                self._for_gh(host, port)
        except EgressRefused:
            message = f"CLIO's network policy does not allow {host}, or the person declined it."
            self._say(403, GitHubReason.blocked, message)
        except (OSError, ValueError, http.client.HTTPException) as exc:
            if self.answered or not self.context.alive():
                self.close_connection = True  # half an answer: the program sees it break off
                return
            why = " ".join(str(exc).split()) or type(exc).__name__
            message = f"CLIO could not reach {host}: {why}"
            if (account := self.context.child.account(host)) is not None:
                _note(GitHubReason.unreachable, message, account)
            self._say(502, GitHubReason.unreachable, message)

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = _forward

    def _for_gh(self, host: str, port: int) -> None:
        given = self.headers.get("Authorization", "")
        if not _is_placeholder(given):
            self._relay(self._ask(host, port, given))
            return
        account = self.context.child.account(host) if port == 443 else None
        if account is None:  # nobody's token is for this host
            self._relay(self._ask(host, port, ""))
        elif token := account.secret():
            self._relay(self._ask(host, port, f"token {token}"), account)
        else:
            self._refused(account)

    def _for_git(self, host: str, port: int) -> None:
        given = self.headers.get("Authorization", "")
        if given and not _is_placeholder(given):
            self._relay(self._ask(host, port, given))
            return
        ways = self._ways(host)
        start = _START.fullmatch(self.path) if self.command == "GET" else None
        if start is None:
            within = _IN_REPOSITORY.fullmatch(self.path.partition("?")[0])
            repository = within["repository"] if within else ""
            way = ways[self.context.child.chosen.get((host, repository), 0)]
            self._relay(self._ask(host, port, way.header()), way.account)
            return
        withheld = False
        refused: tuple[http.client.HTTPResponse, Account | None] | None = None
        for number, way in enumerate(ways):
            header = way.header()
            if not header and number < len(ways) - 1:
                continue  # there is none of this kind
            if way.asks and not self.context.child.own_git:
                withheld = True
                continue
            response = self._ask(host, port, header)
            if response.status not in _NOT_ALLOWED:
                self.context.child.chosen[host, start["repository"]] = number
                if refused is not None:
                    refused[0].close()
                self._relay(response, way.account)
                return
            if refused is None:
                refused = (response, way.account)
            elif not header and response.status == 401 and not given:
                # Git now offers what the address itself holds, or the placeholder.
                refused[0].close()
                self._relay(response)
                return
            else:
                response.close()
        assert refused is not None  # the last way is always tried
        if withheld:
            refused[0].close()
            self._say(403, GitHubReason.own_git_asks, _OWN_GIT_ASKS)
            return
        self._relay(*refused)

    def _ways(self, host: str) -> list[_SignIn]:
        """How a request of Git's may be signed in, in the order they are tried."""

        account = self.context.child.account(host)

        def of_account() -> str:
            token = account.secret() if account is not None else ""
            return _basic("x-access-token", token) if token else ""

        def of_person() -> str:
            user, password = github_cli_account.person_git_sign_in(host)
            return _basic(user, password) if password else ""

        return [_SignIn(of_account, account), _SignIn(of_person, asks=True), _SignIn(lambda: "")]

    # -- one request and its answer ----------------------------------------- #

    def _ask(self, host: str, port: int, authorization: str) -> http.client.HTTPResponse:
        """Send this request to ``host`` with ``authorization`` and return its answer."""

        from clio_agent.runtime.certificates import tls_context  # noqa: PLC0415

        account = self.context.child.account(host)
        # GitHub itself is public: where a proxy looks names up, nothing here may know it.
        public = account is not None and account.host == github_cli_account.HOST
        upstream = self.context.chokepoint.reach(
            self.context.child_id,
            host,
            port,
            alive=self.context.alive,
            classified=False if public else None,
        )
        try:
            upstream.settimeout(_HANDSHAKE_S)
            secured = tls_context().wrap_socket(upstream, server_hostname=host)
        except BaseException:
            upstream.close()
            raise
        connection = http.client.HTTPConnection(host, port)
        connection.auto_open = 0
        connection.sock = secured
        try:
            secured.settimeout(_ANSWER_S)
            connection.putrequest(
                self.command, self.path, skip_host=True, skip_accept_encoding=True
            )
            connection.putheader("Host", host if port == 443 else f"{host}:{port}")
            for name, value in self.headers.items():
                if name.lower() not in _HOP_BY_HOP | {"host", "authorization", "expect"}:
                    connection.putheader(name, value)
            if authorization:
                connection.putheader("Authorization", authorization)
            connection.putheader("Connection", "close")
            chunked = bool(self.headers.get("Transfer-Encoding"))
            if chunked:
                connection.putheader("Transfer-Encoding", "chunked")
            with contextlib.suppress(BrokenPipeError, ConnectionResetError):
                # A host that refuses a large body answers before it has read it all.
                connection.endheaders(self._body(), encode_chunked=chunked)
            return connection.getresponse()
        except BaseException:
            connection.close()
            raise

    def _body(self) -> Iterator[bytes]:
        if self.headers.get("Transfer-Encoding"):
            while size := int(self.rfile.readline(1024).partition(b";")[0].strip(), 16):
                yield from self._exactly(size)
                self.rfile.readline(1024)
            while self.rfile.readline(_CHUNK).strip():
                pass  # trailers
            return
        yield from self._exactly(int(self.headers.get("Content-Length") or 0))

    def _exactly(self, size: int) -> Iterator[bytes]:
        while size:
            part = self.rfile.read1(min(size, _CHUNK))  # type: ignore[attr-defined]
            if not part:
                raise ConnectionAbortedError("the program stopped in the middle of its request")
            size -= len(part)
            yield part

    def _relay(self, response: http.client.HTTPResponse, account: Account | None = None) -> None:
        """Give the program ``response``. A refused account is said, not passed on: Git would
        take a 401 for a reason to forget a sign-in, ``gh`` for one to sign in again."""

        with contextlib.closing(response):
            if account is not None and response.status == 401:
                self._refused(account)
                return
            if account is not None and account.source is Source.link and response.status < 400:
                _works()
            empty = self.command == "HEAD" or response.status in (204, 304)
            sized = response.getheader("Content-Length")
            self.answered = True
            self.send_response_only(response.status, response.reason)
            for name, value in response.headers.items():
                if name.lower() not in _HOP_BY_HOP:
                    self.send_header(name, value)
            chunked = not empty and sized is None
            if chunked:
                self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            if empty:
                return
            sent = 0
            while part := response.read1(_CHUNK):
                sent += len(part)
                self.wfile.write(b"%x\r\n%s\r\n" % (len(part), part) if chunked else part)
            if sized is not None and sent != int(sized):
                raise ConnectionAbortedError("GitHub stopped in the middle of its answer")
            if chunked:
                self.wfile.write(b"0\r\n\r\n")

    def _refused(self, account: Account) -> None:
        github_cli_account.forget_asked(account.host)
        message = _refused_message(account)
        _note(GitHubReason.sign_in_refused, message, account)
        self._say(403, GitHubReason.sign_in_refused, message)

    def _say(self, status: int, reason: GitHubReason, message: str) -> None:
        """Answer in CLIO's name: as text for Git, which shows it, and as JSON for ``gh``."""

        self.close_connection = True  # the rest of the request is not read
        if self.context.git_host:
            kind, body = "text/plain; charset=utf-8", f"{message} ({reason})\n".encode()
        else:
            kind = "application/json"
            body = json.dumps({"message": message, "reason": reason}).encode()
        with contextlib.suppress(OSError):
            self.send_response_only(status)
            self.send_header("Content-Type", kind)
            self.send_header("X-Clio-Reason", reason)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Connection", "close")
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)


def _refused_message(account: Account) -> str:
    what, do = {
        Source.link: ("CLIO's GitHub link", "Link GitHub again in Settings > Sources."),
        Source.environment: (
            "the token in GH_TOKEN or GITHUB_TOKEN of CLIO's environment",
            "Correct or unset it and restart CLIO.",
        ),
        Source.own_gh: ("your own gh sign-in", f"Run gh auth login -h {account.host}."),
    }[account.source]
    return f"GitHub refused {what}. {do}"


__all__ = [
    "GitHubReason",
    "Problem",
    "forget",
    "is_github",
    "last_problem",
    "route",
    "serve",
    "without_fence",
]
