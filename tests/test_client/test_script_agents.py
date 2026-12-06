"""An ``Agent`` class defined in the script: sent once as its spec, run as ``script/<id>``."""

from __future__ import annotations

from typing import Any

import httpx
import pytest

from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client.errors import error_from_response
from clio_agent.client.run_api import AgentNotAvailable
from clio_agent.sdk import Agent


class Triage(Agent):
    id = "triage"
    role = "reproduce a reported bug, find the root cause, and fix it"
    plugins = Agent.plugins + ["workspace", "shell"]


def _client(handler: Any) -> tuple[ClioClient, list[dict[str, Any]]]:
    sent: list[dict[str, Any]] = []
    client = ClioClient(options=ClioOptions(url="http://127.0.0.1:9", banner=False))

    def request(method: str, path: str, *, json: Any = None, **_kw: Any) -> httpx.Response:
        sent.append({"method": method, "path": path, "json": json})
        return handler(method, path, json)

    client._request = request  # type: ignore[method-assign]
    return client, sent


def test_an_agent_class_is_sent_once_as_its_spec() -> None:
    def ok(_method: str, _path: str, body: Any) -> httpx.Response:
        return httpx.Response(200, json={"ref": f"script/{body['id']}"})

    client, sent = _client(ok)
    assert client._agent_ref(Triage) == "script/triage"
    assert client._agent_ref(Triage) == "script/triage"
    assert [(row["method"], row["path"]) for row in sent] == [("PUT", "/v1/agents/script")]
    body = sent[0]["json"]
    assert body == Triage.spec().to_dict()
    assert body["role"] == Triage.role and {"ref": "shell", "layer": "triage"} in body["plugins"]
    # An agent named by id is passed through untouched.
    assert client._agent_ref("deep-researcher") == "deep-researcher"
    assert client._agent_ref(None) is None


def test_an_agent_the_server_cannot_resolve_names_the_problem() -> None:
    def refuse(_method: str, path: str, _body: Any) -> httpx.Response:
        envelope = {
            "error": {
                "error": "agent_resolution_failed",
                "message": "agent 'triage' does not resolve",
                "details": {"errors": [{"message": "plugin 'github' is not installed"}]},
            }
        }
        raise error_from_response(
            httpx.Response(422, json=envelope, request=httpx.Request("PUT", path))
        )

    client, _sent = _client(refuse)
    with pytest.raises(AgentNotAvailable) as raised:
        client._agent_ref(Triage)
    message = str(raised.value)
    assert "Triage" in message and "plugin 'github' is not installed" in message


def test_anything_else_as_an_agent_is_a_type_error() -> None:
    client, _sent = _client(lambda *_a: httpx.Response(200))
    with pytest.raises(TypeError, match="agent id or an Agent class"):
        client._agent_ref(object)  # type: ignore[arg-type]
