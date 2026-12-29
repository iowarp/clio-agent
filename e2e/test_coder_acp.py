"""The coder by itself, driven by an ACP client written with the protocol's own SDK.

Everything the coder writes is held against the protocol's models, as
``tests/test_gact/test_acp_sdk_agent.py`` does for CLIO's side.
"""

from __future__ import annotations

import asyncio
import os
import sys
from pathlib import Path
from typing import Any

import pytest
from acp import Client, RequestError, schema
from acp.connection import StreamEvent
from acp.stdio import spawn_agent_process
from conftest import MODEL_ID, Model

from tests.fixtures.acp_sdk_wire import problems

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.skipif(
        os.environ.get("CLIO_E2E_CODER_PACKAGE") != "1",
        reason="requires the wheel and its pinned coding engine",
    ),
]


class Editor(Client):
    """Keeps what the coder says and answers its questions."""

    def __init__(self) -> None:
        self.text = ""
        self.asked: list[str] = []
        self.wire: dict[str, list[dict[str, Any]]] = {"incoming": [], "outgoing": []}

    def observe(self, event: StreamEvent) -> None:
        self.wire[event.direction.value].append(event.message)

    async def session_update(self, session_id: str, update: Any, **_meta: Any) -> None:
        if isinstance(update, schema.AgentMessageChunk):
            self.text += update.content.text

    async def create_elicitation(self, message: str, mode: Any, **_meta: Any) -> Any:
        self.asked.append(message)
        (field,) = mode.requested_schema.properties
        return schema.AcceptElicitationResponse(action="accept", content={field: "a4"})

    async def ext_notification(self, method: str, params: dict[str, Any]) -> None:
        return None


async def _edit(model: Model, folder: Path) -> Editor:
    editor = Editor()
    coder = ("-m", "clio_coder", "--model", MODEL_ID, "--local-url", model.base_url)
    async with (
        asyncio.timeout(100),
        spawn_agent_process(
            editor,
            sys.executable,
            *(*coder, "acp", "--session", "editor"),
            cwd=folder,
            env={**os.environ, "CLIO_CODER_STATE_DIR": str(folder / "state")},
            use_unstable_protocol=True,
            observers=[editor.observe],
        ) as (agent, process),
    ):
        can = schema.ClientCapabilities.model_validate({"elicitation": {"form": {}, "url": {}}})
        hello = await agent.initialize(1, can)
        assert hello.agent_info and hello.agent_info.name == "clio-coder"
        session = (await agent.new_session(str(folder))).session_id
        with pytest.raises(RequestError, match="controlled by the launcher"):
            await agent.set_session_mode(session, "full-access")

        async def say(text: str) -> schema.PromptResponse:
            return await agent.prompt(session, [schema.TextContentBlock(type="text", text=text)])

        assert (await say("Ask me about paper")).stop_reason == "end_turn"
        assert editor.asked == ["fx asks: Which paper?"] and "Thanks." in editor.text

        working = asyncio.create_task(say("Take long"))
        await asyncio.sleep(1)
        steer = {"sessionId": session, "prompt": [{"type": "text", "text": "Use both sides."}]}
        assert await agent.ext_method("session/steering", steer) == {"outcome": "injected"}
        done = await working
        assert done.stop_reason == "end_turn" and done.field_meta
        assert done.field_meta["usage"]["inputTokens"] > 0

        working = asyncio.create_task(say("Take long again"))
        await asyncio.sleep(1)
        await agent.cancel(session)
        assert (await working).stop_reason == "cancelled"
        assert (await say("Go on")).stop_reason == "end_turn"
    assert process.returncode == 0
    return editor


@pytest.mark.timeout(150)
def test_an_sdk_client_drives_the_coder(model: Model, tmp_path: Path) -> None:
    question = {"question": "Which paper?", "options": [{"label": "a4"}, {"label": "poster"}]}
    ask = {"name": "ask_user_question", "arguments": {"questions": [question]}}
    model.play(
        [
            {"when": {"user": "about paper", "step": 0}, "reply": {"calls": [ask]}},
            {"when": {"user": "about paper"}, "reply": {"text": "Thanks."}},
            {"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 4}},
        ]
    )
    editor = asyncio.run(_edit(model, tmp_path))
    # The coder's timing hooks are an extension, which the protocol has no model for.
    said = [m for m in editor.wire["incoming"] if m.get("method") != "_session/hook"]
    sent = [m for m in editor.wire["outgoing"] if m.get("method") != "_session/steering"]
    steered = {m["id"] for m in editor.wire["outgoing"] if m.get("method") == "_session/steering"}
    assert not problems([m for m in said if m.get("id") not in steered], sent)
