"""Journey: a person uses a plugin that needs packages from both registries.

The plugin's page and its Node.js server import an npm package, its tool a Python one. Before the
person accepts it nothing is downloaded, and they see what would be. Then its page waits for the
packages and opens, and both tools run. The same plugin, exported and installed as a package on
the same computer, brings its own list of npm packages and works as well.

Both registries are served here.
"""

from __future__ import annotations

import re
import shutil
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from conftest import Clio, tool_turn, wait_for
from test_plugin_in_conversation import Talk

from clio_agent.plugins.export import Sharing, export
from clio_agent.plugins.source import PluginSource
from clio_agent.plugins.store import PluginStore
from tests.fixtures.npm_registry import Registry
from tests.test_plugins.test_plugin_environments import Index

pytestmark = pytest.mark.e2e

PLUGIN = '''\
from clio import Action, McpServer, Plugin, Tab, tool


@tool(read_only=True)
def double_it() -> str:
    """Doubles what the Python package has."""
    import tiny_a

    return f"Python says {tiny_a.VALUE * 2}"


@tool(permission=Action.allow)
def triple_it() -> str:
    """Triples it, which the plugin's own rule refuses."""
    return "tripled"


class Charts(Plugin):
    """Draws charts."""

    title = "Charts"
    tabs = [Tab("chart", title="Chart", page="views/chart.html")]
    tools = [double_it, triple_it]
    mcp = [McpServer.stdio("plotter", "node", ["${PLUGIN_ROOT}/server.mjs"])]
    requirements = ["tiny-a>=1"]
    npm_requirements = ["plot@3.1.0"]
'''
PAGE = """<!doctype html><html><head><title>Chart</title>
<script type="module" src="chart.js"></script></head><body></body></html>"""
SCRIPT = "import { plot } from 'plot';\ndocument.body.textContent = `The page drew ${plot}`;\n"
#: A command of the plugin's that refuses a call, and needs the package to say why.
RULE = """{"hooks": {"PreToolUse": [{"hooks": [
  {"type": "command", "command": "node ${PLUGIN_ROOT}/rule.mjs"}]}]}}"""
REFUSES = """import { readFileSync } from 'node:fs';
import { plot } from 'plot';
if (JSON.parse(readFileSync(0, 'utf8')).tool_name.endsWith('triple_it')) {
  process.stderr.write(`The rule says ${plot}`);
  process.exitCode = 2;
}
"""
#: The smallest MCP server there is, with one tool that needs the package.
SERVER = """
import { createInterface } from 'node:readline';
import { plot } from 'plot';
const answers = {
  initialize: ({ protocolVersion }) => ({
    protocolVersion, capabilities: { tools: {} }, serverInfo: { name: 'plotter', version: '1' },
  }),
  'tools/list': () => ({ tools: [{ name: 'plot_it', description: 'Plots.',
    inputSchema: { type: 'object', properties: {} }, annotations: { readOnlyHint: true } }] }),
  'tools/call': () => ({ content: [{ type: 'text', text: `Node.js says ${plot}` }] }),
};
for await (const line of createInterface({ input: process.stdin })) {
  const { id, method, params } = JSON.parse(line);
  if (id === undefined) continue;
  const result = answers[method]?.(params) ?? {};
  process.stdout.write(`${JSON.stringify({ jsonrpc: '2.0', id, result })}\\n`);
}
"""


@pytest.fixture
def registries(monkeypatch: pytest.MonkeyPatch) -> Iterator[tuple[Registry, Index]]:
    """An npm registry and a Python index, which CLIO is set up for."""

    npm, index = Registry(), Index()
    module = {"type": "module"}
    npm.publish("scale", "1.4.0", {"index.js": "export const scale = 2;"}, **module)
    npm.publish(
        "plot",
        "3.1.0",
        {"index.js": "import { scale } from 'scale';\nexport const plot = scale * 21;"},
        dependencies={"scale": "^1.1.0"},
        **module,
    )
    for name, value in {
        "npm_config_registry": npm.url,
        "UV_DEFAULT_INDEX": index.url,
        "NO_PROXY": "127.0.0.1",
        "no_proxy": "127.0.0.1",
        "CLIO_SKIP_BACKGROUND_PACKAGE_PREP": "1",
        "CLIO_BROWSER_PREPARE_AT_START": "0",
    }.items():
        monkeypatch.setenv(name, value)
    yield npm, index
    npm.close()
    index.server.shutdown()
    index.server.server_close()


