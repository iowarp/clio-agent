"""Journeys: a script serves its agent, and clients that are not that script call it.

``examples/sdk/serve_agent.py`` runs as a person runs it. Over A2A the protocol's own SDK
calls it, in both versions it speaks, and so does an agent of a CLIO server, as its peer. Over ACP that server starts it as
a program. The served agent's own model is the scripted one.
"""

from __future__ import annotations

import asyncio
import json
import os
import signal
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Callable, Iterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from a2a.client import (
    A2ACardResolver,
    AgentCardResolutionError,
    AuthInterceptor,
    Client,
    ClientCallContext,
    ClientConfig,
    ClientFactory,
    InMemoryContextCredentialStore,
)
from a2a.helpers import get_artifact_text, get_message_text, new_text_message
from a2a.types import (
    AgentCard,
    CancelTaskRequest,
    GetTaskRequest,
    ListTasksRequest,
    Role,
    SendMessageRequest,
    StreamResponse,
    SubscribeToTaskRequest,
    Task,
    TaskNotCancelableError,
    TaskState,
    UnsupportedOperationError,
)
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for

from clio import (
    A2aExternalAgent,
    Agent,
    LMStudio,
    Status,
)
from clio.deploy import Remote, shared_client

# Each boots a real server (clio-core daemon included) before the first call.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(600)]

EXAMPLE = REPO / "examples" / "sdk" / "serve_agent.py"
CARD = "/.well-known/agent-card.json"
QUESTION = {
    "question": "Which database is it?",
    "kind": "choice",
    "options": [{"label": "Staging", "value": "staging"}, {"label": "Live", "value": "live"}],
    "allow_freeform": False,
}


def _env(clio: Clio, **more: str) -> dict[str, str]:
    return {
        **os.environ,
        "CLIO_PORT": str(clio.port),
        "CLIO_GACT_BEARER_TOKEN": clio.token,
        "CLIO_AGENT_HOME": str(clio.home),
        **more,
    }


def _plugin(clio: Clio, root: Path, name: str, files: dict[str, str]) -> None:
    """Install and trust a plugin that declares a peer, as an operator does."""

    namespace = root / "ai.iowarp.clio"
    files = {"plugin.py": f'from clio import Plugin\nplugin = Plugin("{name}")\n', **files}
    for path, text in files.items():
        (namespace / path).parent.mkdir(parents=True, exist_ok=True)
        (namespace / path).write_text(text, encoding="utf-8")
    schema = "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json"
    manifest = {"$schema": schema, "name": name, "version": "1.0.0", "description": "A peer"}
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    market = clio.post("/v1/plugins/marketplaces", {"source": str(root)})["marketplace"]
    trusted = clio.post(f"/v1/plugins/marketplaces/{market}/trust")
    assert name in trusted["plugins"], trusted["diagnostics"]


# --------------------------------------------------------------------------- #
# over A2A
# --------------------------------------------------------------------------- #


class Desk:
    """The example, serving on a free port, and a program that calls it."""

    def __init__(self, clio: Clio) -> None:
        self.clio = clio
        with socket.socket() as probe:
            probe.bind(("127.0.0.1", 0))
            self.url = f"http://127.0.0.1:{probe.getsockname()[1]}"
        self.token = uuid4().hex
        self.log = clio.root / "serve.log"
        self.process: subprocess.Popen[bytes] | None = None

    def start(self) -> None:
        port, before = self.url.rpartition(":")[2], len(self.said())
        argv = [sys.executable, str(EXAMPLE), "--port", port, "--model", f"lm_studio/{MODEL_ID}"]
        with self.log.open("ab") as log:
            self.process = subprocess.Popen(  # noqa: S603 - fixed argv
                argv,
                cwd=self.clio.workspace,
                env=_env(self.clio, TRIAGE_TOKEN=self.token),
                stdout=log,
                stderr=log,
                # On Windows a process can be asked to stop only with Ctrl-Break, and only
                # in a process group of its own.
                creationflags=getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0),
            )

        def answers() -> bool:
            assert self.process is not None and self.process.poll() is None, self.said()
            return "serving Triage over A2A" in self.said()[before:]

        wait_for(answers, 90, "the script to serve")

    def stop(self) -> None:
        if self.process is not None:
            # A request to stop, which the program hears: SIGTERM on Windows would end it
            # at once, and the caller that waits would get a broken connection.
            self.process.send_signal(getattr(signal, "CTRL_BREAK_EVENT", signal.SIGTERM))
            code, self.process = self.process.wait(60), None
            if os.name != "nt":
                assert code == 0, self.said()

    def said(self) -> str:
        return self.log.read_text("utf-8", "replace") if self.log.exists() else ""

    async def card(self, token: str = "") -> AgentCard:
        """The card, as a caller with ``token`` finds it."""

        carried = {"Authorization": f"Bearer {token}"} if token else {}
        async with httpx.AsyncClient(headers=carried, timeout=30) as http:
            return await A2ACardResolver(http, self.url).get_agent_card()


