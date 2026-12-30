"""CLIO as an ACP client, with a program written with the protocol's own SDK as the agent.

The program is ``tests/fixtures/acp_sdk_agent.py``. After each conversation everything CLIO
wrote is held against the protocol's models (``tests/fixtures/acp_sdk_wire.py``).
"""

from __future__ import annotations

import asyncio
import json
import sys
from collections.abc import AsyncIterator, Mapping, Sequence
from pathlib import Path
from typing import Any, ClassVar

import pytest
import pytest_asyncio

from clio_agent.gact.code_task_context import question_cancel_token
from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.permission_relay import select_permission_outcome
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentLaunchPlan,
    ExternalAgentTurnOutcome,
)
from tests.fixtures.acp_sdk_wire import problems

PROGRAM = Path(__file__).resolve().parents[1] / "fixtures" / "acp_sdk_agent.py"


class Launcher:
    """Starts the program without the host's fence, which not every test host has."""

    #: What the case tells the program: where it writes its log, and how it answers.
    told: ClassVar[dict[str, str]] = {}

    def check_availability(self) -> ExternalAgentAvailability:
        return ExternalAgentAvailability(available=True, route="local")

    def prepare_launch(
        self,
        *,
        cwd: str,
        extra_env: Mapping[str, str],
        mcp_servers: Sequence[Mapping[str, Any]],
        **_kwargs: Any,
    ) -> ExternalAgentLaunchPlan:
        return ExternalAgentLaunchPlan(
            argv=(sys.executable, "-B", str(PROGRAM)),
            cwd=cwd,
            agent_cwd=cwd,
            env={**extra_env, **self.told},
            confined_by_launcher=True,
            confinement_mechanism="test",
            mcp_servers=tuple(dict(row) for row in mcp_servers),
        )

    def map_path_to_agent(self, host_path: str, **_kwargs: Any) -> str:
        return host_path

    def map_path_from_agent(self, agent_path: str, **_kwargs: Any) -> str:
        return agent_path

    def cleanup_session(self, session_id: str, **_kwargs: Any) -> None:
        return None


