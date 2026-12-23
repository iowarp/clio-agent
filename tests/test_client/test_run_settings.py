"""``Triage.run(...)``: what a settings module contributes to a run, and what one gives back.

A later capability adds a setting, or a definition attribute, as one new module. These tests
add one each and follow it to the server's own records.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import clio.definition
import clio.run_settings
import clio.running
from clio import Agent, AgentDefinitionError, Mode, Ollama, Scratch, SettingValue
from clio.running import SessionAttended
from clio.settings import known_settings
from clio_agent.client import ClioClient, ClioOptions, ModelUse, ServerSetupError
from clio_agent.client.attended import Allow, Attended

pytestmark = pytest.mark.usefixtures("host_agent_executor")

SETTING = """
SETTINGS = {"priority": "how soon the run is wanted"}


def check(name, value):
    if value not in ("low", "high"):
        raise ValueError(f"{name} is low or high; got {value!r}")
    return value


def session_fields(given):
    return {"metadata": {"priority": given["priority"]}} if "priority" in given else {}


def message_fields(given):
    return {"metadata": {"asked_as": given["priority"]}} if "priority" in given else {}


def before_session(run, given):
    run.state["steps"] = [("before_session", run.session is None, bool(run.workspace_id))]


def on_session(run, given):
    run.state["steps"].append(("on_session", run.session.id, given))


def after_result(run, result, given):
    result.trusted = run.state["steps"]


def on_close(run):
    run.state["steps"].append(("on_close",))


def server_values(run):
    return {"priority": "normal"}


def show(name, value):
    return value.upper()
"""


@pytest.fixture
def add_module(tmp_path: Path) -> Iterator[Callable[[Any, str, str], None]]:
    """Add a module to a package as a new file would, for one test."""

    with pytest.MonkeyPatch.context() as patch:

        def add(package: Any, name: str, source: str) -> None:
            folder = tmp_path / "more"
            folder.mkdir()
            (folder / f"{name}.py").write_text(source, encoding="utf-8")
            patch.setattr(package, "__path__", [*package.__path__, str(folder)])
            _forget()

        yield add
    _forget()


def _forget() -> None:
    for cached in (clio.run_settings.modules, clio.definition.modules, known_settings):
        cached.cache_clear()


@pytest.fixture
def workspace(tmp_path: Path, client: ClioClient, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The folder of the runs, on the real application in this process."""

    client.options = ClioOptions(url="http://127.0.0.1:9", banner=False)
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: client)
    # The stub agent runs on no model, so there is none to check.
    server = ModelUse("ollama", "qwen3", "server")
    monkeypatch.setattr(
        clio.running,
        "check_model",
        lambda _client, model, **_k: (
            ModelUse(model.id, model.model, "script") if model is not None else server
        ),
    )
    root = tmp_path / "work"
    root.mkdir()
    return root


class Triage(Agent):
    """A bug triager."""

    banner = False
    max_turns = 7


def test_a_new_setting_is_one_new_module(
    client: ClioClient, workspace: Path, add_module: Callable[[Any, str, str], None]
) -> None:
    add_module(clio.run_settings, "priority", SETTING)
    agent = Triage(priority="low", workspace=workspace)
    with pytest.raises(ValueError, match="low or high"):
        agent.run("hello", priority="urgent")

    with agent.session(metadata={"ticket": 42}) as chat:
        result = chat.run("hello", priority="high")
        assert result.status == "completed", result.error
        assert result.settings["priority"] == SettingValue("HIGH", "run")
        assert chat.settings["priority"] == SettingValue("LOW", "instance")
        steps = result.trusted
    assert steps == [
        ("before_session", True, True),
        ("on_session", chat.id, {"priority": "low"}),
        ("on_close",),
    ]
    metadata = client.sessions.get(chat.id).metadata
    assert (metadata["priority"], metadata["ticket"]) == ("low", 42)
    assert metadata["script_settings"]["priority"] == {"value": "LOW", "source": "instance"}
    asked = next(m for m in client.messages.list(chat.id) if m.role == "user")
    assert asked.metadata["asked_as"] == "high"
    unset = Triage.run("hello", workspace=workspace)
    assert unset.settings["priority"] == SettingValue("normal", "server")


