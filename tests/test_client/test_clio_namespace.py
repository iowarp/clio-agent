"""``clio`` is the one namespace: the run surface, the provider classes and the SDK."""

from __future__ import annotations

import json
import subprocess
import sys

import clio
import clio_agent.client as client
import clio_agent.sdk as sdk


def test_clio_exports_the_sdk_and_the_client() -> None:
    assert set(sdk.__all__) <= set(clio.__all__)
    assert set(client.__all__) - {"Agent"} <= set(clio.__all__)
    assert len(clio.__all__) == len(set(clio.__all__))
    for name in clio.__all__:
        assert getattr(clio, name) is not None


def test_agent_is_the_sdk_class_and_the_listing_row_is_agent_info() -> None:
    assert clio.Agent is sdk.Agent
    assert clio.AgentInfo is client.AgentInfo
    # The name the listing row had through 0.9.7.1 still works where it lived.
    assert client.Agent is client.AgentInfo


def test_importing_clio_loads_no_server_or_engine() -> None:
    probe = (
        "import json, sys; import clio; "
        "print(json.dumps(sorted(m for m in sys.modules "
        "if m.startswith('clio_agent.gact') or m in ('fastapi', 'uvicorn', 'dspy'))))"
    )
    result = subprocess.run(
        [sys.executable, "-c", probe], capture_output=True, text=True, check=True, timeout=120
    )
    assert json.loads(result.stdout.strip().splitlines()[-1]) == []
