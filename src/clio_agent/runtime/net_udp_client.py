"""Send and receive UDP from inside the fence, through CLIO's proxy (the in-fence side).

A fenced process has no direct UDP route out: the Windows fence drops it, the Linux fence's
network namespace has only TCP bridges to the proxy, and the macOS fence records only what
uses its proxy. CLIO carries UDP the way it carries TCP, through the child's proxy:

* The client opens ``CONNECT`` :data:`UDP_AUTHORITY` through the proxy in ``HTTPS_PROXY`` /
  ``ALL_PROXY`` (inside the relay tunnel when :data:`RELAY_VARIABLE` is set, as for SSH). That
  documentation address is never routed; CLIO's proxy answers it with ``200`` and gives the
  tunnel ONE UDP socket, so every destination sees the same source address and port (what a
  STUN lookup reports and a UDP hole punch needs).
* Both directions then carry frames: a two-byte big-endian length, then a SOCKS5 UDP datagram
  (RFC 1928 section 7: ``RSV RSV FRAG ATYP DST.ADDR DST.PORT DATA``). Outbound, the address is
  the destination; inbound, the sender. Fragments (``FRAG`` other than 0) are dropped.
* CLIO applies the same egress policy as for TCP to each new destination, records each as
  ``net.egress`` with ``transport="udp"``, and delivers only datagrams from addresses the tunnel
  has sent to.

CLIO sets :data:`UDP_VARIABLE` (the authority) and :data:`HELPER_VARIABLE` (this file) in a
fenced child's environment, and starts the child behind this file's ``socks5`` mode, so it
also finds an in-fence SOCKS5 proxy in :data:`PROXY_VARIABLE` (``UDP_PROXY``) and
:data:`SOCKS_VARIABLE`. Without :data:`UDP_VARIABLE` there is no fence carrying UDP and
:meth:`UdpAssociation.open` uses a plain UDP socket. An application uses this route by:

* any SOCKS5 ``UDP ASSOCIATE`` client (RFC 1928 section 7) pointed at ``UDP_PROXY``;
* importing :class:`UdpAssociation` (``sendto``/``recvfrom``) when it is written in Python;
* running ``python -I net_udp_client.py socks5 [--listen HOST:PORT] [-- PROGRAM ARGS...]``,
  a SOCKS5 proxy (RFC 1928, no sign-in) inside the fence whose ``UDP ASSOCIATE`` uses one
  tunnel per association and whose ``CONNECT`` uses the same proxy as SSH. With a program it
  runs it with :data:`PROXY_VARIABLE` and :data:`SOCKS_VARIABLE` set and ends with it;
  otherwise it prints the URL;
* or speaking the framed tunnel directly (any language).

``python -I net_udp_client.py stun HOST:PORT`` sends one STUN binding request (RFC 5389) and
prints the address the server saw, to check the route.

Like :mod:`net_connect` this runs as a script on CLIO's interpreter in isolated mode, so it
imports only the standard library and :mod:`net_connect` from its own folder.
"""

from __future__ import annotations

import ipaddress
import json
import os
import queue
import shlex
import socket
import struct
import subprocess
import sys
import threading
from collections.abc import Callable, Mapping
from typing import TYPE_CHECKING, Optional

if __package__:
    from clio_agent.runtime import net_connect as _connect
else:  # a script in isolated mode: its folder is not on the path
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import net_connect as _connect  # type: ignore[no-redef]

if TYPE_CHECKING:
    from clio_agent.runtime import net_github as _github_module

#: Set by CLIO in a fenced child's environment when its proxy carries UDP (the authority).
UDP_VARIABLE = "CLIO_UDP_EGRESS"
#: Read and removed by the login shell the agent's command is (``execution_environment``).
AFTER_PROFILE_VARIABLE = "CLIO_AFTER_PROFILE"
#: Set by CLIO next to :data:`UDP_VARIABLE`: the path of this file, for any interpreter.
HELPER_VARIABLE = "CLIO_UDP_HELPER"
#: Set for the program the ``socks5`` mode runs: the in-fence SOCKS5 proxy URL.
SOCKS_VARIABLE = "CLIO_UDP_SOCKS5"
#: The conventional name of a SOCKS5 proxy for UDP, set to the same URL. ``ALL_PROXY`` keeps
#: the HTTP proxy that already carries the program's TCP.
PROXY_VARIABLE = "UDP_PROXY"
#: The UDP tunnel's target: in 2001:db8::/32 (RFC 3849), so it never reaches a real host.
UDP_HOST = "2001:db8::c111"
UDP_PORT = 443
UDP_AUTHORITY = f"[{UDP_HOST}]:{UDP_PORT}"
RELAY_VARIABLE = _connect.RELAY_VARIABLE

