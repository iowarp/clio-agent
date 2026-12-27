"""``clio`` is the one namespace: the run surface, the provider classes and the SDK.

``clio_agent.sdk`` is the SDK's earlier name: every name and submodule there must be the
same object as in ``clio``, so an older marketplace's agent subclasses the class the
runtime checks against.
"""

from __future__ import annotations

import importlib
import json
import subprocess
import sys

import pytest

import clio
import clio.agent
import clio_agent.client as client
import clio_agent.sdk as old_sdk

SUBMODULES = ["agent", "hooks", "model", "plugin", "subagent", "tools", "versions", "workflow"]


def test_clio_exports_the_sdk_and_the_client() -> None:
    assert set(old_sdk.__all__) <= set(clio.__all__)
    assert set(client.__all__) <= set(clio.__all__)
    assert len(clio.__all__) == len(set(clio.__all__))
    for name in clio.__all__:
        assert getattr(clio, name) is not None


def test_agent_is_the_sdk_class_and_the_listing_row_is_agent_info() -> None:
    assert clio.Agent is clio.agent.Agent
    assert clio.AgentInfo is client.AgentInfo
    # The name the listing row had through 0.9.7.1 still imports where it lived.
    assert client.Agent is client.AgentInfo
    assert "Agent" not in client.__all__


@pytest.mark.parametrize("name", sorted(set(old_sdk.__all__) - {"Flow"}))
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
    assert _loaded_after("import clio.marketplace.default, clio.settings, clio.running") == []


def test_flow_is_one_class_under_both_names() -> None:
    probe = (
        "import clio, clio_agent.sdk, clio_agent.sdk.flow as old, clio.flow as new; "
        "print(old is new and clio.Flow is clio_agent.sdk.Flow is new.Flow)"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=300
    )
    assert result.stdout.strip().splitlines()[-1] == "True"
