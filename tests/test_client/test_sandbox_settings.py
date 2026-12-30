"""A run's sandbox: what a script writes, what a session keeps, and which hosts it reaches."""

from __future__ import annotations

from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import pytest

import clio.running
from clio import Agent
from clio.sandbox import Host, Network, Sandbox
from clio_agent import paths
from clio_agent.client import ClioClient, ClioOptions, InvalidRequestError, ModelUse
from clio_agent.gact import run_network
from clio_agent.gact.browser import host_gate
from clio_agent.gact.runtime.grants import install_egress_gate
from clio_agent.gact.session_settings import session_value
from clio_agent.policy import loader
from clio_agent.runtime import egress_origin, net_refusals
from clio_agent.runtime.command_environment import command_environ
from clio_agent.runtime.net_chokepoint import EgressRecord, set_egress_gate
from clio_agent.runtime.sandbox_roots import PROFILE_FLEET, PROFILE_SHELL, effective_write_roots
from clio_agent.tools.caller_scope import tool_caller_context
from clio_agent.tools.file_policy import FileAccessPolicy

pytestmark = pytest.mark.usefixtures("host_agent_executor")


def _create(client: ClioClient, settings: dict[str, Any], **fields: Any) -> dict[str, Any]:
    body = {"settings": settings, **fields}
    return dict(client._request("POST", "/v1/sessions", json=body).json())


def _refusal(client: ClioClient, settings: dict[str, Any]) -> tuple[str, str]:
    with pytest.raises(InvalidRequestError) as refused:
        _create(client, settings, unattended=True)
    assert refused.value.status_code == 422
    return str(refused.value.error), str(refused.value)


