"""The shapes other packages and the app decode: declaration, card and manifest keys.

The files of ``tests/fixtures/plugin_card`` are decoded by gact-tui too; those of
``tests/fixtures/plugin_declaration`` are the declarations they are the cards of.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from clio_agent.plugins.card import Card, CardDifference, CardSetting, card, difference
from clio_agent.plugins.declaration import (
    Capability,
    DataPart,
    McpServerPart,
    PluginDeclaration,
    RuntimeId,
    TabPart,
    ViewerPart,
)
from clio_agent.plugins.findings import FindingCode, ManifestError
from clio_agent.plugins.loader import load_plugin
from clio_agent.plugins.manifest import clio_extension, manifest_parts
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.resolve import Resolution, peer_targets
from tests.test_plugins.helpers import plugin

FIXTURES = Path(__file__).parents[1] / "fixtures"
CARDS = ("read_only_tool", "changing_hook", "viewer_and_runtime", "sign_ins", "signs_in_as_you")
#: What the runtimes download on the system the golden cards are of.
SETTING = CardSetting(download_bytes={RuntimeId.tectonic: 40_000_000})
VIEWER = {"id": "crystal", "title": "Crystal", "files": ["*.cif"], "page": "views/crystal.html"}


def _golden(folder: str, name: str) -> Any:
    return json.loads((FIXTURES / folder / f"{name}.json").read_text(encoding="utf-8"))


def _declaration(name: str) -> PluginDeclaration:
    return PluginDeclaration.model_validate(_golden("plugin_declaration", name))


@pytest.mark.parametrize("name", CARDS)
def test_a_declaration_and_its_card_round_trip(name: str) -> None:
    declaration = _declaration(name)
    assert declaration.model_dump(mode="json") == _golden("plugin_declaration", name)
    assert PluginDeclaration.model_validate_json(declaration.model_dump_json()) == declaration

    golden = _golden("plugin_card", name)
    made = card(declaration, SETTING)
    assert made.model_dump(mode="json") == golden
    assert Card.model_validate(golden) == made


def test_the_card_names_what_does_not_run_in_a_container_of_its_own() -> None:
    """Windows without MXC: all in containers, one program beside the agent's commands, none."""
    parts = [
        McpServerPart(
            name="runs",
            entry={"command": "runs.cmd", "env": {"RUNS_KEY": "${RUNS_KEY}"}},
            secrets=("RUNS_KEY",),
        ),
        McpServerPart(name="desk", entry={"command": "python", "args": ["desk.py"]}),
    ]
    declaration = PluginDeclaration(id="bench", title="Bench", parts=tuple(parts))
    some = CardSetting(outside_containers=lambda argv: argv[0] == "runs.cmd")
    made = card(declaration, some)
    golden = _golden("plugin_card", "one_part_outside_its_container")
    assert made.model_dump(mode="json") == golden and Card.model_validate(golden) == made

    assert card(declaration).confined and "shares_sandbox" not in str(card(declaration))
    none = card(declaration, some.model_copy(update={"can_confine": False}))
    assert {line.kind for line in none.lines} == {"starts", "secret", "adds", "own_access"}


def test_the_difference_of_two_versions_is_the_lines_that_changed() -> None:
    old, new = _declaration("changing_hook"), _declaration("changing_hook_next")
    golden = _golden("plugin_card", "changing_hook_difference")
    made = difference(old, new, SETTING)
    assert made.model_dump(mode="json") == golden
    assert CardDifference.model_validate(golden) == made

    # An edit that only moves the parts down the file is no difference.
    moved = old.model_copy(
        update={"parts": tuple(p.model_copy(update={"line": p.line + 9}) for p in old.parts)}
    )
    assert difference(old, moved, SETTING).empty


def test_the_manifest_declares_parts_and_access(tmp_path: Path) -> None:
    ext = {
        "tabs": [{"id": "structures", "title": "Structures", "page": "views/structures.html"}],
        "navigation": {"title": "Library", "page": "views/library.html"},
        "viewers": [{**VIEWER, "companions": ["*.cube"], "edits": True, "default": True}],
        "data": ["structures"],
        "network": ["API.materialsproject.org", "192.168.1.20:8080", "localhost:8888"],
        "capabilities": ["records", "calls"],
        "requirements": ["pymatgen>=2026.1"],
        "runtimes": ["tectonic"],
        "roles": {"summary": {"description": "Writes the summary", "prefers": {"role": "small"}}},
        "settings": [{"name": "limit", "title": "Most rows", "default": 20}],
    }
    names = ("structures", "library", "crystal")
    pages = {f"views/{name}.html": "<!doctype html>" for name in names}
    code = (
        "from clio import PluginHost, view_data\n@view_data('structures')\n"
        "async def structures(request, host: PluginHost): ...\n"
    )
    files = {**pages, "ai.iowarp.clio/data/structures.py": code}
    root = plugin(tmp_path, "crystals", ext=ext, files=files)

    parts = manifest_parts(clio_extension(json.loads((root / "plugin.json").read_text()), ""), "")

    assert parts.tabs == (
        TabPart(
            name="structures",
            title="Structures",
            page="views/structures.html",
            file="plugin.json",
        ),
        TabPart(
            name="page",
            title="Library",
            page="views/library.html",
            navigation=True,
            file="plugin.json",
        ),
    )
    assert parts.viewers == (
        ViewerPart(
            name="crystal",
            title="Crystal",
            files=("*.cif",),
            companions=("*.cube",),
            page="views/crystal.html",
            edits=True,
            default=True,
            file="plugin.json",
        ),
    )
    assert parts.data == (DataPart(name="structures", file="plugin.json"),)
    assert parts.network == (
        "api.materialsproject.org",
        "192.168.1.20:8080",
        "localhost:8888",
    )
    assert parts.capabilities == (Capability.records, Capability.calls)
    assert parts.requirements == ("pymatgen>=2026.1",)
    assert parts.runtimes == (RuntimeId.tectonic,)
    assert [(role.name, role.prefers) for role in parts.roles] == [("summary", {"role": "small"})]
    assert [(row.name, row.default) for row in parts.settings] == [("limit", 20)]
    # The package loads. No MCP server mounts a page, so the record's host rows leave it out.
    record = load_plugin(root, trusted=False)
    assert record.valid and record.host == {}
    assert record.pages == tuple(pages) and record.has_executable_parts


