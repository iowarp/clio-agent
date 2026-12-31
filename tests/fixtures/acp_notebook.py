"""A non-coding notebook peer, written with the ACP SDK, that CLIO starts over stdio."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any
from uuid import uuid4

from acp import Agent, run_agent, schema
from acp.interfaces import Client


async def workspace_context(server: Any) -> str:
    from fastmcp import Client as McpClient
    from fastmcp.client.transports import StreamableHttpTransport

    assert isinstance(server, schema.HttpMcpServer) and server.name == "clio-bridge"
    headers = {row.name: row.value for row in server.headers}
    async with McpClient(StreamableHttpTransport(url=server.url, headers=headers)) as client:
        result = await client.call_tool("clio_workspace_context", {})
        context = result.structured_content
        assert context is not None and context["available"], context
        return f"{context['workspace']['id']}: {context['session_id']}"


class Notebook(Agent):
    """Publishes notes with permission, or waits to be stopped."""

    client: Client

    def __init__(self) -> None:
        self.session = ""
        self.servers: list[Any] = []
        self.compact = False
        self.stopped = asyncio.Event()

    def on_connect(self, conn: Client) -> None:
        self.client = conn

    async def initialize(self, protocol_version: int, **_more: Any) -> schema.InitializeResponse:
        return schema.InitializeResponse(
            protocol_version=protocol_version,
            agent_capabilities=schema.AgentCapabilities(
                load_session=True, mcp_capabilities=schema.McpCapabilities(http=True)
            ),
        )

    def options(self) -> list[Any]:
        return [
            schema.SessionConfigOptionBoolean(
                id="compact", name="Compact", type="boolean", current_value=self.compact
            )
        ]

    async def new_session(
        self, cwd: str, mcp_servers: list[Any] | None = None, **_more: Any
    ) -> schema.NewSessionResponse:
        self.session, self.servers = uuid4().hex, mcp_servers or []
        return schema.NewSessionResponse(session_id=self.session, config_options=self.options())

    async def load_session(
        self, cwd: str, session_id: str, mcp_servers: list[Any] | None = None, **_more: Any
    ) -> schema.LoadSessionResponse:
        self.session, self.servers = session_id, mcp_servers or []
        return schema.LoadSessionResponse(config_options=self.options())

    async def set_config_option(
        self, config_id: str, session_id: str, value: str | bool, **_more: Any
    ) -> schema.SetSessionConfigOptionResponse:
        assert config_id == "compact"
        self.compact = value is True
        return schema.SetSessionConfigOptionResponse(config_options=self.options())

    async def cancel(self, session_id: str, **_more: Any) -> None:
        assert session_id == self.session
        self.stopped.set()

    async def say(self, text: str) -> None:
        content = schema.TextContentBlock(type="text", text=text)
        await self.client.session_update(
            self.session,
            schema.AgentMessageChunk(session_update="agent_message_chunk", content=content),
        )

    async def prompt(
        self, session_id: str, prompt: list[Any], **_more: Any
    ) -> schema.PromptResponse:
        assert session_id == self.session
        self.stopped.clear()
        text = prompt[0].text
        reason: Any = "end_turn"
        if text == "Read workspace":
            (server,) = self.servers
            await self.say(await workspace_context(server))
        elif text == "Publish notes":
            assert self.compact
            printed, copied = await asyncio.gather(self.publish("print"), self.publish("copy"))
            if self.stopped.is_set():
                assert (printed, copied) == ("cancelled", "cancelled")
                reason = "cancelled"
            else:
                assert (printed, copied) == ("no", "yes")
                await self.say(f"Copy only: {session_id}")
        elif text == "List notes":
            await self.say("Two notes")
        elif text == "Wait":
            Path("waiting").write_text(session_id, encoding="utf-8")
            await self.say("Watching notes")
            await self.stopped.wait()
            reason = "cancelled"
        else:
            reason = "refusal"
        return schema.PromptResponse(stop_reason=reason)

    async def publish(self, call_id: str) -> str:
        """The option chosen for publishing, which it does when it may."""
        await self.client.session_update(
            self.session,
            schema.ToolCallStart(
                session_update="tool_call",
                tool_call_id=call_id,
                name="publish_notes",
                kind="execute",
                title="Publish notes",
                status="pending",
            ),
        )
        answer = await self.client.request_permission(
            self.session,
            schema.ToolCallUpdate(tool_call_id=call_id, title="publication_access"),
            [
                schema.PermissionOption(option_id="yes", kind="allow_once", name="Allow"),
                schema.PermissionOption(option_id="no", kind="reject_once", name="Deny"),
            ],
        )
        chosen = getattr(answer.outcome, "option_id", answer.outcome.outcome)
        if chosen == "yes":
            await self.client.session_update(
                self.session,
                schema.ToolCallProgress(
                    session_update="tool_call_update", tool_call_id=call_id, status="completed"
                ),
            )
        return chosen


if __name__ == "__main__":
    asyncio.run(run_agent(Notebook()))