_MAX_DATAGRAM = 65535
_STUN_MAGIC = 0x2112A442


class UdpRouteError(OSError):
    """The proxy did not open the UDP tunnel (refused, unreachable, or not CLIO's)."""


# --------------------------------------------------------------------------- #
# The SOCKS5 UDP datagram header and the frames that carry it.
# --------------------------------------------------------------------------- #


def encode_address(host: str, port: int) -> bytes:
    """``ATYP DST.ADDR DST.PORT`` for ``host`` (an IP literal or a name) and ``port``."""
    name = host.strip("[]")
    try:
        address = ipaddress.ip_address(name)
    except ValueError:
        raw = name.encode("idna")
        if not 0 < len(raw) < 256:
            raise ValueError(f"host name {host!r} cannot be sent") from None
        return b"\x03" + bytes([len(raw)]) + raw + port.to_bytes(2, "big")
    kind = b"\x01" if address.version == 4 else b"\x04"
    return kind + address.packed + port.to_bytes(2, "big")


def decode_address(data: bytes, offset: int) -> tuple[str, int, int]:
    """``(host, port, end)`` of the ``ATYP DST.ADDR DST.PORT`` at ``offset``."""
    kind = data[offset]
    if kind == 1:
        end = offset + 5
        host = str(ipaddress.IPv4Address(data[offset + 1 : end]))
    elif kind == 4:
        end = offset + 17
        host = str(ipaddress.IPv6Address(data[offset + 1 : end]))
    elif kind == 3:
        end = offset + 2 + data[offset + 1]
        host = data[offset + 2 : end].decode("idna")
    else:
        raise ValueError(f"unknown address type {kind}")
    if len(data) < end + 2:
        raise ValueError("truncated address")
    return host, int.from_bytes(data[end : end + 2], "big"), end + 2


def encode_datagram(host: str, port: int, payload: bytes) -> bytes:
    """A SOCKS5 UDP datagram addressed to (or from) ``host:port``."""
    return b"\x00\x00\x00" + encode_address(host, port) + payload


def decode_datagram(data: bytes) -> tuple[str, int, bytes]:
    """``(host, port, payload)`` of a SOCKS5 UDP datagram. Raises ``ValueError``."""
    if len(data) < 4 or data[:2] != b"\x00\x00":
        raise ValueError("not a SOCKS5 UDP datagram")
    if data[2] != 0:
        raise ValueError("fragmented datagrams are not carried")
    host, port, end = decode_address(data, 3)
    return host, port, data[end:]


def write_frame(sock: socket.socket, datagram: bytes) -> None:
    """Send one datagram on a tunnel."""
    if len(datagram) > _MAX_DATAGRAM:
        raise ValueError("datagram too large")
    sock.sendall(struct.pack("!H", len(datagram)) + datagram)


def read_frame(sock: socket.socket) -> Optional[bytes]:
    """Read one datagram from a tunnel; ``None`` when it closed cleanly between frames."""
    head = _read_exact(sock, 2, allow_eof=True)
    if head is None:
        return None
    return _need(sock, struct.unpack("!H", head)[0])


def _need(sock: socket.socket, size: int) -> bytes:
    """Exactly ``size`` bytes from ``sock``; raises ``ConnectionError`` at end of stream."""
    data = _read_exact(sock, size)
    if data is None:
        raise ConnectionError("the connection closed")
    return data


def _read_exact(sock: socket.socket, size: int, *, allow_eof: bool = False) -> Optional[bytes]:
    data = b""
    while len(data) < size:
        chunk = sock.recv(size - len(data))
        if not chunk:
            if allow_eof and not data:
                return None
            raise ConnectionError("the UDP tunnel closed mid-frame")
        data += chunk
    return data


# --------------------------------------------------------------------------- #
# Opening the tunnel, and a Python-level association over it.
# --------------------------------------------------------------------------- #


