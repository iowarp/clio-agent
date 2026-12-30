"""One permission rule at a time: ``POST /v1/policies`` and ``DELETE /v1/policies/{id}``.

The person's rules are shared by every client and by the answers they give in the app, so
what matters is that one writer's rule never costs another's, and that a rule a script
adds does what it says.
"""

from __future__ import annotations

import json
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

import pytest

from clio import Action
from clio_agent.client import ClioClient, InvalidRequestError, NotFoundError
from clio_agent.client.api.policies import Policies
from clio_agent.gact.runtime.grant_resolver import resolve


def _stored(app: Any) -> list[dict[str, Any]]:
    path = Path(app.state.permission_policies_path)
    return json.loads(path.read_text(encoding="utf-8"))["policies"]


def _answer(app: Any, tool: str, workspace: str) -> str | None:
    return resolve(
        "tool", tool, policies=app.state.permission_policies, session_id="s", workspace_id=workspace
    )


def test_a_rule_is_added_read_back_and_removed_by_its_id(app: Any, client: ClioClient) -> None:
    policies = Policies(client)
    rule = policies.add(tool="shell_bash", action=Action.deny, workspace="ws_1")
    assert (rule.scope, rule.scope_id, rule.action) == ("workspace", "ws_1", "deny")
    assert [row.id for row in policies.list()] == [rule.id]
    assert policies.add(tool="shell_bash", action=Action.deny, workspace="ws_1").id == rule.id
    assert len(policies.list(workspace="ws_1")) == 1 and policies.list(workspace="ws_2") == []
    # The id is served, never stored: it says what the rule says, so it outlives a restart.
    assert "id" not in _stored(app)[0]

    policies.remove(rule)
    assert policies.list() == [] and _stored(app) == []
    with pytest.raises(NotFoundError):
        policies.remove(rule.id)


def test_a_new_rule_never_loosens_what_is_in_force(app: Any, client: ClioClient) -> None:
    policies = Policies(client)
    policies.add(tool="shell_*", action=Action.allow, workspace="*")
    policies.add(tool="shell_bash", action=Action.deny, workspace="ws_1")
    assert _answer(app, "shell_bash", "ws_1") == "deny"
    assert _answer(app, "shell_bash", "ws_2") == "allow"
    policies.add(tool="*", action=Action.allow, workspace="ws_1")
    policies.add(tool="*", action=Action.ask, workspace="*")
    assert _answer(app, "shell_bash", "ws_1") == "deny"
    assert _answer(app, "shell_bash", "ws_2") == "allow"
    assert _answer(app, "fs_write_file", "ws_2") == "ask"


def test_a_rule_the_list_would_refuse_is_refused(app: Any, client: ClioClient) -> None:
    policies = Policies(client)
    kept = policies.add(tool="shell_bash", action=Action.deny, workspace="*")
    with pytest.raises(InvalidRequestError) as raised:
        policies.add(tool="shell_bash", action=Action.deny, workspace="*", kind="no-such-kind")
    assert [row["field"] for row in raised.value.details["policy_errors"]] == ["kind"]
    # A field no rule has: saved, this rule would block nothing.
    for kind, meant in [("domain", "host_pattern"), ("fs_read", "path_pattern"), (None, "tool_na")]:
        rule = {"scope": "workspace", "scope_id": "*", "action": "deny", "pattern": "*.org"}
        with pytest.raises(InvalidRequestError) as raised:
            client._request("POST", "/v1/policies", json=rule | ({"kind": kind} if kind else {}))
        [error, *_] = raised.value.details["policy_errors"]
        assert error["field"] == "pattern" and meant in error["message"]
    assert [row.id for row in policies.list()] == [kept.id]


def test_rules_added_at_the_same_moment_are_all_kept(app: Any, client: ClioClient) -> None:
    policies = Policies(client)
    old = policies.add(tool="old", action=Action.allow, workspace="*")

    def change(index: int) -> None:
        if index == 5:
            policies.remove(old)
        elif index % 2:  # the app's Tools page saves the whole list
            body = {"tools": [f"page_{index}"], "permission": "ask"}
            client._request("PUT", "/v1/settings/tools", json=body)
        else:
            policies.add(tool=f"script_{index}", action=Action.allow, workspace="*")

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(change, range(16)))

    expected = {f"{'page' if i % 2 else 'script'}_{i}" for i in range(16) if i != 5}
    assert {row.tool_name_pattern for row in policies.list()} == expected
    assert {row["tool_name_pattern"] for row in _stored(app)} == expected


def test_the_list_as_served_can_be_put_back(app: Any, client: ClioClient) -> None:
    Policies(client).add(host="example.org", action=Action.allow, workspace="ws_1")
    served = client._request("GET", "/v1/policies").json()
    assert client._request("PUT", "/v1/policies", json=served).json() == served
    assert "id" not in _stored(app)[0]
