"""Settings of one session tree: the ``settings`` block, its refusals, the two reads, and
what the Python settings send and show."""

from __future__ import annotations

import json
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

import clio.run_settings._session as session_module
import clio.running
from clio import Agent, LMStudio, Ollama, SettingValue
from clio.marketplace.default import delegation, shell
from clio.policy import All, Main, Sampling, ToolPolicy
from clio_agent.client import ClioClient, ClioOptions, InvalidRequestError, ModelUse
from clio_agent.gact.agents.tool_settings import declared_callers, declared_permission
from clio_agent.gact.fleet.child_model import choose_child_model
from clio_agent.gact.runtime.tool_permission_layers import tool_default
from clio_agent.gact.session_settings import ELIGIBLE, session_value
from clio_agent.policy import loader

pytestmark = pytest.mark.usefixtures("host_agent_executor")

BLOCK: dict[str, Any] = {
    "tools.permissions": {"shell_bash": "deny"},
    "tools.callers": {"*": "code", "web_fetch": None},
    "fleet.fast": {"provider_id": "ollama", "model_id": "small"},
    "fleet.subagents": {"explore": "main"},
    "sampling": {"temperature": 0.2, "seed": 7},
    "limits.turn_timeout_s": 1800,
    "sandbox.write": [str(Path(tempfile.gettempdir()).resolve())],
    "sandbox.env": ["CI"],
    "sandbox.network": {"allow": ["pypi.org"]},
    "hooks.mode": {"conversation": "watch", "plugins": {"lab": "off"}, "behaviors": {}},
    "hooks.turn_start": "now",
    "trust.unattended": "refuse",
}


def _create(client: ClioClient, settings: dict[str, Any], **fields: Any) -> dict[str, Any]:
    body = {"settings": settings, **fields}
    return dict(client._request("POST", "/v1/sessions", json=body).json())


def _settings(client: ClioClient, session_id: str) -> dict[str, Any]:
    answer = client._request("GET", f"/v1/sessions/{session_id}/settings").json()
    return dict(answer["settings"])


@pytest.fixture
def managed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Any]:
    """Lock configuration keys as an operator's policy file does."""

    def lock(**keys: Any) -> None:
        path = tmp_path / "policy.json"
        locked = {name.replace("__", "."): value for name, value in keys.items()}
        path.write_text(json.dumps({"locked": locked, "reason": "Set by IT"}), encoding="utf-8")
        monkeypatch.setenv("CLIO_MANAGED_POLICY_PATH", str(path))
        loader.reload_managed_policy()

    yield lock
    monkeypatch.delenv("CLIO_MANAGED_POLICY_PATH", raising=False)
    loader.reload_managed_policy()


def test_a_block_is_kept_on_the_root_and_read_by_its_children(app: Any, client: ClioClient) -> None:
    root = _create(client, BLOCK)
    assert root["metadata"]["session_settings"] == BLOCK
    child = app.state.sessions.create(
        workspace_id=root["workspace_id"], title="child", parent_session_id=root["id"]
    )
    assert "session_settings" not in child.metadata
    for key, value in BLOCK.items():
        assert session_value(key, session_id=child.id, app=app) == value

    answer = client._request("GET", f"/v1/sessions/{child.id}/settings").json()
    assert (answer["session_id"], answer["root_session_id"]) == (child.id, root["id"])
    assert set(answer["settings"]) == set(ELIGIBLE)
    assert {row["source"] for row in answer["settings"].values()} == {"session"}
    assert answer["settings"]["limits.turn_timeout_s"]["value"] == 1800
    assert answer["settings"]["fleet.fast"]["value"] == BLOCK["fleet.fast"]
    # Another session is not touched, and a session that sets nothing is told the server's.
    other = _settings(client, client.sessions.create().id)
    assert {row["source"] for row in other.values()} == {"server"}
    assert other["limits.turn_timeout_s"]["value"] == 900
    assert other == client._request("GET", "/v1/session-settings").json()["settings"]


