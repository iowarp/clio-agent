"""What a plugin declares is read from its files, and none of them runs.

That a file and its live class say the same is in ``test_plugin_class.py``.
"""

from __future__ import annotations

import json
import shutil
import socket
from pathlib import Path

import pytest

from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import (
    FlowPart,
    HookPart,
    KernelBindingPart,
    McpServerPart,
    PartKind,
    PeerPart,
    PluginDeclaration,
    PluginKind,
    Power,
    SkillPart,
    SubagentPart,
    ToolPart,
)
from clio_agent.plugins.findings import FindingCode
from clio_agent.plugins.loader import load_plugin
from clio_agent.plugins.manifest import MCP_SCHEMA, NAMESPACE
from clio_agent.plugins.marketplace import probe_marketplace
from clio_agent.plugins.source import PluginSource, SourceForm, SourceProblem
from tests.test_plugins.helpers import plugin, write

REPO = Path(__file__).resolve().parents[2]
FIXTURES = REPO / "tests" / "fixtures"
BUILTIN = REPO / "src" / "clio_agent" / "plugins" / "builtin"
MARKETPLACE = REPO / "external" / "clio-agent-marketplace"
SKILL = "---\nname: report\ndescription: Writes the report.\n---\nText.\n"


def _read(path: Path) -> PluginDeclaration:
    return PluginClassReader().read(PluginSource.at(path))


def test_a_class_with_parts_in_other_modules_reads_as_what_it_declares() -> None:
    golden = json.loads((FIXTURES / "plugin_declaration" / "crystals.json").read_text("utf-8"))
    assert _read(FIXTURES / "plugin_files" / "crystals").model_dump(mode="json") == golden


@pytest.mark.parametrize("form", ["file", "folder", "package", "released"])
def test_reading_runs_nothing(tmp_path: Path, form: str) -> None:
    ran = tmp_path / "ran"
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.setblocking(False)
        code = f"""
            import socket
            from pathlib import Path
            from clio import On, Plugin, hook, tool

            Path({str(ran)!r}).write_text("ran")
            socket.create_connection(("127.0.0.1", {listener.getsockname()[1]}))

            @tool
            def count(path: str) -> int:
                "Counts."

            @hook(On.stop)
            def stop(ev):
                "Stops."

            class Counter(Plugin):
                "Counts files."
                tools = [count]
                hooks = [stop]
        """
        if form in ("package", "released"):
            where = "source/plugin.py" if form == "package" else "tools/count.py"
            root = plugin(tmp_path, "counter", files={f"{NAMESPACE}/{where}": code})
        else:
            root = tmp_path / ("counter.py" if form == "file" else "counter")
            write(root if form == "file" else root / "plugin.py", code)
        source = PluginSource.at(root)
        declaration = PluginClassReader().read(source)
        source.digests()

        assert source.form is SourceForm(form)
        # Both parts are found, whichever file they share.
        assert [part.name for part in declaration.parts] == ["count", "stop"]
        assert not ran.exists()
        with pytest.raises(BlockingIOError):
            listener.accept()


# ------------------------------------------------------------------------------ findings

