"""Journeys: a script serves its agent, and CLIO's own clients are the ones that call it.

``examples/sdk/serve_agent.py`` runs as a person runs it. Over A2A a plain HTTP client
calls it, and an agent of a CLIO server does, as its peer. Over ACP that server starts it as
a program. The served agent's own model is the scripted one.
"""

from __future__ import annotations

import json
import os
import signal
import socket
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for

from clio import (
    A2aExternalAgent,
    AcpExternalAgent,
    Agent,
    Allow,
    AskedPermission,
    Attended,
    Deny,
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
            )

        def answers() -> bool:
            assert self.process is not None and self.process.poll() is None, self.said()
            return "serving Triage over A2A" in self.said()[before:]

        wait_for(answers, 90, "the script to serve")

    def stop(self) -> None:
        if self.process is not None:
            self.process.send_signal(signal.SIGTERM)
            code, self.process = self.process.wait(60), None
            if os.name != "nt":
                assert code == 0, self.said()

    def said(self) -> str:
        return self.log.read_text("utf-8", "replace") if self.log.exists() else ""

    def post(self, method: str, params: dict[str, Any], **headers: str) -> httpx.Response:
        body = {"jsonrpc": "2.0", "id": "7", "method": method, "params": params}
        given = {"Authorization": f"Bearer {self.token}", **headers}
        return httpx.post(self.url, json=body, headers=given, timeout=90)

    def call(self, method: str, params: dict[str, Any]) -> Any:
        body = self.post(method, params).json()
        assert "result" in body, f"{body}\n{self.said()}{self.clio.explain()}"
        return body["result"]

    def send(self, text: str, **where: str) -> Any:
        return self.call("message/send", _message(text, **where))


def _message(text: str, **where: str) -> dict[str, Any]:
    parts = [{"kind": "text", "text": text}]
    message = {"kind": "message", "role": "user", "messageId": uuid4().hex, "parts": parts}
    return {"message": {**message, **where}}


def _answer(task: dict[str, Any]) -> str:
    (artifact,) = task["artifacts"]
    return str(artifact["parts"][0]["text"])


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
            *tool_turn("reproduce", "ask_user", QUESTION, say="First a question.", then="Asked."),
            {"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 60}},
            {"when": {"system": "staging"}, "reply": {"text": "It fails on staging."}},
        ],
        default={"text": "It fails on staging."},
    )
    refused = httpx.get(desk.url + CARD, timeout=30)
    assert refused.status_code == 401 and refused.headers["WWW-Authenticate"] == "Bearer"
    assert desk.post("message/send", _message("hi"), Authorization="Bearer no").status_code == 401
    card = httpx.get(desk.url + CARD, headers={"Authorization": f"Bearer {desk.token}"}).json()
    assert card["name"] == "Triage" and card["capabilities"]["streaming"]
    assert card["securitySchemes"]["bearer"]["scheme"] == "bearer"
    assert [skill["id"] for skill in card["skills"]] == ["triage"]

    # Two callers: neither sees what the other said, and a context goes on after a restart.
    first = desk.send("The ticket is 4711.")
    assert first["status"]["state"] == "completed" and _answer(first) == "Noted."
    assert _answer(desk.send("Which ticket is it?")) == "You named none."
    named = desk.send("The ticket is 4711.", contextId="desk-1")
    assert named["contextId"] == "desk-1"
    desk.stop()
    desk.start()
    assert _answer(desk.send("Which ticket is it?", contextId="desk-1")) == "4711."

    # The agent asks: the task waits, and the next message that names it is the answer.
    asks = desk.send("Please reproduce the bug.")
    assert asks["status"]["state"] == "input-required"
    question = asks["status"]["message"]["parts"][0]["text"]
    assert question.startswith("Which database is it?") and "- staging" in question
    where = {"taskId": asks["id"], "contextId": asks["contextId"]}
    frames: list[dict[str, Any]] = []
    body = {"jsonrpc": "2.0", "id": "8", "method": "message/stream"}
    with httpx.stream(
        "POST",
        desk.url,
        json={**body, "params": _message("staging", **where)},
        headers={"Authorization": f"Bearer {desk.token}"},
        timeout=90,
    ) as stream:
        for line in stream.iter_lines():
            if line.startswith("data: "):
                frames.append(json.loads(line[6:])["result"])
    assert frames[0]["kind"] == "task" and frames[0]["status"]["state"] == "working"
    assert any(frame["kind"] == "artifact-update" for frame in frames), frames
    assert frames[-1]["final"] and frames[-1]["status"]["state"] == "completed", frames
    done = desk.call("tasks/get", {"id": asks["id"]})
    assert _answer(done) == "It fails on staging.", f"{done}{desk.clio.explain()}"
    late = desk.post("message/send", _message("again", **where)).json()["error"]
    assert "asks nothing" in late["message"]

    # In the spelling of protocol 1.0, and cancelled while it works.
    slow = _message("This will take long.") | {"configuration": {"returnImmediately": True}}
    task = desk.call("SendMessage", slow)["task"]
    assert task["status"]["state"] == "TASK_STATE_WORKING"
    wait_for(
        lambda: any("take long" in str(r["messages"]) for r in desk.clio.model.requests()),
        60,
        "the slow task to reach its model",
    )
    stopped = desk.call("tasks/cancel", {"id": task["id"]})
    assert stopped["status"]["state"] == "canceled", stopped
    assert desk.post("tasks/cancel", {"id": task["id"]}).json()["error"]["code"] == -32002
    assert desk.token not in desk.said() and "Traceback" not in desk.said()


