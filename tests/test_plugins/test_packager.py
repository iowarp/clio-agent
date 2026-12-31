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
from clio_agent.plugins.cli import run_plugin_cli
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
from clio_agent.plugins.local_export import local_marketplace_files
from clio_agent.plugins.package_check import manifest_out_of_date, standard_findings
from clio_agent.plugins.package_contents import LeftOutReason
from clio_agent.plugins.packager import PackageFile, PackageFiles, pack, package, write_file
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import SOURCE_FOLDER, PluginSource, SourceForm, SourceProblem
from clio_agent.plugins.store import PluginStore
from tests.test_plugins.helpers import plugin, write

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


def test_a_folder_with_no_manifest_brings_its_files_too(by_hand: Path, tmp_path: Path) -> None:
    (by_hand / "plugin.json").unlink()
    (by_hand / NAMESPACE / "commands").rename(by_hand / "commands")
    root = _written(_package(by_hand), tmp_path / "lab")
    before, after = _read(by_hand), _read(root)
    assert before.findings == after.findings == ()
    assert [(part.kind, part.name, part.file) for part in after.parts] == [
        (part.kind, part.name, part.file) for part in before.parts
    ]
    # Another host and CLIO each find the command where they look.
    texts = [root / "commands/weigh.md", root / NAMESPACE / "commands/weigh.md"]
    assert texts[0].read_bytes() == texts[1].read_bytes()
    assert manifest_out_of_date(PluginSource.at(root)) == ()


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

    # A repository of packages: --check writes nothing, and without it each is made again.
    before = (root / "plugin.json").read_bytes()
    assert run_plugin_cli(["export", str(root.parent), "--check"]) == 1
    assert (root / "plugin.json").read_bytes() == before
    # The skill the class does not list is for the person to settle, so the exit says so.
    assert run_plugin_cli(["export", str(root.parent)]) == 1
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
    plugins = store.my_plugins
    plugins.mkdir(parents=True)
    by_hand.rename(plugins / "lab")
    write(plugins / "old" / "plugin.json", '{"name": "old"}')
    files = local_marketplace_files(PluginService(store, default_marketplace=False))
    wanted = {f"plugins/lab/{path}" for path in _package(plugins / "lab")}
    assert {path for path in files if path.startswith("plugins/lab/")} == wanted
    assert files["plugins/old/plugin.json"][0] == b'{"name": "old"}'


KEY = f"-----BEGIN OPENSSH PRIVATE KEY-----\n{'b3BlbnNzaC1rZXktdjEA' * 5}\n"


@pytest.fixture()
def messy(tmp_path: Path) -> Path:
    """A folder a person works in: what the plugin uses, and what only lies there."""

    root = tmp_path / "work" / "lab"
    for name, text in {
        "plugin.py": """
            from pathlib import Path

            from clio import McpServer, Plugin, PluginRoot, Skill, Tab, tool

            from .weights import weigh

            LIMITS = Path(__file__).parent / "limits.csv"

            class Lab(Plugin):
                "Does lab work. The analysis.ipynb is not part of it."
                version = "1.0.0"
                author = "A. Person"
                license = "MIT"
                tools = [weigh]
                tabs = [Tab("lab", title="Lab", page="lab.html")]
                skills = [Skill.dir("skills/report")]
                mcp = [McpServer.stdio("bench", "python3", [PluginRoot / "server/main.py"])]
        """,
        "weights.py": """
            import units
            from clio import tool

            @tool
            def weigh(sample: str) -> str:
                "Weighs."
                return units.GRAM
        """,
        "units.py": "GRAM = 'g'\n",
        "limits.csv": "1\n",
        "lab.html": '<script src="./assets/lab.js?v=2"></script>',
        "assets/lab.js": "fetch('table.json')",
        "assets/table.json": "[]",
        "server/main.py": "import helper\n",
        "server/helper.py": "",
        "skills/report/SKILL.md": SKILL + "Copy `.env` from a colleague.\n",
        "skills/report/reference/units.txt": "g",
        "skills/report/run.sh": "#!/bin/sh\n",
        "README.md": "Weighs.",
        "analysis.ipynb": "{}",
        "drafts/old.py": "x = 1\n",
        ".env": "DOCS_TOKEN=shh-1",
        "skills/report/deploy.txt": KEY,
        ".git/config": "x",
        "assets/node_modules/a/index.js": "x",
        ".vscode/settings.json": "{}",
    }.items():
        write(root / name, text)
    return root


