"""``clio`` is the one namespace: the run surface, the provider classes and the SDK.

``clio_agent.sdk`` is the SDK's earlier name: every name and submodule there must be the
same object as in ``clio``, so an older marketplace's agent subclasses the class the
runtime checks against.

A plugin's file imports ``clio`` in a process that has nothing but pydantic, so the modules it
is written with are imported here in exactly such an environment. So are the modules of the
``clio-coder`` wheel, which is installed without CLIO too: with what it declares, and no more.
"""

from __future__ import annotations

import ast
import importlib
import importlib.metadata
import json
import pkgutil
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

import pytest
from packaging.requirements import Requirement

import clio
import clio.agent
import clio_agent.client as client
import clio_agent.sdk as old_sdk
import clio_coder
import clio_tls

SUBMODULES = [
    "agent",
    "flow",
    "hooks",
    "model",
    "plugin",
    "subagent",
    "tools",
    "versions",
    "workflow",
]


def test_clio_exports_the_sdk_and_the_client() -> None:
    assert set(old_sdk.__all__) <= set(clio.__all__)
    assert set(client.__all__) <= set(clio.__all__)
    assert len(clio.__all__) == len(set(clio.__all__))
    for name in clio.__all__:
        assert getattr(clio, name) is not None


def test_an_editor_sees_the_names_a_script_gets() -> None:
    tree = ast.parse(Path(clio.__file__).read_text(encoding="utf-8"))
    shown = {
        (alias.name, node.module)
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.col_offset
        for alias in node.names
    }
    listed = {
        (name, module)
        for module, names in clio._HOMES.items()
        if not module.startswith("clio_agent.")
        for name in names.split()
    }
    assert shown - {("data", "clio"), ("*", "clio_agent.client")} == listed
    # A module of the same name would take a name's place as soon as it is imported.
    modules = {module.name for module in pkgutil.iter_modules(clio.__path__)}
    assert modules & set(clio.__all__) == {"data"}


def test_agent_is_the_sdk_class_and_the_listing_row_is_agent_info() -> None:
    assert clio.Agent is clio.agent.Agent
    assert clio.AgentInfo is client.AgentInfo
    # The name the listing row had through 0.9.7.1 still imports where it lived.
    assert client.Agent is client.AgentInfo
    assert "Agent" not in client.__all__


@pytest.mark.parametrize("name", sorted(old_sdk.__all__))
def test_the_earlier_name_gives_the_same_objects(name: str) -> None:
    assert getattr(old_sdk, name) is getattr(clio, name)


@pytest.mark.parametrize("module", SUBMODULES)
def test_each_earlier_submodule_is_the_clio_module(module: str) -> None:
    assert importlib.import_module(f"clio_agent.sdk.{module}") is importlib.import_module(
        f"clio.{module}"
    )


def _loaded_after(statement: str) -> list[str]:
    probe = (
        f"import json, sys; {statement}; "
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.startswith('clio_agent.gact') or m in ('fastapi', 'uvicorn', 'dspy'))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_importing_clio_loads_no_server_or_engine() -> None:
    assert _loaded_after("import clio") == []
    assert _loaded_after("import clio_agent.sdk") == []
    assert _loaded_after("import clio.marketplace.default, clio.flow, clio.running") == []


# --------------------------------------------------------------------------- #
# what a plugin's file needs
# --------------------------------------------------------------------------- #

PLUGIN_FILES = Path(__file__).resolve().parents[1] / "fixtures" / "plugin_files"

#: The modules of ``clio`` that run an agent, and so need ``clio_agent``. Every other one is
#: what a plugin is written with. A module that is not here must import without it.
RUN_LAYER = {
    "data",
    "deploy",
    "marketplace.sources",
    "policy",
    "presentation",
    "run_inputs",
    "run_settings",
    "running",
    "script_content",
    "script_functions",
    "script_secrets",
    "serve",
    "setup_check",
}