def test_a_runs_folders_hold_for_its_tree_and_not_for_shared_servers(
    app: Any, client: ClioClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact import context

    # Temp is writable for every command, so the folder has to be elsewhere to tell.
    monkeypatch.setenv("CLIO_ALLOWED_ROOTS", str(tmp_path / "allowed"))
    monkeypatch.setenv("CLIO_ALLOW_SYSTEM_TEMP", "false")
    cache = tmp_path / "cache"
    root = _create(client, {"sandbox.write": [str(cache)]})
    assert root["metadata"]["session_settings"] == {"sandbox.write": [str(cache.resolve())]}
    assert cache.is_dir()  # a fence rules only on folders that exist
    child = app.state.sessions.create(
        workspace_id=root["workspace_id"], title="child", parent_session_id=root["id"]
    )
    assert session_value("sandbox.write", session_id=child.id, app=app) == [str(cache.resolve())]

    def has(session_id: str, territory: Callable[[], tuple[Path, ...]]) -> bool:
        tokens = [context.set_app(app), context.set_session_id(session_id)]
        try:
            return cache.resolve() in territory()
        finally:
            for token in reversed(tokens):
                context.reset(token)

    other = client.sessions.create().id
    for session_id, expected in ((child.id, True), (other, False)):
        assert has(session_id, lambda: FileAccessPolicy.from_env().allowed_roots) is expected
        assert has(session_id, lambda: effective_write_roots(PROFILE_SHELL)) is expected
        assert has(session_id, lambda: effective_write_roots(PROFILE_FLEET)) is False


@pytest.mark.parametrize(
    ("settings", "names"),
    [
        ({"sandbox.write": ["build"]}, "relative"),
        ({"sandbox.write": "/srv/x"}, "list of folders"),
        ({"sandbox.env": ["*"]}, "everything"),
        ({"sandbox.env": ["CLIO_SECRET_TOKEN"]}, "CLIO's own"),
        ({"sandbox.env": ["CI=1"]}, "CI=1"),
        ({"sandbox.network": {"allow": ["https://pypi.org/simple"]}}, "host alone"),
        ({"sandbox.network": {"deny": []}}, "allow"),
    ],
)
def test_a_part_that_cannot_apply_is_refused(
    client: ClioClient, settings: dict[str, Any], names: str
) -> None:
    code, message = _refusal(client, settings)
    assert code == "session_setting_invalid" and names in message


def test_what_an_operator_or_a_person_keeps_from_agents_is_refused(
    app: Any, client: ClioClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    code, message = _refusal(client, {"sandbox.write": [str(paths.user_config_dir())]})
    assert code == "session_setting_invalid" and "CLIO keeps its own settings" in message

    kept = tmp_path / "kept"
    rule = {"kind": "fs_root", "scope": "workspace", "path_pattern": str(kept), "action": "deny"}
    app.state.permission_policies.append(rule)
    code, message = _refusal(client, {"sandbox.write": [str(kept)]})
    assert code == "session_setting_locked" and str(kept) in message

    policy = tmp_path / "policy.json"
    policy.write_text(
        '{"locked": {"sandbox.network": {"allow": []}, "tools.file_policy.allowed_roots": "/x"},'
        ' "reason": "Set by IT"}',
        encoding="utf-8",
    )
    monkeypatch.setenv("CLIO_MANAGED_POLICY_PATH", str(policy))
    loader.reload_managed_policy()
    try:
        for settings in (
            {"sandbox.network": {"allow": ["pypi.org"]}},
            {"sandbox.write": [str(tmp_path / "more")]},
        ):
            code, message = _refusal(client, settings)
            assert code == "session_setting_locked" and "Set by IT" in message
    finally:
        monkeypatch.delenv("CLIO_MANAGED_POLICY_PATH")
        loader.reload_managed_policy()


def test_a_command_sees_no_credential_and_only_what_a_run_lists() -> None:
    server = {
        "PATH": "/bin",
        "HOME": "/home/me",
        "CI": "1",
        "SLURM_JOB_ID": "7",
        "EDITOR": "vi",
        "ANTHROPIC_API_KEY": "sk-a",
        "AWS_SECRET_ACCESS_KEY": "aws",
        "CLIO_AUTH_TOKEN": "t",
        "CLIO_SECRET_X": "s",
    }
    default = command_environ(None, source=server)
    assert set(server) - set(default) == {"ANTHROPIC_API_KEY", "CLIO_AUTH_TOKEN", "CLIO_SECRET_X"}
    assert "AWS_SECRET_ACCESS_KEY" not in command_environ(None, script=True, source=server)
    assert set(command_environ([], source=server)) == {"PATH", "HOME"}
    listed = command_environ(["CI", "SLURM_*", "*_KEY"], source=server)
    assert set(listed) == {"PATH", "HOME", "CI", "SLURM_JOB_ID", "AWS_SECRET_ACCESS_KEY"}
    assert command_environ(["ANTHROPIC_API_KEY"], source=server)["ANTHROPIC_API_KEY"] == "sk-a"


# --------------------------------------------------------------------------- #
# the network
# --------------------------------------------------------------------------- #


@pytest.fixture
def gate(app: Any) -> Iterator[Callable[..., Any]]:
    """The proxy's question for a program of ``sessions``, answered by the running server."""

    decide = install_egress_gate(app)
    assert decide is not None

    def ask(session: dict[str, Any], host: str, port: int = 443, network: str = "") -> Any:
        egress_origin.opened(f"child_{session['id']}", session["id"], session["id"])
        workspace = app.state.workspaces.get(session["workspace_id"])
        record = EgressRecord(
            child_id=f"child_{session['id']}",
            host=host,
            port=port,
            resolved_ip="",
            transport="connect",
            mechanism="",
            workspace_root=str(workspace.root_path),
            at="",
            network=network,
        )
        decision = decide(record)
        return getattr(decision, "reason", "") or str(decision)

    yield ask
    set_egress_gate(None)


def _rule(app: Any, host: str, action: str, workspace_id: str) -> None:
    app.state.permission_policies.append(
        {
            "kind": "domain",
            "scope": "workspace",
            "scope_id": workspace_id,
            "host_pattern": host,
            "action": action,
        }
    )


def test_a_run_reaches_the_hosts_it_lists_and_never_waits_for_a_person(
    app: Any, client: ClioClient, tmp_path: Path, gate: Callable[..., Any]
) -> None:
    workspace = client.workspaces.create(name="net", root_path=str(tmp_path / "net")).id
    listing = {"sandbox.network": {"allow": ["pypi.org", "*.example.org", "git.test:22"]}}
    listed = _create(client, listing, unattended=True, workspace_id=workspace)
    refuses = {"trust.unattended": "refuse"}
    plain = _create(client, refuses, unattended=True, workspace_id=workspace)
    accepts = _create(client, {}, unattended=True, workspace_id=workspace)
    no, person_says_no = "egress_not_allowed", "policy_deny"
    for host, port, answer in (
        ("pypi.org", 443, "allow"),
        ("PyPI.org", 80, "allow"),
        ("data.example.org", 443, "allow"),
        ("example.org", 443, no),
        ("git.test", 22, "allow"),
        ("git.test", 443, no),
        ("evil.test", 443, no),
    ):
        assert gate(listed, host, port) == answer, host
    # Without a list the workspace decides: open, and a private address goes by the setting for
    # when nobody is there.
    assert gate(plain, "evil.test") == "allow"
    assert gate(plain, "intranet.test", network="private") == no
    assert gate(accepts, "intranet.test", network="private") == "allow"
    assert gate(listed, "data.example.org", network="private") == "allow"
    # A page of the browser is decided the same way; what is left to ask goes by the setting.
    assert host_gate.decision_for(app, plain["id"], "evil.test") == "allow"
    assert host_gate.decision_for(app, plain["id"], "localhost") == ""
    assert run_network.answer_alone(app, plain["id"], "localhost", 80) == "deny"
    assert host_gate.decision_for(app, listed["id"], "evil.test") == "deny"

    # A workspace that asks about unknown hosts: the list answers, else it is a refusal.
    app.state.workspaces.get(workspace).config["network_deny_mode"] = True
    assert gate(listed, "pypi.org") == "allow"
    assert gate(plain, "pypi.org") == no
    assert gate(accepts, "pypi.org") == "allow"
    assert host_gate.decision_for(app, plain["id"], "pypi.org") == ""

    # The list never lifts a person's rule.
    _rule(app, "pypi.org", "deny", workspace)
    _rule(app, "data.example.org", "ask", workspace)
    assert gate(listed, "pypi.org") == person_says_no
    assert gate(listed, "data.example.org") == "allow"
    assert not app.state.permissions


def test_a_shared_servers_connection_keeps_to_every_callers_list(
    client: ClioClient, tmp_path: Path, gate: Callable[..., Any]
) -> None:
    workspace = client.workspaces.create(name="shared", root_path=str(tmp_path / "s")).id
    listing = {"sandbox.network": {"allow": ["pypi.org"]}}
    listed = _create(client, listing, unattended=True, workspace_id=workspace)
    # Another conversation launched the server, so on its own the connection is that one's.
    other = _create(client, {}, workspace_id=workspace)
    assert gate(other, "evil.test") == "allow"
    with tool_caller_context(listed["id"], listed["id"]), net_refusals.watching():
        net_refusals.join(f"child_{other['id']}", label="the shared server")
        assert gate(other, "evil.test") == "egress_not_allowed"
        assert gate(other, "pypi.org") == "allow"
    assert gate(other, "evil.test") == "allow"


# --------------------------------------------------------------------------- #
# what a script writes
# --------------------------------------------------------------------------- #


class Builder(Agent):
    """Builds the project."""

    banner = False


def test_each_part_comes_from_the_nearest_layer_and_is_shown_with_its_source(
    client: ClioClient, tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capfd: Any
) -> None:
    cache = tmp_path / "cache"
    monkeypatch.setattr(clio.running, "shared_client", lambda *_a, **_k: client)
    monkeypatch.setattr(clio.running, "check_model", lambda *_a, **_k: ModelUse("m", "m", "server"))
    client.options = ClioOptions(url="http://127.0.0.1:9", banner=False)
    Builder.sandbox = Sandbox(write=[cache], network=Network(allow=["pypi.org"]))  # type: ignore[attr-defined]
    agent = Builder(workspace=tmp_path, sandbox=Sandbox(env=["CI"], network=Network.none()))
    result = agent.run("hello", banner=True)

    assert client.sessions.get(result.session_id).metadata["session_settings"] == {
        "sandbox.write": [str(cache.resolve())],
        "sandbox.env": ["CI"],
        "sandbox.network": {"allow": []},
    }
    shown = result.settings["sandbox"]
    assert shown.source == "instance, class:Builder"
    assert shown.value["write"] == [str(cache.resolve())] and shown.value["env"] == ["CI"]
    assert shown.value["network"]["allow"] == []
    assert isinstance(shown.value["network"]["enforced"], bool)
    assert shown.value["sources"]["state"] == "server"
    banner = capfd.readouterr().err
    assert str(cache) in banner and "network" in banner

    with pytest.raises(ValueError, match="can only be set when a session is made"):
        agent.session(id=result.session_id, sandbox=Sandbox(env=[]))


@pytest.mark.parametrize(
    ("make", "error", "says"),
    [
        (lambda: Sandbox(write=["build"]), ValueError, "relative"),
        (lambda: Sandbox(write="/tmp"), TypeError, "a list"),
        (lambda: Sandbox(env={"CI": "1"}), TypeError, "a list"),
        (lambda: Sandbox(env=["CI=1"]), ValueError, "names of variables"),
        (lambda: Sandbox(network=["pypi.org"]), TypeError, "Network"),
        (lambda: Network(allow="pypi.org"), TypeError, "list of hosts"),
        (lambda: Network(allow=["https://pypi.org"]), ValueError, "host's name"),
        (lambda: Network.allow(), ValueError, "Network.none"),
        (lambda: Host("pypi.org", port=0), ValueError, "65535"),
        (lambda: Builder.run("x", sandbox="off"), TypeError, "Sandbox"),
    ],
)
def test_a_wrong_value_says_what_to_write(make: Any, error: type[Exception], says: str) -> None:
    with pytest.raises(error, match=says):
        make()


def test_a_host_is_written_as_text_or_with_its_port() -> None:
    network = Network.allow("github.com:22", Host("[::1]".strip("[]"), port=8080), "::1")
    assert [str(host) for host in network.hosts] == ["github.com:22", "[::1]:8080", "::1"]