def test_a_package_has_what_the_plugin_names_and_nothing_else(messy: Path, tmp_path: Path) -> None:
    report = _export(tmp_path, messy, tmp_path / "out")
    assert report.findings == ()
    inside = f"{SOURCE_FOLDER}/"
    assert {path.removeprefix(inside) for path in report.files if path.startswith(inside)} == {
        *("plugin.py", "weights.py", "units.py", "limits.csv", "lab.html", "README.md"),
        *("assets/lab.js", "assets/table.json", "server/main.py", "server/helper.py"),
        *("skills/report/SKILL.md", "skills/report/run.sh", "skills/report/reference/units.txt"),
    }
    skill = {path for path in report.files if path.startswith("skills/")}
    names = ("SKILL.md", "run.sh", "reference/units.txt")
    assert skill == {f"skills/report/{name}" for name in names}
    assert {row.path: row.reason for row in report.left_out} == {
        ".env": LeftOutReason.credential,
        "skills/report/deploy.txt": LeftOutReason.credential,
        ".git/": LeftOutReason.tooling,
        ".vscode/": LeftOutReason.tooling,
        "assets/node_modules/": LeftOutReason.tooling,
        "analysis.ipynb": LeftOutReason.not_named,
        "drafts/": LeftOutReason.not_named,
    }
    assert "shh-1" not in report.model_dump_json()
    # The digests a person trusts cover the files that ship, all of them and no other.
    written = PluginSource.at(report.folder)
    assert {row.path for row in written.files()} == set(report.files)
    digests = written.digests()
    write(messy / "analysis.ipynb", "{ }")
    _export(tmp_path, messy, tmp_path / "again")
    assert PluginSource.at(tmp_path / "again" / "lab").digests() == digests


@pytest.mark.parametrize(
    ("file", "line"),
    [
        ("weights.py", "KEYS = '.env'\n"),
        ("lab.html", "<script src='.env'></script>"),
        ("mcp.json", None),
    ],
)
def test_a_credential_a_part_names_is_a_finding(
    messy: Path, tmp_path: Path, file: str, line: str | None
) -> None:
    server = {"type": "stdio", "command": "cat", "args": ["${PLUGIN_ROOT}/.env"]}
    text = line or json.dumps({"$schema": MCP_SCHEMA, "mcpServers": {"keys": server}})
    before = (messy / file).read_text("utf-8") if (messy / file).exists() else ""
    (messy / file).write_text(before + text, encoding="utf-8")
    report = _export(tmp_path, messy, tmp_path / "out")
    (finding,) = report.findings
    assert finding.code is FindingCode.plugin_names_credential
    assert finding.file == file and "`.env`" in finding.message and "Secret.env" in finding.fix
    assert not any(path.endswith(".env") for path in report.files)
    assert not (tmp_path / "out").exists()


def test_a_released_package_that_uses_a_credential_is_not_exported(tmp_path: Path) -> None:
    server = {"type": "stdio", "command": "cat", "args": ["${PLUGIN_ROOT}/.env"]}
    files = {
        ".env": "x",
        "mcp.json": json.dumps({"$schema": MCP_SCHEMA, "mcpServers": {"k": server}}),
    }
    root = plugin(tmp_path / "work", "keys", files=files)
    report = _export(tmp_path, root, tmp_path / "out", SHARING)
    assert [finding.code for finding in report.findings] == [FindingCode.plugin_names_credential]


def test_a_server_that_works_in_the_folder_itself_gets_all_of_it(messy: Path) -> None:
    server = {"type": "stdio", "command": "uv", "args": ["run", "--project", "${PLUGIN_ROOT}", "x"]}
    write(messy / "mcp.json", json.dumps({"$schema": MCP_SCHEMA, "mcpServers": {"x": server}}))
    packed = pack(_read(messy), PluginSource.at(messy))
    assert f"{SOURCE_FOLDER}/drafts/old.py" in packed.files
    assert LeftOutReason.not_named not in {row.reason for row in packed.left_out}
    assert f"{SOURCE_FOLDER}/.env" not in packed.files and packed.findings == ()


def test_a_package_made_again_in_place_loses_none_of_its_authors_files(
    messy: Path, tmp_path: Path
) -> None:
    root = tmp_path / "out" / "lab"
    _export(tmp_path, messy, root.parent)
    write(root / SOURCE_FOLDER / "notes.ipynb", "{}")
    write(root / ".env", "x")
    report = _export(tmp_path, root, root.parent)
    assert (report.findings, report.removed) == ((), ())
    assert {row.path for row in report.left_out} == {".env", f"{SOURCE_FOLDER}/notes.ipynb"}
    assert (root / ".env").is_file() and (root / SOURCE_FOLDER / "notes.ipynb").is_file()


def test_a_backup_has_no_credential_of_any_plugin(messy: Path, tmp_path: Path) -> None:
    store = PluginStore(tmp_path / "store")
    plugins = store.my_plugins
    plugins.mkdir(parents=True)
    messy.rename(plugins / "lab")
    write(plugins / "old" / "plugin.json", '{"name": "old"}')
    write(plugins / "old" / ".env", "x")
    files = local_marketplace_files(PluginService(store, default_marketplace=False))
    assert f"plugins/lab/{SOURCE_FOLDER}/weights.py" in files and "plugins/old/plugin.json" in files
    assert not [path for path in files if path.endswith((".env", ".ipynb", "deploy.txt"))]
