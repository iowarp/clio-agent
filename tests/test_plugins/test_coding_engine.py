"""SDK, plugin loader, resolver, and ``plugin check`` tests for ``CodingEngine``."""

from __future__ import annotations

import json
from pathlib import Path

from clio_agent.plugins import authored, check
from clio_agent.plugins.resolve import Delta, delegable_subagents, resolve_subagent
from clio_agent.plugins.service import PluginService
from clio_agent.plugins.store import PluginStore
from tests.test_plugins.helpers import plugin, write


def test_builtin_code_plugin_resolves_and_is_removable(tmp_path: Path) -> None:
    market = tmp_path / "market"
    write(market / "ai.iowarp.clio" / "marketplace.json", json.dumps({"name": "demo"}))
    write(
        market / "agents" / "worker.py",
        """
        from clio_agent.sdk import Agent

        class Worker(Agent):
            id = "worker"
            version = "1.0.0"
            role = "a worker agent"
            plugins = Agent.plugins
        """,
    )
    service = PluginService(PluginStore(tmp_path / "store"), default_marketplace=False)
    service.store.install(str(market), name="demo", default=True)

    resolved = service.resolve("demo/worker")
    assert "code" in resolved.plugin_ids
    code_row = next(row for row in delegable_subagents(resolved) if row["id"] == "code")
    assert code_row["kind"] == "coding_engine"
    assert code_row["engine"] == "fx"
    assert code_row["contract"] == {
        "input": "CodeTask",
        "output": "CodeReport",
        "module": "clio_agent.gact.acp.code_contract",
    }

    sub = resolve_subagent(service.catalog(), resolved, "code")
    assert sub.agent["kind"] == "coding_engine"
    assert sub.agent["engine"] == "fx"
    assert sub.agent["flow"] == {"id": "", "options": {}}
    assert sub.agent["contract"] == code_row["contract"]

    without_code = service.resolve("demo/worker", delta=Delta(remove=("code",)))
    assert "code" not in without_code.plugin_ids
    assert not any(row["id"] == "code" for row in without_code.subagents)


def test_plugin_check_validates_coding_engine_declaration(tmp_path: Path) -> None:
    service = PluginService(PluginStore(tmp_path / "store"), default_marketplace=False)
    good = plugin(
        tmp_path,
        "good-code",
        files={
            "ai.iowarp.clio/subagents/coder.py": (
                "from clio_agent.sdk import CodingEngine\n\n"
                'coder = CodingEngine("my-coder", engine="fx", description="Builds code.")\n'
            )
        },
    )
    good_report = check.check(good, service=service)
    assert good_report.ok, good_report.render()
    assert authored.review(good)["subagents"] == [
        {
            "id": "my-coder",
            "description": "Builds code.",
            "file": "ai.iowarp.clio/subagents/coder.py",
            "kind": "coding_engine",
            "engine": "fx",
        }
    ]

    bad = plugin(
        tmp_path,
        "bad-code",
        files={
            "ai.iowarp.clio/subagents/coder.py": (
                "from clio_agent.sdk import CodingEngine\n\n"
                'coder = CodingEngine("my-coder", engine="unknown-engine")\n'
            )
        },
    )
    bad_report = check.check(bad, service=service)
    assert not bad_report.ok
    codes = {d.code for target in bad_report.targets for d in target.diagnostics}
    assert "coding_engine_unknown" in codes
