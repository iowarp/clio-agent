"""Journey: a script says what its agent's commands may write, see and reach.

The model is scripted and told which command to run, so this proves the mechanism: what a
real shell command, a ``run_code`` script and the web tools can do under the limits a script
states. The last case runs ``examples/sdk/sandbox.py``, whose code the website shows.
"""

from __future__ import annotations

import http.server
import json
import os
import re
import secrets
import shutil
import subprocess
import sys
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest
from conftest import MODEL_ID, REPO, Clio, tool_turn, wait_for

from clio import LMStudio
from clio.deploy import Remote, shared_client
from clio.marketplace.default import StandardAgent, core
from clio.sandbox import Network, Sandbox

pytestmark = pytest.mark.e2e

RUN_CODE = core.tools.run_python.name
SERVER_ENV = {
    "BUILD_FLAVOUR": "release",
    "TEAM_NOTE": "internal",
    "OPENAI_API_KEY": "sk-fake",
    "HOME": str(Path.home()),
}


class Builder(StandardAgent):
    """Builds and tests the project."""


@pytest.fixture(scope="module")
def server(
    tmp_path_factory: pytest.TempPathFactory, workspace_for: Callable[[Path], Path]
) -> Iterator[Clio]:
    """A server whose own environment holds variables a command may or may not see."""

    from conftest import Model

    root = tmp_path_factory.mktemp("sandbox")
    made = Clio(root, Model(), workspace=workspace_for(root), extra_env=SERVER_ENV)
    try:
        made.start()
        yield made
    finally:
        try:
            made.close()
        finally:
            made.model.close()


@pytest.fixture(scope="module")
def builder(server: Clio) -> Iterator[Builder]:
    target = Remote(server.url, token=server.token)
    with Builder(on=target, model=LMStudio(MODEL_ID), workspace=server.workspace) as agent:
        yield agent
    shared_client(target).close()


@pytest.fixture
def outside() -> Iterator[Path]:
    """A folder in the home, since every command may write the temporary folder."""

    folder = Path.home() / f"clio-e2e-sandbox-{secrets.token_hex(4)}"
    folder.mkdir()
    yield folder
    shutil.rmtree(folder, ignore_errors=True)


@pytest.fixture
def page() -> Iterator[int]:
    """A web page on this machine, on a free port."""

    class Page(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - the base class's name
            self.send_response(200)
            self.send_header("Content-Type", "text/plain")
            self.end_headers()
            self.wfile.write(b"The osprey is back.")

        def log_message(self, *_args: Any) -> None:
            """Say nothing."""

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Page)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


@pytest.fixture
def ask(server: Clio, builder: Builder) -> Callable[..., Any]:
    """Have the agent call one tool; the result, whose text is what the tool returned."""

    def run(tool: str, arguments: dict[str, Any], **settings: Any) -> Any:
        task = f"do the job {secrets.token_hex(3)}"
        server.model.play(
            tool_turn(task, tool, arguments, say="On it.", then="It said: {{tool_result}}")
        )
        result = builder.run(f"Please {task}.", **settings)
        assert result.status == "completed", f"{result.error}{server.explain()}"
        return result

    return run


# Boots one real server (clio-core daemon included) before the first run.
@pytest.mark.timeout(600)
def test_a_folder_the_script_names_is_writable_and_no_other(
    server: Clio, ask: Callable[..., Any], outside: Path
) -> None:
    fence = server.get("/v1/system/sandbox", timeout=180)
    if not fence["active"]:
        pytest.skip(f"this machine has no write fence: {fence['reason']}")
    built = outside / "built.txt"
    command = {"command": f"echo done > '{built}'"}

    refused = ask("shell_bash", command)
    assert not built.exists(), f"written without permission{server.explain()}"
    assert refused.settings["sandbox"].value["write"] == []

    allowed = ask("shell_bash", command, sandbox=Sandbox(write=[outside]))
    assert built.exists(), f"{allowed.text}{server.explain()}"
    shown = allowed.settings["sandbox"]
    assert shown.value["state"] == f"on ({fence['mechanism']})"
    assert (shown.value["write"], shown.source) == ([str(outside.resolve())], "run")
    assert shown.value["sources"] == {
        "state": "server",
        "write": "run",
        "env": "server",
        "network": "server",
    }

    # The scripts the agent writes have the same folder, and only a run that names it.
    note = outside / "note.txt"
    script = {"code": f"from pathlib import Path\nPath({str(note)!r}).write_text('hi')"}
    ask(RUN_CODE, script)
    assert not note.exists(), server.explain()
    ask(RUN_CODE, script, sandbox=Sandbox(write=[outside]))
    assert note.exists(), server.explain()


