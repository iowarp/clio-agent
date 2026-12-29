"""An ACP peer, written with the protocol's SDK, that asks a person, asks permission and
listens while it works."""

from __future__ import annotations

import asyncio
import json
from typing import Any
from uuid import uuid4

from acp import Agent, RequestError, run_agent, schema
from acp.interfaces import Client

#: What "Print notes" asks, one after the other: a free text, then one of two choices.
QUESTIONS: dict[str, tuple[str, dict[str, Any]]] = {
    "reader": ("Who reads the notes?", {"type": "string", "description": "A first name."}),
    "format": (
        "How should they be printed?",
        {
            "type": "string",
            "oneOf": [
                {"const": "a4", "title": "On A4 paper"},
                {"const": "poster", "title": "As a poster"},
            ],
        },
    ),
}


class Reader(Agent):
    """One conversation with CLIO."""

    client: Client

    def __init__(self) -> None:
        self.session = ""
        self.dictation: asyncio.Queue[str] = asyncio.Queue()

    def on_connect(self, conn: Client) -> None:
        self.client = conn

    async def initialize(self, protocol_version: int, **_more: Any) -> schema.InitializeResponse:
        return schema.InitializeResponse(
            protocol_version=protocol_version, field_meta={"steering": {"supported": True}}
        )

    async def new_session(self, cwd: str, **_more: Any) -> schema.NewSessionResponse:
        self.session = uuid4().hex
        return schema.NewSessionResponse(session_id=self.session)

    async def cancel(self, session_id: str, **_more: Any) -> None:
        return None

    async def say(self, text: str) -> None:
        content = schema.TextContentBlock(type="text", text=text)
        await self.client.session_update(
            self.session,
            schema.AgentMessageChunk(session_update="agent_message_chunk", content=content),
        )

    async def prompt(
        self, session_id: str, prompt: list[Any], **_more: Any
    ) -> schema.PromptResponse:
        text = prompt[0].text
        if text == "Print notes":
            await self.say(await self.print_notes())
        elif text == "Take dictation":
            await self.say("Listening. ")
            await self.say(f"Noted: {await self.dictation.get()}")
        else:
            await self.say(f"Permission: {await self.may(text)}")
        return schema.PromptResponse(stop_reason="end_turn")

    async def ext_method(self, method: str, params: dict[str, Any]) -> dict[str, Any]:
        if method != "session/steering":
            raise RequestError.method_not_found(f"_{method}")
        self.dictation.put_nowait(params["prompt"][0]["text"])
        return {"outcome": "injected"}

    async def print_notes(self) -> str:
        answers: dict[str, Any] = {}
        for name, (message, spec) in QUESTIONS.items():
            form = {"type": "object", "properties": {name: spec}, "required": [name]}
            mode = schema.ElicitationFormSessionMode.model_validate(
                {"sessionId": self.session, "requestedSchema": form}
            )
            answer = await self.client.create_elicitation(message, mode)
            if not isinstance(answer, schema.AcceptElicitationResponse):
                return "Not printed"
            answers[name] = (answer.content or {})[name]
        return f"Printed: {json.dumps(answers)}"

    async def may(self, title: str) -> str | None:
        answer = await self.client.request_permission(
            self.session,
            schema.ToolCallUpdate(tool_call_id="press", title=title, kind="execute"),
            [
                schema.PermissionOption(option_id="yes", kind="allow_once", name="Allow"),
                schema.PermissionOption(option_id="no", kind="reject_once", name="Deny"),
            ],
        )
        return getattr(answer.outcome, "option_id", None)


if __name__ == "__main__":
    asyncio.run(run_agent(Reader(), use_unstable_protocol=True))