class Peer:
    """CLIO's client, connected to the program, and what a person says to it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.log = folder / "wire.jsonl"
        self.agent = AcpExternalAgent(self.declaration())
        self.agent.on_elicitation = self.answer
        self.events: list[dict[str, Any]] = []
        self.asked: list[Mapping[str, Any]] = []
        #: Set for a person who does not answer until the turn, or the program, moves on.
        self.away = False

    def declaration(self, answers: str = "") -> ExternalAgentDeclaration:
        Launcher.told = {"ACP_LOG": str(self.log), "ACP_ANSWERS": answers}
        return ExternalAgentDeclaration(
            id="notebook",
            plugin_id="notebook",
            protocol="acp",
            title="Notebook",
            launcher_module=__name__,
            launcher_attr="Launcher",
            trusted=True,
        )

    async def start(self, **more: Any) -> Any:
        return await self.agent.start_session(
            "s", cwd=str(self.folder), instance_home=str(self.folder / "home"), **more
        )

    async def permission(self, _session: str, params: Mapping[str, Any]) -> dict[str, Any]:
        self.asked.append(params)
        ended = question_cancel_token(None, "s")
        while self.away and ended is not None and not ended.is_set():
            await asyncio.sleep(0.01)
        self.events.append({"type": "asked no more"})
        return select_permission_outcome(params, action="allow")

    async def answer(
        self, _session: str, params: Mapping[str, Any], stopped: asyncio.Event
    ) -> dict[str, Any]:
        if params["mode"] == "url":
            self.asked.append(params)
            await stopped.wait()
            return {"action": "cancel"}
        (field,) = params["requestedSchema"]["properties"]
        return {"action": "accept", "content": {field: "Ada"}}

    def turn(self, prompt: str) -> asyncio.Task[ExternalAgentTurnOutcome]:
        return asyncio.create_task(
            self.agent.run_turn(
                "s",
                prompt,
                turn_id=prompt,
                on_event=self.events.append,
                on_permission=self.permission,
            )
        )

    async def until(self, what: str) -> None:
        """Wait until the program said ``what`` or asked for permission for it."""

        async with asyncio.timeout(20):
            while what not in str(self.events) and what not in str(self.asked):
                await asyncio.sleep(0.01)

    def wire(self, way: str) -> list[Any]:
        rows = [json.loads(line) for line in self.log.read_text("utf-8").splitlines()]
        return [row["message"] for row in rows if row["way"] == way]


@pytest_asyncio.fixture
async def peer(tmp_path: Path) -> AsyncIterator[Peer]:
    made = Peer(tmp_path)
    yield made
    await made.agent.aclose()
    assert not problems(made.wire("incoming"), made.wire("outgoing"))


async def test_a_conversation_with_an_sdk_agent(peer: Peer) -> None:
    state = await peer.start(
        mcp_servers=[{"name": "notes", "command": "notes-mcp", "args": [], "env": []}]
    )
    assert [(row.id, row.current_value) for row in state.settings] == [
        ("compact", False),
        ("size", "small"),
    ]
    assert (await peer.agent.set_setting("s", "compact", True)).settings[0].current_value is True
    assert (await peer.agent.set_setting("s", "size", "large")).settings[1].current_value == "large"

    printed = await peer.turn("publish")
    assert printed.ok, printed.error
    assert [part["type"] for part in printed.parts] == ["reasoning", "tool", "text"]
    assert printed.reply_text == ("Printed with once. See [the notes](https://example.org/notes)")
    (call,) = printed.tool_calls
    assert (call["status"], call["rawInput"]) == ("completed", {"copies": 2})
    (shown,) = call["content"]  # an update replaces what a call shows
    assert shown["content"]["text"] == "Page 1\nPage 2"

    assert "accept: {'reader': 'Ada'}" in (await peer.turn("question")).reply_text
    # CLIO offered no files, so it does not have the method.
    assert (await peer.turn("read a file")).reply_text == "-32601"


async def test_an_sdk_agent_takes_a_question_back(peer: Peer) -> None:
    await peer.start()
    peer.away = True
    async with asyncio.timeout(20):
        done = await peer.turn("withdraw")
    assert done.ok and done.reply_text == "I went on without it."
    # The person is asked no more as soon as it is taken back, not when the turn is over.
    seen = [event["type"] for event in peer.events]
    assert seen[:3] == ["tool_call", "asked no more", "text_delta"]


async def test_an_sdk_agent_says_that_a_page_is_done(peer: Peer) -> None:
    await peer.start()
    async with asyncio.timeout(20):
        done = await peer.turn("open a page")
    assert peer.asked[0]["url"] == "https://example.org/notes"
    assert done.reply_text == "cancel: the page is done."


async def test_an_sdk_agent_that_ends_in_a_turn(peer: Peer) -> None:
    await peer.start()
    ended = await peer.turn("fall over")
    assert (ended.status, ended.stop_reason) == ("failed", "process_exited")
    assert ended.error and "the notebook is on fire" in str(ended.error)
    assert not peer.agent.has_live_session("s")


async def test_an_sdk_agent_stops_when_it_is_cancelled(peer: Peer) -> None:
    await peer.start()
    held = peer.turn("hold")
    await peer.until("Holding.")
    held.cancel()  # as Stop does
    stopped = await held
    assert (stopped.status, stopped.stop_reason) == ("cancelled", "cancelled")
    assert "Let go." in stopped.reply_text  # what it said while it stopped is kept

    peer.away = True
    asking = peer.turn("hold a question")
    await peer.until("Print the notes")
    assert (await peer.agent.cancel("s"))["cancelled"]
    told = await asking
    assert told.status == "cancelled" and "Told cancelled." in told.reply_text

    # The program that stopped its work is the one that takes the next prompt.
    assert peer.agent.has_live_session("s")
    peer.away = False
    assert (await peer.turn("publish")).ok


async def test_an_sdk_agent_that_ignores_a_cancel_is_ended(peer: Peer) -> None:
    await peer.start()
    held = peer.turn("ignore the cancel")
    await peer.until("Holding.")
    held.cancel()
    async with asyncio.timeout(20):
        stopped = await held
    assert stopped.status == "cancelled"
    assert peer.wire("note") == ["its input ended"]  # it had the time to see that
    assert not peer.agent.has_live_session("s")

    await peer.start(resume_remote_id="notes-1")  # the conversation goes on in a new program
    assert (await peer.turn("publish")).ok


async def test_an_sdk_agent_loads_the_session_it_has(peer: Peer) -> None:
    with pytest.raises(ExternalAgentError) as unknown:
        await peer.start(resume_remote_id="notes-2")
    assert unknown.value.reason == "acp_session_resume_failed"
    await peer.start(resume_remote_id="notes-1")
    assert peer.agent.remote_session_id("s") == "notes-1"
    assert not peer.events  # what it says again was said before


@pytest.mark.parametrize(
    ("answers", "reason"),
    [
        ("old", "acp_protocol_version_unsupported"),
        ("signed-out", "acp_authentication_required"),
    ],
)
async def test_an_sdk_agent_clio_cannot_use(peer: Peer, answers: str, reason: str) -> None:
    peer.agent = AcpExternalAgent(peer.declaration(answers))
    with pytest.raises(ExternalAgentError) as refused:
        await peer.start()
    assert refused.value.reason == reason