# The parent waits for a real child session and its confined shell process.
@pytest.mark.timeout(600)
def test_parent_receives_child_command_failure_and_finishes(server: Clio, builder: Builder) -> None:
    command = (
        "[Console]::Error.WriteLine('row count mismatch'); exit 23"
        if os.name == "nt"
        else "echo 'row count mismatch' >&2; exit 23"
    )
    server.model.play(
        [
            *tool_turn(
                "delegate the check",
                "spawn_agents_parallel",
                {"spawns": [{"task": "Check the row count."}], "wait": True},
                say="Delegating.",
                then="Collected: {{tool_result}}",
            ),
            # A delegated assignment has no person message. Match its first call
            # after the parent's more specific rule, then relay only observed fields.
            *tool_turn(
                "",
                "shell_bash",
                {"command": command},
                say="Checking.",
                then="Exit {{tool_json:exit_code}}: {{tool_json:stderr}}",
            ),
        ]
    )
    result = builder.run("Please delegate the check.")
    assert result.status == "completed", f"{result.error}{server.explain()}"
    assert "Exit 23: row count mismatch" in result.text, f"{result.text}{server.explain()}"


@pytest.mark.timeout(600)
def test_a_command_sees_the_variables_the_script_names(
    server: Clio, ask: Callable[..., Any]
) -> None:
    names = [*SERVER_ENV, "CLIO_AUTH_TOKEN"]
    prefix = "$env:" if os.name == "nt" else "$"
    printing = {"command": "; ".join(f'echo "{name}=[{prefix}{name}]"' for name in names)}
    script = {
        "code": f"import os\nfor n in {names!r}: print(f'{{n}}=[{{os.environ.get(n, \"\")}}]')"
    }

    for tool, arguments in (("shell_bash", printing), (RUN_CODE, script)):
        text = ask(tool, arguments).text
        assert "BUILD_FLAVOUR=[release]" in text and "TEAM_NOTE=[internal]" in text, text
        assert "OPENAI_API_KEY=[]" in text and "CLIO_AUTH_TOKEN=[]" in text, text

        text = ask(tool, arguments, sandbox=Sandbox(env=["BUILD_*"])).text
        if tool == "shell_bash":
            # The shell returns JSON, including escaped Windows path separators.
            text = json.JSONDecoder().raw_decode(text.removeprefix("It said: "))[0]["stdout"]
        assert "BUILD_FLAVOUR=[release]" in text and "TEAM_NOTE=[]" in text, text
        assert f"HOME=[{Path.home()}]" in text, text
        assert "OPENAI_API_KEY=[]" in text and "CLIO_AUTH_TOKEN=[]" in text, text


