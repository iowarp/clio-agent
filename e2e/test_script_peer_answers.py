"""A script runs an external agent: answers what it asks, adds to its work, checks its calls."""

from __future__ import annotations

import json
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from conftest import Clio

from clio import AcpExternalAgent, Attended, Deny, On, hook
from clio.deploy import Remote, shared_client
from clio.hooks import HookEvent
from clio_agent.client.attended import AskedQuestion
from clio_agent.client.errors import NothingRunning

pytestmark = pytest.mark.e2e
PEER = Path(__file__).resolve().parents[1] / "tests" / "fixtures" / "acp_reader.py"


class Reader(AcpExternalAgent):
    id = "reader"
    plugins = ["press"]
    title = "Reader"


checked: list[str] = []


@hook(On.tool_call)
def no_press(call: HookEvent) -> dict[str, Any]:
    checked.append(call.tool)
    return hook.deny("The press is off")


class Checked(Reader):
    hooks = [no_press]


def _install(clio: Clio, root: Path) -> None:
    peers = root / "ai.iowarp.clio" / "peers"
    peers.mkdir(parents=True)
    (peers.parent / "plugin.py").write_text(
        'from clio import Plugin\nplugin = Plugin("press")\n', encoding="utf-8"
    )
    (peers / "reader.py").write_text(
        "from clio import AcpExternalAgent\n"
        "class Reader(AcpExternalAgent):\n"
        "    id = 'reader'\n"
        f"    command = {sys.executable!r}\n"
        f"    args = ('-I', '-B', {str(PEER)!r})\n",
        encoding="utf-8",
    )
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "press",
        "version": "1.0.0",
        "description": "Prints notes",
    }
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    market = clio.post("/v1/plugins/marketplaces", {"source": str(root)})["marketplace"]
    clio.post(f"/v1/plugins/marketplaces/{market}/trust")


# Its own server, and a peer that starts once for each of four conversations.
@pytest.mark.timeout(420)
def test_a_script_works_with_a_peer(own_clio: Callable[..., Clio], tmp_path: Path) -> None:
    clio = own_clio()
    clio.start()
    _install(clio, tmp_path / "press")
    asked: list[AskedQuestion] = []

    def answer(question: AskedQuestion) -> str:
        asked.append(question)
        return question.options[1].value if question.options else "Ada"

    def refuse(request: object) -> Deny:
        return Deny("Nothing here needs it")

    target = Remote(clio.url, token=clio.token)
    kept: dict[str, Any] = {"on": target, "workspace": clio.workspace, "banner": False}
    try:
        # A question for one value reaches the script's question function, with its choices.
        attended = Attended(question=answer, permission=refuse)
        with Reader(**kept, attended=attended, title="Printing").session() as chat:
            result = chat.run("Print notes", timeout=90)
            assert result.text.strip() == 'Printed: {"reader": "Ada", "format": "poster"}', result
            free, choice = asked
            assert free.allow_text and not free.options
            assert "Who reads the notes?" in free.prompt and "A first name." in free.prompt
            assert not choice.allow_text
            assert [option.label for option in choice.options] == ["On A4 paper", "As a poster"]
            assert not result.refused
            assert chat.client.sessions.get(chat.id).title == "Printing"

        with Reader(**kept) as reader:
            # Nobody is there to answer. The conversation is named after the request.
            result = reader.run("Print notes", timeout=90)
            assert result.completed and result.text.strip() == "Not printed", result.error
            with clio.client() as client:
                assert client.sessions.get(result.session_id).title == "Print notes"

            # The text reaches the peer in the turn it works on, not in one after it.
            with reader.session() as chat:
                handle = chat.start("Take dictation", timeout=90)
                chat.steer("Rain at noon")
                result = handle.result(timeout=90)
                assert result.completed, result.error
                assert result.text.split() == "Listening. Noted: Rain at noon".split()
                with pytest.raises(NothingRunning):
                    chat.steer("Too late")

        # A script's hook decides what the peer asks to do.
        with Checked(**kept) as reader:
            result = reader.run("Start the press", timeout=90)
            assert result.completed and result.text.strip() == "Permission: no", result.error
            assert checked == ["external_execute"]
    finally:
        shared_client(target).close()
