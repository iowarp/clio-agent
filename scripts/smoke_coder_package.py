"""Drive an installed clio-coder over stdio using only a scripted loopback model."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import Any
from uuid import uuid4

from smoke_first_chat import MODEL_ID, ScriptedModel


async def smoke(executable: Path, cwd: Path, model: ScriptedModel) -> None:
    """Require a real ACP handshake, a new session and text from the local model."""
    nonce = uuid4().hex
    with model.script.lock:
        model.script.data = {"rules": [], "default": {"text": nonce}}
    process = await asyncio.create_subprocess_exec(
        executable,
        "--model",
        MODEL_ID,
        "--local-url",
        model.address,
        "acp",
        "--session",
        "smoke",
        cwd=cwd,
        env={**os.environ, "CLIO_CODER_STATE_DIR": str(cwd / "state")},
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
    )
    reader, writer = process.stdout, process.stdin
    assert reader and writer
    chunks: list[str] = []

    async def call(identity: int, method: str, **params: Any) -> dict[str, Any]:
        request = {"jsonrpc": "2.0", "id": identity, "method": method, "params": params}
        writer.write(json.dumps(request).encode() + b"\n")
        await writer.drain()
        while line := await reader.readline():
            frame = json.loads(line)
            if "method" not in frame:
                if frame.get("id") != identity or "error" in frame:
                    raise RuntimeError(f"{method}: {frame}")
                return frame["result"]
            if "id" in frame:
                raise RuntimeError(f"Unexpected ACP request: {frame['method']}")
            if frame["method"] == "session/update":
                update = frame["params"]["update"]
                if update["sessionUpdate"] == "agent_message_chunk":
                    chunks.append(update["content"]["text"])
        raise RuntimeError(f"Process closed during {method}")

    try:
        async with asyncio.timeout(90):
            init = await call(1, "initialize", protocolVersion=1, clientCapabilities={})
            assert init["agentInfo"]["name"] == "clio-coder", init
            session = await call(2, "session/new", cwd=str(cwd), mcpServers=[])
            result = await call(
                3,
                "session/prompt",
                sessionId=session["sessionId"],
                prompt=[{"type": "text", "text": "Respond with the package receipt."}],
            )
            assert result["stopReason"] == "end_turn" and nonce in "".join(chunks), result
            print(f"{executable}: {init['agentInfo']}, scripted ACP reply received")
    finally:
        writer.close()
        try:
            await asyncio.wait_for(process.wait(), 15)
        except TimeoutError:
            process.kill()
            await process.wait()
            raise
    if process.returncode != 0:
        raise RuntimeError(f"clio-coder exited {process.returncode}")


if __name__ == "__main__":
    provider = ScriptedModel()
    try:
        with TemporaryDirectory() as workspace:
            asyncio.run(smoke(Path(sys.argv[1]).resolve(strict=True), Path(workspace), provider))
    finally:
        provider.close()
