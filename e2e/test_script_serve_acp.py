"""Journeys: an agent served over ACP, with CLIO and with the test as its client.

The served agent's own model is the scripted one.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for
from test_script_serve import EXAMPLE, _env, _plugin

from clio import AcpExternalAgent, Allow, AskedPermission, Attended, Deny, Status
from clio.deploy import Remote, shared_client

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