def _open(clio: Clio, session: str) -> tuple[dict[str, Any], list[str]]:
    """The tab's opening, asked for as the app does until its packages are there; what it was
    told before."""

    told: list[str] = []
    body = {
        "engine": {"name": "chromium", "version": "158.0.8127.88"},
        "view": "charts/chart",
        "placement": "tab",
        "session_id": session,
    }
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120) as http:

        def opened() -> dict[str, Any] | None:
            reply = http.post("/v1/workspaces/ws_default/views/openings", json=body)
            if reply.status_code == 201:
                return reply.json()
            told.append(reply.json()["error"]["error"])
            assert told[-1] == "view_packages_preparing", reply.text + clio.explain()
            return None

        return wait_for(opened, 180, f"the page's packages{clio.explain()}", step=0.3), told


def _reads(clio: Clio, opening: dict[str, Any]) -> str:
    """The module the page's import of ``plot`` leads to, found as the browser finds it."""

    page = f"{clio.url}/v1/views/{opening['id']}/page/"
    document = httpx.get(f"{page}chart.html")
    named = re.search(r'"plot":"\./([^"]+)"', document.text)
    assert named, document.text
    module = httpx.get(page + named[1])
    assert module.headers["content-type"].startswith("text/javascript")
    return module.text


@pytest.mark.timeout(1200)
@pytest.mark.skipif(shutil.which("node") is None, reason="its server is a Node.js program")
def test_a_plugin_with_python_and_npm_packages_works_once_it_is_accepted(
    own_clio: Callable[..., Clio], registries: tuple[Registry, Index], tmp_path: Path
) -> None:
    npm, index = registries
    clio = own_clio()
    clio.start()
    clio.model.play(
        [
            *tool_turn("double it", "double_it", {}, say="Doubling.", then="Done."),
            *tool_turn("triple it", "triple_it", {}, say="Tripling.", then="Done."),
            *tool_turn("plot it", "plotter_plot_it", {}, say="Plotting.", then="Done."),
        ]
    )
    folder = Path(clio.get("/v1/plugins/mine", timeout=120)["folders"]["personal"]) / "charts"
    for name, text in {
        "plugin.py": PLUGIN,
        "server.mjs": SERVER,
        "rule.mjs": REFUSES,
        "hooks/hooks.json": RULE,
        "views/chart.html": PAGE,
        "views/chart.js": SCRIPT,
    }.items():
        (folder / name).parent.mkdir(parents=True, exist_ok=True)
        (folder / name).write_text(text, encoding="utf-8")

    def waiting() -> dict[str, Any] | None:
        rows = clio.get("/v1/plugins/mine", timeout=120)["plugins"]
        return next((row["waiting"] for row in rows if row["plugin"] == "charts"), None)

    asked = wait_for(waiting, 60, "the plugin to wait for the person")
    installs = {
        line["kind"]: line["package"] for line in asked["card"]["lines"] if "package" in line
    }
    assert installs == {"installs": "tiny-a", "installs_npm": "plot"}
    assert npm.asked == [] and index.asked == [], "something was downloaded before the yes"

    npm.slow_s = 1.5
    clio.post(
        "/v1/plugins/mine/accept",
        {"ref": asked["ref"], "version": asked["version"], "applies_to": "every_conversation"},
        timeout=120,
    )
    talk = Talk(clio)
    opening, told = _open(clio, talk.id)
    assert told, "the page opened before its packages were there"
    assert "scale * 21" in _reads(clio, opening)
    assert "42" in talk.results("Please double it.", "Python says")[-1]
    assert "42" in talk.results("Please plot it.", "Node.js says")[-1]
    assert "42" in talk.results("Please triple it.", "The rule says")[-1]

    # Exported, it says itself which npm packages it brings, and needs no look-up.
    shared = export(
        PluginSource.at(folder),
        tmp_path / "shared",
        sharing=Sharing(version="1.0.0", author="A. Person", license="MIT"),
        store=PluginStore(tmp_path / "store"),
    )
    assert shared.folder and "npm-lock.json" in shared.files, shared
    with httpx.Client(base_url=clio.url, headers=clio._headers(), timeout=120) as http:
        http.delete("/v1/plugins/mine", params={"ref": asked["ref"]}).raise_for_status()
        npm.asked.clear()
        npm.packages.clear()  # its records are gone: what the package lists is all there is
        market = http.post("/v1/plugins/marketplaces", json={"source": shared.folder}).json()
        name = market["marketplace"]
        assert npm.asked == []
        http.post(f"/v1/plugins/marketplaces/{name}/trust", json={}).raise_for_status()
        again = Talk(clio)
        added = http.patch(
            f"/v1/sessions/{again.id}/agent", json={"add": [f"{name}/charts"], "remove": []}
        )
        assert added.status_code < 300, added.text
    opening, _ = _open(clio, again.id)
    assert "scale * 21" in _reads(clio, opening)
    assert sorted(npm.asked) == ["plot/-/plot-3.1.0.tgz", "scale/-/scale-1.4.0.tgz"]
    assert "42" in again.results("Please plot it.", "Node.js says")[-1]