@pytest.mark.parametrize(
    ("settings", "code", "names"),
    [
        ({"trace.backend": "file"}, "session_setting_unknown", "trace.backend"),
        ({"sampling": {"heat": 1}}, "session_setting_invalid", "heat"),
        ({"sampling": {"top_p": 3}}, "session_setting_invalid", "top_p"),
        ({"tools.callers": {"run_code": "code"}}, "session_setting_invalid", "tools.callers"),
        (
            {"fleet.fast": {"provider_id": "nope", "model_id": "x"}},
            "session_setting_invalid",
            "nope",
        ),
        (
            {"tools.permissions": {"shell_bash": "ask"}},
            "session_setting_needs_person",
            "shell_bash",
        ),
        (
            {"tools.permissions": {"run_pyton": "deny"}},
            "session_setting_tool_unknown",
            "'run_pyton' .did you mean run_python",
        ),
    ],
)
def test_a_value_that_cannot_apply_is_refused(
    client: ClioClient, settings: dict[str, Any], code: str, names: str
) -> None:
    before = len(client.sessions.list())
    with pytest.raises(InvalidRequestError, match=names) as refused:
        _create(client, settings, unattended=True)
    assert (refused.value.status_code, refused.value.error) == (422, code)
    assert len(client.sessions.list()) == before


def test_a_person_can_be_asked_and_metadata_cannot_carry_the_block(client: ClioClient) -> None:
    asking = {"tools.permissions": {"shell_bash": "ask"}}
    assert _settings(client, _create(client, asking)["id"])["tools.permissions"] == {
        "value": {"shell_bash": "ask"},
        "source": "session",
    }
    for call in (
        lambda: _create(client, {}, metadata={"session_settings": BLOCK}),
        lambda: client.sessions.update(
            client.sessions.create().id, fields={"metadata": {"session_settings": BLOCK}}
        ),
    ):
        with pytest.raises(InvalidRequestError) as refused:
            call()
        assert refused.value.error == "metadata_reserved"
    # Nor what the server writes there itself: a person's consent to a paid account is one.
    for key in ("fleet_spending_consent", "model_choice", "model_role", "memory_curator"):
        with pytest.raises(InvalidRequestError) as refused:
            _create(client, {}, metadata={key: ["openai"]})
        assert refused.value.details["keys"] == [key]


def test_an_operators_lock_wins_before_and_after_the_session(
    client: ClioClient, managed: Any
) -> None:
    earlier = _create(client, BLOCK)["id"]
    managed(limits__turn_timeout_s=60, lm__temperature=0.0)
    row = _settings(client, earlier)["limits.turn_timeout_s"]
    assert (row["value"], row["source"], row["reason"]) == (60, "managed", "Set by IT")
    for key in ("limits.turn_timeout_s", "sampling"):
        with pytest.raises(InvalidRequestError, match="Set by IT") as refused:
            _create(client, {key: BLOCK[key]})
        assert refused.value.error == "session_setting_locked"
        assert refused.value.details["key"] == key


def test_the_readers_answer_for_the_session(
    app: Any, client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("CLIO_TOOLS_PERMISSIONS", json.dumps({"web_search": "deny"}))
    strict = {"*": "deny", "fs_read_file": None, "web_search": "allow"}
    sid = _create(client, {"tools.permissions": strict})["id"]
    names = ("shell_bash", "fs_read_file", "web_search", "submit")
    # A tool the server denies stays denied, and "*" never takes away the final answer.
    assert [tool_default(app, sid, name) for name in names] == ["deny", "", "deny", ""]
    assert tool_default(app, client.sessions.create().id, "shell_bash") == ""
    shown = _settings(client, sid)["tools.permissions"]["value"]
    assert (shown["*"], shown["web_search"]) == ("deny", "deny")

    from clio_agent.gact import context

    coded = _create(client, {"tools.callers": {"*": "code"}})["id"]
    tokens = [context.set_app(app), context.set_session_id(coded)]
    try:
        assert declared_callers("fs_read_file", None, None).value == "code"
        assert declared_callers("run_python", None, None).value != "code"
        assert declared_permission("shell_bash", None).value == ""
    finally:
        for token in reversed(tokens):
            context.reset(token)


def test_a_subagents_model_comes_from_the_session_before_its_own_preference(
    app: Any, client: ClioClient
) -> None:
    app.state.provider_catalog = {
        "providers": [
            {
                "id": "ollama",
                "auth": "not_required",
                "health": "ready",
                "models": [
                    {"model_id": name, "chat_selectable": True, "availability": "available"}
                    for name in ("main-model", "small", "preferred")
                ],
            }
        ]
    }
    named = {"provider_id": "ollama", "model_id": "small"}
    root = _create(
        client,
        {"fleet.subagents": {"explore": named, "critic": "main"}},
        model={"provider_id": "ollama", "model_id": "main-model"},
    )
    parent = app.state.sessions.get(root["id"])

    class Child:
        model = {"prefers_chain": [{"model": "ollama/preferred", "source": "the plugin"}]}

    def chosen(target: str, explicit: str = "") -> tuple[str, str]:
        choice = choose_child_model(
            app, parent, Child(), explicit=explicit, same_agent=False, target=target
        )
        return choice.source, choice.ran["model_id"]

    assert chosen("explore") == ("script", "small")
    assert chosen("critic") == ("script", "main-model")
    assert chosen("planner") == ("prefers", "preferred")
    assert chosen("explore", "ollama/preferred") == ("explicit", "preferred")


class Reviewer(Agent):
    """Reviews a change."""

    banner = False
    tool_policy = ToolPolicy(deny=[shell.tools.shell_bash])
    subagent_models = {delegation.subagents.explore: Ollama("small"), "critic": Main}


@pytest.fixture
def workspace(tmp_path: Path, client: ClioClient, monkeypatch: pytest.MonkeyPatch) -> Path:
    client.options = ClioOptions(url="http://127.0.0.1:9", banner=False)
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: client)
    # No provider is signed in here, so there is none to check.
    for module in (clio.running, session_module):
        monkeypatch.setattr(
            module, "check_model", lambda *_a, **_k: ModelUse("ollama", "m", "server")
        )
    return tmp_path