class Caller:
    """A program that calls the agent with the protocol's SDK, by its card."""

    def __init__(self, client: Client) -> None:
        self.client = client
        #: Under which the SDK finds the token that the card says a call needs.
        self.context = ClientCallContext(state={"sessionId": "caller"})

    @classmethod
    @asynccontextmanager
    async def of(
        cls, desk: Desk, *, version: str = "1.0", streaming: bool = False
    ) -> AsyncIterator[Caller]:
        card = await desk.card(desk.token)
        spoken = [each for each in card.supported_interfaces if each.protocol_version == version]
        del card.supported_interfaces[:]
        card.supported_interfaces.extend(spoken)
        tokens = InMemoryContextCredentialStore()
        await tokens.set_credentials("caller", "bearer", desk.token)
        async with httpx.AsyncClient(timeout=90) as http:
            factory = ClientFactory(ClientConfig(streaming=streaming, httpx_client=http))
            yield cls(factory.create(card, [AuthInterceptor(tokens)]))

    async def stream(self, text: str, *, at_once: bool = False, **where: str) -> list[Any]:
        """Send a message; what comes back: a task, or its updates when it streams."""

        message = new_text_message(text, role=Role.ROLE_USER, **where)
        request = SendMessageRequest(message=message)
        request.configuration.return_immediately = at_once
        return [_event(e) async for e in self.client.send_message(request, context=self.context)]

    async def send(self, text: str, *, at_once: bool = False, **where: str) -> Task:
        (task,) = await self.stream(text, at_once=at_once, **where)
        assert isinstance(task, Task)
        return task

    async def get(self, task_id: str) -> Task:
        return await self.client.get_task(GetTaskRequest(id=task_id), context=self.context)

    async def cancel(self, task_id: str) -> Task:
        return await self.client.cancel_task(CancelTaskRequest(id=task_id), context=self.context)

    async def watch(self, task_id: str) -> list[Any]:
        request = SubscribeToTaskRequest(id=task_id)
        return [_event(e) async for e in self.client.subscribe(request, context=self.context)]


def _event(response: StreamResponse) -> Any:
    return getattr(response, response.WhichOneof("payload") or "")


def _state(event: Any) -> str:
    return TaskState.Name(event.status.state).removeprefix("TASK_STATE_").lower()


def _answer(task: Task) -> str:
    (artifact,) = task.artifacts
    return get_artifact_text(artifact)


@pytest.fixture
def desk(own_clio: Callable[..., Clio], tmp_path: Path) -> Iterator[Desk]:
    clio = own_clio()
    served = Desk(clio)
    clio.extra_env["CLIO_PEER_TRIAGE"] = served.token
    config = clio.home / "config" / "config.yaml"
    config.parent.mkdir(exist_ok=True)
    config.write_text(
        f"peers:\n  triage:\n    card: {served.url}{CARD}\n"
        "    auth:\n      bearer_env: CLIO_PEER_TRIAGE\n",
        encoding="utf-8",
    )
    clio.start()
    try:
        served.start()
        yield served
    finally:
        served.stop()


