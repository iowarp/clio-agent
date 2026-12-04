"""A fenced server's loopback listeners are attributed to its launch, not its current parents."""

from __future__ import annotations

import json
import os
import socket
import sys
import threading
import time
from types import SimpleNamespace

import psutil
import pytest

from clio_agent.runtime import fence_loopback, fence_ownership
from clio_agent.runtime.fence_loopback import LoopbackPublisher, _Published, _Server
from clio_agent.runtime.fence_loopback_agent import Control, Failed, rewrite
from clio_agent.runtime.fence_ownership import Fences, own_listener, server_identity

AGENT = 4000
FORWARD = 5000
PORT = 53551


def _listening(pid: int, port: int = PORT, ip: str = "127.0.0.1") -> SimpleNamespace:
    return SimpleNamespace(
        status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=ip, port=port), pid=pid
    )


@pytest.fixture
def table(monkeypatch: pytest.MonkeyPatch) -> dict[int, str]:
    """A listener on PORT owned by FORWARD, outside the agent's tree; maps pid -> container."""

    containers: dict[int, str] = {AGENT: "S-1-15-2-1", FORWARD: "S-1-15-2-1"}
    monkeypatch.setattr(fence_ownership, "_LINUX", False)
    monkeypatch.setattr(psutil, "net_connections", lambda kind: [_listening(FORWARD)])
    monkeypatch.setattr(fence_ownership, "_tree", lambda pid: {pid})
    monkeypatch.setattr(fence_ownership, "_container_sid", lambda pid: containers.get(pid, ""))
    return containers


def test_a_detached_listener_in_the_servers_container_is_its_own(table: dict[int, str]) -> None:
    assert own_listener(AGENT, PORT, "S-1-15-2-1") == "127.0.0.1"


def test_a_listener_in_another_container_is_not(table: dict[int, str]) -> None:
    table[FORWARD] = "S-1-15-2-2"
    assert own_listener(AGENT, PORT, "S-1-15-2-1") is None


def test_without_a_container_only_the_tree_counts(table: dict[int, str]) -> None:
    assert own_listener(AGENT, PORT) is None
    assert own_listener(FORWARD, PORT) == "127.0.0.1"


def test_a_container_listener_on_a_non_loopback_address_is_not(
    monkeypatch: pytest.MonkeyPatch, table: dict[int, str]
) -> None:
    monkeypatch.setattr(
        psutil, "net_connections", lambda kind: [_listening(FORWARD, ip="10.0.0.5")]
    )
    assert own_listener(AGENT, PORT, "S-1-15-2-1") is None


PLUGIN = server_identity("plugin:relay", "relay", "c", "d:\\a")


def test_a_host_wide_declaration_is_one_server_in_every_folder() -> None:
    assert server_identity("plugin:relay", "relay", "c", "d:\\b") == PLUGIN
    assert server_identity("user", "relay", "c", "d:\\a") == server_identity(
        "user", "relay", "c", "d:\\b"
    )
    assert server_identity("workspace", "relay", "c", "d:\\a") != server_identity(
        "workspace", "relay", "c", "d:\\b"
    )
    assert server_identity("plugin:other", "relay", "c", "d:\\a") != PLUGIN


def test_a_listener_in_another_launch_of_the_same_server_is_its(table: dict[int, str]) -> None:
    table[FORWARD] = "S-1-15-2-2"
    fences = Fences()
    fences.note("sid:S-1-15-2-2", PLUGIN)
    found = fences.listener(PLUGIN, PORT, [_listening(FORWARD)])
    assert found == ("sid:S-1-15-2-2", "127.0.0.1")
    assert (
        fences.listener(server_identity("user", "x", "", ""), PORT, [_listening(FORWARD)]) is None
    )


def test_a_fence_seen_under_two_servers_is_nobodys(table: dict[int, str]) -> None:
    table[FORWARD] = "S-1-15-2-2"
    fences = Fences()
    fences.note("sid:S-1-15-2-2", PLUGIN)
    fences.note("sid:S-1-15-2-2", server_identity("user", "x", "", ""))
    assert fences.listener(PLUGIN, PORT, [_listening(FORWARD)]) is None