def _install(folder: Path, *requirements: str) -> None:
    """Put the packages ``requirements`` name, and what those need here, into ``folder``."""

    wanted, copied = [Requirement(text) for text in requirements], set()
    while wanted:
        need = wanted.pop()
        if need.name in copied or (need.marker and not need.marker.evaluate({"extra": ""})):
            continue
        copied.add(need.name)
        package = importlib.metadata.distribution(need.name)
        for file in package.files or []:
            if ".." not in file.parts and file.suffix != ".pyc":
                target = folder / file
                target.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(str(file.locate()), target)
        wanted += [Requirement(text) for text in package.requires or []]


@pytest.fixture(scope="module")
def bare(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """A folder with ``clio``, pydantic and what pydantic needs, and nothing of ``clio_agent``."""

    folder = tmp_path_factory.mktemp("bare")
    _install(folder, "pydantic")
    shutil.copytree(clio.__path__[0], folder / "clio", ignore=shutil.ignore_patterns("*.pyc"))
    return folder


def _in_bare(bare: Path, code: str, *arguments: str) -> subprocess.CompletedProcess[str]:
    """Run ``code`` with the standard library and ``bare`` to import from, and nothing else."""

    code = f"import sys; sys.path.append(sys.argv.pop(1)); {code}"
    # -I and -S: no site-packages, no PYTHONPATH, no current folder.
    return subprocess.run(
        [sys.executable, "-I", "-S", "-B", "-c", code, str(bare), *arguments],
        capture_output=True,
        text=True,
        timeout=120,
    )


@pytest.mark.parametrize("file", sorted(PLUGIN_FILES.glob("*.py")), ids=lambda path: path.stem)
def test_a_plugin_file_needs_only_clio_and_pydantic(bare: Path, file: Path) -> None:
    ran = _in_bare(bare, "import runpy; runpy.run_path(sys.argv[1])", str(file))
    assert ran.returncode == 0, ran.stderr


def test_every_module_a_plugin_is_written_with_imports_alone(bare: Path) -> None:
    code = """if 1:
        import importlib, json, pkgutil, clio
        failed = {}
        for name in [m.name for m in pkgutil.walk_packages(clio.__path__, "clio.")]:
            try:
                importlib.import_module(name)
            except ImportError as exc:
                failed[name] = str(exc)
        print(json.dumps(failed))
    """
    ran = _in_bare(bare, f"exec({code!r})")
    assert ran.returncode == 0, ran.stderr
    failed = json.loads(ran.stdout)
    layer = {name: name.removeprefix("clio.") for name in failed}
    run = {
        name: module
        for name, own in layer.items()
        for module in RUN_LAYER
        if own == module or own.startswith(f"{module}.")
    }
    unlisted = {name: why for name, why in failed.items() if name not in run}
    assert not unlisted, "a module a plugin is written with imports what only a server has"
    assert set(run.values()) == RUN_LAYER  # none is listed that needs no server


def test_a_name_that_runs_an_agent_is_refused_there(bare: Path) -> None:
    ran = _in_bare(bare, "from clio import ClioClient")
    assert "No module named 'clio_agent'" in ran.stderr


# --------------------------------------------------------------------------- #
# what the coder's own wheel needs
# --------------------------------------------------------------------------- #


def test_every_module_of_the_coders_wheel_imports_without_clio(tmp_path: Path) -> None:
    source = Path(clio_coder.__path__[0])
    project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))
    _install(tmp_path, *project["project"]["dependencies"])
    # What the project's build hook puts into the wheel.
    for package in (clio_coder, clio_tls):
        for file in Path(package.__path__[0]).glob("*.py"):
            target = tmp_path / package.__name__ / file.name
            target.parent.mkdir(exist_ok=True)
            shutil.copyfile(file, target)
    modules = sorted(path.stem for path in source.glob("*.py"))
    assert len(modules) > 20
    # A process of its own for each, so the failure names the module.
    for module in modules:
        ran = _in_bare(tmp_path, f"import clio_coder.{module}")
        assert ran.returncode == 0, f"clio_coder.{module}: {ran.stderr}"
