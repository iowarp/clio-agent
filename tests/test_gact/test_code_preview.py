"""A port alone admits no clients. Only the owning Browser transport gets the forward."""

import asyncio
import socket
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from clio_agent.gact.browser import preview_forward
from clio_agent.gact.browser.live import _visible_page
from clio_agent.gact.browser.preview import Preview, TerminalPreviews
from clio_agent.gact.browser.preview_forward import PreviewForward
from clio_agent.gact.browser.service import PageRecord
from clio_agent.gact.browser.settings import BrowserError
from clio_agent.runtime.fence_service import FencedNamespace


async def test_only_the_page_transport_connects_and_retirement_ends_its_connections(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    target = FencedNamespace(42, 17)
    remote, server = socket.socketpair()
    server.setblocking(False)
    monkeypatch.setattr(preview_forward, "terminal_listener", lambda *_: target)
    monkeypatch.setattr(preview_forward, "connect_in_namespace", lambda *_: remote)
    forward = PreviewForward(1, target, 0)
    loop = asyncio.get_running_loop()
    try:
        reader, writer = await asyncio.open_connection(*forward.address)
        assert await asyncio.wait_for(reader.read(1), 2) == b""
        writer.close()
        await writer.wait_closed()
        with await forward.connect() as client:
            await loop.sock_sendall(client, b"GET")
            assert await asyncio.wait_for(loop.sock_recv(server, 3), 2) == b"GET"
            await loop.sock_sendall(server, b"OK")
            assert await asyncio.wait_for(loop.sock_recv(client, 2), 2) == b"OK"
            await forward.close()
            assert await asyncio.wait_for(loop.sock_recv(client, 1), 2) == b""
        with pytest.raises(OSError):
            await asyncio.open_connection(*forward.address)
    finally:
        await forward.close()
        server.close()
        remote.close()


def test_preview_is_not_visible_as_a_child_sessions_page() -> None:
    record = PageRecord("p1", "child", "", "", None, asyncio.Lock(), preview_port=5173)
    assert _visible_page(None, record, "child")
    assert not _visible_page(None, record, "parent")


@pytest.mark.parametrize("reason", ["requested", "shell_closed", "page_closed"])
async def test_publication_is_idempotent_and_reports_its_retirement(
    monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    loop = asyncio.get_running_loop()
    app = Mock()
    term = Mock(session_id="code", running=True)
    term.process.returncode = None
    term.info.return_value = {"confined": True}
    svc = Mock()
    svc.submit.side_effect = lambda coro: asyncio.run_coroutine_threadsafe(coro, loop)
    svc.state.return_value = {"id": "p1"}
    record = PageRecord("p1", "code", "", "", Mock(), asyncio.Lock(), preview_port=5173)
    preview = SimpleNamespace(svc=svc, record=record, forward=Mock(port=5173), close=AsyncMock())
    opened = AsyncMock(return_value=preview)
    monkeypatch.setattr(Preview, "open", opened)
    monkeypatch.setattr("clio_agent.gact.browser.preview.service", lambda: svc)
    owner = TerminalPreviews()
    for _ in range(2):
        assert await owner.publish(app, term, 5173) == {"page": {"id": "p1"}, "port": 5173}
    opened.assert_awaited_once()
    if reason == "requested":
        await owner.unpublish(5173)
    elif reason == "shell_closed":
        await owner.retire()
    else:
        record.closed = True
        record.page.once.call_args.args[1]()
        async with asyncio.timeout(2):
            while not preview.close.await_count:
                await asyncio.sleep(0.01)
    preview.close.assert_awaited_once()
    events = [call.args[0] for call in app.state.bus.publish.call_args_list]
    assert [(e.type, e.session_id, e.payload) for e in events] == [
        ("code.preview.published", "code", {"port": 5173, "page_id": "p1", "reason": "requested"}),
        ("code.preview.unpublished", "code", {"port": 5173, "page_id": "p1", "reason": reason}),
    ]
    with pytest.raises(BrowserError, match="preview_not_published"):
        await owner.unpublish(5173)