def open_tunnel(env: Mapping[str, str] | None = None) -> socket.socket:
    """Open the framed UDP tunnel through the fence's proxy. Raises :class:`UdpRouteError`."""
    env = os.environ if env is None else env
    proxy = _connect.proxy_from_environment(dict(env))
    relay = (env.get(RELAY_VARIABLE) or "").strip()
    if not proxy or proxy.lower().startswith("socks"):
        raise UdpRouteError("CLIO's UDP tunnel needs the fence's HTTP proxy in the environment")
    try:
        sock, first = _connect.open_tunnel(UDP_HOST, UDP_PORT, proxy, relay)
    except _connect.ProxyRefused as exc:
        detail = f" ({exc.fence_error})" if exc.fence_error else ""
        raise UdpRouteError(f"the proxy refused the UDP tunnel: {exc.line}{detail}") from exc
    if first:
        sock.close()
        raise UdpRouteError("the proxy sent data before the UDP tunnel started")
    sock.settimeout(None)
    return sock


def _dual_stack_socket() -> socket.socket:
    """One UDP socket for IPv4 and IPv6 destinations (IPv4 only where IPv6 is off)."""
    try:
        sock = socket.socket(socket.AF_INET6, socket.SOCK_DGRAM)
        try:
            sock.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
            sock.bind(("::", 0))
        except OSError:
            sock.close()
            raise
        return sock
    except OSError:
        sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        sock.bind(("0.0.0.0", 0))
        return sock


def _plain_ip(address: str) -> str:
    """``address`` without an IPv4-mapped IPv6 prefix or scope."""
    try:
        parsed = ipaddress.ip_address(address.split("%", 1)[0])
    except ValueError:
        return address
    if isinstance(parsed, ipaddress.IPv6Address) and parsed.ipv4_mapped is not None:
        return str(parsed.ipv4_mapped)
    return str(parsed)


class UdpAssociation:
    """One UDP source address for many destinations: CLIO's tunnel, or a plain socket.

    ``route`` is ``"clio"`` when datagrams travel through CLIO's proxy and ``"direct"`` when
    the environment names no UDP tunnel (no fence carries UDP here).
    """

    def __init__(
        self, *, tunnel: Optional[socket.socket] = None, direct: Optional[socket.socket] = None
    ) -> None:
        self._tunnel = tunnel
        self._direct = direct
        self._inbox: queue.Queue[Optional[tuple[bytes, tuple[str, int]]]] = queue.Queue()
        self._send_lock = threading.Lock()
        self.route = "clio" if tunnel is not None else "direct"
        if tunnel is not None:
            threading.Thread(target=self._receive_tunnel, daemon=True).start()

    @classmethod
    def open(cls, env: Mapping[str, str] | None = None) -> "UdpAssociation":
        """Open through CLIO's tunnel when the environment names one, else a plain socket."""
        env = os.environ if env is None else env
        if (env.get(UDP_VARIABLE) or "").strip():
            return cls(tunnel=open_tunnel(env))
        return cls(direct=_dual_stack_socket())

    def sendto(self, payload: bytes, address: tuple[str, int]) -> None:
        """Send ``payload`` to ``address`` (``(host, port)``; a host may be a name)."""
        host, port = str(address[0]), int(address[1])
        if self._tunnel is not None:
            with self._send_lock:
                write_frame(self._tunnel, encode_datagram(host, port, payload))
            return
        assert self._direct is not None
        family = self._direct.family
        infos = socket.getaddrinfo(host.strip("[]"), port, type=socket.SOCK_DGRAM)
        for info_family, _kind, _proto, _name, sockaddr in infos:
            if family == socket.AF_INET6 and info_family == socket.AF_INET:
                self._direct.sendto(payload, (f"::ffff:{sockaddr[0]}", port))
                return
            if info_family == family:
                self._direct.sendto(payload, sockaddr)
                return
        raise OSError(f"no address of {host} fits this socket")

    def recvfrom(self, timeout: Optional[float] = None) -> tuple[bytes, tuple[str, int]]:
        """The next datagram and its sender. Raises ``TimeoutError``, or ``ConnectionError``
        once the tunnel has closed."""
        if self._direct is not None:
            self._direct.settimeout(timeout)
            while True:
                try:
                    data, sender = self._direct.recvfrom(_MAX_DATAGRAM)
                except ConnectionResetError:
                    continue  # Windows: an ICMP port-unreachable from an earlier send
                return data, (_plain_ip(str(sender[0])), int(sender[1]))
        try:
            item = self._inbox.get(timeout=timeout)
        except queue.Empty:
            raise TimeoutError("no datagram arrived") from None
        if item is None:
            self._inbox.put(None)
            raise ConnectionError("CLIO's UDP tunnel closed")
        return item

    def _receive_tunnel(self) -> None:
        assert self._tunnel is not None
        try:
            while (datagram := read_frame(self._tunnel)) is not None:
                try:
                    host, port, payload = decode_datagram(datagram)
                except ValueError:
                    continue
                self._inbox.put((payload, (host, port)))
        except OSError:
            pass
        self._inbox.put(None)

    def close(self) -> None:
        for sock in (self._tunnel, self._direct):
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def __enter__(self) -> "UdpAssociation":
        return self

    def __exit__(self, *_exc: object) -> None:
        self.close()


