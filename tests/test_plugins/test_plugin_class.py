"""What a ``Plugin`` class may list, and what it declares to the server.

The declarations of ``tests/fixtures/plugin_classes`` are what both the live class
(``clio.plugin.declaration``) and the server's class reader, which imports nothing, give.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from collections.abc import Iterator
from enum import StrEnum
from pathlib import Path
from types import ModuleType
from typing import Any

import pytest

from clio import Agent, AgentDefinitionError, Plugin, PluginDefinitionError, Skill, tool
from clio.definition import Owner, modules
from clio.definition.hooks import RELEASED_POWERS
from clio.errors import PluginProblem
from clio.external import PeerProtocol
from clio.hooks import On, Power, Shows
from clio.host import Capability
from clio.plugin import declaration
from clio.role import RoleKind
from clio.runtime import Platform, Runtime
from clio.sign_in import Connection
from clio.tool_schema import input_schema
from clio_agent.hooks._points import point_of, released_powers
from clio_agent.plugins import declaration as server
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.findings import FindingCode
from clio_agent.plugins.manifest import SUPPORTED_PLATFORMS
from clio_agent.plugins.source import PluginSource
from clio_agent.vault.catalog import default_catalog

FIXTURES = Path(__file__).parents[1] / "fixtures"
#: A plugin's file, its class and the golden declaration of both.
PLUGINS = {
    "plan_example": (FIXTURES / "plugin_files" / "plan_example.py", "LabSafety"),
    "every_part": (FIXTURES / "plugin_files" / "every_part.py", "BenchWork"),
    "crystals": (FIXTURES / "plugin_classes" / "crystals" / "plugin.py", "Crystals"),
}


@pytest.fixture()
def load() -> Iterator[Any]:
    """Import a plugin's file as CLIO does: in a private package of its folder."""

    made: list[str] = []

    def importing(file: Path) -> ModuleType:
        package = f"_plugin_under_test_{len(made)}"
        spec = importlib.util.spec_from_loader(package, None, is_package=True)
        assert spec is not None
        sys.modules[package] = importlib.util.module_from_spec(spec)
        sys.modules[package].__path__ = [str(file.parent)]
        made.append(package)
        return importlib.import_module(f"{package}.{file.stem}")

    yield importing
    for name in [name for name in sys.modules if name.split(".")[0] in made]:
        del sys.modules[name]


def _declared(plugin: Any) -> server.PluginDeclaration:
    return server.PluginDeclaration.model_validate(declaration(plugin))


@pytest.mark.parametrize("name", PLUGINS)
def test_a_live_class_declares_what_its_file_says(name: str, load: Any) -> None:
    file, cls = PLUGINS[name]
    golden = json.loads((FIXTURES / "plugin_classes" / f"{name}.json").read_text("utf-8"))
    assert _declared(getattr(load(file), cls)).model_dump(mode="json") == golden


@pytest.mark.parametrize("name", PLUGINS)
def test_the_class_reader_says_the_same_of_the_file(name: str) -> None:
    file, _cls = PLUGINS[name]
    read = PluginClassReader().read(PluginSource.at(file))
    golden = json.loads((FIXTURES / "plugin_classes" / f"{name}.json").read_text("utf-8"))
    assert read.model_dump(mode="json") == golden


@pytest.mark.parametrize(
    ("author", "reader"),
    [
        (On, server.Point),
        (Power, server.Power),
        (Shows, server.Shows),
        (Capability, server.Capability),
        (Runtime, server.RuntimeId),
        (RoleKind, server.RoleKind),
        (Connection, server.Connection),
        (PeerProtocol, server.PeerProtocol),
    ],
)
def test_the_words_an_author_writes_are_the_ones_the_server_reads(
    author: type[StrEnum], reader: type[StrEnum]
) -> None:
    assert {word.name: word.value for word in author} == {word.name: word.value for word in reader}


def test_each_connection_has_a_token_or_a_key_a_request_can_carry() -> None:
    """The names are the vault's, and none is a sign-in to a subscription or a password."""

    kinds = {
        name: {kind.kind for kind in spec.kinds}
        for name in Connection
        if (spec := default_catalog().get(name)) is not None
    }
    assert set(kinds) == set(Connection)
    assert not any(
        found & {"key_pair", "password", "host_cloud", "chatgpt_plan", "setup_token"}
        for found in kinds.values()
    )


def test_the_two_sides_agree_on_the_rest() -> None:
    assert {word.value for word in Platform} == set(SUPPORTED_PLATFORMS)
    assert {word.value for word in PluginProblem} <= {code.value for code in FindingCode}
    for point in On:
        assert set(RELEASED_POWERS.get(point, ())) == released_powers(point_of(point))


def test_every_part_of_a_plugin_is_in_its_declaration(load: Any) -> None:
    """The fixtures use every attribute, so none can be accepted and then left out."""

    used = set()
    for file, cls in PLUGINS.values():
        used |= set(vars(getattr(load(file), cls)))
    parts = {
        name
        for module in modules(Owner.plugin)
        if module.__name__ != "clio.definition.facts"
        for name in module.ATTRIBUTES
    }
    assert parts <= used


WRONG = """
from clio import *
from clio.hooks import On

@tool
def read(path: str) -> str:
    "Reads."

@hook(On.tool_call)
def watch(ev):
    "Watches."

class Wrong(Plugin):
    "A plugin with a mistake."
    {line}
"""


