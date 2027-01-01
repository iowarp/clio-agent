"""A server starts from the environment its launcher prepared, where builds run outside the fence."""

from __future__ import annotations

import json
import os
from pathlib import Path

import pytest

from clio_agent.tools import mcp_prepare, prepared_launch
from clio_agent.tools.mcp_config import MCPServerSpec

SCRIPTS, END = ("Scripts", ".exe") if os.name == "nt" else ("bin", "")


@pytest.fixture
def environment(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setattr(mcp_prepare, "builds_outside_fence", lambda: True)
    monkeypatch.setattr(prepared_launch, "_READY", {})
    folder = tmp_path / "env"
    (folder / SCRIPTS).mkdir(parents=True)
    for program in ("python", "runs-mcp"):
        (folder / SCRIPTS / f"{program}{END}").touch()
    return folder


def _spec(command: str, *args: str) -> MCPServerSpec:
    return MCPServerSpec(name="runs", transport="stdio", command=command, args=args)


def _started(spec: MCPServerSpec, answer: str) -> tuple[str, list[str]] | None:
    """What starts ``spec`` once its launcher answered, and what was asked of the launcher."""
    plan = mcp_prepare.provision_plan(spec, str(spec.command))
    assert isinstance(plan, mcp_prepare.ProvisionPlan) and plan.asks is not None
    prepared_launch.remember(spec, plan.argv, answer)
    found = prepared_launch.prepared_launch(spec, {"PATH": "x"})
    if found is None:
        return None
    command, args, env = found
    assert env["PATH"].split(os.pathsep)[0] == str(Path(command).parent)
    return command, args


def test_a_server_starts_from_what_its_launcher_prepared(environment: Path, tmp_path: Path) -> None:
    program = str(environment / SCRIPTS / f"runs-mcp{END}")
    python = str(environment / SCRIPTS / f"python{END}")
    uvx = _spec("uvx", "--from", "runs", "runs-mcp@1.2", "--stdio")
    assert _started(uvx, f"Installed 3 packages\n{environment}\n") == (program, ["--stdio"])

    source = tmp_path / "server.py"
    source.write_text("# /// script", encoding="utf-8")
    script = _spec("uv", "run", "--script", str(source), "-v")
    assert _started(script, python) == (python, [str(source), "-v"])
    os.utime(source, ns=(1, 1))  # its packages may be others now
    assert not prepared_launch.is_prepared(script)

    answer = {"environment": str(environment), "argv": [program], "env": {"CLIO_KIT_X": "1"}}
    prepared_launch.remember(_spec("clio-kit", "mcp-server", "runs"), (), json.dumps(answer))
    kit = prepared_launch.prepared_launch(_spec("clio-kit", "mcp-server", "runs"), {})
    assert kit is not None and kit[0] == program and kit[2]["CLIO_KIT_X"] == "1"


def test_without_an_answer_the_launcher_starts_it(environment: Path) -> None:
    assert _started(_spec("uvx", "other"), "error: no such package") is None
    assert _started(_spec("uvx", "missing-program"), str(environment)) is None