# --------------------------------------------------------------------------- #
# The in-fence SOCKS5 proxy (UDP ASSOCIATE through the tunnel; CONNECT as for SSH).
# --------------------------------------------------------------------------- #


def _socks_reply(code: int, host: str = "0.0.0.0", port: int = 0) -> bytes:
    return b"\x05" + bytes([code]) + b"\x00" + encode_address(host, port)


def _serve_socks_client(client: socket.socket) -> None:
    try:
        greeting = _need(client, 2)
        methods = _need(client, greeting[1])
        if greeting[0] != 5 or 0 not in methods:
            client.sendall(b"\x05\xff")
            return
        client.sendall(b"\x05\x00")
        head = _need(client, 4)
        if head[3] == 3:
            size = _need(client, 1)
            rest = size + _need(client, size[0] + 2)
        else:
            rest = _need(client, {1: 6, 4: 18}[head[3]])
        host, port, _end = decode_address(head[3:4] + rest, 0)
        if head[1] == 3:
            _associate(client)
        elif head[1] == 1:
            _socks_connect(client, host, port)
        else:
            client.sendall(_socks_reply(7))
    except (OSError, ValueError, IndexError, KeyError):
        pass
    finally:
        client.close()


def _associate(control: socket.socket) -> None:
    """``UDP ASSOCIATE``: one CLIO tunnel and one local relay socket, until ``control`` closes."""
    try:
        tunnel = open_tunnel()
    except OSError as exc:
        _connect._say(f"UDP ASSOCIATE failed: {exc}")
        control.sendall(_socks_reply(2 if "refused" in str(exc) else 1))
        return
    local_host = control.getsockname()[0]
    relay = socket.socket(control.family, socket.SOCK_DGRAM)
    relay.bind((local_host, 0))
    client_ip = control.getpeername()[0]
    peer: list[tuple] = []

    def to_tunnel() -> None:
        while True:
            try:
                data, sender = relay.recvfrom(_MAX_DATAGRAM + 512)
            except ConnectionResetError:
                continue  # Windows: an ICMP port-unreachable from an earlier send
            if sender[0] != client_ip:
                continue
            if not peer:
                peer.append(sender)
            try:
                decode_datagram(data)
            except ValueError:
                continue
            write_frame(tunnel, data)

    def to_client() -> None:
        while (datagram := read_frame(tunnel)) is not None:
            if peer:
                relay.sendto(datagram, peer[0])

    workers = [
        threading.Thread(target=_quietly, args=(job,), daemon=True)
        for job in (to_tunnel, to_client)
    ]
    control.sendall(_socks_reply(0, local_host, relay.getsockname()[1]))
    for worker in workers:
        worker.start()
    try:
        while control.recv(1024):
            pass
    except OSError:
        pass
    finally:
        tunnel.close()
        relay.close()


def _quietly(job: Callable[[], object]) -> None:
    try:
        job()
    except OSError:
        pass


def _socks_connect(client: socket.socket, host: str, port: int) -> None:
    proxy = _connect.proxy_from_environment(os.environ)
    relay = (os.environ.get(RELAY_VARIABLE) or "").strip()
    try:
        upstream, first = _connect.open_tunnel(host, port, proxy, relay)
    except _connect.ProxyRefused as exc:
        client.sendall(_socks_reply(2 if exc.status == 403 else 1))
        return
    except OSError:
        client.sendall(_socks_reply(5))
        return
    upstream.settimeout(None)
    client.sendall(_socks_reply(0))
    if first:
        client.sendall(first)

    def pump(src: socket.socket, dst: socket.socket) -> None:
        try:
            while chunk := src.recv(65536):
                dst.sendall(chunk)
        except OSError:
            pass
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass

    worker = threading.Thread(target=pump, args=(client, upstream), daemon=True)
    worker.start()
    pump(upstream, client)
    worker.join(timeout=1.0)
    upstream.close()