@pytest.mark.parametrize(
    ("line", "problem", "says"),
    [
        ("tolls = [read]", "plugin_attribute_unknown", "Did you mean `tools`"),
        ("description = 'x'", "plugin_attribute_unknown", "docstring"),
        ("def helper(self): ...", "plugin_attribute_unknown", "`_helper`"),
        ("tools = [read, watch]", "plugin_part_wrong_kind", "watch, which belongs in hooks"),
        ("hooks = [read]", "plugin_part_wrong_kind", "read, which belongs in tools"),
        ("tabs = [Role('x')]", "plugin_part_wrong_kind", "belongs in roles"),
        ("tools = read", None, "must be a list"),
        ("tools = [read, read]", None, "two tools named 'read'"),
        ("skills = [Skill.dir('../notes')]", "plugin_path_outside", "leaves the plugin's folder"),
        ("skills = [Skill.dir('/etc')]", "plugin_path_outside", "leaves the plugin's folder"),
        (
            "subagents = [Subagent('a', prompt=PromptFile('../a.md'))]",
            "plugin_path_outside",
            "leaves",
        ),
        ("runtimes = ['tectonic']", None, "write Runtime.tectonic"),
        ("capabilities = [Capability.calls, 'records']", None, "write Capability.records"),
        ("network = ['https://example.org/x']", None, "exact name of a computer"),
        ("sign_ins = [SignIn('a', connection='ndp', hosts=['x.org'])]", None, "Connection.ndp"),
        ("sign_ins = [SignIn('a', hosts=['x.org'])]", None, "what the person is asked for"),
        ("sign_ins = [SignIn('a', title='A', hosts=[])]", None, "needs the hosts it is for"),
        ("requirements = ['x @ https://example.org/x.whl']", None, "not a package"),
        ("members = ['pdf']", None, "only a Pack"),
        ("id = 'Not An Id'", None, "lowercase"),
        ("mcp = [McpServer.stdio('a', 'a'), McpServer.stdio('a', 'b')]", None, "two servers"),
    ],
)
def test_a_mistake_is_an_error_at_the_class_statement(
    line: str, problem: str | None, says: str, tmp_path: Path, load: Any
) -> None:
    file = tmp_path / "wrong.py"
    file.write_text(WRONG.format(line=line), encoding="utf-8")
    with pytest.raises(PluginDefinitionError) as raised:
        load(file)
    assert says in str(raised.value)
    assert raised.value.problem == problem


def test_what_is_wrong_beside_the_class_is_a_finding(tmp_path: Path, load: Any) -> None:
    file = tmp_path / "wrong.py"
    file.write_text(WRONG.format(line="skills = [Skill.dir('skills/gone')]"), encoding="utf-8")
    findings = _declared(load(file).Wrong).findings
    assert [(row.code.value, row.line) for row in findings] == [
        ("plugin_part_missing", 15),
        ("plugin_part_not_listed", 6),
        ("plugin_part_not_listed", 10),
    ]
    assert all(row.file == "wrong.py" and str(tmp_path) not in row.message for row in findings)
    # A link that leaves the folder is refused before anything is read through it.
    (tmp_path / "skills").mkdir()
    (tmp_path / "skills" / "gone").symlink_to(FIXTURES, target_is_directory=True)
    with pytest.raises(PluginDefinitionError, match="leaves the plugin's folder"):
        load(file)


def test_an_agent_refuses_what_neither_it_nor_a_plugin_has() -> None:
    with pytest.raises(AgentDefinitionError, match="Did you mean `tools`"):
        type("Wrong", (Agent,), {"tolls": []})
    with pytest.raises(AgentDefinitionError, match="List it on a Plugin class"):
        type("Wrong", (Agent,), {"commands": []})
    with pytest.raises(AgentDefinitionError, match="Did you mean `max_turns`"):
        type("Wrong", (Agent,), {"max_turn": 4})

    class Fine(Agent):
        """An agent with a setting and helpers of its own."""

        max_turns = 4
        _seen: list[str] = []

        @staticmethod
        def helper() -> int:
            return 1

    assert Fine.helper() == 1


def test_a_skill_of_a_plugin_is_in_the_plugins_folder_wherever_it_is_named(
    tmp_path: Path, load: Any
) -> None:
    (tmp_path / "parts").mkdir()
    (tmp_path / "parts" / "__init__.py").touch()
    (tmp_path / "parts" / "known.py").write_text(
        "from clio import Skill\nreport = Skill.dir('skills/report')\n", encoding="utf-8"
    )
    folder = tmp_path / "skills" / "report"
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text("---\nname: report\ndescription: Reports.\n---\nDo.\n")
    file = tmp_path / "plugin.py"
    file.write_text(
        "from clio import Plugin\nfrom .parts.known import report\n"
        "class Notes(Plugin):\n    skills = [report]\n",
        encoding="utf-8",
    )
    (part,) = _declared(load(file).Notes).parts
    assert (part.name, part.path, part.file, part.line) == (
        "report",
        "skills/report",
        "parts/known.py",
        2,
    )


def test_the_agent_is_not_told_of_the_host(load: Any) -> None:
    weigh = load(PLUGINS["every_part"][0]).weigh
    assert list(input_schema(weigh.function)["properties"]) == ["sample"]

    @tool(replaces="workspace.fs_read_file")
    def read(path: str) -> str:
        """Reads."""

    with pytest.raises(AgentDefinitionError, match="List it on a Plugin class"):
        type("Wrong", (Agent,), {"tools": [weigh]})
    with pytest.raises(AgentDefinitionError, match="List it on a Plugin class"):
        type("Wrong", (Agent,), {"tools": [read]})
    with pytest.raises(PluginDefinitionError, match="lowercase"):
        Skill.text("Bad Name", "x", "y")
    assert type("Fine", (Plugin,), {"tools": [read]}).id == "fine"
