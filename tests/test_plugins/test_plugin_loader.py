"""A plugin is listed, checked, reviewed and resolved from its files, and none of them runs
until an accepted plugin's part does.
"""

from __future__ import annotations

import json
import socket
import textwrap
from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from clio.versions import PluginRef
from clio_agent.gact.app import build_app
from clio_agent.plugins.agent_reader import load_agent_specs
from clio_agent.plugins.authored import review
from clio_agent.plugins.check import check
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.code import PluginCodeError, WorkerPart, load_attribute, load_code
from clio_agent.plugins.declaration import PartKind
from clio_agent.plugins.loader import PluginLoadError, load_plugin
from clio_agent.plugins.manifest import NAMESPACE
from clio_agent.plugins.records import PluginRecord
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import PluginSource
from clio_agent.plugins.store import PluginStore
from tests.test_plugins.helpers import plugin, write

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures"
FORMS = ("file", "folder", "package", "released")


class Trap:
    """Python that writes a file and opens a connection when it is imported."""

    def __init__(self, tmp_path: Path, listener: socket.socket) -> None:
        self.ran = tmp_path / "ran"
        self.listener = listener
        self.code = textwrap.dedent(
            f"""
            import socket
            from pathlib import Path

            Path({str(self.ran)!r}).write_text("ran")
            socket.create_connection(("127.0.0.1", {listener.getsockname()[1]})).close()
            """
        )

    def sprung(self) -> bool:
        """Whether it ran since the last time."""

        written = self.ran.exists()
        self.ran.unlink(missing_ok=True)
        try:
            self.listener.accept()[0].close()
        except BlockingIOError:
            return written
        return True


@pytest.fixture
def trap(tmp_path: Path) -> Iterator[Trap]:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        listener.setblocking(False)
        yield Trap(tmp_path, listener)


@pytest.fixture
def service(tmp_path: Path) -> PluginService:
    return PluginService(PluginStore(tmp_path / "store"), default_marketplace=False)


PARTS = '''
from clio import On, Plugin, Power, command, hook, tool


@tool(read_only=True, timeout=20)
def count(path: str) -> int:
    """Counts the files in a folder."""
    return len(path)


@hook(On.tool_call, title="Ask first", tools=[count], may=[Power.ask, Power.deny], after="other.first")
def ask_first(ev):
    """Asks before it counts."""
    return hook.ask("Count?")


@command("tally", title="Show the tally")
async def tally(args, host):
    """Shows what was counted."""
'''
CLASS = '''

class Counter(Plugin):
    """Counts files."""

    version = "1.0.0"
    instructions = "Count before you write."
    tools = [count]
    hooks = [ask_first]
    commands = [tally]
'''


def _counter(tmp_path: Path, form: str, before: str = "") -> Path:
    """The same plugin in each of its forms. A released one has no class."""

    if form == "released":
        return plugin(
            tmp_path, "counter", files={f"{NAMESPACE}/tools/count.py": before + PARTS.strip()}
        )
    code = before + PARTS + CLASS
    if form == "package":
        return plugin(
            tmp_path,
            "counter",
            ext={"title": "Counter"},
            manifest_extra={"description": "Counts files."},
            files={f"{NAMESPACE}/source/plugin.py": code},
        )
    root = tmp_path / ("counter.py" if form == "file" else "counter")
    write(root if form == "file" else root / "plugin.py", code)
    return root


@pytest.mark.parametrize("form", FORMS)
def test_checking_and_reviewing_a_plugin_runs_none_of_it(
    tmp_path: Path, trap: Trap, service: PluginService, form: str
) -> None:
    root = _counter(tmp_path, form, trap.code)

    report = check(root, service=service)

    assert report.ok, report.render()
    assert report.card is not None and "Runs without asking count" in report.render()
    rows = [row for target in report.targets for row in target.diagnostics]
    (unsaid,) = [row for row in rows if row.code == "hook_failure_unsaid"]
    assert unsaid.severity == "warning" and "fail_closed=False" in unsaid.fix
    files = [root, *root.rglob("*.py")]
    written = next(path for path in files if path.as_posix().endswith(unsaid.file))
    line = written.read_text("utf-8").splitlines()[unsaid.line - 1]
    assert line.startswith("def ask_first")
    record = load_plugin(root, trusted=True)
    assert record.tool_names() == ["count"] and record.hooks[0].id == "counter.ask_first"
    if form != "file":
        review(root)
    assert not trap.sprung()

    # It runs once the accepted plugin's part does, and the trap would have told.
    spec = load_attribute(record.root, record.tools[0].module, record.tools[0].attr)
    assert spec.function("abc") == 3 and trap.sprung()