def _serve_socks(listener: socket.socket) -> None:
    while True:
        client, _addr = listener.accept()
        threading.Thread(target=_serve_socks_client, args=(client,), daemon=True).start()


def socks5_main(args: list[str]) -> int:
    """``socks5 [--listen HOST:PORT] [-- PROGRAM ARGS...]``."""
    bind_host, bind_port = "127.0.0.1", 0
    program: list[str] = []
    if "--" in args:
        program = args[args.index("--") + 1 :]
        args = args[: args.index("--")]
    if args[:1] == ["--listen"] and len(args) > 1:
        bind_host, _sep, port_text = args[1].rpartition(":")
        bind_port = int(port_text)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    try:
        listener.bind((bind_host.strip("[]") or "127.0.0.1", bind_port))
        listener.listen(64)
    except OSError as exc:
        listener.close()
        _connect._say(f"no SOCKS5 UDP endpoint on {bind_host}:{bind_port}: {exc}")
        return _run_program(program, None, {}) if program else 1
    url = f"socks5://{bind_host}:{listener.getsockname()[1]}"
    if not program:
        print(url, flush=True)
        _serve_socks(listener)
        return 0
    return _run_program(program, listener, {PROXY_VARIABLE: url, SOCKS_VARIABLE: url})


#: The variables a program is told its certificates in, which CLIO may name a copy in.
_CERTIFICATES = (
    *("SSL_CERT_FILE", "SSL_CERT_DIR", "REQUESTS_CA_BUNDLE", "CURL_CA_BUNDLE"),
    *("NODE_EXTRA_CA_CERTS", "GIT_SSL_CAINFO"),
)


def after_profile(environment: Mapping[str, str], github: bool, named: bool) -> str:
    """What a login shell runs once its profiles have: the settings above as they were.

    A site's profiles export its own proxy, which a fence does not reach, and its certificates for
    Git, which would win over the one CLIO answers with for GitHub's addresses (``github``) and so
    have Git refuse CLIO. Those are kept for every other host, as Git's general setting, unless
    the program was given certificates for Git already (``named``).
    """
    own = environment.get(UDP_VARIABLE)  # else its proxy is the computer's, as it was
    said = [
        f"export {name}={shlex.quote(value)}"
        for name, value in environment.items()
        if (own and name.lower().endswith("_proxy"))
        or name in ("GH_CONFIG_DIR", "GIT_SSH_COMMAND", *_CERTIFICATES)
        or name.startswith("GIT_CONFIG_")
    ]
    if github and named:
        said.append("unset GIT_SSL_CAINFO")
    elif github:
        count = int(environment.get("GIT_CONFIG_COUNT") or 0)
        said.append(
            'if [ -n "${GIT_SSL_CAINFO-}" ]; then '
            f"export GIT_CONFIG_KEY_{count}=http.sslCAInfo "
            f'GIT_CONFIG_VALUE_{count}="$GIT_SSL_CAINFO" GIT_CONFIG_COUNT={count + 1}; '
            "unset GIT_SSL_CAINFO; fi"
        )
    return "\n".join(said)


def _run_program(program: list[str], listener: socket.socket | None, env: dict[str, str]) -> int:
    """Run ``program`` with ``env`` added while ``listener`` serves SOCKS5, then end with it.

    A child that may use a GitHub account gets its endpoint here too (:mod:`net_github`).

    POSIX: a forked process serves (its standard streams on the null device, so it never
    holds the program's pipes open) and ends with the program, which replaces this process
    (same pid, same streams and signals), as the TCP forwarder does. Windows has no
    ``exec``: the program is a child here, in a kill-on-close Job that this process holds, so
    stopping this process stops the program, and this process exits with its code.
    """
    if __package__:
        from clio_agent.runtime import net_github as _github
    else:
        import net_github as _github  # type: ignore[no-redef]

    _connect.own_temporary_folder()
    os.environ.update(env)
    named = bool(os.environ.get("GIT_SSL_CAINFO"))
    github = _github.prepare()
    if "-lc" in program:
        os.environ[AFTER_PROFILE_VARIABLE] = after_profile(os.environ, github is not None, named)
    if sys.platform != "win32":
        if listener is not None or github is not None:
            parent = os.getpid()
            if os.fork() == 0:
                try:
                    _serve_beside(parent, listener, github)
                finally:
                    os._exit(0)
            if listener is not None:
                listener.close()
            if github is not None:
                github.close()
        try:
            os.execvp(program[0], program)
        except OSError as exc:
            _connect._say(f"could not run {program[0]}: {exc}")
            return 127
        return 127  # pragma: no cover - execvp does not return
    _connect._bind_to_launcher()
    if listener is not None:
        threading.Thread(
            target=_quietly, args=(lambda: _serve_socks(listener),), daemon=True
        ).start()
    if github is not None:
        github.serve()
    try:
        return subprocess.call(program)
    except OSError as exc:
        _connect._say(f"could not run {program[0]}: {exc}")
        return 127
    except KeyboardInterrupt:
        return 130
    finally:
        if github is not None:
            github.remove()


