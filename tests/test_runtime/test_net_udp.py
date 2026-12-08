"""The fence's UDP route: one gated, recorded UDP socket per tunnel through CLIO's proxy."""

from __future__ import annotations

import os
import socket
import threading
from collections.abc import Iterator

import pytest

from clio_agent.runtime import net_chokepoint as nc
from clio_agent.runtime import net_connect, net_udp_client


def _udp_echo() -> tuple[socket.socket, int]:
    """A loopback UDP server that answers each datagram with ``<payload>|<sender port>``."""
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))
    server.settimeout(5.0)

    def serve() -> None:
        try:
            while True:
                data, sender = server.recvfrom(2048)
                server.sendto(data + b"|" + str(sender[1]).encode(), sender)
        except OSError:
            pass

    threading.Thread(target=serve, daemon=True).start()
    return server, server.getsockname()[1]


@pytest.fixture
def proxy() -> Iterator[nc.Chokepoint]:
    nc.set_egress_gate(None)
    nc.set_egress_recorder(None)
    chokepoint = nc.Chokepoint().start()
    yield chokepoint
    chokepoint.stop()
    nc.set_egress_gate(None)
    nc.set_egress_recorder(None)


def _association(proxy: nc.Chokepoint, *, relayed: bool = False) -> net_udp_client.UdpAssociation:
    env = {
        "HTTPS_PROXY": f"http://127.0.0.1:{proxy.port}",
        net_udp_client.UDP_VARIABLE: net_udp_client.UDP_AUTHORITY,
    }
    if relayed:
        env[net_connect.RELAY_VARIABLE] = net_connect.RELAY_AUTHORITY
    association = net_udp_client.UdpAssociation.open(env)
    assert association.route == "clio"
    return association


@pytest.mark.parametrize("relayed", [False, True])
def test_an_approved_destination_is_reached_and_recorded_as_udp(
    proxy: nc.Chokepoint, relayed: bool
) -> None:
    asked: list[nc.EgressRecord] = []
    recorded: list[nc.EgressRecord] = []
    nc.set_egress_gate(lambda rec: asked.append(rec) or "allow")
    nc.set_egress_recorder(recorded.append)
    server, port = _udp_echo()
    with server, _association(proxy, relayed=relayed) as association:
        association.sendto(b"one", ("127.0.0.1", port))
        association.sendto(b"two", ("127.0.0.1", port))
        first, sender = association.recvfrom(5.0)
        second, _sender = association.recvfrom(5.0)
    assert sender == ("127.0.0.1", port)
    assert first.startswith(b"one|") and second.startswith(b"two|")
    assert first.split(b"|")[1] == second.split(b"|")[1]  # one source port for the tunnel
    assert [(rec.host, rec.port, rec.transport, rec.network) for rec in asked] == [
        ("127.0.0.1", port, "udp", nc.NETWORK_LOOPBACK)
    ]
    assert [(rec.host, rec.resolved_ip, rec.transport) for rec in recorded] == [
        ("127.0.0.1", "127.0.0.1", "udp")
    ]


def test_a_declined_destination_gets_nothing(proxy: nc.Chokepoint) -> None:
    recorded: list[nc.EgressRecord] = []
    nc.set_egress_gate(lambda _rec: "deny")
    nc.set_egress_recorder(recorded.append)
    server, port = _udp_echo()
    with server, _association(proxy) as association:
        association.sendto(b"hello", ("127.0.0.1", port))
        with pytest.raises(TimeoutError):
            association.recvfrom(0.5)
    assert recorded == []


def test_without_a_gate_a_local_destination_stays_closed(proxy: nc.Chokepoint) -> None:
    server, port = _udp_echo()
    with server, _association(proxy) as association:
        association.sendto(b"hello", ("127.0.0.1", port))
        with pytest.raises(TimeoutError):
            association.recvfrom(0.5)


