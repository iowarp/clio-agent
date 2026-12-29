"""Drive an installed clio-coder over stdio using only a scripted loopback model."""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from acp import Client, schema
from acp.stdio import spawn_agent_process
from smoke_first_chat import MODEL_ID, ScriptedModel


class Reader(Client):
    """Keeps what the agent says. Whatever else it asks for is not offered."""

    def __init__(self) -> None:
        self.text = ""

    async def session_update(self, session_id: str, update: Any, **_meta: Any) -> None:
        if isinstance(update, schema.AgentMessageChunk):
            self.text += update.content.text


async def smoke(executable: Path, cwd: Path, model: ScriptedModel) -> None:
    """Require a real ACP handshake, a new session and text from the local model."""
    nonce = uuid4().hex
    with model.script.lock:
        model.script.data = {"rules": [], "default": {"text": nonce}}
    reader = Reader()
    arguments = ("--model", MODEL_ID, "--local-url", model.address, "acp", "--session", "smoke")
    async with (
        asyncio.timeout(90),
        spawn_agent_process(
            reader,
            str(executable),
            *arguments,
            cwd=cwd,
            env={**os.environ, "CLIO_CODER_STATE_DIR": str(cwd / "state")},
            transport_kwargs={"shutdown_timeout": 15.0},
        ) as (agent, process),
    ):
        hello = await agent.initialize(protocol_version=1)
        assert hello.agent_info and hello.agent_info.name == "clio-coder", hello
        session = await agent.new_session(cwd=str(cwd))
        prompt = [schema.TextContentBlock(type="text", text="Respond with the package receipt.")]
        answer = await agent.prompt(session_id=session.session_id, prompt=prompt)
        assert answer.stop_reason == "end_turn" and nonce in reader.text, answer
        print(f"{executable}: {hello.agent_info}, scripted ACP reply received")
    if process.returncode != 0:
        raise RuntimeError(f"clio-coder exited {process.returncode}")


if __name__ == "__main__":
    provider = ScriptedModel()
    try:
        with TemporaryDirectory() as workspace:
            asyncio.run(smoke(Path(sys.argv[1]).resolve(strict=True), Path(workspace), provider))
    finally:
        provider.close()
