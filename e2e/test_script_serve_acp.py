"""Journeys: an agent served over ACP, with CLIO and with the protocol's own SDK as its client.

The served agent's own model is the scripted one. Everything the served agent writes to the
SDK is held against the protocol's models (``tests/fixtures/acp_sdk_wire.py``).
"""

from __future__ import annotations

import asyncio
import base64
import sys
import threading
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any

import pytest
from acp import Client, RequestError, schema, spawn_agent_process
from acp.connection import StreamDirection, StreamEvent
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for
from test_script_serve import EXAMPLE, QUESTION, _env, _plugin

from clio import AcpExternalAgent, Allow, AskedPermission, Attended, Deny, Status
from clio.deploy import Remote, shared_client

sys.path.insert(0, str(REPO / "tests" / "fixtures"))

from acp_sdk_wire import problems  # noqa: E402  # pyright: ignore[reportMissingImports]

# Each boots a real server (clio-core daemon included) before the first call.
pytestmark = [pytest.mark.e2e, pytest.mark.timeout(600)]


# Boots two servers: CLIO's fence keeps a program CLIO started from the CLIO that started it.
@pytest.mark.timeout(900)
def test_clio_starts_a_served_agent_over_acp(own_clio: Callable[..., Clio], tmp_path: Path) -> None:
    runs_it, clio = own_clio("runs-it"), own_clio("calls-it")
    endpoint = f"127.0.0.1:{runs_it.port}"
    if sys.platform == "linux":  # the fence gives the program a loopback of its own
        clio.extra_env["CLIO_SANDBOX_FORWARD_TCP"] = endpoint
    runs_it.start()
    clio.start()
    if sys.platform == "linux":
        clio.post("/v1/workspaces/ws_default/grants", {"domain": endpoint})
    # A command's environment is not the server's: what an editor would set is set here.
    keys = ("CLIO_PORT", "CLIO_GACT_BEARER_TOKEN")
    wanted = {name: value for name, value in _env(runs_it).items() if name in keys}
    # The fence's proxy takes public hosts only; the forwarded port is reached directly.
    wanted |= dict.fromkeys(("NO_PROXY", "no_proxy"), "127.0.0.1")
    argv = [str(EXAMPLE), "--acp", "--model", f"lm_studio/{MODEL_ID}"]
    # Given inline: on Windows the fence does not let the program read pytest's temporary folder.
    program = (
        "import os, runpy, sys\n"
        f"os.environ.update({wanted!r})\n"
        f"sys.path.insert(0, {str(REPO / 'src')!r})\n"
        f"sys.argv = {argv!r}\n"
        "runpy.run_path(sys.argv[0], run_name='__main__')\n"
    )
    peer = (
        "from clio import AcpExternalAgent\n"
        "class Triage(AcpExternalAgent):\n"
        "    id = 'triage'\n"
        "    plugins = ['triage-program']\n"
        f"    command = {sys.executable!r}\n"
        f"    args = ('-B', '-c', {program!r})\n"
    )
    _plugin(clio, tmp_path / "triage-program", "triage-program", {"peers/triage.py": peer})
    runs_it.model.play(
        [
            *tool_turn(
                "note the cause",
                "write_file",
                {"path": "cause.txt", "content": "the unit is dropped\n"},
                say="Writing it down.",
                then="Written.",
            ),
            {"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 60}},
        ]
    )

    class Triage(AcpExternalAgent):
        id = "triage"
        plugins = ["triage-program"]

    asked: list[AskedPermission] = []

    def permission(request: AskedPermission) -> Allow | Deny:
        asked.append(request)
        return Allow() if len(asked) > 1 else Deny("Not yet.")

    def question(request: object) -> str:
        pytest.fail(f"nothing should have asked: {request}")

    target = Remote(clio.url, token=clio.token)
    written = clio.workspace / "cause.txt"
    try:
        with Triage(on=target, workspace=clio.workspace, banner=False).session(
            attended=Attended(question=question, permission=permission)
        ) as chat:
            refused = chat.run("Please note the cause.", timeout=120)
            assert refused.completed, f"{refused.error}{runs_it.explain()}"
            assert not written.exists() and len(asked) == 1
            allowed = chat.run("Please note the cause.", timeout=120)
            assert allowed.completed, f"{allowed.error}{runs_it.explain()}"
            assert "Written." in allowed.text and len(asked) == 2
            assert written.read_text(encoding="utf-8") == "the unit is dropped\n"

            events = chat.stream("This will take long.", timeout=120)
            seen = threading.Event()

            def cancel_when_it_works() -> None:
                wait_for(
                    lambda: any(
                        "take long" in str(r["messages"]) for r in runs_it.model.requests()
                    ),
                    90,
                    "the served agent to reach its model",
                )
                seen.set()
                events.cancel()

            threading.Thread(target=cancel_when_it_works, daemon=True).start()
            cancelled = events.finish()
            assert seen.is_set() and cancelled.status == Status.cancelled, cancelled.error

            def stopped() -> bool:
                rows = runs_it.get("/v1/sessions?include_all_workspaces=true")["sessions"]
                states = [row["status"] for row in rows]
                return "cancelled" in states and "running" not in states

            # Well inside the model's 60 s: CLIO gave the program the time to stop its run.
            wait_for(stopped, 20, "the served agent's own run to be cancelled at its server")
    finally:
        shared_client(target).close()


NOTE = {"path": "cause.txt", "content": "the unit is dropped\n"}


class Editor(Client):
    """The person's end of an editor that is written with the protocol's own SDK."""

    def __init__(self) -> None:
        self.received: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.updates: list[Any] = []
        self.allowed: list[str] = []
        self.questions: list[tuple[str, list[str]]] = []

    def observe(self, event: StreamEvent) -> None:
        kept = self.received if event.direction is StreamDirection.INCOMING else self.sent
        kept.append(event.message)

    async def session_update(self, session_id: str, update: Any, **_kwargs: Any) -> None:
        self.updates.append(update)

    async def request_permission(
        self, session_id: str, tool_call: Any, options: list[Any], **_kwargs: Any
    ) -> schema.RequestPermissionResponse:
        self.allowed.append(tool_call.tool_call_id)
        chosen = next(row for row in options if row.kind == "allow_once")
        outcome = schema.AllowedOutcome(outcome="selected", option_id=chosen.option_id)
        return schema.RequestPermissionResponse(outcome=outcome)

    async def create_elicitation(
        self, message: str, mode: Any, **_kwargs: Any
    ) -> schema.AcceptElicitationResponse:
        ((name, field),) = mode.requested_schema.properties.items()
        self.questions.append((message, [option.title for option in field.one_of]))
        content = {name: field.one_of[0].const}
        return schema.AcceptElicitationResponse(action="accept", content=content)

    def said(self, since: int = 0) -> list[tuple[str, str]]:
        """The updates from ``since`` on: the text of each message, and each tool call."""

        out: list[tuple[str, str]] = []
        for update in self.updates[since:]:
            kind = update.session_update
            if kind in ("tool_call", "tool_call_update"):
                out.append((kind, f"{update.tool_call_id} {update.status}"))
            elif out and out[-1][0] == kind:
                out[-1] = (kind, out[-1][1] + update.content.text)
            else:
                out.append((kind, update.content.text))
        return out


@pytest.mark.timeout(600)
def test_an_sdk_client_drives_a_served_agent(own_clio: Callable[..., Clio]) -> None:
    clio = own_clio("runs-it")
    clio.start()
    clio.model.play(
        [
            *tool_turn("note the cause", "write_file", NOTE, say="Noting it.", then="Written."),
            *tool_turn("which one", "ask_user", QUESTION, say="I will ask.", then="Asked."),
            {"when": {"user": "look at this"}, "reply": {"text": "Looked."}},
            {"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 60}},
        ]
    )
    asyncio.run(_edit(clio))


async def _edit(clio: Clio) -> None:
    editor, cwd = Editor(), str(clio.workspace)
    argv = [sys.executable, "-B", str(EXAMPLE), "--acp", "--model", f"lm_studio/{MODEL_ID}"]
    env = _env(clio, PYTHONPATH=str(REPO / "src"))
    async with spawn_agent_process(
        editor,
        *argv,
        env=env,
        transport_kwargs={"shutdown_timeout": 30.0},
        use_unstable_protocol=True,
        observers=[editor.observe],
    ) as (agent, program):

        async def refused(asking: Awaitable[Any]) -> int:
            with pytest.raises(RequestError) as error:
                await asking
            return error.value.code

        def text(words: str) -> schema.TextContentBlock:
            return schema.TextContentBlock(type="text", text=words)

        async def runs(count: int, status: str) -> None:
            """Wait until ``count`` runs of the agent were ``status`` at its server."""

            def reached() -> bool:
                rows = clio.get("/v1/sessions?include_all_workspaces=true")["sessions"]
                return [row["status"] for row in rows].count(status) == count

            # Well inside the model's 60 s: the run was stopped, it did not end.
            await asyncio.to_thread(wait_for, reached, 20, f"{count} {status} at the server")

        async def working(times: int) -> None:
            def reached() -> bool:
                asked = [r for r in clio.model.requests() if "take long" in r["user"].lower()]
                return len(asked) >= times

            await asyncio.to_thread(wait_for, reached, 90, "the agent to reach its model")

        shows = schema.ElicitationCapabilities(form=schema.ElicitationFormCapabilities())
        known = await agent.initialize(1, schema.ClientCapabilities(elicitation=shows))
        assert known.protocol_version == 1 and known.agent_info.name == "triage"
        assert known.agent_capabilities.load_session and not known.auth_methods
        # What it does not do, it refuses with the protocol's error.
        assert await refused(agent.authenticate("any")) == -32602
        assert await refused(agent.list_sessions()) == -32601
        assert await refused(agent.new_session("here")) == -32602
        assert await refused(agent.load_session(cwd, "nothing")) == -32002

        session = (await agent.new_session(cwd)).session_id
        wrote = await agent.prompt(session, [text("Please note the cause.")])
        assert wrote.stop_reason == "end_turn", clio.explain()
        assert (clio.workspace / "cause.txt").read_text("utf-8") == NOTE["content"]
        (allowed,) = editor.allowed
        assert ("tool_call_update", f"{allowed} completed") in editor.said()
        assert editor.said()[-1] == ("agent_message_chunk", "Written.")

        asked = await agent.prompt(session, [text("Ask me which one.")])
        assert asked.stop_reason == "end_turn", clio.explain()
        assert editor.questions == [("Which database is it?", ["Staging", "Live"])]

        blob = schema.BlobResourceContents(
            uri="file:///elsewhere/trace.bin", blob=base64.b64encode(b"\x00\x01").decode()
        )
        attached = schema.EmbeddedResourceContentBlock(type="resource", resource=blob)
        looked = await agent.prompt(session, [text("Look at this."), attached])
        assert looked.stop_reason == "end_turn", clio.explain()
        assert "trace.bin" in str(clio.model.requests()[-1]["messages"])

        before = len(editor.updates)
        live = editor.said()
        assert (await agent.load_session(cwd, session)) is not None
        again = editor.said(before)
        assert ("user_message_chunk", "Please note the cause.") in again
        assert ("tool_call", f"{allowed} completed") in again
        answers = [
            "".join(t for k, t in rows if k == "agent_message_chunk") for rows in (live, again)
        ]
        assert answers[0] == answers[1]

        held = asyncio.create_task(agent.prompt(session, [text("This will take long.")]))
        await working(1)
        await agent.cancel(session)
        assert (await held).stop_reason == "cancelled", clio.explain()
        await runs(1, "cancelled")

        # An editor offers every agent the MCP servers of its person: this one says it uses none.
        server = schema.McpServerStdio(name="mine", command="mine", args=[], env=[])
        other = (await agent.new_session(cwd, mcp_servers=[server])).session_id
        since = len(editor.updates)
        await agent.prompt(other, [text("Please look at this.")])
        ((_kind, answer),) = editor.said(since)
        assert "(mine)" in answer and answer.endswith("Looked."), answer

        # Giving up on the request itself, which the SDK tells the agent.
        held = asyncio.create_task(agent.prompt(other, [text("This will take long too.")]))
        await working(2)
        held.cancel()
        await runs(2, "cancelled")

        # A client that cancels and leaves at once: the run is stopped before the program ends.
        last = (await agent.new_session(cwd)).session_id
        held = asyncio.create_task(agent.prompt(last, [text("This will take long again.")]))
        await working(3)
        await agent.cancel(last)
    with pytest.raises(ConnectionError):
        await held
    # The program ended by itself, and CLIO still knows how the run ended.
    assert program.returncode == 0
    rows = clio.get("/v1/sessions?include_all_workspaces=true")["sessions"]
    assert [row["status"] for row in rows].count("cancelled") == 3
    assert not problems(editor.received, editor.sent)
