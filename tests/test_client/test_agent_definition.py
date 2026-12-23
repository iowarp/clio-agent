"""What a script author relies on when defining an agent: composition, identity, the record
sent to a server, settings, and the importable default marketplace."""

from __future__ import annotations

import hashlib
import json
import subprocess
import sys
from typing import Any

import pytest

from clio import Agent, AgentDefinitionError, Conversation, Requires
from clio.agent import AgentSpec
from clio.marketplace.default import (
    Barebone,
    Science,
    Standard,
    browser,
    hdf5,
    ndp,
    relay,
    shell,
    web,
)
from clio.settings import SettingValue, resolve
from tests._marketplace import REPO_ROOT


class Triage(Agent):
    """A bug triager that reproduces a report. It then fixes it."""

    plugins = [shell, "workspace"]


def _carried(agent: type[Agent]) -> list[tuple[str, str]]:
    return [(str(row.ref), row.layer) for row in agent.spec().plugins]


def test_plugins_add_and_without_drops_along_the_class_chain() -> None:
    class Careful(Triage):
        id = "careful"
        plugins = ["hdf5@^2"]
        without = [shell, "memory"]

    class Again(Careful):
        plugins = Careful.plugins + [shell]  # the older spelling means the same

    base = [(plugin, "agent") for plugin in ("core", "memory", "guide", "builder")]
    assert _carried(Triage) == [*base, ("shell", "Triage"), ("workspace", "Triage")]
    kept = [*base[:1], *base[2:], ("workspace", "Triage"), ("hdf5@^2", "careful")]
    assert _carried(Careful) == kept
    assert _carried(Again) == [*kept, ("shell", "Again")]
    # The server is told what was dropped, so that no other plugin brings it back.
    assert Careful.wire()["dropped"] == ["memory", "shell"]
    assert Again.wire()["dropped"] == ["memory"] and "dropped" not in Triage.wire()


def test_a_class_says_what_it_is_from_its_name_and_docstring() -> None:
    assert (Triage.spec().id, Triage.spec().name) == ("triage", "Triage")
    assert Triage.spec().role == "a bug triager that reproduces a report"
    assert Triage.spec().description == Triage.__doc__

    class HDF5Reader(Triage):
        pass

    class Quiet(Triage):
        """Says nothing about itself."""

        id = "quiet-one"
        name = ""
        role = ""

    assert HDF5Reader.spec().id == "hdf5-reader"
    assert HDF5Reader.spec().role == Triage.spec().role
    assert (Quiet.spec().name, Quiet.spec().role) == ("quiet-one", "")


@pytest.mark.parametrize(
    ("body", "says"),
    [
        ({"without": ["browser"]}, "does not inherit. It inherits: core, memory, guide, builder"),
        ({"plugins": [web], "without": ["web"]}, "in both plugins and without"),
        ({"plugins": [web, "web@^1"]}, "lists 'web' more than once"),
        ({"plugins": ["Not An Id"]}, "invalid plugin id"),
        ({"plugins": "shell"}, "must be a list"),
        ({"bare": True}, "sets bare, which is gone"),
        ({"id": "Bad Id"}, "lowercase"),
    ],
)
def test_a_wrong_class_fails_where_it_is_written(body: dict[str, Any], says: str) -> None:
    with pytest.raises(AgentDefinitionError, match=says) as raised:
        type("Wrong", (Agent,), body)
    assert "Wrong" in str(raised.value)


def _checksum(record: dict[str, Any]) -> str:
    body = {key: value for key, value in record.items() if key != "checksum"}
    blob = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(blob.encode()).hexdigest()


def test_an_agent_of_the_scripts_own_classes_is_sent_whole() -> None:
    assert Triage.wire() == Triage.spec().to_dict()
    assert AgentSpec.from_dict(Triage.wire()) == Triage.spec()