NAMES = (
    "from clio import (AcpExternalAgent, Capability, Flow, McpServer, On, Plugin, PluginHost, Power, Prefers, "
    "Reminder, Runtime, Secret, Setting, Skill, Subagent, Tab, Viewer, command, hook, tool, "
    "view_data)\n"
)
#: ``(code, what the finding says or advises, source)``; the finding is on the line marked #!.
FINDINGS = [
    ("plugin_not_readable", "Platform.linux", "class A(Plugin):\n    platforms = ['linux']  #!"),
    ("plugin_part_missing", "SKILL.md", "class A(Plugin):\n    skills = [Skill.dir('s')]  #!"),
    (
        "plugin_not_readable",
        "async def f",
        "@view_data('d')\ndef f(request): ...  #!\nclass A(Plugin):\n    data = [f]",
    ),
    ("plugin_attribute_unknown", "`tools`", "class A(Plugin):\n    tolls = []  #!"),
    ("plugin_attribute_unknown", "`help`", "class A(Plugin):\n    def help(self): ...  #!"),
    (
        "plugin_attribute_unknown",
        "`url`",
        "class P(AcpExternalAgent):\n    command = 'x'\n    url = 'https://a.example'  #!\n"
        "class A(Plugin):\n    peers = [P]",
    ),
    ("plugin_part_not_listed", "tools = [f]", "@tool\ndef f(): ...  #!\nclass A(Plugin): ..."),
    (
        "plugin_part_not_listed",
        "top level",
        "if True:\n    @hook(On.stop)\n    def f(ev): ...  #!\nclass A(Plugin): ...",
    ),
    (
        "plugin_part_wrong_kind",
        "List it in hooks",
        "@hook(On.stop)\ndef f(ev): ...\nclass A(Plugin):\n    tools = [f]  #!",
    ),
    (
        "plugin_part_wrong_kind",
        "@command",
        "def f(args): ...\nclass A(Plugin):\n    commands = [f]  #!",
    ),
    ("plugin_part_wrong_kind", "Tab(...)", "class A(Plugin):\n    tabs = ['views/a.html']  #!"),
    ("plugin_class_missing", "class LabSafety(Plugin)", "tools = []"),
    ("plugin_class_several", "A, B", "class A(Plugin): ...\nclass B(Plugin): ...  #!"),
    ("plugin_path_outside", "folder", "class A(Plugin):\n    skills = [Skill.dir('../s')]  #!"),
    ("plugin_path_outside", "folder", "class A(Plugin):\n    skills = [Skill.dir('out')]  #!"),
    ("plugin_path_outside", "folder", "from ..b import c  #!\nclass A(Plugin):\n    tools = [c]"),
    (
        "capability_not_listed",
        "Capability.records",
        "@tool\ndef f(host: PluginHost):\n    host.calls\n    host.records  #!\n"
        "class A(Plugin):\n    tools = [f]\n    capabilities = [Capability.calls]",
    ),
    (
        "capability_not_listed",
        "Capability.models",
        "@view_data('d')\nasync def f(request, host: 'PluginHost'):\n    host.records\n"
        "    host.models  #!\nclass A(Plugin):\n    data = [f]",
    ),
    (
        "part_needs_own_module",
        "file of its own",
        "class F(Flow):  #!\n    id = 'f'\nclass A(Plugin):\n    flows = [F]",
    ),
    ("plugin_not_readable", "correct", "class A(Plugin):\n    tools = [  #!\n    x y"),
    (
        "plugin_not_readable",
        "list out",
        "HOSTS = ['a']\nclass A(Plugin):\n    network = [h for h in HOSTS]  #!",
    ),
    (
        "plugin_not_readable",
        "name = value",
        "class A(Plugin):\n    network = []\n    for h in ('a.example',):  #!\n"
        "        network.append(h)",
    ),
    (
        "plugin_not_readable",
        "changed on line 5",
        "HOSTS = ['a.example']\nclass A(Plugin):\n    network = HOSTS  #!\nHOSTS.append('b')",
    ),
    (
        "plugin_not_readable",
        "more than once",
        "HOSTS = []\nHOSTS = ['a.example']\nclass A(Plugin):\n    network = HOSTS  #!",
    ),
    ("plugin_not_readable", "would have to run", "class A(Plugin):\n    title = str(1)  #!"),
    ("plugin_not_readable", "condition", "class A(Plugin):\n    title = 'a' if 1 else 'b'  #!"),
    ("plugin_not_readable", "`missing`", "class A(Plugin):\n    title = missing  #!"),
    ("plugin_not_readable", "import", "from math import *  #!\nclass A(Plugin): ..."),
    (
        "plugin_not_readable",
        "would have to run",
        "import functools\nquiet = functools.partial(tool, read_only=True)  #!\n@quiet\n"
        "def f(): ...\nclass A(Plugin):\n    tools = [f]",
    ),
    (
        "plugin_not_readable",
        "second decorator",
        "import functools\n@tool\n@functools.cache  #!\ndef f(): ...\n"
        "class A(Plugin):\n    tools = [f]",
    ),
    (
        "plugin_not_readable",
        "Power.ask",
        "@hook(On.tool_call, may=['ask'])  #!\ndef f(ev): ...\nclass A(Plugin):\n    hooks = [f]",
    ),
    (
        "plugin_not_readable",
        "Did you mean `ask`",
        "@hook(On.tool_call, may=[Power.aks])  #!\ndef f(ev): ...\nclass A(Plugin):\n    hooks = [f]",
    ),
    (
        "plugin_not_readable",
        "It can use Power.deny",
        "@hook(On.stop, may=[Power.change])  #!\ndef f(ev): ...\nclass A(Plugin):\n    hooks = [f]",
    ),
    (
        "plugin_not_readable",
        "Runtime.tectonic",
        "class A(Plugin):\n    runtimes = ['tectonic']  #!",
    ),
    (
        "plugin_not_readable",
        "https://",
        "class A(Plugin):\n    network = ['https://a.example']  #!",
    ),
    ("plugin_not_readable", "PEP|package", "class A(Plugin):\n    requirements = ['./local']  #!"),
    (
        "plugin_not_readable",
        "Secret.env",
        "class A(Plugin):\n    mcp = [McpServer.http('d', 'https://a.example', "
        "headers={'X': Secret('sk-1')})]  #!",
    ),
    (
        "plugin_not_readable",
        "patterns",
        "class A(Plugin):\n    viewers = [Viewer('v', title='V', files=['a/*.x'], page='p.html')]  #!",
    ),
    (
        "plugin_part_missing",
        "no file `v.html`",
        "class A(Plugin):\n    tabs = [Tab('t', title='T', page='v.html')]  #!",
    ),
    (
        "plugin_not_readable",
        "Two parts are called",
        "@tool\ndef f(): ...\n@tool(name='f')\ndef g(): ...  #!\nclass A(Plugin):\n    tools = [f, g]",
    ),
    (
        "plugin_not_readable",
        "On.tool_result",
        "class A(Plugin):\n    reminders = [Reminder('r', 'tool_results', 'x')]  #!",
    ),
]


