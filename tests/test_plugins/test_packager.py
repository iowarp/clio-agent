"""A plugin file becomes the standard package other hosts read, and says the same after.

``tests/fixtures/plugin_package/`` holds what CLIO writes beside the author's own files.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import pytest

from clio._rules import MCP_SCHEMA, NAMESPACE
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import CommandPart, HookPart, PluginDeclaration
from clio_agent.plugins.export import (
    ExportError,
    ExportRefusal,
    ExportReport,
    RunsOn,
    ShareFact,
    Sharing,
    export,
)
from clio_agent.plugins.findings import FindingCode
from clio_agent.plugins.local import PRIVATE_MARKETPLACE
from clio_agent.plugins.local_export import local_marketplace_files
from clio_agent.plugins.package_check import manifest_out_of_date, standard_findings
from clio_agent.plugins.packager import PackageFile, PackageFiles, package, write_file
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import SOURCE_FOLDER, PluginSource, SourceForm, SourceProblem
from clio_agent.plugins.store import PluginStore
from tests.test_plugins.helpers import write

FIXTURES = Path(__file__).parents[1] / "fixtures"
PLUGINS = {
    "plan": FIXTURES / "plugin_files" / "plan_example.py",
    "every_part": FIXTURES / "plugin_files" / "every_part.py",
    "crystals": FIXTURES / "plugin_files" / "crystals",
    "crystals_with_a_title": FIXTURES / "plugin_classes" / "crystals",
}
SHARING = Sharing(version="1.0.0", author="A. Person", license="MIT")
SKILL = "---\nname: report\ndescription: Writes the report.\n---\nText.\n"
STDIO = {"type": "stdio", "command": "./bin/start", "args": ["${PLUGIN_ROOT}/data"], "cwd": "./bin"}


def _read(path: Path) -> PluginDeclaration:
    return PluginClassReader().read(PluginSource.at(path))


def _package(path: Path) -> PackageFiles:
    return package(_read(path), PluginSource.at(path))


def _written(files: PackageFiles, root: Path) -> Path:
    for name, file in files.items():
        write_file(root / name, file)
    return root


def _json(files: PackageFiles, name: str) -> Any:
    return json.loads(files[name].data)


def _export(tmp_path: Path, path: Path, out: Path, sharing: Sharing | None = None) -> ExportReport:
    return export(
        PluginSource.at(path), out, sharing=sharing, store=PluginStore(tmp_path / "store")
    )


@pytest.mark.parametrize(("name", "plugin"), [("plan", "lab-safety"), ("crystals", "crystals")])
def test_a_plugin_file_makes_the_package_the_standard_describes(name: str, plugin: str) -> None:
    files = _package(PLUGINS[name])
    golden = FIXTURES / "plugin_package" / plugin
    wanted = {
        path.relative_to(golden).as_posix(): path.read_text("utf-8")
        for path in golden.rglob("*")
        if path.is_file()
    }
    made = {path: file for path, file in files.items() if not path.startswith(SOURCE_FOLDER)}
    assert {path: file.data.decode("utf-8") for path, file in made.items()} == wanted
    # The author's own files are all there, as they are.
    source = PluginSource.at(PLUGINS[name])
    own = {
        "plugin.py" if source.form is SourceForm.file else row.path: source.root / row.path
        for row in source.files()
    }
    assert {path.removeprefix(f"{SOURCE_FOLDER}/") for path in files.keys() - made.keys()} == set(
        own
    )
    for path, original in own.items():
        assert files[f"{SOURCE_FOLDER}/{path}"].data == original.read_bytes()


@pytest.mark.parametrize("name", PLUGINS)
def test_a_package_declares_what_its_plugin_file_does(name: str, tmp_path: Path) -> None:
    files = _package(PLUGINS[name])
    assert standard_findings(files) == ()
    root = _written(files, tmp_path / "package")
    before, after = _read(PLUGINS[name]), _read(root)
    if PLUGINS[name].is_file():
        # The one difference: a single file is called plugin.py in its package.
        renamed = (part.model_copy(update={"file": "plugin.py"}) for part in before.parts)
        before = before.model_copy(update={"parts": tuple(renamed)})
    assert after == before
    # Making it again changes nothing.
    assert package(after, PluginSource.at(root)) == files
    assert manifest_out_of_date(PluginSource.at(root)) == ()


@pytest.fixture()
def by_hand(tmp_path: Path) -> Path:
    """A folder with a class, and beside it what no attribute of a class can say."""

    root = tmp_path / "work" / "lab"
    manifest = {
        "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
        "name": "lab",
        "repository": "https://example.org/lab",
        "author": {"name": "A. Person", "email": "a@example.org"},
        "category": "science",
        "extensions": {
            "org.other.host": {"color": "red"},
            NAMESPACE: {
                "connections": {"mail": "mail"},
                "kernel_bindings": {"lab": {"source": f"{NAMESPACE}/kernel/lab.py"}},
                "servers": {"bench": {"defer": True}},
            },
        },
    }
    start = "${CLAUDE_PLUGIN_ROOT}/bin/log --quiet"
    hooks = {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": start}]}]}}
    for name, text in {
        "plugin.py": """
            from clio import Plugin, Skill

            class Lab(Plugin):
                "Does lab work."
                version = "1.0.0"
                license = "MIT"
                skills = [Skill.dir("skills/report")]
        """,
        "plugin.json": json.dumps(manifest),
        "mcp.json": json.dumps({"$schema": MCP_SCHEMA, "mcpServers": {"bench": STDIO}}),
        "hooks/hooks.json": json.dumps(hooks),
        "skills/report/SKILL.md": SKILL,
        "LICENSE": "MIT",
        "bin/start": "#!/bin/sh\n",
        f"{NAMESPACE}/commands/weigh.md": "---\ndescription: Weighs.\n---\nWeigh $ARGUMENTS.\n",
        f"{NAMESPACE}/kernel/lab.py": "export = object()\n",
    }.items():
        write(root / name, text)
    (root / "bin" / "start").chmod(0o755)
    return root


def test_what_only_the_files_say_is_in_the_package(by_hand: Path, tmp_path: Path) -> None:
    files = _package(by_hand)
    assert standard_findings(files) == ()
    manifest = _json(files, "plugin.json")
    ext = manifest["extensions"][NAMESPACE]
    assert manifest["extensions"]["org.other.host"] == {"color": "red"}
    assert manifest["author"] == {"name": "A. Person", "email": "a@example.org"}
    assert manifest["repository"] == "https://example.org/lab"
    # The standard has no category, so it is CLIO's.
    assert ("category" in manifest, ext["category"]) == (False, "science")
    assert ext["connections"] == {"mail": "mail"} and ext["servers"] == {"bench": {"defer": True}}
    # What starts in the package finds its files in the author's folder.
    assert _json(files, "mcp.json")["mcpServers"]["bench"] == {
        "type": "stdio",
        "command": f"./{SOURCE_FOLDER}/bin/start",
        "args": [f"${{PLUGIN_ROOT}}/{SOURCE_FOLDER}/data"],
        "cwd": f"./{SOURCE_FOLDER}/bin",
    }
    (group,) = _json(files, "hooks/hooks.json")["hooks"]["PreToolUse"]
    command = f"${{CLAUDE_PLUGIN_ROOT}}/{SOURCE_FOLDER}/bin/log --quiet"
    assert group["hooks"][0]["command"] == command
    assert files["commands/weigh.md"] == files[f"{NAMESPACE}/commands/weigh.md"]
    assert {"LICENSE", f"{NAMESPACE}/kernel/lab.py"} <= files.keys()
    assert files[f"{SOURCE_FOLDER}/bin/start"].executable == (os.name != "nt")

    root = _written(files, tmp_path / "package")
    after = _read(root)
    assert after.findings == ()
    assert [(part.kind, part.name) for part in after.parts] == [
        (part.kind, part.name) for part in _read(by_hand).parts
    ]
    assert manifest_out_of_date(PluginSource.at(root)) == ()
    report = _export(tmp_path, by_hand, tmp_path / "out")
    portable = {row.name for row in report.parts if row.runs_on is RunsOn.any_host}
    (hook,), (typed,) = after.of(HookPart), after.of(CommandPart)
    assert portable == {"report", "bench", hook.name, typed.name}


def test_a_report_says_who_runs_each_part(tmp_path: Path) -> None:
    report = _export(tmp_path, PLUGINS["crystals"], tmp_path, Sharing(license="MIT"))
    rows = {(str(row.kind), row.name): row for row in report.parts}
    assert {key for key, row in rows.items() if row.runs_on is RunsOn.any_host} == {
        ("skill", "report"),
        ("skill", "name-a-crystal"),
        ("mcp_server", "docs"),
        ("mcp_server", "stats"),
    }
    assert {key[0] for key, row in rows.items() if row.runs_on is RunsOn.clio} == {
        *("tab", "viewer", "data", "tool", "hook", "command", "reminder", "role", "setting"),
        *("subagent", "flow", "peer", "instructions", "catalog", "runtime", "requirement"),
        "plugin",
    }
    assert rows["mcp_server", "docs"].secrets == ("DOCS_TOKEN",)
    assert ExportReport.model_validate_json(report.model_dump_json()) == report
    # What the public marketplace would refuse is told, and does not stop the export.
    assert Path(report.folder, "plugin.json").is_file()
    assert "tools_manifest_missing" in {row.code for row in report.marketplace}


def test_sharing_needs_a_version_an_author_and_a_license(tmp_path: Path) -> None:
    plan, out = PLUGINS["plan"], tmp_path / "out"
    report = _export(tmp_path, plan, out)
    assert report.missing == (ShareFact.version, ShareFact.author, ShareFact.license)
    assert (report.folder, out.exists()) == ("", False)

    report = _export(tmp_path, plan, out, SHARING)
    assert (report.missing, report.findings, report.marketplace) == ((), (), ())
    assert Path(report.folder) == (out / "lab-safety").resolve()
    after = _read(out / "lab-safety")
    assert (after.version, after.author, after.license) == ("1.0.0", "A. Person", "MIT")

    other = _export(tmp_path, out / "lab-safety", out, Sharing(version="2.0.0"))
    assert [finding.code for finding in other.findings] == [FindingCode.manifest_invalid]
    assert "1.0.0" in other.findings[0].message


def test_a_plugin_with_a_mistake_is_not_exported(tmp_path: Path) -> None:
    write(tmp_path / "lab.py", "from clio import Plugin\nclass Lab(Plugin):\n    tolls = []\n")
    report = _export(tmp_path, tmp_path / "lab.py", tmp_path / "out", SHARING)
    assert [finding.line for finding in report.findings] == [3]
    assert not (tmp_path / "out").exists()


def test_an_export_brings_an_earlier_one_up_to_date(tmp_path: Path) -> None:
    file, out = tmp_path / "lab.py", tmp_path / "out"
    text = """
        from clio import Plugin, Skill

        class Lab(Plugin):
            "Does lab work."
            skills = [Skill.text("{}", "When to use it", "Text.")]
    """
    write(file, text.format("first"))
    assert _export(tmp_path, file, out, SHARING).folder
    write(out / "lab" / "README.md", "Mine.")
    write(file, text.format("second"))
    report = _export(tmp_path, file, out, SHARING)
    assert report.removed == ("skills/first/SKILL.md",)
    assert sorted(path.name for path in (out / "lab" / "skills").iterdir()) == ["second"]
    assert (out / "lab" / "README.md").read_text("utf-8") == "Mine."


def test_an_export_never_writes_over_something_else(by_hand: Path, tmp_path: Path) -> None:
    write(tmp_path / "taken" / "lab" / "notes.txt", "Mine.")
    with pytest.raises(ExportError) as taken:
        _export(tmp_path, by_hand, tmp_path / "taken")
    assert taken.value.code is ExportRefusal.target_taken
    for out in (by_hand.parent, by_hand / "out"):
        with pytest.raises(ExportError) as inside:
            _export(tmp_path, by_hand, out)
        assert inside.value.code is ExportRefusal.target_in_plugin


def test_a_link_out_of_the_folder_is_never_packed(by_hand: Path, tmp_path: Path) -> None:
    write(tmp_path / "secret.txt", "x")
    try:
        (by_hand / "notes.txt").symlink_to(tmp_path / "secret.txt")
    except OSError:
        pytest.skip("this account may not make links")
    with pytest.raises(SourceProblem):
        _package(by_hand)


def test_a_package_that_is_not_what_its_class_makes_is_out_of_date(
    by_hand: Path, tmp_path: Path
) -> None:
    root = _written(_package(by_hand), tmp_path / "out" / "lab")
    manifest = json.loads((root / "plugin.json").read_text("utf-8"))
    ext = manifest["extensions"][NAMESPACE]
    # What no attribute has is the package's own to say, in any layout.
    ext["defer"] = True
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert manifest_out_of_date(PluginSource.at(root)) == ()

    ext["network"] = ["api.example.org"]
    manifest["license"] = "GPL-3.0"
    (root / "plugin.json").write_text(json.dumps(manifest), encoding="utf-8")
    write(root / SOURCE_FOLDER / "skills/report/SKILL.md", SKILL.replace("Text.", "Other."))
    write(root / "skills/extra/SKILL.md", SKILL.replace("report", "extra"))
    found = manifest_out_of_date(PluginSource.at(root))
    assert {finding.code for finding in found} == {FindingCode.manifest_out_of_date}
    assert [finding.file for finding in found] == [
        "plugin.json",
        "skills/report/SKILL.md",
        "skills/extra/SKILL.md",
    ]
    assert "`license`" in found[0].message and "`network`" in found[0].message
    assert all("clio-agent plugin export" in finding.fix for finding in found[:2])

    report = _export(tmp_path, root, root.parent)
    assert Path(report.folder) == root.resolve()
    ext = json.loads((root / "plugin.json").read_text("utf-8"))["extensions"][NAMESPACE]
    assert ("network" in ext, ext["defer"]) == (False, True)
    assert [f.file for f in manifest_out_of_date(PluginSource.at(root))] == [
        "skills/extra/SKILL.md"
    ]


@pytest.mark.parametrize(
    ("file", "change", "says"),
    [
        ("plugin.json", {"category": "science"}, "category"),
        ("plugin.json", {"author": "A. Person"}, "author"),
        ("plugin.json", {"name": "Lab Safety"}, "name"),
        ("plugin.json", {"extensions": {NAMESPACE: {"viewer": []}}}, "viewer"),
        ("mcp.json", {"servers": {}}, "servers"),
        ("mcp.json", {"mcpServers": {"my_docs": STDIO}}, "my_docs"),
        (
            "mcp.json",
            {"mcpServers": {"docs": {"type": "http", "url": "https://a.example"}}},
            "docs",
        ),
    ],
)
def test_what_the_standard_does_not_allow_is_a_finding(
    file: str, change: dict[str, Any], says: str
) -> None:
    files = _package(PLUGINS["crystals"])
    value = _json(files, file) | change
    broken = files | {file: PackageFile(json.dumps(value).encode())}
    found = standard_findings(broken)
    assert found and {finding.file for finding in found} == {file}
    assert any(says in finding.message for finding in found)


def test_a_backup_holds_a_plugin_file_as_its_package(by_hand: Path, tmp_path: Path) -> None:
    store = PluginStore(tmp_path / "store")
    plugins = store.root / "local" / PRIVATE_MARKETPLACE / "plugins"
    plugins.mkdir(parents=True)
    by_hand.rename(plugins / "lab")
    write(plugins / "old" / "plugin.json", '{"name": "old"}')
    files = local_marketplace_files(PluginService(store, default_marketplace=False))
    wanted = {f"plugins/lab/{path}" for path in _package(plugins / "lab")}
    assert {path for path in files if path.startswith("plugins/lab/")} == wanted
    assert files["plugins/old/plugin.json"][0] == b'{"name": "old"}'