def test_an_agent_below_a_shipped_one_is_sent_as_its_changes() -> None:
    class Base(Science):
        """A bug triager that works from data."""

        plugins = Science.plugins + [relay, shell, hdf5 >= "2.1"]
        without = [browser, web]

    class Final(Base):
        plugins = [ndp, web]
        without = [hdf5]
        requires = Requires(vision=True)

    record = Final.wire()
    assert record == {
        "id": "final",
        "version": "0.0.0",
        "name": "Final",
        "role": "a bug triager that works from data",
        "description": "A bug triager that works from data.",
        "extends": f"clio/science@^{Science.version.split('.')[0]}",
        "add": ["clio-relay", "ndp"],
        "remove": ["browser"],
        "requires": {"vision": True},
        "source": "script",
        "checksum": _checksum(record),
    }
    assert "hdf5@>=2.1" in Base.wire()["add"] and "requires" not in Base.wire()
    with pytest.raises(AgentDefinitionError, match="clio/science"):
        Science.wire()


def test_an_agent_may_leave_core_out() -> None:
    class Alone(Agent):
        """A model on its own."""

        without = ["core", "memory", "guide", "builder"]

    class Raw(Barebone):
        role = ""

    assert Alone.wire()["plugins"] == [] == list(Barebone.spec().plugins)
    record = Raw.wire()
    assert (record["extends"], record["role"]) == ("clio/barebone@^1", "")
    assert record["add"] == record["remove"] == []

    class CorelessScience(Science):
        without = ["core"]

    assert CorelessScience.wire()["remove"] == ["core"]


def test_a_stored_bare_spec_is_read_as_an_agent_with_nothing_added() -> None:
    """An installed marketplace keeps the specs it froze before ``bare`` was removed."""

    stored: dict[str, Any] = {
        **Triage.spec().body(),
        "plugins": [{"ref": "core", "layer": "agent"}],
        "bare": True,
    }
    spec = AgentSpec.from_dict({**stored, "checksum": _checksum(stored)})
    assert (spec.id, spec.plugins, spec.role) == ("triage", (), "")
    assert AgentSpec.from_dict(spec.to_dict()) == spec
    with pytest.raises(AgentDefinitionError, match="checksum"):
        AgentSpec.from_dict({**stored, "checksum": _checksum({**stored, "name": "Other"})})


def test_the_nearest_setting_wins_and_says_where_it_came_from() -> None:
    class Limited(Triage):
        max_turns = 40
        timeout = 600
        conversation = Conversation.coding

    class Tighter(Limited):
        timeout = 60

    agent = Tighter(conversation=Conversation.science, title="nightly")
    assert resolve(agent, {"title": "now", "max_budget_usd": 1.0}) == {
        "conversation": SettingValue("science", "instance"),
        "max_turns": SettingValue(40, "class:Limited"),
        "max_budget_usd": SettingValue(1.0, "run"),
        "timeout": SettingValue(60, "class:Tighter"),
        "title": SettingValue("now", "run"),
    }
    assert "title" not in resolve(Tighter)
    with pytest.raises(TypeError, match=r"class Triage2\(Triage\): plugins = \[\.\.\.\]"):
        Triage(plugins=[web])
    with pytest.raises(TypeError, match="unknown setting 'modle'.*Settings: model, .*effort"):
        Triage(modle="x")


def test_marketplace_names_are_checked_when_a_script_loads() -> None:
    assert shell.tools.shell_bash.name == "shell_bash"
    with pytest.raises(AttributeError, match="shell_bash"):
        _ = shell.tools.shell_bush
    with pytest.raises(ImportError):
        from clio.marketplace.default import shel  # type: ignore[attr-defined]  # noqa: F401
    assert "workspace" in [ref for ref, _ in _carried(Standard)]


@pytest.mark.marketplace
def test_the_importable_marketplace_matches_the_pinned_checkout() -> None:
    script = REPO_ROOT / "scripts" / "generate_marketplace_module.py"
    done = subprocess.run(
        [sys.executable, str(script), "--check"], capture_output=True, text=True, timeout=120
    )
    assert done.returncode == 0, done.stderr