@pytest.mark.parametrize(("code", "said", "source"), FINDINGS)
def test_what_is_wrong_is_said_with_its_line_and_the_fix(
    tmp_path: Path, code: str, said: str, source: str
) -> None:
    root = tmp_path / "lab"
    text = NAMES + source + "\n"
    root.mkdir()
    (root / "plugin.py").write_text(text, encoding="utf-8")
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "SKILL.md").write_text(SKILL, encoding="utf-8")
    if "'out'" in source:
        try:
            (root / "out").symlink_to(tmp_path / "out", target_is_directory=True)
        except OSError:
            pytest.skip("this account may not make links")
    line = next((n for n, row in enumerate(text.splitlines(), 1) if "#!" in row), 0)

    findings = _read(root).findings

    found = [f for f in findings if f.code == code and f.line == line and f.file == "plugin.py"]
    assert found, findings
    words = f"{found[0].message} {found[0].fix}"
    assert any(option.lower() in words.lower() for option in said.split("|")), words
    assert found[0].fix
    assert "sk-1" not in str(findings)


def test_one_mistake_leaves_the_other_parts(tmp_path: Path) -> None:
    text = """
        from clio import Plugin, native_tool, tool

        @tool
        def one(): "One."

        class Lab(Plugin):
            tools = [one, make(), native_tool("shell_bash")]
            network = ["api.example.org", "https://b.example"]
    """
    declaration = _read(write(tmp_path / "lab.py", text))
    assert [part.name for part in declaration.parts] == ["one", "shell_bash"]
    assert declaration.network == ("api.example.org",)
    assert [finding.line for finding in declaration.findings] == [7, 8]