def test_the_api_lists_a_plugin_nobody_accepted_without_running_it(
    tmp_path: Path, trap: Trap
) -> None:
    root = tmp_path / "lab"
    for name in ("folder", "released"):
        _counter(root / "plugins" / name, name, trap.code).rename(root / "plugins" / f"{name}-one")
    manifest = root / "plugins" / "released-one" / "plugin.json"
    manifest.write_text(manifest.read_text("utf-8").replace("counter", "released-one"), "utf-8")
    write(
        root / "agents" / "lab.py",
        trap.code + 'from clio import Agent\n\nclass Lab(Agent):\n    "A lab."\n    id = "lab"\n',
    )
    app = build_app(sessions_path=tmp_path / "sessions.json")
    app.state.peer_address_getter = lambda _scope: "127.0.0.1"
    app.state.peer_user_check = lambda _scope: True
    with TestClient(app, base_url="http://127.0.0.1:17800") as client:
        reply = client.post("/v1/plugins/marketplaces", json={"source": str(root)})
        assert reply.status_code == 201, reply.text
        market = reply.json()["marketplace"]

        def rows() -> dict[str, dict[str, object]]:
            listed = client.get("/v1/plugins").json()["plugins"]
            return {row["id"]: row for row in listed if row["marketplace"] == market}

        untrusted = rows()
        assert set(untrusted) == {"counter", "released-one"}
        for row in untrusted.values():
            assert (row["trusted"], row["tools"]) == (False, ["count"])
        # The hook of the released one is in a tools file. It is used, and said to be there.
        (wrong,) = [
            row
            for row in untrusted["released-one"]["diagnostics"]  # type: ignore[attr-defined]
            if row["code"] == "plugin_part_wrong_kind" and "ask_first" in row["message"]
        ]
        assert wrong["severity"] == "warning" and wrong["line"] and "hooks/" in wrong["fix"]
        checked = client.post("/v1/plugins/check", json={"path": str(root)})
        assert checked.status_code == 200

        # Accepting it does not run it either: its parts run when an agent uses them.
        assert client.post(f"/v1/plugins/marketplaces/{market}/trust", json={}).status_code == 200
        assert all(row["trusted"] for row in rows().values())
        agents = [row["ref"] for row in client.get("/v1/agents").json()["agents"]]
        assert f"{market}/lab" in agents
    assert not trap.sprung()


@pytest.mark.parametrize("form", FORMS)
def test_each_form_becomes_a_record_that_is_stored_whole(tmp_path: Path, form: str) -> None:
    root = _counter(tmp_path, form)
    record = load_plugin(root, marketplace="lab", trusted=True)

    assert record.valid and record.id == "counter"
    assert PluginRecord.from_dict(json.loads(json.dumps(record.to_dict()))) == record
    (count,), (ask,), (tally,) = record.tools, record.hooks, record.commands
    assert (count.read_only, count.timeout_s) == (True, 20)
    assert (ask.event, ask.title, ask.may, ask.after) == (
        "PreToolUse",
        "Ask first",
        ("ask", "deny"),
        ("other.first",),
    )
    assert ask.tools == "(?:count)"
    assert (tally.id, tally.title, tally.attr) == ("tally", "Show the tally", "tally")
    bodies = [row.body for row in record.fragments]
    assert bodies == ([] if form == "released" else ["Count before you write."])

    source = PluginSource.at(root)
    code = load_code(source, PluginClassReader().read(source), marketplace="clio")
    assert set(code) == {
        (PartKind.tool, "count"),
        (PartKind.hook, "ask_first"),
        (PartKind.command, "tally"),
    }
    assert code[PartKind.tool, "count"].function("abc") == 3
    # Of a plugin that is not CLIO's own nothing is imported here: its process does that.
    theirs = load_code(source, PluginClassReader().read(source), marketplace="lab")
    assert set(theirs) == set(code) and isinstance(theirs[PartKind.tool, "count"], WorkerPart)


def test_a_folder_carries_everything_its_class_lists() -> None:
    record = load_plugin(FIXTURES / "plugin_files" / "crystals", trusted=True)

    assert (record.tools[0].replaces, record.tools[-1].kind) == ("workspace.fs_read_file", "native")
    assert [row.kind for row in record.roles] == ["text", "classifier"]
    assert [(row.id, row.default) for row in record.settings] == [("limit", 20)]
    assert [(row.id, row.event) for row in record.reminders] == [("look-again", "turn_start")]
    assert [(row.id, row.navigation) for row in record.tabs] == [
        ("structures", False),
        ("library", True),
    ]
    assert [row.files for row in record.viewers] == [("*.cif",)]
    assert [(row.id, row.attr) for row in record.data] == [("structures", "structures")]
    assert record.network == ("api.materialsproject.org",)
    assert (record.capabilities, record.runtimes) == (("calls",), ("tectonic",))
    assert record.requirements == ("pymatgen>=2026.1",)
    assert record.subagents[0].prompt and record.flows[0].id == "compare-structures"
    assert record.skills[0].path.endswith("SKILL.md") and record.skills[1].text
    assert [Path(row.path).name for row in record.catalogs if row.path] == ["crystal"]


