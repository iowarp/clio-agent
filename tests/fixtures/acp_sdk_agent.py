"""A program written with the ACP SDK, which CLIO starts and talks to as its client.

It does what the text of a prompt names, answers with what CLIO said, and keeps every
message of the connection in ``$ACP_LOG``. ``$ACP_ANSWERS`` changes how it introduces
itself: ``old`` speaks another version of the protocol, ``signed-out`` wants a sign-in.
"""

from __future__ import annotations

import asyncio
import json
import os
import sys
from pathlib import Path
from typing import Any

from acp import Agent, RequestError, run_agent, schema
from acp.connection import StreamEvent
from acp.interfaces import Client

LOG = Path(os.environ["ACP_LOG"])
ANSWERS = os.environ.get("ACP_ANSWERS", "")
OPTIONS = [
    schema.PermissionOption(option_id="once", name="Allow", kind="allow_once"),
    schema.PermissionOption(option_id="always", name="Always", kind="allow_always"),
    schema.PermissionOption(option_id="no", name="Deny", kind="reject_once"),
]


def keep(row: dict[str, Any]) -> None:
    with LOG.open("a", encoding="utf-8") as log:
        log.write(json.dumps(row) + "\n")


def observe(event: StreamEvent) -> None:
    keep({"way": event.direction.value, "message": event.message})