def test_an_agent_of_another_clio_calls_a_served_agent(desk: Desk, tmp_path: Path) -> None:
    clio = desk.clio
    clio.model.play(
        [
            {"when": {"user": "parser returns 0"}, "reply": {"text": "It drops the unit."}},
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

            # CLIO stops a peer's program when it cancels a turn, so the program is gone
            # before it can stop its own run: the next journey has a client that stays.
    finally:
        shared_client(target).close()


def _acp(program: subprocess.Popen[bytes]) -> tuple[Callable[..., None], Callable[[Any], Any]]:
    """Speak ACP to ``program`` as an editor does: ``send(method, params, id=)`` and
    ``answer(id)``, which waits for the response to that request."""

    assert program.stdin is not None and program.stdout is not None
    answers: dict[Any, Any] = {}
    arrived = threading.Condition()

    def read() -> None:
        assert program.stdout is not None
        for line in program.stdout:
            message = json.loads(line)
            if "method" not in message and "id" in message:
                with arrived:
                    answers[message["id"]] = message
                    arrived.notify_all()

    threading.Thread(target=read, daemon=True).start()

    def send(method: str, params: dict[str, Any], id: int | None = None) -> None:  # noqa: A002
        assert program.stdin is not None
        message = {"jsonrpc": "2.0", "method": method, "params": params}
        program.stdin.write(json.dumps(message | ({} if id is None else {"id": id})).encode())
        program.stdin.write(b"\n")
        program.stdin.flush()

    def answer(id: Any) -> Any:  # noqa: A002
        with arrived:
            assert arrived.wait_for(lambda: id in answers, 120), f"no answer to request {id}"
            return answers[id].get("result", answers[id])

    return send, answer


@pytest.mark.timeout(600)
def test_a_client_that_cancels_stops_the_served_agents_run(
    own_clio: Callable[..., Clio], tmp_path: Path
) -> None:
    clio = own_clio("runs-it")
    clio.start()
    clio.model.play([{"when": {"user": "take long"}, "reply": {"text": "Done.", "delay_s": 60}}])
    program = subprocess.Popen(
        [sys.executable, "-B", str(EXAMPLE), "--acp", "--model", f"lm_studio/{MODEL_ID}"],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        env=_env(clio, PYTHONPATH=str(REPO / "src")),
    )
    try:
        send, answer = _acp(program)
        send("initialize", {"protocolVersion": 1, "clientCapabilities": {}}, id=1)
        assert answer(1)["protocolVersion"] == 1
        send("session/new", {"cwd": str(clio.workspace), "mcpServers": []}, id=2)
        session = answer(2)["sessionId"]
        prompt = [{"type": "text", "text": "This will take long."}]
        send("session/prompt", {"sessionId": session, "prompt": prompt}, id=3)
        wait_for(
            lambda: any("take long" in str(r["messages"]) for r in clio.model.requests()),
            90,
            "the served agent to reach its model",
        )
        send("session/cancel", {"sessionId": session})
        assert answer(3)["stopReason"] == "cancelled", clio.explain()

        def stopped() -> bool:
            rows = clio.get("/v1/sessions?include_all_workspaces=true")["sessions"]
            states = [row["status"] for row in rows]
            return "cancelled" in states and "running" not in states

        # Well inside the model's 60 s: the run was stopped at its server, it did not end.
        wait_for(stopped, 20, "the served agent's own run to be cancelled at its server")
    finally:
        assert program.stdin is not None
        program.stdin.close()  # the client leaves, and the program ends
        try:
            program.wait(30)
        except subprocess.TimeoutExpired:
            program.kill()
            pytest.fail("the served program did not end when its client left")
