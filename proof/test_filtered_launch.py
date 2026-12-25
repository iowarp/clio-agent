"""Exercise both filtered launch boundaries through one trusted, non-coding peer."""

import json
from pathlib import Path

import pytest
from conftest import REPO

LAUNCHER = """
import os
import sys
from pathlib import Path

class Launcher:
    def check_availability(self):
        return {"available": True}

    def prepare_launch(self, *, cwd, **kwargs):
        assert os.environ["CLIO_PROOF_PARENT"] == "not-for-peer"
        return {
            "argv": [sys.executable, "-I", "-B", "-c",
                     "import os,runpy; assert 'CLIO_PROOF_PARENT' not in os.environ; "
                     "assert os.environ['NOTEBOOK_MODE']=='filtered'; "
                     "runpy.run_path(" + repr(NOTEBOOK) + ", run_name='__main__')"],
            "env": {"PATH": os.environ["PATH"], "SYSTEMROOT": os.environ["SYSTEMROOT"],
                    "NOTEBOOK_MODE": "filtered"},
            "metadata": {"inherit_env": False},
            "cwd": cwd,
        }

    def map_path_to_agent(self, host_path, **kwargs):
        return host_path

    def map_path_from_agent(self, agent_path, **kwargs):
        return agent_path

    def cleanup_session(self, session_id, **kwargs):
        pass

    def session_commands(self, binding, **kwargs):
        return {"notebook-check": {"description": "Check notebook", "argument_hint": "list",
                                   "read_only": ["list"]}}

    def run_session_command(self, command, words, *, binding, instance_home, run_confined, **kwargs):
        assert words == ["list"] and os.environ["CLIO_PROOF_PARENT"] == "not-for-peer"
        text = run_confined(Path(sys.executable), ["-I", "-B", "-c",
             "import os; assert 'CLIO_PROOF_PARENT' not in os.environ; "
             "print(os.environ['NOTEBOOK_MODE'])"],
             home=instance_home, cwd=Path(binding["cwd"]), env={"NOTEBOOK_MODE": "filtered-list"})
        return {"text": text}
"""


@pytest.mark.timeout(480)
def test_filtered(own_clio, tmp_path: Path):
    server = own_clio(extra_env={"CLIO_PROOF_PARENT": "not-for-peer"})
    server.start()
    root = tmp_path / "filtered"
    ns = root / "ai.iowarp.clio"
    (ns / "peers").mkdir(parents=True)
    (root / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "filtered",
                "version": "1.0.0",
                "description": "Filtered notebook",
            }
        )
    )
    (ns / "plugin.py").write_text('from clio import Plugin\nplugin = Plugin("filtered")\n')
    (ns / "peers" / "filtered.py").write_text(
        "from clio import AcpExternalAgent\n"
        "class Filtered(AcpExternalAgent):\n"
        "    id = 'filtered'\n"
        "    launcher = {'module': 'native.py', 'attr': 'Launcher'}\n"
    )
    script = REPO / "tests" / "fixtures" / "acp_notebook.py"
    (ns / "native.py").write_text(f"NOTEBOOK = {str(script)!r}\n{LAUNCHER}")
    market = server.post("/v1/plugins/marketplaces", {"source": str(root)})["marketplace"]
    result = server.post(f"/v1/plugins/marketplaces/{market}/trust")
    assert "filtered" in result["plugins"], result["diagnostics"]
    route = "/v1/external-agents/filtered"
    availability = server.get(route + "/availability")
    assert availability["available"], availability
    before = len(server.model.requests())
    created = server.post(route + "/sessions", {"workspace_id": "ws_default"}, timeout=90)
    sid = created["session"]["id"]
    assert created["external_agent"]["remote_session_id"]
    assert created["settings"]["settings"][0]["current_value"] is False
    print("FILTERED ACP initialized with parent sentinel absent", sid)
    command = server.post(
        f"/v1/sessions/{sid}/commands/notebook-check", {"input": "list"}, timeout=60
    )
    assert command["result"]["text"] == "filtered-list", command
    assert len(server.model.requests()) == before
    print("FILTERED COMMAND", command["result"], "additional model requests 0")