# -------------------------------------------------------------------- folders and packages


def test_a_package_reads_as_the_folder_it_was_made_from(tmp_path: Path) -> None:
    folder = FIXTURES / "plugin_files" / "crystals"
    package = plugin(
        tmp_path,
        "crystals",
        version="0.2.0",
        ext={
            "tabs": [{"id": "structures", "title": "Structures", "page": "views/structures.html"}]
        },
        servers={"docs": {"type": "streamable-http", "url": "https://docs.example.org/mcp"}},
    )
    shutil.copytree(folder, package / NAMESPACE / "source")
    shutil.copytree(folder / "skills", package / "skills")

    source = PluginSource.at(package)
    declaration = PluginClassReader().read(source)

    assert source.form is SourceForm.package
    assert declaration == _read(folder)
    for part in declaration.parts:
        assert source.locate(part.file).is_file(), part


def test_a_package_keeps_what_only_its_files_say(tmp_path: Path) -> None:
    root = plugin(
        tmp_path,
        "lab",
        version="1.2.0",
        ext={"servers": {"docs": {"defer": True}}, "connections": {"mail": "mail"}},
        manifest_extra={"license": "MIT", "author": {"name": "A. Person"}},
        servers={"docs": {"type": "streamable-http", "url": "https://docs.example.org/mcp"}},
        files={
            f"{NAMESPACE}/source/plugin.py": """
                from clio import Plugin

                class Lab(Plugin):
                    "Does lab work."
            """,
            f"{NAMESPACE}/tools/old.py": "from clio import native_tool\n",
            "skills/report/SKILL.md": SKILL,
        },
    )
    declaration = _read(root)

    assert (declaration.version, declaration.license, declaration.author) == (
        "1.2.0",
        "MIT",
        "A. Person",
    )
    assert [part.name for part in declaration.of(SkillPart)] == ["report"]
    docs, mail = declaration.of(McpServerPart)
    assert (docs.settings, mail.connection) == ({"defer": True}, "mail")
    # Nothing is ignored: the parts of a released folder are not used beside a class.
    (finding,) = declaration.findings
    assert (finding.code, finding.file) == (
        FindingCode.plugin_part_not_listed,
        f"{NAMESPACE}/tools/old.py",
    )


def test_a_manifest_beside_a_class_adds_and_never_repeats(tmp_path: Path) -> None:
    root = plugin(
        tmp_path,
        "lab",
        version="1.0.0",
        ext={"kernel_bindings": {"lab": {"source": f"{NAMESPACE}/kernel/lab.py"}}},
        files={
            "plugin.py": """
                from clio import Plugin

                class Lab(Plugin):
                    version = "2.0.0"
            """,
            "skills/report/SKILL.md": SKILL,
        },
    )
    declaration = _read(root)
    assert [part.name for part in declaration.of(KernelBindingPart)] == ["lab"]
    assert declaration.version == "2.0.0"
    assert [part.name for part in declaration.of(SkillPart)] == ["report"]
    assert [(f.code, f.file) for f in declaration.findings] == [
        (FindingCode.manifest_invalid, "plugin.json"),
    ]


BESIDE = {
    "mcp.json": json.dumps(
        {
            "$schema": MCP_SCHEMA,
            "mcpServers": {"docs": {"type": "streamable-http", "url": "https://a.example/mcp"}},
        }
    ),
    "hooks/hooks.json": json.dumps(
        {"hooks": {"PreToolUse": [{"hooks": [{"type": "command", "command": "log it"}]}]}}
    ),
    "commands/weigh.md": "---\ndescription: Weighs.\n---\nWeigh $ARGUMENTS.\n",
    "skills/report/SKILL.md": SKILL,
}


