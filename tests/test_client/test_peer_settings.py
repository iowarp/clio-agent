"""What a script asks of an external agent and it never gets is refused, not ignored."""

from __future__ import annotations

from typing import Any

import pytest

from clio import CodeTask, Effort, Mode, On, Sandbox, ToolPolicy, hook, tool
from clio.external import A2aExternalAgent
from clio.marketplace.default import ClioCoder
from clio_agent.client import ClioClient


@tool
def add(a: int, b: int) -> int:
    """Add two numbers."""

    return a + b


@hook(On.stop)
def at_the_end(event: object) -> None:
    """Runs in CLIO's own loop, which a peer does not have."""


class Weather(A2aExternalAgent):
    id = "weather"


class Loaded(ClioCoder):
    instructions = "Prefer small changes."
    tools = [add]
    hooks = [at_the_end]
    max_budget_usd = 0.10


@pytest.fixture(autouse=True)
def no_server(monkeypatch: pytest.MonkeyPatch) -> None:
    def connect(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("the run went on to a server")

    monkeypatch.setattr("clio.running.shared_client", connect)


def test_all_a_class_and_a_run_ask_for_in_vain_is_listed_before_a_server_is_used() -> None:
    with pytest.raises(ValueError) as refused:
        Loaded.run(CodeTask(task="Fix it"), effort=Effort.low, max_turns=3)
    for name in ("instructions", "tools", "hooks", "max_budget_usd", "max_turns", "effort"):
        assert f"- {name}" in str(refused.value)


@pytest.mark.parametrize(
    ("agent", "asked", "names"),
    [
        (ClioCoder, {"images": ["plot.png"]}, "images"),
        (ClioCoder, {"files": ["notes.md"]}, "files"),
        (ClioCoder, {"sandbox": Sandbox(env=["HOME"])}, "sandbox"),
        (ClioCoder, {"tool_policy": ToolPolicy(deny=["shell_bash"])}, "tool_policy"),
        (Weather, {"mode": Mode.plan}, "mode"),
    ],
)
def test_a_setting_a_peer_cannot_honour_is_refused(
    agent: Any, asked: dict[str, Any], names: str
) -> None:
    task = CodeTask(task="Fix it") if agent is ClioCoder else "Rain?"
    with pytest.raises(ValueError, match=names):
        agent.run(task, **asked)


def test_what_a_peer_honours_goes_on_to_the_server() -> None:
    lifted = {"max_budget_usd": None, "timeout": 60, "mode": Mode.edit}
    with pytest.raises(AssertionError, match="went on"):
        ClioCoder.run(CodeTask(task="Fix it"), **lifted)


def test_the_client_does_not_run_a_peer_as_an_agent_of_its_own() -> None:
    with pytest.raises(TypeError, match="ClioCoder.run"):
        ClioClient().run("Fix it", agent=ClioCoder)