#: ``(code, file, line, files)`` of a released package's text files.
TEXTS = [
    ("skill_invalid", "skills/a/SKILL.md", 1, {"skills/a/SKILL.md": "---\nname: b\n---\n"}),
    ("mcp_config_invalid", "mcp.json", 2, {"mcp.json": '{\n"mcpServers": }'}),
    ("hooks_invalid", "hooks/hooks.json", 1, {"hooks/hooks.json": "{"}),
    (
        "hook_event_unmapped",
        "hooks/hooks.json",
        3,
        {"hooks/hooks.json": '{\n"hooks": {\n"Nothing": []}}'},
    ),
    (
        "command_invalid",
        f"{NAMESPACE}/commands/lab/run.md",
        1,
        {f"{NAMESPACE}/commands/lab/run.md": "---\n- a\n---\n"},
    ),
    (
        "subagent_invalid",
        f"{NAMESPACE}/subagents/reader.json",
        0,
        {f"{NAMESPACE}/subagents/reader.json": '{"id": "reader", "derive": "nobody"}'},
    ),
]


@pytest.mark.parametrize(("code", "file", "line", "files"), TEXTS, ids=[row[0] for row in TEXTS])
def test_a_mistake_in_a_text_file_says_where_it_is_and_what_to_do(
    tmp_path: Path, service: PluginService, code: str, file: str, line: int, files: dict[str, str]
) -> None:
    root = plugin(tmp_path, "lab", files=files)
    (row,) = [row for row in load_plugin(root, trusted=False).diagnostics if row.code == code]
    assert (row.file, row.line) == (file, line) and row.fix
    shown = check(root, service=service).render()
    assert (f"{file}:{line}: {row.fix}" if line else f"{file}: {row.fix}") in shown


def test_what_is_wrong_with_a_manifest_reaches_whoever_loads_it(
    tmp_path: Path, service: PluginService
) -> None:
    root = plugin(tmp_path, "lab", ext={"viewer": []})
    with pytest.raises(PluginLoadError) as refused:
        load_plugin(root, trusted=False)
    row = refused.value.diagnostic("lab")
    assert (row.code, row.file) == ("manifest_key_unknown", "plugin.json")
    assert "viewers" in row.fix
    assert check(root, service=service).diagnostics == [row]


def _late(tmp_path: Path) -> Path:
    return write(tmp_path / "late.py", PARTS + "\nraise RuntimeError('no scale')\n" + CLASS)


@pytest.mark.parametrize(
    ("make", "code", "told"),
    [
        (_late, "plugin_import_failed", "no scale"),
        (
            lambda tmp: write(tmp / "gone.py", PARTS + CLASS + "\ndel globals()['count']\n"),
            "plugin_part_missing",
            "`count`",
        ),
    ],
)
def test_code_that_does_not_run_is_a_finding(
    tmp_path: Path, make: Callable[[Path], Path], code: str, told: str
) -> None:
    source = PluginSource.at(make(tmp_path))
    with pytest.raises(PluginCodeError) as refused:
        load_code(source, PluginClassReader().read(source), marketplace="clio")
    finding = refused.value.finding
    assert (finding.code, finding.file) == (code, source.name) and told in finding.message
    if code == "plugin_import_failed":
        text = source.path.read_text("utf-8").splitlines()
        assert text[finding.line - 1].startswith("raise RuntimeError")


def test_the_agents_of_a_marketplace_are_read_and_not_run(tmp_path: Path, trap: Trap) -> None:
    write(
        tmp_path / "agents" / "base.py",
        trap.code
        + textwrap.dedent('''
            from clio import Agent, Prefers
            from clio.marketplace.default import shell

            MORE = Agent.plugins + [shell]

            class Bench(Agent):
                """A base that is no agent itself."""

                plugins = MORE

            class Weigher(Bench):
                """Weighs samples and writes them down. It is careful."""

                id = "weigher"
                version = "1.2.0"
                plugins = Bench.plugins + ["pdf@^1"]
                prefers = Prefers(role="small")

            class Loop(Bench):
                """Is worked out when it runs."""

                id = "loop"
                plugins = [name for name in ("pdf", "docx")]
        '''),
    )
    specs, problems = load_agent_specs(tmp_path, "lab")
    (spec,) = specs

    assert not trap.sprung()
    assert (spec.id, spec.version, spec.role) == (
        "weigher",
        "1.2.0",
        "weighs samples and writes them down",
    )
    assert spec.source == "agents.base.Weigher" and spec.prefers["role"] == "small"
    carried = [row.ref for row in spec.plugins]
    assert PluginRef.parse("pdf@^1") in carried and "shell" in {ref.id for ref in carried}
    (problem,) = problems
    assert (problem.code, problem.file) == ("agent_invalid", "agents/base.py")
    lines = (tmp_path / "agents" / "base.py").read_text("utf-8").splitlines()
    assert "for name in" in lines[problem.line - 1]