def test_only_addresses_the_tunnel_reached_are_heard(proxy: nc.Chokepoint) -> None:
    nc.set_egress_gate(lambda _rec: "allow")
    server, port = _udp_echo()
    stranger = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        stranger.bind(("127.0.0.2", 0))  # another address than the one the tunnel reached
    except OSError:
        stranger.close()
        server.close()
        pytest.skip("this host has no second loopback address")
    with server, stranger, _association(proxy) as association:
        association.sendto(b"probe", ("127.0.0.1", port))
        answer, _sender = association.recvfrom(5.0)
        mapped = int(answer.split(b"|")[1])
        stranger.sendto(b"unsolicited", ("127.0.0.1", mapped))
        association.sendto(b"again", ("127.0.0.1", port))
        heard, sender = association.recvfrom(5.0)
    assert heard.startswith(b"again|")
    assert sender == ("127.0.0.1", port)


def test_a_fragment_or_bad_datagram_is_refused_by_the_codec() -> None:
    with pytest.raises(ValueError):
        net_udp_client.decode_datagram(b"\x00\x00\x01\x01\x7f\x00\x00\x01\x00\x35data")
    host, port, payload = net_udp_client.decode_datagram(
        net_udp_client.encode_datagram("stun.example", 3478, b"x")
    )
    assert (host, port, payload) == ("stun.example", 3478, b"x")


#: A plain SOCKS5 UDP ASSOCIATE client (RFC 1928) that knows only ``UDP_PROXY``.
_STANDARD_CLIENT = r"""
import os, socket, sys
host, port = os.environ["UDP_PROXY"].removeprefix("socks5://").rsplit(":", 1)
control = socket.create_connection((host, int(port)), timeout=5)
control.sendall(b"\x05\x01\x00")
assert control.recv(2) == b"\x05\x00"
control.sendall(b"\x05\x03\x00\x01" + bytes(6))
reply = control.recv(10)
assert reply[1] == 0, reply
relay = (socket.inet_ntoa(reply[4:8]), int.from_bytes(reply[8:10], "big"))
udp = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
udp.settimeout(5)
target = int(sys.argv[1]).to_bytes(2, "big")
udp.sendto(b"\x00\x00\x00\x01" + socket.inet_aton("127.0.0.1") + target + b"ping", relay)
answer = udp.recv(2048)
print(answer[10:].decode(), os.environ["UDP_PROXY"] == os.environ["CLIO_UDP_SOCKS5"],
      os.environ.get("ALL_PROXY"))
"""


def test_a_wrapped_program_reaches_udp_through_udp_proxy(proxy: nc.Chokepoint) -> None:
    import subprocess
    import sys

    from clio_agent.runtime import sandbox_net

    recorded: list[nc.EgressRecord] = []
    nc.set_egress_gate(lambda rec: "allow")
    nc.set_egress_recorder(recorded.append)
    tcp_proxy = f"http://127.0.0.1:{proxy.port}"
    net_env = {
        "HTTPS_PROXY": tcp_proxy,
        "ALL_PROXY": tcp_proxy,
        net_udp_client.UDP_VARIABLE: net_udp_client.UDP_AUTHORITY,
        net_udp_client.HELPER_VARIABLE: net_udp_client.__file__,
    }
    server, port = _udp_echo()
    command, args = sandbox_net.wrap_udp_proxy(
        sys.executable, ["-c", _STANDARD_CLIENT, str(port)], net_env
    )
    with server:
        done = subprocess.run(
            [command, *args],
            env={**os.environ, **net_env},
            capture_output=True,
            text=True,
            timeout=30,
        )
    assert done.returncode == 0, done.stderr
    echoed, same_url, all_proxy = done.stdout.split()
    assert echoed.startswith("ping|") and same_url == "True"
    assert all_proxy == tcp_proxy  # TCP keeps its HTTP proxy
    assert [(rec.port, rec.transport) for rec in recorded] == [(port, "udp")]


def test_the_udp_endpoint_wraps_only_a_child_whose_proxy_carries_udp() -> None:
    from clio_agent.runtime import sandbox_net

    net_env = {
        net_udp_client.UDP_VARIABLE: net_udp_client.UDP_AUTHORITY,
        net_udp_client.HELPER_VARIABLE: "/clio/net_udp_client.py",
    }
    command, args = sandbox_net.wrap_udp_proxy("tool", ["--x"], net_env)
    assert args[1:] == ["/clio/net_udp_client.py", "socks5", "--", "tool", "--x"]
    assert sandbox_net.wrap_udp_proxy("tool", ["--x"], {}) == ("tool", ["--x"])
    assert sandbox_net.wrap_udp_proxy("tool", ["--x"], net_env, skip=True) == ("tool", ["--x"])