def test_a_scripts_settings_reach_the_session_and_come_back_with_their_source(
    client: ClioClient, workspace: Path, capfd: pytest.CaptureFixture[str]
) -> None:
    result = Reviewer(workspace=workspace, sampling=Sampling(temperature=0.2)).run(
        "hello",
        banner=True,
        fast_model=LMStudio("tiny"),
        subagent_models={delegation.subagents.explore: Main},
    )
    kept = client.sessions.get(result.session_id).metadata["session_settings"]
    assert kept == {
        "tools.permissions": {"shell_bash": "deny"},
        "fleet.fast": {"provider_id": "lm_studio", "model_id": "tiny"},
        "fleet.subagents": {"explore": "main", "critic": "main"},
        "sampling": {"temperature": 0.2},
    }
    shown = result.settings
    assert shown["fast_model"] == SettingValue("lm_studio/tiny", "run")
    assert shown["sampling"] == SettingValue({"temperature": 0.2}, "instance")
    assert shown["subagent_models"].source == "run, class:Reviewer"
    assert shown["tool_policy"].source == "class:Reviewer"
    assert shown["turn_timeout"] == SettingValue(900, "server")
    banner = capfd.readouterr().err
    assert "denied: shell_bash" in banner and "lm_studio/tiny" in banner


@pytest.mark.parametrize(
    ("policy", "callers", "permissions"),
    [
        (ToolPolicy(model=All, code=None), {"*": "direct"}, None),
        (ToolPolicy(model=None, code=All), {"*": "code"}, None),
        (
            ToolPolicy(model=All.except_("h5_read"), code=["h5_read", "fs_read_file"]),
            {"*": "direct", "h5_read": "code", "fs_read_file": "both"},
            None,
        ),
        (
            ToolPolicy(model=["fs_read_file"], code=["h5_read"]),
            {"fs_read_file": "direct", "h5_read": "code"},
            {"*": "deny", "fs_read_file": None, "h5_read": None, "run_python": None},
        ),
        (ToolPolicy(model=None, code=None), None, {"*": "deny"}),
        (ToolPolicy(model=All, deny=["web_search"]), {"*": "direct"}, {"web_search": "deny"}),
        (ToolPolicy(), None, None),
    ],
)
def test_a_tool_policy_says_who_calls_each_tool(
    policy: ToolPolicy, callers: Any, permissions: Any
) -> None:
    wire = policy.to_settings()
    assert (wire.get("tools.callers"), wire.get("tools.permissions")) == (callers, permissions)


@pytest.mark.parametrize(
    ("make", "error", "says"),
    [
        (lambda: ToolPolicy(model="shell_bash"), TypeError, "list of tools"),
        (lambda: ToolPolicy(deny=[shell]), TypeError, "a tool is"),
        (lambda: ToolPolicy(code=All, deny=["run_code"]), ValueError, "runs that code"),
        (lambda: Sampling(seed=1.5), TypeError, "whole number"),
        (lambda: Reviewer.run("x", fast_model="ollama/x"), TypeError, "provider class"),
        (
            lambda: Reviewer.run("x", fast_model=LMStudio("x", api_base="http://a/v1")),
            ValueError,
            "environment",
        ),
        (lambda: Reviewer.run("x", subagent_models={shell: Main}), TypeError, "a key of"),
    ],
)
def test_a_wrong_value_says_what_to_write(make: Any, error: type[Exception], says: str) -> None:
    with pytest.raises(error, match=says):
        make()