class Notebook(Agent):
    """One conversation with CLIO."""

    client: Client

    def __init__(self) -> None:
        self.stopped = asyncio.Event()
        self.compact, self.size = False, "small"

    def on_connect(self, conn: Client) -> None:
        self.client = conn

    async def initialize(self, protocol_version: int, **_kwargs: Any) -> schema.InitializeResponse:
        methods = [schema.AuthMethodAgent(id="login", name="Sign in with the notebook")]
        return schema.InitializeResponse(
            protocol_version=2 if ANSWERS == "old" else protocol_version,
            agent_capabilities=schema.AgentCapabilities(load_session=True),
            agent_info=schema.Implementation(name="notebook", version="1"),
            auth_methods=methods if ANSWERS == "signed-out" else [],
        )

    def settings(self) -> list[Any]:
        sizes = [schema.SessionConfigSelectOption(value=v, name=v) for v in ("small", "large")]
        return [
            schema.SessionConfigOptionBoolean(
                id="compact", name="Compact", type="boolean", current_value=self.compact
            ),
            schema.SessionConfigOptionSelect(
                id="size", name="Size", type="select", current_value=self.size, options=sizes
            ),
        ]

    async def new_session(self, cwd: str, **_kwargs: Any) -> schema.NewSessionResponse:
        if ANSWERS == "signed-out":
            raise RequestError.auth_required()
        return schema.NewSessionResponse(session_id="notes-1", config_options=self.settings())

    async def load_session(
        self, cwd: str, session_id: str, **_kwargs: Any
    ) -> schema.LoadSessionResponse:
        if session_id != "notes-1":
            raise RequestError.session_not_found(session_id)
        await self.say(session_id, "What was said before.")
        return schema.LoadSessionResponse(config_options=self.settings())

    async def set_config_option(
        self, config_id: str, session_id: str, value: str | bool, **_kwargs: Any
    ) -> schema.SetSessionConfigOptionResponse:
        if isinstance(value, bool):
            self.compact = value
        else:
            self.size = value
        return schema.SetSessionConfigOptionResponse(config_options=self.settings())

    async def cancel(self, session_id: str, **_kwargs: Any) -> None:
        self.stopped.set()

    # -- the work of a prompt -------------------------------------------------- #

    async def prompt(
        self, session_id: str, prompt: list[Any], **_kwargs: Any
    ) -> schema.PromptResponse:
        self.stopped.clear()
        work = getattr(self, prompt[0].text.replace(" ", "_"))
        reason = await work(session_id)
        return schema.PromptResponse(stop_reason=reason or "end_turn")

    async def say(self, session: str, text: str) -> None:
        content = schema.TextContentBlock(type="text", text=text)
        chunk = schema.AgentMessageChunk(session_update="agent_message_chunk", content=content)
        await self.client.session_update(session, chunk)

    async def ask(self, session: str, call: str) -> str:
        """The option chosen for a tool call, ``cancelled`` when none was."""

        tool = schema.ToolCallUpdate(tool_call_id=call, title="Print the notes", kind="execute")
        answer = await self.client.request_permission(session, tool, OPTIONS)
        outcome = answer.outcome
        return getattr(outcome, "option_id", outcome.outcome)

    async def publish(self, session: str) -> None:
        thought = schema.TextContentBlock(type="text", text="Thinking it over.")
        await self.client.session_update(
            session, schema.AgentThoughtChunk(session_update="agent_thought_chunk", content=thought)
        )
        await self.client.session_update(
            session,
            schema.ToolCallStart(
                session_update="tool_call",
                tool_call_id="print",
                title="Print the notes",
                kind="execute",
                status="pending",
                raw_input={"copies": 1, "draft": True},
            ),
        )
        chosen = await self.ask(session, "print")
        for text in ("Page 1", "Page 1\nPage 2"):  # each replaces what was there
            shown = schema.TextContentBlock(type="text", text=text)
            await self.client.session_update(
                session,
                schema.ToolCallProgress(
                    session_update="tool_call_update",
                    tool_call_id="print",
                    status="in_progress",
                    raw_input={"copies": 2},
                    content=[schema.ContentToolCallContent(type="content", content=shown)],
                ),
            )
        await self.client.session_update(
            session,
            schema.ToolCallProgress(
                session_update="tool_call_update", tool_call_id="print", status="completed"
            ),
        )
        await self.say(session, f"Printed with {chosen}. See ")
        link = schema.ResourceContentBlock(
            type="resource_link", name="the notes", uri="https://example.org/notes"
        )
        await self.client.session_update(
            session,
            schema.AgentMessageChunk(session_update="agent_message_chunk", content=link),
        )

    async def question(self, session: str) -> None:
        reader = schema.ElicitationStringPropertySchema(type="string", title="Reader")
        form = schema.ElicitationSchema(properties={"reader": reader}, required=["reader"])
        mode = schema.ElicitationFormSessionMode(session_id=session, requested_schema=form)
        answer = await self.client.create_elicitation("Who reads the notes?", mode)
        await self.say(session, f"{answer.action}: {getattr(answer, 'content', None)}")

    async def withdraw(self, session: str) -> None:
        """Ask for a permission, and take the request back before it is answered."""

        asking = asyncio.create_task(self.ask(session, "copy"))
        await asyncio.sleep(0.5)
        asking.cancel()
        await asyncio.wait({asking})
        await asyncio.sleep(1)
        await self.say(session, "I went on without it.")

    async def read_a_file(self, session: str) -> None:
        try:
            await self.client.read_text_file(session, "/etc/hostname")
        except RequestError as exc:
            await self.say(session, str(exc.code))

    async def open_a_page(self, session: str) -> None:
        """Send the person to a page, and say that they are done there."""

        page = schema.ElicitationUrlSessionMode(
            session_id=session, elicitation_id="page", url="https://example.org/notes"
        )
        asking = asyncio.create_task(self.client.create_elicitation("Sign the notes.", page))
        await asyncio.sleep(0.5)
        await self.client.complete_elicitation("page")
        await self.say(session, f"{(await asking).action}: the page is done.")

    async def fall_over(self, session: str) -> None:
        print("the notebook is on fire", file=sys.stderr, flush=True)
        os._exit(3)

    async def hold(self, session: str) -> str:
        await self.say(session, "Holding.")
        await self.stopped.wait()
        await asyncio.sleep(0.2)  # what it has to stop elsewhere
        await self.say(session, "Let go.")
        return "cancelled"

    async def hold_a_question(self, session: str) -> str:
        await self.say(session, f"Told {await self.ask(session, 'hold')}.")
        await self.stopped.wait()
        return "cancelled"

    async def ignore_the_cancel(self, session: str) -> None:
        await self.say(session, "Holding.")
        try:
            await asyncio.Event().wait()
        finally:
            keep({"way": "note", "message": "its input ended"})


if __name__ == "__main__":
    asyncio.run(run_agent(Notebook(), use_unstable_protocol=True, observers=[observe]))