@pytest.mark.timeout(600)
def test_a_host_outside_the_list_is_refused_at_once(
    server: Clio, ask: Callable[..., Any], page: int
) -> None:
    network = server.get("/v1/system/sandbox", timeout=180)["network"]
    here, elsewhere = f"http://127.0.0.1:{page}/", f"http://localhost:{page}/"
    listed = Sandbox(network=Network(allow=[f"127.0.0.1:{page}"]))

    # CLIO's own web tool keeps to the list on every machine.
    assert "The osprey is back." in ask("web_fetch", {"url": here}, sandbox=listed).text
    result = ask("web_fetch", {"url": elsewhere}, sandbox=listed)
    assert "egress_not_allowed" in result.text and "osprey" not in result.text, result.text
    shown = result.settings["sandbox"].value["network"]
    assert shown == {"allow": [f"127.0.0.1:{page}"], **network}

    # A command is held to it through CLIO's proxy, which every fenced command is given.
    if network["mechanism"] == "none":
        pytest.skip("this machine has no fence, so nothing holds a command to the list")
    fetch = "import urllib.request as u; print(u.urlopen('http://1.0.0.1/').read())"
    for tool, arguments in (
        ("shell_bash", {"command": f'python3 -c "{fetch}"'}),
        (RUN_CODE, {"code": fetch}),
    ):
        result = ask(tool, arguments, sandbox=Sandbox(network=Network.none()))
        assert "1.0.0.1" in result.text and "egress_not_allowed" in result.text, result.text
        assert result.duration_s < 60


@pytest.mark.timeout(600)
def test_a_folder_granted_to_a_run_is_gone_when_it_ends(
    server: Clio, ask: Callable[..., Any], outside: Path
) -> None:
    if not server.get("/v1/system/sandbox", timeout=180)["active"]:
        pytest.skip("this machine has no write fence")
    during, after = outside / "during.txt", outside / "after.txt"
    asking = {
        "command": f"echo hi > '{during}'",
        "access_paths": [str(outside)],
        "access_reason": "The build goes there.",
    }
    result = ask("shell_bash", asking)
    assert during.exists(), f"{result.text}{server.explain()}"
    assert any(
        (row["about"], row["subject"], row["answer"]) == ("folder", str(outside), "accept")
        for row in result.unattended_answers
    ), result.unattended_answers

    log = server.log_path()
    ended = f"run folder grant ended run={result.session_id} folder={outside} "
    wait_for(lambda: ended in log.read_text(encoding="utf-8"), 60, "the grant to end")
    ask("shell_bash", {"command": f"echo hi > '{after}'"})
    assert not after.exists(), f"the folder is still granted{server.explain()}"


@pytest.mark.timeout(600)
def test_the_sandbox_example_runs_and_is_what_the_website_shows(
    server: Clio, tmp_path: Path, workspace_for: Callable[[Path], Path]
) -> None:
    source = (REPO / "examples" / "sdk" / "sandbox.py").read_text(encoding="utf-8")
    docs = REPO / "site" / "src" / "content" / "docs" / "docs" / "python"
    text = (docs / "sandbox-and-network.mdx").read_text(encoding="utf-8")
    shown = re.findall(r"```python\n(.*?)```", text, re.DOTALL)
    assert shown and all(block in source for block in shown), "the page shows other code"

    cache = Path.home() / ".cache" / "clio-sandbox-demo"
    had = cache.exists()
    server.model.play(
        tool_turn(
            "Run `python3 build.py",
            "shell_bash",
            {"command": f"python3 build.py {cache}"},
            say="Building.",
            then="It printed: {{tool_result}}",
        )
    )
    demo = workspace_for(tmp_path)
    demo.mkdir(exist_ok=True)
    env = {
        **os.environ,
        "CLIO_PORT": str(server.port),
        "CLIO_GACT_BEARER_TOKEN": server.token,
        "CLIO_AGENT_HOME": str(server.home),
        **dict.fromkeys(("TMPDIR", "TEMP", "TMP"), str(demo)),
    }
    try:
        done = subprocess.run(  # noqa: S603 - fixed argv
            [
                sys.executable,
                str(REPO / "examples" / "sdk" / "sandbox.py"),
                *("--model", f"lm_studio/{MODEL_ID}"),
            ],
            cwd=server.root,
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=300,
            check=False,
        )
    finally:
        if not had:
            shutil.rmtree(cache, ignore_errors=True)
    assert done.returncode == 0, f"{done.stdout}\n{done.stderr}{server.explain()}"
    assert "VERDICT: completed, the cache is filled" in done.stdout
    assert "telemetry failed" in done.stdout and "telemetry sent" not in done.stdout
    assert "only pypi.org, files.pythonhosted.org" in done.stderr