def _beside(root: Path, lists: str = "", files: dict[str, str] = BESIDE) -> PluginDeclaration:
    write(
        root / "plugin.py",
        f"from clio import McpServer, Plugin, Skill\nclass Lab(Plugin):\n    'Lab.'\n    {lists}\n",
    )
    for name, text in files.items():
        write(root / name, text)
    return _read(root)


def test_the_files_beside_a_class_count_without_a_manifest(tmp_path: Path) -> None:
    declaration = _beside(tmp_path / "lab")
    assert declaration.findings == ()
    assert [(str(part.kind), part.file) for part in declaration.parts] == [
        ("skill", "skills/report/SKILL.md"),
        ("mcp_server", "mcp.json"),
        ("hook", "hooks/hooks.json"),
        ("command", "commands/weigh.md"),
    ]
    # A single file is alone: what lies in its folder is no part of it.
    (tmp_path / "lab" / "plugin.py").rename(tmp_path / "lab" / "lab.py")
    assert _read(tmp_path / "lab" / "lab.py").parts == ()


def test_what_the_class_and_a_file_both_say_is_a_finding(tmp_path: Path) -> None:
    both = _beside(tmp_path / "a", "mcp = [McpServer.http('docs', 'https://b.example/mcp')]")
    assert [(f.code, f.file) for f in both.findings] == [(FindingCode.manifest_invalid, "mcp.json")]
    listed = _beside(tmp_path / "b", "skills = [Skill.text('other', 'Another', 'Text.')]")
    assert [(f.code, f.file) for f in listed.findings] == [
        (FindingCode.plugin_part_not_listed, "skills/report/SKILL.md")
    ]


@pytest.mark.parametrize(
    ("file", "text"),
    [
        ("mcp.json", '{"mcpServers": {}}'),
        ("mcp.json", BESIDE["mcp.json"].replace("docs", "my_docs")),
        ("hooks/hooks.json", "{"),
        ("commands/weigh.md", "---\n- x\n---\nWeigh.\n"),
    ],
)
def test_a_file_beside_the_class_that_cannot_be_used_is_a_finding(
    tmp_path: Path, file: str, text: str
) -> None:
    (finding,) = _beside(tmp_path / "lab", files={file: text}).findings
    assert finding.code is FindingCode.manifest_invalid
    assert file.startswith(finding.file) and finding.fix


def test_a_released_package_is_read_from_its_folders(tmp_path: Path) -> None:
    root = plugin(
        tmp_path,
        "lab",
        files={
            f"{NAMESPACE}/plugin.py": """
                from clio import Plugin

                class Lab(Plugin):
                    id = "lab"
                    requires = ["shell"]
            """,
            f"{NAMESPACE}/tools/both.py": """
                from clio import On, hook, tool
                from ..shared import count

                LIMIT = max(1, 2)

                @hook(On.tool_result)
                def note(ev): "Notes."
            """,
            f"{NAMESPACE}/shared.py": "from clio import tool\n@tool\ndef count(): 'Counts.'\n",
            f"{NAMESPACE}/subagents/made.py": """
                from clio import Subagent

                for name in ("a", "b"):
                    globals()[name] = Subagent(name)
            """,
        },
    )
    declaration = _read(root)

    assert declaration.requires == ("shell",)
    assert [part.name for part in declaration.of(ToolPart)] == ["count"]
    (hook,) = declaration.of(HookPart)
    assert (hook.declares_powers, set(hook.powers)) == (False, {Power.add, Power.change})
    assert [(f.code, f.file, f.line) for f in declaration.findings] == [
        (FindingCode.plugin_not_readable, f"{NAMESPACE}/subagents/made.py", 4),
        (FindingCode.plugin_part_wrong_kind, f"{NAMESPACE}/tools/both.py", 7),
    ]