def test_a_new_definition_attribute_is_one_new_module(
    add_module: Callable[[Any, str, str], None],
) -> None:
    with pytest.raises(AgentDefinitionError, match="does not support in a script yet"):
        type("Early", (Agent,), {"hooks": ["x"]})
    source = (
        "from clio.definition import declared\n"
        'ATTRIBUTES = {"lore": "knowledge the script brings"}\n'
        "def record(cls):\n"
        '    found = [name for _k, names in declared(cls, "lore") for name in names]\n'
        '    return {"lore": found} if found else {}\n'
    )
    add_module(clio.definition, "lore", source)
    base: Any = type("Base", (Agent,), {"lore": ["a"]})
    child: Any = type("Child", (base,), {"lore": ["b"]})
    assert child.wire()["lore"] == ["a", "b"]
    assert child.wire()["checksum"] != child.spec().checksum
    assert "lore" not in Triage.wire()
    with pytest.raises(TypeError, match="new agent: class Child2"):
        child(lore=[])


def test_a_session_takes_what_belongs_to_a_message_and_keeps_the_rest(
    client: ClioClient, workspace: Path
) -> None:
    agent = Triage(workspace=workspace, mode="plan")
    with agent.session(max_turns=None) as chat:
        assert client.sessions.get(chat.id).mode == "plan"
        assert "run_limits" not in client.sessions.get(chat.id).metadata
        with pytest.raises(TypeError, match=r"Triage\.session\(max_turns="):
            chat.run("hello", max_turns=3)
    with agent.session(id=chat.id, mode=Mode.edit, model=Ollama("qwen3-next")) as again:
        assert again.settings["mode"] == SettingValue("edit", "run")
        assert again.settings["workspace"] == SettingValue(str(workspace), "server")
    assert client.sessions.get(chat.id).model.model_id == "qwen3-next"
    for fixed in ({"max_turns": 3}, {"workspace": workspace}, {"memory": False}):
        with pytest.raises(ValueError, match="can only be set when a session is made"):
            agent.session(id=chat.id, **fixed)


def test_a_conversation_started_in_the_app_is_not_continued(
    client: ClioClient, workspace: Path
) -> None:
    agent = Triage(workspace=workspace)
    with agent.session() as chat:
        chat.run("hello")
        fork = chat.fork()  # a script's own fork has nobody to ask either
    with agent.session(id=fork.id) as again:
        assert again.run("and now?").status == "completed"
    # Nor can a script start answering in one that asks nobody.
    answers = Attended(question=lambda _q: "yes", permission=lambda _p: Allow())
    with pytest.raises(ValueError, match="was made unattended, for good"):
        agent.session(id=fork.id, attended=answers, model=Ollama("other"), title="mine")
    kept = client.sessions.get(fork.id)
    assert (kept.title, kept.model) == (fork.session.title, fork.session.model)

    folder = client.sessions.get(chat.id).workspace_id
    started_in_the_app = client.sessions.create(workspace_id=folder)
    for attended in (started_in_the_app, client.sessions.fork(started_in_the_app.id)):
        with pytest.raises(SessionAttended, match="was started in the app") as refused:
            agent.session(id=attended.id, title="mine")
        assert isinstance(refused.value, ServerSetupError)
        with pytest.raises(SessionAttended, match="was started in the app"):
            client.session(id=attended.id, title="mine")
        after = client.sessions.get(attended.id)
        assert (after.title, after.message_count) == (attended.title, attended.message_count)


@pytest.mark.parametrize(
    ("settings", "error", "says"),
    [
        ({"mode": "read"}, ValueError, "'edit', 'plan'"),
        ({"model": "ollama/qwen3"}, TypeError, "Provider.parse"),
        ({"max_turns": 0}, ValueError, "more than 0"),
        ({"timeout": "5"}, TypeError, "takes a number"),
        ({"on": "http://127.0.0.1:1"}, TypeError, "Remote"),
        ({"context": {"compact_at": 0.5}}, TypeError, "Context"),
        ({"tools": []}, TypeError, "new agent"),
    ],
)
def test_a_wrong_setting_fails_before_anything_is_connected(
    settings: dict[str, Any], error: type[Exception], says: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: pytest.fail("connected"))
    with pytest.raises(error, match=says):
        Triage.run("hello", **settings)


def test_a_scratch_workspace_lasts_as_long_as_its_instance(
    client: ClioClient, workspace: Path
) -> None:
    with Triage(workspace=Scratch()) as agent:
        first, second = agent.run("one"), agent.run("two")
        folder = Path(first.settings["workspace"].value)
        assert folder.is_dir() and second.settings["workspace"].value == str(folder)
    assert not folder.exists()
    assert str(folder) not in {row.root_path for row in client.workspaces.list()}


async def test_async_forms_end_with_the_same_result(client: ClioClient, workspace: Path) -> None:
    agent = Triage(workspace=workspace)
    assert (await agent.arun("one")).text == "stub answer"
    events = [event async for event in agent.astream("two")]
    assert events[-1].status == "completed" and events[-1].settings["max_turns"].value == 7
    async with await agent.asession() as chat:
        assert (await chat.run("three", timeout=60)).settings["timeout"].source == "run"
