"""The connection to fx: the ACP SDK's client side, over a transport that knows fx's dialect.

:class:`EngineTransport` is the one place where this package touches a message itself. fx
0.0.21 says five things in a form ACP does not have; each is moved into ACP's form (or an
extension of it) before the SDK reads it, and back where fx reads it. Everything else is
the SDK's: framing, matching, cancelling and the models of every message.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from typing import Any

from acp import connect_to_agent
from acp._transport import NdjsonTransport, Transport
from acp.client.connection import ClientSideConnection
from acp.interfaces import Client
from acp.task import MessageSender

from clio_coder.fx_adapter import STOP_REASONS, command_output

#: How fx's timing frames reach :meth:`acp.interfaces.Client.ext_notification`.
HOOK = "libfx/hook"


def _from_engine(message: dict[str, Any]) -> dict[str, Any]:
    method, result = message.get("method"), message.get("result")
    if method == HOOK:  # an extension's name starts with an underscore
        message["method"] = f"_{HOOK}"
    elif method == "session/update":
        update = message["params"]["update"]
        if "command_result" in update:  # a field of its own beside rawOutput
            command_output(update)
    elif isinstance(result, dict) and "stopReason" in result:
        result["stopReason"] = STOP_REASONS.get(result["stopReason"], result["stopReason"])
        if "usage" in result:  # ACP has no usage on a prompt's answer
            result.setdefault("_meta", {})["usage"] = result.pop("usage")
    return message


def _to_engine(message: dict[str, Any]) -> dict[str, Any]:
    params = message.get("params")
    prompt = params.get("systemPrompt") if isinstance(params, dict) else None
    if not isinstance(prompt, Mapping):
        return message
    # fx reads the content blocks themselves, and the mode beside them.
    return {
        **message,
        "params": {
            **message["params"],
            "systemPrompt": prompt["content"],
            "systemPromptMode": prompt["mode"],
        },
    }


class EngineTransport:
    """The SDK's line transport, with fx's dialect translated on the way."""

    def __init__(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self._lines: Transport = NdjsonTransport(reader, MessageSender(writer))

    async def send(self, message: dict[str, Any]) -> None:
        await self._lines.send(_to_engine(message))

    async def receive(self) -> dict[str, Any] | None:
        message = await self._lines.receive()
        return None if message is None else _from_engine(message)

    async def close(self) -> None:
        await self._lines.close()


def connect(client: Client, process: asyncio.subprocess.Process) -> ClientSideConnection:
    """Speak ACP to a running fx; ``client`` answers what it asks."""
    assert process.stdin and process.stdout
    return connect_to_agent(
        client, EngineTransport(process.stdout, process.stdin), use_unstable_protocol=True
    )