def _serve_beside(
    parent: int, listener: socket.socket | None, github: _github_module.Endpoint | None
) -> None:
    """Serve a program's endpoints from a forked process, until the program has ended.

    With a GitHub endpoint that is until nothing of the program's process group runs any
    more: a push it left running still needs its sign-in. This process then leaves the group,
    so that it does not count as something left running.
    """
    null = os.open(os.devnull, os.O_RDWR)
    for fd in (0, 1, 2):
        os.dup2(null, fd)
    group = os.getpgrp()
    # Behind the Landlock rung's helper the group is led by the process CLIO started.
    leader = os.environ.pop("CLIO_FENCE_LEADER", "")
    alone = github is not None and str(group) in (str(parent), leader)
    if alone:
        os.setpgid(0, 0)
    elif github is None:
        _connect._die_with_parent(parent)
    if listener is not None:
        threading.Thread(
            target=_quietly, args=(lambda: _serve_socks(listener),), daemon=True
        ).start()
    if github is not None:
        github.serve()
    while _group_lives(group) if alone else os.getppid() == parent:
        threading.Event().wait(0.5)
    if github is not None:
        github.remove()


def _group_lives(group: int) -> bool:
    try:
        os.killpg(group, 0)
    except PermissionError:
        return True
    except ProcessLookupError:
        return False
    return True


# --------------------------------------------------------------------------- #
# The STUN check.
# --------------------------------------------------------------------------- #


def stun_binding(association: UdpAssociation, server: tuple[str, int], timeout: float = 5.0) -> str:
    """Send one STUN binding request; return ``host:port`` the server saw this socket as."""
    transaction = os.urandom(12)
    association.sendto(struct.pack("!HHI", 1, 0, _STUN_MAGIC) + transaction, server)
    while True:
        data, _sender = association.recvfrom(timeout)
        if len(data) < 20 or data[8:20] != transaction:
            continue
        offset, end = 20, 20 + struct.unpack("!H", data[2:4])[0]
        while offset + 4 <= min(end, len(data)):
            kind, size = struct.unpack("!HH", data[offset : offset + 4])
            value = data[offset + 4 : offset + 4 + size]
            if kind in (0x0020, 0x0001) and len(value) >= 8:
                port = struct.unpack("!H", value[2:4])[0]
                raw = value[4:8] if value[1] == 1 else value[4:20]
                if kind == 0x0020:
                    port ^= _STUN_MAGIC >> 16
                    mask = struct.pack("!I", _STUN_MAGIC) + transaction
                    raw = bytes(b ^ m for b, m in zip(raw, mask, strict=False))
                host = str(ipaddress.ip_address(raw))
                return f"[{host}]:{port}" if ":" in host else f"{host}:{port}"
            offset += 4 + size + (-size % 4)
        raise ValueError("the STUN answer carried no mapped address")


def stun_main(args: list[str]) -> int:
    """``stun HOST:PORT``: print the route and the address the STUN server saw, as JSON."""
    if len(args) != 1:
        _connect._say("usage: net_udp_client.py stun HOST:PORT")
        return 2
    host, _sep, port_text = args[0].rpartition(":")
    try:
        with UdpAssociation.open() as association:
            mapped = stun_binding(association, (host.strip("[]"), int(port_text)))
            print(json.dumps({"route": association.route, "server": args[0], "mapped": mapped}))
    except (OSError, ValueError) as exc:
        _connect._say(f"STUN to {args[0]} failed: {exc}")
        return 1
    return 0


def main(argv: list[str]) -> int:
    if argv[:1] == ["socks5"]:
        return socks5_main(argv[1:])
    if argv[:1] == ["stun"]:
        return stun_main(argv[1:])
    _connect._say(
        "usage: net_udp_client.py socks5 [--listen HOST:PORT] [-- PROGRAM...] | stun HOST:PORT"
    )
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
