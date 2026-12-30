"""What an unattended run trusts: the plugins its agent and flow need, until it ends."""

from __future__ import annotations

import time
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client import ClioClient
from clio_agent.client.api.tasks import Tasks
from clio_agent.client.errors import ServiceUnavailableError
from clio_agent.gact.app import build_app
from clio_agent.plugins import run_holds
from clio_agent.plugins.store import AGENTS_DIGEST, PluginStore
from tests._plugin_fixtures import custom_marketplace
from tests.test_client.conftest import StubAgent, _fresh_arc
from tests.test_plugins.helpers import plugin, write

TOOL = """
from clio import tool


@tool
def fit(x: int) -> int:
    '''Fit.'''
    return x
"""
FLOW = """
from clio import Flow


class Echo(Flow):
    id = "echo"
    description = "Say it again."

    async def aforward(self, ctx, input):
        return input
"""
BINDING = {"probe": {"source": "ai.iowarp.clio/kernel/probe.py", "requires": []}}


@pytest.fixture()
def app(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    custom_marketplace(tmp_path, monkeypatch)
    lab = tmp_path / "lab"
    plugin(lab / "plugins", "fitting", files={"ai.iowarp.clio/tools/fit.py": TOOL})
    plugin(lab / "plugins", "looping", files={"ai.iowarp.clio/flows/echo.py": FLOW})
    plugin(lab / "plugins", "other", files={"ai.iowarp.clio/flows/other.py": FLOW})
    plugin(
        lab / "plugins",
        "bound",
        ext={"kernel_bindings": BINDING},
        files={"ai.iowarp.clio/kernel/probe.py": "export = 1\n"},
    )
    return build_app(
        sessions_path=tmp_path / "sessions.json", agent=StubAgent(), arc=_fresh_arc(tmp_path)
    )


@pytest.fixture()
def client(client: ClioClient, tmp_path: Path) -> ClioClient:
    source = {"source": str(tmp_path / "lab"), "name": "lab"}
    client._request("POST", "/v1/plugins/marketplaces", json=source)
    return client


def start(client: ClioClient, *add: str, unattended: bool = True, **fields: Any) -> str:
    delta = {"agent_delta": {"add": [f"lab/{name}" for name in add], "remove": []}}
    return client.sessions.create(unattended=unattended, metadata=delta, **fields).id


def trusted(client: ClioClient) -> set[str]:
    rows = client._request("GET", "/v1/plugins").json()["plugins"]
    return {row["id"] for row in rows if row["marketplace"] == "lab" and row["trusted"]}


def recorded(client: ClioClient, session_id: str) -> list[tuple[str, str]]:
    rows = client.sessions.get(session_id).metadata["unattended_trusted"]
    return [(row["plugin"], row["marketplace"]) for row in rows]


def run(client: ClioClient, session_id: str) -> None:
    before = len(Tasks(client).query(session_id))
    client.messages.post(session_id, "hello")
    eventually(lambda: len(Tasks(client).query(session_id)) > before)
    for row in Tasks(client).query(session_id):
        Tasks(client).wait(session_id, row.handle, timeout=30)


def eventually(check: Any) -> None:
    deadline = time.monotonic() + 30
    while not check():
        assert time.monotonic() < deadline, "it did not happen"
        time.sleep(0.05)


def test_a_run_trusts_what_it_needs_until_it_ends(client: ClioClient) -> None:
    first, second = start(client, "fitting"), start(client, "fitting")
    assert trusted(client) == {"fitting"}
    assert recorded(client, first) == recorded(client, second) == [("fitting", "lab")]

    run(client, first)
    time.sleep(0.5)
    assert trusted(client) == {"fitting"}, "the second run still needs it"
    run(client, second)
    eventually(lambda: not trusted(client))

    # The conversation goes on: its next run has the plugin again, and gives it back.
    # (e2e/test_script_own_content.py uses it in one.)
    run(client, first)
    eventually(lambda: not trusted(client))

    # What a person trusts while a run uses it is theirs.
    third = start(client, "fitting")
    client._request("POST", "/v1/plugins/marketplaces/lab/trust")
    run(client, third)
    time.sleep(0.5)
    assert "fitting" in trusted(client)


def test_a_flow_of_an_untrusted_plugin_brings_its_plugin_and_no_other(client: ClioClient) -> None:
    session_id = start(client, flow={"id": "echo", "options": {}})
    assert recorded(client, session_id) == [("looping", "lab")]
    assert trusted(client) == {"looping"}


def test_a_plugin_of_kernel_code_alone_needs_the_trust_step(client: ClioClient) -> None:
    with pytest.raises(ServiceUnavailableError, match="trust step"):
        start(client, "bound", unattended=False)
    # A run that does not accept with nobody there is told the same, before it starts.
    for setting in ("refuse", "ask"):
        with pytest.raises(ServiceUnavailableError, match="trust step"):
            start(client, "bound", fields={"settings": {"trust.unattended": setting}})
        assert not trusted(client)
    assert recorded(client, start(client, "bound")) == [("bound", "lab")]


AGENT = """
from clio import Agent


class Chemist(Agent):
    id = "chemist"
    version = "1.0.0"
    role = "{role}"
"""


def installed(store: PluginStore) -> dict[str, Any]:
    """What the store holds of ``lab`` that a run's trust can change."""

    state = store.read_state()
    entry = state["marketplaces"]["lab"]
    return {
        "tools": {k: [t["name"] for t in v["tools"]] for k, v in state["plugins"].items()},
        "roots": {k: v["root"] for k, v in state["plugins"].items()},
        "pending": sorted(state["pending"]),
        "roles": {k: v["role"] for k, v in state["agents"].items()},
        "trust": (entry["trusted"], entry["trust_reason"], entry["trusted_digests"]),
    }


def test_the_store_is_as_it_was_once_the_last_run_ends(tmp_path: Path) -> None:
    lab, store = tmp_path / "lab", PluginStore(tmp_path / "store")

    def install(tool: str, role: str) -> dict[str, Any]:
        files = {"ai.iowarp.clio/tools/fit.py": TOOL.replace("def fit", f"def {tool}")}
        plugin(lab / "plugins", "fitting", files=files)
        write(lab / "agents" / "chemist.py", AGENT.format(role=role))
        store.install(str(lab), name="lab")
        return installed(store)

    # Never trusted, and the server that ran it was killed.
    untrusted = install("fit", "a chemist")
    store.trust("lab", reason="unattended_run", run="killed")
    assert installed(store)["roles"] == {"lab/chemist": "a chemist"}
    state = store.read_state()
    state["run_trust"]["lab"]["runs"]["killed"]["pid_created"] = 1.0
    store._write_state(state)
    assert run_holds.release_dead(store)
    assert installed(store) == untrusted and not store.holds_run_trust()

    # Trusted by a person, with an update nobody reviewed that two runs use.
    store.trust("lab")
    waiting = install("refit", "a new chemist")
    assert (waiting["tools"], waiting["pending"]) == ({"lab/fitting": ["fit"]}, ["lab/fitting"])
    store.trust("lab", reason="unattended_run", plugins=frozenset({"fitting"}), run="one")
    used = installed(store)
    assert used["tools"] == {"lab/fitting": ["refit"]} and used["roles"] == waiting["roles"]
    store.trust("lab", reason="unattended_run", plugins=frozenset({AGENTS_DIGEST}), run="one")
    assert installed(store)["roles"] == {"lab/chemist": "a new chemist"}
    assert run_holds.join(store, "two", [("lab", "fitting")]) == [("lab", "fitting")]
    assert run_holds.release(store, "one") == [f"lab/{AGENTS_DIGEST}"]
    assert installed(store) == used
    assert run_holds.release(store, "two") == ["lab/fitting"]
    assert installed(store) == waiting
