"""One authenticated, local connection to an independently fenced coding peer."""

from __future__ import annotations

import asyncio
import base64
import json
import os
import ssl
import sys
import threading
from typing import Any
from urllib.parse import SplitResult, urlsplit


async def copy_stream(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """Copy bounded chunks and propagate backpressure."""
    while block := await reader.read(65536):
        writer.write(block)
        await writer.drain()


async def splice(
    left: tuple[asyncio.StreamReader, asyncio.StreamWriter],
    right: tuple[asyncio.StreamReader, asyncio.StreamWriter],
) -> None:
    """Retire both sides when either end disconnects."""
    tasks = [
        asyncio.create_task(copy_stream(left[0], right[1])),
        asyncio.create_task(copy_stream(right[0], left[1])),
    ]
    try:
        await asyncio.wait(tasks, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        left[1].close()
        right[1].close()
        await asyncio.gather(*tasks, return_exceptions=True)


async def connect(
    endpoint: dict[str, Any], role: str
) -> tuple[asyncio.StreamReader, asyncio.StreamWriter]:
    """Trust only this launch's certificate, received on CLIO's private control pipe."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
    context.load_verify_locations(cadata=endpoint["certificate"])
    async with asyncio.timeout(10):
        reader, writer = await asyncio.open_connection(
            "127.0.0.1", endpoint["port"], ssl=context, server_hostname="localhost"
        )
        writer.write(f"{role} {endpoint['bearer']}\n".encode())
        await writer.drain()
        response = await reader.readline()
        if response != b"OK\n":
            writer.close()
            raise RuntimeError("The coding guest refused the protected connection")
    return reader, writer


async def _forward(endpoint: dict[str, Any], proxy: SplitResult, group: asyncio.TaskGroup) -> None:
    """Offer reverse streams only to the Windows child's existing CLIO egress channel.

    The channel's secret stays on this side: it is added to each request the guest sends.
    """
    signed = base64.b64encode(f"{proxy.username or ''}:{proxy.password or ''}".encode())
    while True:
        stream = await connect(endpoint, "egress")
        try:
            if await stream[0].readexactly(1) != b"+":
                raise RuntimeError("Invalid coding guest network request")
            request = await stream[0].readline()
            local = await asyncio.open_connection("127.0.0.1", proxy.port)
            local[1].write(request + b"Proxy-Authorization: Basic " + signed + b"\r\n")
        except BaseException:
            stream[1].close()
            raise
        group.create_task(splice(stream, local))


async def _send(writer: asyncio.StreamWriter) -> None:
    loop = asyncio.get_running_loop()
    frames: asyncio.Queue[bytes] = asyncio.Queue(maxsize=4)

    def read() -> None:
        with os.fdopen(os.dup(sys.stdin.fileno()), "rb", buffering=0) as pipe:
            while True:
                block = pipe.read(65536)
                if loop.is_closed():
                    return
                asyncio.run_coroutine_threadsafe(frames.put(block), loop).result()
                if not block:
                    return

    threading.Thread(target=read, daemon=True).start()
    while block := await frames.get():
        writer.write(block)
        await writer.drain()


async def _receive(reader: asyncio.StreamReader) -> None:
    while data := await reader.read(65536):
        sys.stdout.buffer.write(data)
        sys.stdout.buffer.flush()


async def client() -> None:
    """The protected Windows process handles ACP bytes, never a guest launch command.

    CLIO's first line names the endpoint; the rest of the pipe is spliced to the guest.
    """
    endpoint = json.loads(sys.stdin.buffer.readline())
    proxy = urlsplit(os.environ["HTTPS_PROXY"])
    if proxy.scheme != "http" or proxy.hostname != "127.0.0.1" or not proxy.port:
        raise RuntimeError("The coding client requires its local CLIO egress channel")
    reader, writer = await connect(endpoint, "acp")
    try:
        print("OK", flush=True)  # what follows is the guest's
        async with asyncio.TaskGroup() as group:
            network = group.create_task(_forward(endpoint, proxy, group))
            up = group.create_task(_send(writer))
            down = group.create_task(_receive(reader))
            await asyncio.wait([up, down], return_when=asyncio.FIRST_COMPLETED)
            for task in (up, down, network):
                task.cancel()
    finally:
        writer.close()
