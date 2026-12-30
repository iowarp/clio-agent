"""The builder's examples are plugins that work, and its references name them as they are.

The model copies what the references show, ``make_plugin``'s description has the tab, and
``clio-agent plugin new`` starts a plugin from one.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

from clio.hooks.words import Power
from clio_agent.hooks._points import POINTS
from clio_agent.plugins.check import check
from clio_agent.plugins.cli import run_plugin_cli
from clio_agent.plugins.commands import BUILTIN_ROOT
from clio_agent.plugins.examples import EXAMPLES, Example, example_files, started, write_started
from clio_agent.plugins.export import Sharing, export
from clio_agent.plugins.personal import PersonalPlugins
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.source import PluginSource
from clio_agent.plugins.store import PluginStore

ALL = sorted(path.name for path in EXAMPLES.iterdir() if path.name != "__pycache__")
SKILL = EXAMPLES.parent


@pytest.fixture
def service(tmp_path: Path) -> PluginService:
    return PluginService(PluginStore(tmp_path / "store"))


@pytest.mark.parametrize("name", ALL)
def test_an_example_has_no_mistake_and_is_exported_whole(
    name: str, tmp_path: Path, service: PluginService
) -> None:
    report = check(EXAMPLES / name, service=service)
    assert report.ok, report.render()
    assert not any(target.diagnostics for target in report.targets), report.render()
    assert report.card and not report.card.findings

    shared = export(
        PluginSource.at(EXAMPLES / name),
        tmp_path / "out",
        sharing=Sharing(version="1.0.0", author="A. Person", license="MIT"),
        store=service.store,
    )
    assert shared.folder and not shared.findings and not shared.left_out, shared
    package = check(Path(shared.folder), service=service)
    assert package.ok, package.render()


def test_the_references_name_files_that_are_there() -> None:
    named: set[str] = set()
    for file in [*SKILL.glob("*.md"), *SKILL.glob("references/*.md")]:
        found = re.findall(r"(?:examples|references)/[\w./-]*\w", file.read_text(encoding="utf-8"))
        missing = [path for path in found if not (SKILL / path).exists()]
        assert not missing, f"{file.name} names {missing}"
        named.update(found)
    for name in ALL:
        assert any(path.startswith(f"examples/{name}") for path in named), f"nothing names {name}"


def test_the_tables_of_moments_are_the_one_hooks_run_by() -> None:
    text = (SKILL / "references/hook.md").read_text(encoding="utf-8")
    page = (Path(__file__).parents[2] / "docs/HOOKS.md").read_text(encoding="utf-8")
    for row in POINTS.values():
        powers = ", ".join(f"`{word}`" for word in Power if word in row.actions)
        told = f"| `{row.point}` | {row.when} | {powers or 'it only looks'} |"
        assert told in text and f"| `{row.event}` {told}" in page


def test_the_guide_sends_people_to_pages_that_are_there() -> None:
    guide = BUILTIN_ROOT / "guide/skills/clio"
    text = (guide / "SKILL.md").read_text(encoding="utf-8")
    pages = {name.removeprefix("docs/") for name in re.findall(r"[\w/-]+\.md", text)}
    assert not [name for name in pages - {"docs-map.md"} if not (guide / "docs" / name).is_file()]


BROKEN = """<html><head>
<script src="https://cdn.example.org/plot.js"></script>
<script type="module" src="notes.js"></script>
<script type="module" src="gone.js"></script>
</head><body><button onclick="go()">Go</button>
<script>go()</script></body></html>
"""


def test_a_page_that_could_not_start_is_told_with_its_line(
    tmp_path: Path, service: PluginService
) -> None:
    for path, text in example_files(Example.tab).items():
        (tmp_path / "bad" / path).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / "bad" / path).write_text(text, encoding="utf-8")
    (tmp_path / "bad/views/notes.html").write_text(BROKEN, encoding="utf-8")
    script = "import * as kit from\n  '@clio/view-kit.js';\nimport './more.js';\n"
    (tmp_path / "bad/views/notes.js").write_text(script, encoding="utf-8")

    (target,) = check(tmp_path / "bad", service=service).targets
    assert not target.ok
    found = {(row.severity, row.code, row.file, row.line) for row in target.diagnostics}
    assert found == {
        ("warning", "page_host_not_listed", "views/notes.html", 2),
        ("error", "page_import_unresolved", "views/notes.js", 2),
        ("error", "page_file_missing", "views/notes.js", 3),
        ("error", "page_file_missing", "views/notes.html", 4),
        ("error", "page_script_inline", "views/notes.html", 5),
        ("error", "page_script_inline", "views/notes.html", 6),
    }
    assert all(row.fix for row in target.diagnostics)


def test_the_next_version_of_an_accepted_plugin_is_checked_in_its_place(
    tmp_path: Path, service: PluginService
) -> None:
    store = service.store
    write_started(started("lab-notes", Example.tab), store.my_plugins, "lab-notes")
    mine = PersonalPlugins(store)
    mine.refresh()
    (row,) = mine.listed()
    assert row.waiting is not None
    mine.accept(row.ref, row.waiting.version)

    # In any folder: it does not stand beside the one that runs.
    draft = write_started(started("lab-notes", Example.tab), tmp_path, "lab-notes")
    report = check(draft.rename(tmp_path / "draft"), service=service)
    assert report.ok, report.render()


@pytest.mark.parametrize(
    ("flags", "name"),
    [
        ([], "lab-notes"),
        (["--tab"], "lab-notes"),
        (["--viewer", ".cif"], "3d-view"),
        (["--behavior"], "x.y"),
    ],
)
def test_new_writes_a_plugin_of_that_name_that_works(
    flags: list[str], name: str, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "here").mkdir()
    monkeypatch.chdir(tmp_path / "here")
    assert run_plugin_cli(["new", name, *flags, "--here"]) == 0
    (made,) = (tmp_path / "here").iterdir()
    assert run_plugin_cli(["check", str(made)]) == 0
    assert PluginSource.at(made).form.value == ("file" if made.suffix else "folder")
    files = started(name, Example.viewer, ".cif")
    assert "*.cif" in files["plugin.py"] and "csv" not in files["plugin.py"].lower()
    # What is there is never written over.
    assert run_plugin_cli(["new", name, "--tab", "--here"]) == 1
    assert run_plugin_cli(["new", name, "--tool", "--here"]) == 1

    out = ["export", str(made), "--out", str(tmp_path / "out")]
    assert run_plugin_cli(out) == 1  # no version, author or license yet
    given = ["--version", "1.0.0", "--author", "A. Person", "--license", "MIT"]
    assert run_plugin_cli([*out, *given]) == 0
    assert (tmp_path / "out" / name / "plugin.json").is_file()