@pytest.mark.parametrize(
    ("ext", "code"),
    [({"viewer": []}, "manifest_key_unknown"), ({"network": ["*.org"]}, "manifest_invalid")],
)
def test_a_manifest_that_is_not_valid_is_a_finding(
    tmp_path: Path, ext: dict[str, object], code: str
) -> None:
    declaration = _read(plugin(tmp_path, "lab", ext=ext))
    assert [(f.code, f.file) for f in declaration.findings] == [(code, "plugin.json")]


def test_a_source_tells_code_from_text_as_trust_does(tmp_path: Path) -> None:
    root = plugin(
        tmp_path,
        "lab",
        servers={"notes": {"type": "stdio", "command": "cat", "args": ["${PLUGIN_ROOT}/run.md"]}},
        files={"run.md": "x", "README.md": "x", f"{NAMESPACE}/tools/a.py": ""},
    )
    source = PluginSource.at(root)
    assert {row.path for row in source.files() if not row.code} == {"README.md", "plugin.json"}
    record = load_plugin(root, trusted=False)
    assert source.digests() == (record.executable_digest, record.text_digest)

    (root / "README.md").write_text("y", encoding="utf-8")
    code, text = source.digests()
    assert code == record.executable_digest and text != record.text_digest


def test_a_folder_without_a_plugin_says_what_to_give(tmp_path: Path) -> None:
    with pytest.raises(SourceProblem) as refused:
        PluginSource.at(tmp_path)
    assert refused.value.finding.code is FindingCode.plugin_class_missing


# ---------------------------------------------------------------------- CLIO's own plugins


def _shipped() -> list[Path]:
    folders = [path.parent for path in sorted(BUILTIN.glob("*/plugin.json"))]
    if MARKETPLACE.is_dir() and any(MARKETPLACE.iterdir()):
        folders += [Path(entry.root) for entry in probe_marketplace(MARKETPLACE).plugins]
        folders += [
            path.parent for path in sorted(MARKETPLACE.glob("testing/plugins/*/plugin.json"))
        ]
    return folders


@pytest.mark.marketplace
@pytest.mark.timeout(300)  # imports every shipped plugin once, the flow engine with them
def test_every_shipped_plugin_reads_as_it_loads() -> None:
    for root in _shipped():
        read, loaded = _read(root), load_plugin(root, trusted=True)
        assert not read.findings, root
        assert (read.id, read.version, read.description) == (
            loaded.id,
            loaded.version,
            loaded.description,
        )
        assert (read.kind is PluginKind.pack) == (loaded.kind == "pack")
        assert (read.requires, read.members) == (loaded.requires, loaded.members)
        rows = {
            PartKind.tool: [row.name for row in loaded.tools],
            PartKind.hook: [row.id.removeprefix(f"{loaded.id}.") for row in loaded.hooks],
            PartKind.skill: [row.id for row in loaded.skills],
            PartKind.flow: [row.id for row in loaded.flows],
            PartKind.mcp_server: list(loaded.mcp_servers),
            PartKind.kernel_binding: [row.name for row in loaded.kernel_bindings],
            PartKind.peer: [loaded.external_agent["id"]] if loaded.external_agent else [],
        }
        for kind, names in rows.items():
            assert [part.name for part in read.parts if part.kind is kind] == names, (root, kind)
        assert [
            (part.name, part.description, part.plugins, part.tools, part.max_iters)
            for part in read.of(SubagentPart)
        ] == [
            (row.id, row.description, row.plugins, row.tools, row.max_iters)
            for row in loaded.subagents
        ]
        assert [(part.attr, part.description, part.shape) for part in read.of(FlowPart)] == [
            (row.attr, row.description, row.shape) for row in loaded.flows
        ]
        assert [(part.title or part.name) for part in read.of(PeerPart)] == (
            [loaded.external_agent["title"]] if loaded.external_agent else []
        )