def test_a_program_calls_a_served_agent(desk: Desk) -> None:
    desk.clio.model.play(
        [
            {"when": {"user": "ticket is 4711"}, "reply": {"text": "Noted."}},
            {"when": {"user": "which ticket", "history": "4711"}, "reply": {"text": "4711."}},
            {"when": {"user": "which ticket"}, "reply": {"text": "You named none."}},
            {"when": {"system": "staging"}, "reply": {"text": "It fails on staging."}},
            *tool_turn("reproduce", "ask_user", QUESTION, say="First a question.", then="Asked."),
            {"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 60}},
        ],
        default={"text": "It fails on staging."},
    )
    asyncio.run(_the_card_says_how_to_call(desk))
    asyncio.run(_callers_have_conversations_of_their_own(desk))
    for version in ("1.0", "0.3"):
        asyncio.run(_the_caller_answers_and_cancels(desk, version))
    asyncio.run(_stopping_ends_what_a_caller_waits_for(desk))
    assert desk.token not in desk.said() and "Traceback" not in desk.said(), desk.said()


async def _the_card_says_how_to_call(desk: Desk) -> None:
    for token in ("", "no"):
        with pytest.raises(AgentCardResolutionError) as refused:
            await desk.card(token)
        assert refused.value.status_code == 401
    assert httpx.get(desk.url + CARD).headers["WWW-Authenticate"] == "Bearer"
    assert httpx.post(desk.url, json={}, timeout=30).status_code == 401
    card = await desk.card(desk.token)
    assert card.name == "Triage" and card.version and "bug triager" in card.description
    assert card.capabilities.streaming and not card.capabilities.push_notifications
    spoken = [(i.protocol_binding, i.protocol_version) for i in card.supported_interfaces]
    assert spoken == [("JSONRPC", "1.0"), ("JSONRPC", "0.3")]
    assert list(card.default_input_modes) == list(card.default_output_modes) == ["text/plain"]
    ((name, scheme),) = card.security_schemes.items()
    assert scheme.http_auth_security_scheme.scheme == "bearer"
    assert name in card.security_requirements[0].schemes
    (skill,) = card.skills
    assert skill.id == "triage" and "root cause" in skill.description and "bugs" in skill.tags


async def _callers_have_conversations_of_their_own(desk: Desk) -> None:
    """Neither sees what the other said, and a context goes on after a restart."""

    async with Caller.of(desk) as caller:
        first = await caller.send("The ticket is 4711.")
        assert _state(first) == "completed" and _answer(first) == "Noted."
        assert _answer(await caller.send("Which ticket is it?")) == "You named none."
        named = await caller.send("The ticket is 4711.", context_id="desk-1")
        assert named.context_id == "desk-1"
        theirs = ListTasksRequest(context_id="desk-1")
        listed = await caller.client.list_tasks(theirs, context=caller.context)
        assert [task.id for task in listed.tasks] == [named.id]
        with pytest.raises(UnsupportedOperationError, match="contextId"):
            await caller.client.list_tasks(ListTasksRequest(), context=caller.context)
    desk.stop()
    desk.start()
    async with Caller.of(desk) as caller:
        again = await caller.send("Which ticket is it?", context_id="desk-1")
        assert _answer(again) == "4711."


async def _the_caller_answers_and_cancels(desk: Desk, version: str) -> None:
    async with (
        Caller.of(desk, version=version) as caller,
        Caller.of(desk, version=version, streaming=True) as streaming,
    ):
        # The agent asks: the task waits, and the next message that names it is the answer.
        asks = await caller.send("Please reproduce the bug.")
        assert _state(asks) == "input_required", f"{asks}\n{desk.said()}{desk.clio.explain()}"
        question = get_message_text(asks.status.message)
        assert question.startswith("Which database is it?") and "- staging" in question
        with pytest.raises(UnsupportedOperationError, match="asks something"):
            await caller.send("Another thing.", context_id=asks.context_id)
        first, *updates = await streaming.stream("staging", task_id=asks.id)
        assert isinstance(first, Task) and first.id == asks.id and _state(first) == "working"
        assert any(hasattr(update, "artifact") for update in updates), updates
        assert _state(updates[-1]) == "completed", updates
        done = await caller.get(asks.id)
        assert _state(done) == "completed" and _answer(done) == "It fails on staging.", done
        assert "staging" in [get_message_text(said) for said in done.history]
        with pytest.raises(UnsupportedOperationError, match="asks nothing"):
            await caller.send("again", task_id=asks.id)

        # Work that takes long: the caller leaves, comes back for it, and cancels it.
        task = await caller.send(f"This will take long over {version}.", at_once=True)
        assert _state(task) == "working"
        watching = asyncio.create_task(streaming.watch(task.id))
        await asyncio.to_thread(_reaches_its_model, desk, f"take long over {version}")
        stopped = await caller.cancel(task.id)
        assert _state(stopped) == "canceled", stopped
        seen = await asyncio.wait_for(watching, 30)
        assert isinstance(seen[0], Task) and _state(seen[-1]) == "canceled", seen
        with pytest.raises(TaskNotCancelableError):
            await caller.cancel(task.id)


async def _stopping_ends_what_a_caller_waits_for(desk: Desk) -> None:
    async with Caller.of(desk, streaming=True) as caller:
        waiting = asyncio.create_task(caller.stream("This will take long until the end."))
        await asyncio.to_thread(_reaches_its_model, desk, "until the end")
        await asyncio.to_thread(desk.stop)
        *_, last = await asyncio.wait_for(waiting, 30)
        assert _state(last) == "failed" and "cancelled" in get_message_text(last.status.message)


def _reaches_its_model(desk: Desk, words: str) -> None:
    requests = desk.clio.model.requests
    wait_for(lambda: any(words in str(r["messages"]) for r in requests()), 60, words)


def test_an_agent_of_another_clio_calls_a_served_agent(desk: Desk, tmp_path: Path) -> None:
    clio = desk.clio
    clio.model.play(
        [
            {"when": {"user": "parser returns 0"}, "reply": {"text": "It drops the unit."}},
            {"when": {"system": "staging"}, "reply": {"text": "It fails on staging."}},
            *tool_turn("reproduce", "ask_user", QUESTION, say="First a question.", then="Asked."),
        ],
        default={"text": "It fails on staging."},
    )
    peer = (
        "from clio import A2aExternalAgent\n"
        "class Triage(A2aExternalAgent):\n"
        "    id = 'triage'\n"
        "    plugins = ['triage-desk']\n"
        "    subagent = 'triage'\n"
        "    required_skills = ('triage',)\n"
        "    description = 'Reproduces a bug report'\n"
    )
    flow = (
        "from clio import Flow\n"
        "class DeskFlow(Flow):\n"
        "    id = 'desk-flow'\n"
        "    async def forward(self, task, ctx):\n"
        "        result = await ctx.call(Triage, 'The parser returns 0.')\n"
        "        return {'answer': 'Triage says: ' + result.reply}\n"
    )
    files = {"peers/triage.py": peer, "flows/desk.py": peer + flow}
    _plugin(clio, tmp_path / "triage-desk", "triage-desk", files)
    row = next(r for r in clio.get("/v1/external-agents")["agents"] if r["id"] == "triage")
    assert row["available"], f"{row}\n{desk.said()}"

    class Triage(A2aExternalAgent):
        id = "triage"
        plugins = ["triage-desk"]
        subagent = "triage"
        required_skills = ("triage",)

    class Manager(Agent):
        plugins = ["triage-desk"]
        flow = "desk-flow"

    target = Remote(clio.url, token=clio.token)
    here = {"on": target, "workspace": clio.workspace, "banner": False}
    try:
        with Manager(**here, model=LMStudio(MODEL_ID)) as manager:
            result = manager.run("Have the bug triaged.", timeout=90)
        assert result.completed, f"{result.error}\n{desk.said()}{clio.explain()}"
        assert result.text == "Triage says: It drops the unit."
        with Triage(**here).session() as chat:
            question = chat.run("Please reproduce the bug.", timeout=90)
            assert question.status == Status.input_required, f"{question.error}\n{desk.said()}"
            assert "Which database is it?" in question.text
            answer = chat.run("staging", timeout=90)
            assert answer.completed and "It fails on staging." in answer.text, answer.error
    finally:
        shared_client(target).close()


# --------------------------------------------------------------------------- #
# over ACP
# --------------------------------------------------------------------------- #