def _server(pid: int, container: str) -> _Server:
    return _Server(token="t", pid=pid, control=socket.socket(), container=container)


def test_a_container_shared_by_two_servers_singles_out_neither() -> None:
    publisher = LoopbackPublisher()
    try:
        first, second, alone = _server(1, "S-a"), _server(2, "S-a"), _server(3, "S-b")
        publisher._servers.update({"1": first, "2": second, "3": alone})
        assert publisher._container(first) == ""
        assert publisher._container(second) == ""
        assert publisher._container(alone) == "S-b"
    finally:
        publisher._listener.close()
        for server in (first, second, alone):
            server.control.close()


@pytest.mark.skipif(sys.platform != "win32", reason="AppContainer SIDs are Windows tokens")
def test_an_unfenced_process_has_no_container() -> None:
    assert fence_loopback._container_sid(os.getpid()) == ""
    assert fence_loopback._container_sid(-1) == ""


def test_other_platforms_have_no_container(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(sys, "platform", "linux")
    assert fence_loopback._container_sid(os.getpid()) == ""


@pytest.fixture
def published(monkeypatch: pytest.MonkeyPatch):
    """A running server with PORT published on a real host port; the watch is driven by hand."""

    monkeypatch.setattr(fence_loopback, "_WATCH_S", 3600.0)
    monkeypatch.setattr(fence_loopback, "_LINUX", False)
    monkeypatch.setattr(fence_ownership, "_LINUX", False)
    monkeypatch.setattr(fence_ownership, "_tree", lambda pid: {pid})
    monkeypatch.setattr(fence_ownership, "_container_sid", lambda pid: "")
    publisher = LoopbackPublisher()
    ours, theirs = socket.socketpair()
    server = _Server(token="t", pid=AGENT, control=ours)
    entry = _Published(
        token="t",
        port=PORT,
        listeners=[socket.create_server(("127.0.0.1", 0))],
        address="127.0.0.1",
        server=server,
    )
    publisher._servers["k"] = server
    publisher._published[("t", PORT)] = entry
    yield publisher, entry, theirs
    publisher._listener.close()
    for sock in (*entry.listeners, ours, theirs):
        sock.close()


def _refused(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=5).close()
    except ConnectionRefusedError:
        return True
    return False


def test_a_closed_listener_is_refused_until_the_same_port_listens_again(published) -> None:
    publisher, entry, _control = published
    host_port = entry.host_port[0]

    publisher._check(entry, [entry.server], [])
    assert not entry.listening
    assert _refused(host_port)

    publisher._check(entry, [entry.server], [_listening(AGENT)])
    assert entry.listening
    assert entry.host_port[0] == host_port
    assert not _refused(host_port)


def test_a_port_not_listened_on_again_in_time_is_released_and_the_agent_told(
    published, monkeypatch: pytest.MonkeyPatch
) -> None:
    publisher, entry, control = published
    host_port = entry.host_port[0]

    publisher._check(entry, [entry.server], [])
    monkeypatch.setattr(fence_loopback, "_REBIND_WAIT_S", -1.0)
    publisher._check(entry, [entry.server], [])

    assert ("t", PORT) not in publisher._published
    control.settimeout(5)
    assert control.recv(64) == f"DROP {PORT} {host_port}\n".encode()


def test_a_gone_server_never_relaunched_has_its_port_released(published) -> None:
    publisher, entry, _control = published
    entry.server, entry.gone = None, time.monotonic() - fence_loopback._RELAUNCH_WAIT_S - 1

    publisher._check(entry, [], [])

    assert ("t", PORT) not in publisher._published


def test_the_agent_forgets_only_the_publication_dropped() -> None:
    control = Control.__new__(Control)
    control.answered = threading.Condition()
    control.outward = {PORT: (51257, True)}
    control.inward = {51257: PORT}

    control._forget(PORT, 60000)
    assert control.outward == {PORT: (51257, True)}

    control._forget(PORT, 51257)
    assert control.outward == {}
    assert control.inward == {}


@pytest.mark.parametrize(
    ("text", "outward", "expected"),
    [
        # Windows: the server holds 127.0.0.1:PORT in the shared port space, CLIO [::1]:PORT.
        (b"http://127.0.0.1:%d/a" % PORT, (51257, True), b"http://127.0.0.1:51257/a"),
        (b"http://localhost:%d/a" % PORT, (51257, True), b"http://127.0.0.1:51257/a"),
        (b"forward 127.0.0.1:%d" % PORT, (51257, False), b"forward 127.0.0.1:51257"),
        # Linux, the host port free: CLIO holds the server's own address.
        (b"http://127.0.0.1:%d/a" % PORT, (PORT, False), b"http://127.0.0.1:%d/a" % PORT),
        (b"http://localhost:%d/a" % PORT, (PORT, True), b"http://localhost:%d/a" % PORT),
        (b"http://localhost:%d/a" % PORT, (PORT, False), b"http://127.0.0.1:%d/a" % PORT),
    ],
)
def test_the_agent_advertises_only_an_address_clio_bound(
    text: bytes, outward: tuple[int, bool], expected: bytes
) -> None:
    control = Control.__new__(Control)
    control.answered = threading.Condition()
    control.outward = {PORT: outward}
    control.refused = {}

    assert rewrite(text, control.outbound) == expected


def _control(**answers) -> Control:
    """A control connection with the answers CLIO gave already in place."""

    control = Control.__new__(Control)
    control.answered = threading.Condition()
    control.outward, control.refused, control.failed = {}, {}, {}
    control.closed = ""
    control.sock = None
    for name, value in answers.items():
        setattr(control, name, value)
    return control


def test_a_publish_clio_could_not_make_gives_out_its_notice_page_and_says_why() -> None:
    reason = "OSError: [WinError 10013] access forbidden"
    control = _control(failed={PORT: (time.monotonic(), Failed(61000, reason))})
    line = (
        b'{"jsonrpc":"2.0","id":7,"result":{"content":[{"type":"text",'
        b'"text":"open http://127.0.0.1:%d/login"}]}}\n' % PORT
    )

    out = json.loads(control.outgoing(line))

    first, note = out["result"]["content"]
    assert first["text"] == "open http://127.0.0.1:61000/login"
    assert f"127.0.0.1:{PORT}" in note["text"]
    assert reason in note["text"]
    assert "http://127.0.0.1:61000/" in note["text"]


def test_without_clio_the_address_is_kept_and_an_elicitation_says_why() -> None:
    control = _control(closed="CLIO's loopback publisher closed its connection")
    line = (
        b'{"jsonrpc":"2.0","id":1,"method":"elicitation/create","params":{"mode":"url",'
        b'"url":"http://127.0.0.1:%d/a","message":"Sign in"}}\r\n' % PORT
    )

    out = control.outgoing(line)

    assert out.endswith(b"}\r\n")
    params = json.loads(out)["params"]
    assert params["url"] == f"http://127.0.0.1:{PORT}/a"
    assert params["message"].startswith("Sign in\n\nCLIO could not publish")
    assert "closed its connection" in params["message"]


def test_a_publish_that_raises_is_answered_with_the_error_and_a_notice_page(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    publisher = LoopbackPublisher()
    ours, theirs = socket.socketpair()
    server = _Server(token="t", pid=AGENT, control=ours, identity="user\0clio-relay\0stdio")

    def refuse(_server, _port):
        raise PermissionError("bind refused")

    monkeypatch.setattr(publisher, "_publish", refuse)
    try:
        publisher._command(server, ["PUB", str(PORT)])
        answer = theirs.makefile("rb").readline().decode().split()
        assert answer[:2] == ["ERR", str(PORT)]
        assert " ".join(answer[3:]) == "PermissionError: bind refused"
        with socket.create_connection(("127.0.0.1", int(answer[2])), timeout=5) as page:
            page.sendall(b"GET / HTTP/1.1\r\nHost: x\r\n\r\n")
            reply = page.makefile("rb").read()
        assert reply.startswith(b"HTTP/1.1 502 ")
        assert b"clio-relay" in reply
        assert b"PermissionError: bind refused" in reply
    finally:
        publisher.notices.withdraw("t", PORT)
        publisher._listener.close()
        ours.close()
        theirs.close()
