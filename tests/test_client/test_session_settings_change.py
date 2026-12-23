"""Changing the settings of a session that exists: ``PATCH /v1/sessions/{sid}/settings``,
its refusals and its event, and the same change from a script and from the app."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from clio import SettingValue
from clio.marketplace.default import shell
from clio.policy import Sampling, ToolPolicy
from clio_agent.client import ClioClient, ConflictError, InvalidRequestError, NotFoundError

from .test_session_settings import BLOCK, Reviewer, _create, managed, workspace

__all__ = ["managed", "workspace"]  # fixtures

pytestmark = pytest.mark.usefixtures("host_agent_executor")


def _change(client: ClioClient, session_id: str, **settings: Any) -> dict[str, Any]:
    """PATCH, with ``__`` for the dot in a key."""

    body = {key.replace("__", "."): value for key, value in settings.items()}
    return dict(client._request("PATCH", f"/v1/sessions/{session_id}/settings", json=body).json())


def test_a_change_is_kept_on_the_root_and_told_to_open_clients(
    app: Any, client: ClioClient
) -> None:
    root = _create(client, BLOCK)["id"]
    child = app.state.sessions.create(
        workspace_id=client.sessions.get(root).workspace_id, title="child", parent_session_id=root
    )
    answer = _change(client, child.id, tools__permissions={"web_search": "ask"}, fleet__fast=None)
    assert (answer["session_id"], answer["root_session_id"]) == (child.id, root)
    # A named key is replaced whole, null gives it back to the server, the rest stays.
    assert answer["own"] == {
        **{key: value for key, value in BLOCK.items() if key != "fleet.fast"},
        "tools.permissions": {"web_search": "ask"},
    }
    assert answer["settings"]["fleet.fast"]["source"] == "server"
    assert answer["settings"]["tools.permissions"] == {
        "value": {"web_search": "ask"},
        "source": "session",
    }
    assert answer == client._request("GET", f"/v1/sessions/{child.id}/settings").json()
    assert "session_settings" not in client.sessions.get(child.id).metadata

    for sid in (root, child.id):
        with client.sessions.events(sid, last_event_id=1) as stream:
            event = next(row for row in stream if row.type == "session.settings.updated")
        assert event.payload == {
            "session_id": child.id,
            "root_session_id": root,
            "keys": ["tools.permissions", "fleet.fast"],
        }


def test_a_change_that_cannot_apply_changes_nothing(client: ClioClient, managed: Any) -> None:
    sid = _create(client, BLOCK, unattended=True)["id"]
    managed(limits__turn_timeout_s=60)
    for change, code in (
        ({"trace__backend": "file"}, "session_setting_unknown"),
        ({"sampling": {"top_p": 3}}, "session_setting_invalid"),
        ({"tools__permissions": {"shell_bash": "ask"}}, "session_setting_needs_person"),
        ({"limits__turn_timeout_s": 5}, "session_setting_locked"),
    ):
        with pytest.raises(InvalidRequestError) as refused:
            _change(client, sid, fleet__subagents=None, **change)
        assert (refused.value.status_code, refused.value.error) == (422, code)
    assert client.sessions.get(sid).metadata["session_settings"] == BLOCK
    with pytest.raises(NotFoundError):
        _change(client, "sess_missing", sampling=None)


def test_only_what_is_read_when_used_changes_during_a_turn(app: Any, client: ClioClient) -> None:
    root = _create(client, BLOCK)["id"]
    child = app.state.sessions.create(
        workspace_id=client.sessions.get(root).workspace_id, title="child", parent_session_id=root
    )
    fixed = client._request("GET", f"/v1/sessions/{root}/settings").json()["fixed_while_running"]
    assert {"tools.callers", "sampling", "limits.turn_timeout_s"} <= set(fixed)
    with app.state.turn_runner.session_change(child.id):  # a subagent is at work
        with pytest.raises(ConflictError, match="sampling cannot change while") as refused:
            _change(client, root, sampling={"seed": 1}, tools__permissions=None)
        assert refused.value.error == "session_setting_turn_running"
        assert refused.value.details["keys"] == ["sampling"]
        # The value it has already is not a change.
        answer = _change(client, root, sampling=BLOCK["sampling"], tools__permissions=None)
    assert "tools.permissions" not in answer["own"]
    assert _change(client, root, sampling=None)["settings"]["sampling"]["source"] == "server"


def test_a_script_and_the_app_change_the_same_settings(client: ClioClient, workspace: Path) -> None:
    with Reviewer(workspace=workspace).session(sampling=Sampling(seed=7)) as chat:
        chat.change(tool_policy=ToolPolicy(model=["web_search"]), sampling=None, turn_timeout=60)
        own = client._request("GET", f"/v1/sessions/{chat.id}/settings").json()["own"]
        assert own == {
            "fleet.subagents": {
                "explore": {"provider_id": "ollama", "model_id": "small"},
                "critic": "main",
            },
            "tools.callers": {"web_search": "direct"},
            "tools.permissions": {"*": "deny", "web_search": None},
            "limits.turn_timeout_s": 60,
        }
        assert chat.settings["turn_timeout"] == SettingValue(60, "run")
        assert chat.settings["sampling"].source == "server"
        with pytest.raises(TypeError, match="max_turns cannot change"):
            chat.change(max_turns=3)

        # A person changes them in the app.
        denied = {"shell_bash": "deny"}
        _change(client, chat.id, tools__permissions=denied, tools__callers=None)
        result = chat.run("hello")
        expected = SettingValue({"tools.permissions": denied}, "session")
        assert result.settings["tool_policy"] == expected == chat.settings["tool_policy"]
        assert result.settings["turn_timeout"] == SettingValue(60, "run")

    # Continued by a script that gives its own policy and says nothing of the timeout.
    with Reviewer(workspace=workspace).session(
        id=chat.id, tool_policy=ToolPolicy(deny=[shell.tools.shell_bash, "web_search"])
    ) as again:
        assert again.settings["turn_timeout"] == SettingValue(60, "session")
        assert again.settings["tool_policy"].source == "run"
    row = client._request("GET", f"/v1/sessions/{chat.id}/settings").json()
    assert set(row["own"]["tools.permissions"]) == {"shell_bash", "web_search"}