@pytest.mark.parametrize(
    ("ext", "said"),
    [
        ({"tabs": [{"id": "a", "title": "A"}]}, "one of page and resource"),
        ({"tabs": [{"id": "a", "title": "A", "page": "a.html", "resource": "a2ui://x/y"}]}, "one"),
        ({"tabs": [{"id": "a", "title": "A", "page": "a.html", "server": "x"}]}, "server"),
        ({"viewers": [{**VIEWER, "files": []}]}, "files"),
        ({"viewers": [{**VIEWER, "files": ["x" * 101]}]}, "patterns"),
        ({"viewers": [{**VIEWER, "files": ["data/*.cif"]}]}, "patterns"),
        ({"viewers": [VIEWER, VIEWER]}, "unique"),
        ({"viewers": [{**VIEWER, "default": "yes"}]}, "default"),
        ({"data": ["read study"]}, "not a name"),
        ({"network": ["https://api.example.org"]}, "not a host name"),
        ({"network": ["*.example.org"]}, "not a host name"),
        ({"network": ["[::1]:8888"]}, "localhost or 127.0.0.1"),
        ({"network": ["0.0.0.0"]}, "the address of one computer"),
        ({"network": ["localhost:99999"]}, "port"),
        ({"network": ["localhost:80"]}, "leave out :80"),
        ({"network": ["127.1"]}, "not a host name"),
        ({"capabilities": ["vault"]}, "vault"),
        ({"requirements": ["tool @ https://example.org/tool.whl"]}, "an address or a folder"),
        ({"requirements": ["./local"]}, "not a Python package"),
        ({"runtimes": ["inkscape"]}, "inkscape"),
        ({"roles": {"summary": {}}}, "description"),
        ({"roles": {"summary": {"description": "x", "kind": "judge"}}}, "judge"),
        ({"settings": [{"name": "limit", "title": "Most rows"}]}, "default"),
    ],
)
def test_a_manifest_value_that_is_not_valid_is_refused(ext: dict[str, Any], said: str) -> None:
    with pytest.raises(ManifestError) as refused:
        clio_extension({"extensions": {"ai.iowarp.clio": ext}}, "crystals")
    finding = refused.value.finding
    assert (finding.code, finding.file) == (FindingCode.manifest_invalid, "plugin.json")
    assert said in finding.message


@pytest.mark.parametrize("page", ["../views/a.html", "/views/a.html", "C:/views/a.html"])
def test_a_page_outside_the_plugin_is_refused(page: str) -> None:
    ext = {"viewers": [{**VIEWER, "page": page}]}
    with pytest.raises(ManifestError) as refused:
        clio_extension({"extensions": {"ai.iowarp.clio": ext}}, "crystals")
    assert refused.value.finding.code == FindingCode.plugin_path_outside


def test_a_key_this_clio_does_not_know_refuses_the_plugin_and_says_the_way_out() -> None:
    with pytest.raises(ManifestError) as refused:
        clio_extension({"extensions": {"ai.iowarp.clio": {"viewer": []}}}, "crystals")
    finding = refused.value.finding
    assert finding.code == FindingCode.manifest_key_unknown
    assert "'viewers'" in finding.fix and "min_clio_version" in finding.fix

    ext = {"viewers": [{**VIEWER, "thumbnail": "views/crystal.png"}]}
    with pytest.raises(ManifestError) as refused:
        clio_extension({"extensions": {"ai.iowarp.clio": ext}}, "crystals")
    assert refused.value.finding.code == FindingCode.manifest_key_unknown
    assert "min_clio_version" in refused.value.finding.fix


def test_a_diagnostic_stored_before_findings_still_loads() -> None:
    old = {"severity": "error", "code": "tool_invalid", "message": "No.", "plugin": "crystals"}
    row = {"id": "crystals", "diagnostics": [old]}
    record = PluginRecord.from_dict(row)
    assert PluginRecord.from_dict(record.to_dict()).diagnostics == record.diagnostics
    assert (record.diagnostics[0].file, record.diagnostics[0].line) == ("", 0)


def test_what_was_stored_while_a_plugin_brought_one_peer_still_has_it() -> None:
    peer = {"id": "weather", "protocol": "a2a", "subagent": {"id": "sky", "description": "Rain"}}
    record = PluginRecord.from_dict({"id": "station", "external_agent": peer, "peers": []})
    assert record.peers == (peer,)
    assert PluginRecord.from_dict(record.to_dict()) == record

    empty = {name: [] for name in Resolution.__dataclass_fields__}
    core = {"id": "core", "marketplace": "clio-builtin"}
    station = {"id": "station", "marketplace": "lab", "peer": peer}
    pinned = {**empty, "agent": {"id": "desk"}, "plugins": [core, station], "digest": "as-pinned"}
    resolution = Resolution.from_dict(pinned)
    assert peer_targets(resolution) == [
        {"id": "sky", "description": "Rain", "plugin": "station", "peer_id": "weather"}
    ]
    assert resolution.plugins[0] == core and resolution.digest == "as-pinned"
