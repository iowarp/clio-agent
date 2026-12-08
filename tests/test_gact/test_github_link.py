"""The one GitHub link: every consumer reuses it, or gets a typed reason it cannot."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import pytest

from clio_agent.gact.storage import github_link, github_oauth
from clio_agent.gact.storage.github_link import (
    AGENT_GH,
    COPILOT,
    SOURCES,
    GitHubLink,
    GitHubLinkUnavailable,
    sync_agent_gh,
)
from clio_agent.gact.storage.service import StorageService
from clio_agent.runtime import github_cli_account

APP_TOKEN = "ghu_" + "a" * 36
OAUTH_TOKEN = "gho_" + "b" * 36


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> dict[str, Any]:
    """A storage service whose GitHub device flow returns ``grant`` (edit it per test)."""
    now = [1000.0]
    grant: dict[str, Any] = {
        "access_token": APP_TOKEN,
        "refresh_token": "ghr_private",
        "expires_in": 28800,
    }
    monkeypatch.setenv("CLIO_STORAGE_GITHUB_CLIENT_ID", "test-client")
    monkeypatch.delenv("GH_TOKEN", raising=False)
    monkeypatch.delenv("GITHUB_TOKEN", raising=False)
    monkeypatch.setattr(github_oauth.time, "time", lambda: now[0])
    monkeypatch.setattr(github_link, "_agent_gh_failure", None)
    gh_root = tmp_path / "gh-account"
    monkeypatch.setattr(github_cli_account, "account_config_dir", lambda: gh_root)

    def handle(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login/device/code":
            return httpx.Response(
                200,
                json={
                    "device_code": "private-device",
                    "user_code": "ABCD-EFGH",
                    "verification_uri": "https://github.com/login/device",
                    "expires_in": 900,
                    "interval": 5,
                },
            )
        return httpx.Response(200, json=grant)

    def client() -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(handle))

    begin, poll = github_oauth.begin, github_oauth.poll
    monkeypatch.setattr(github_oauth, "begin", lambda client_id: begin(client_id, client()))
    monkeypatch.setattr(
        github_oauth,
        "poll",
        lambda flow, client_id, http=None: poll(flow, client_id, http or client()),
    )
    service = StorageService(tmp_path / "data", tmp_path / "auth.json")
    return {"service": service, "grant": grant, "now": now, "gh_root": gh_root}


def _link(github: dict[str, Any]) -> GitHubLink:
    service = github["service"]
    login = service.auth.account_login(service.principal, service.store.clio_id, "github")
    assert service.auth.complete(login, service.auth.start(login)["flow_id"], "")
    return GitHubLink.of(service)


def test_not_linked_is_one_typed_reason_for_every_consumer(github: dict[str, Any]) -> None:
    link = GitHubLink.of(github["service"])
    wire = link.wire()
    assert wire["linked"] is False
    assert wire["link_step"] == {"method": "POST", "path": "/v1/storage/accounts/github/auth/start"}
    for consumer in (COPILOT, SOURCES, AGENT_GH):
        row = wire["consumers"][consumer]
        assert row["usable"] is False
        assert row["reason"] == "github_not_linked"
        assert "Link GitHub once" in row["message"]
        assert row["link_step"] == wire["link_step"]
    with pytest.raises(GitHubLinkUnavailable) as caught:
        link.credential(COPILOT)
    assert caught.value.reason == "github_not_linked"
    assert isinstance(caught.value, PermissionError)


def test_an_app_link_is_reused_by_copilot_sources_and_the_agents_gh(
    github: dict[str, Any],
) -> None:
    link = _link(github)
    wire = link.wire()
    assert wire["linked"] is True
    assert all(row["usable"] for row in wire["consumers"].values())
    assert wire["consumers"][SOURCES]["token_kind"] == "github_app_user"
    assert "CLIO GitHub App is installed on" in wire["consumers"][AGENT_GH]["access_limit"]
    assert wire["consumers"][COPILOT]["access_limit"] is None
    assert APP_TOKEN not in str(wire)
    assert link.credential(COPILOT) == (APP_TOKEN, 28800)


def test_an_oauth_link_without_repo_scope_names_the_missing_access(
    github: dict[str, Any],
) -> None:
    github["grant"].update(access_token=OAUTH_TOKEN, scope="read:user")
    link = _link(github)
    sources = link.status(SOURCES)
    assert (sources.usable, sources.reason, sources.missing_access) == (
        False,
        "github_access_missing",
        ("repo",),
    )
    assert "'repo'" in sources.message and "Link GitHub again" in sources.message
    agent = link.status(AGENT_GH)
    assert agent.missing_access == ("repo", "read:org")
    # Copilot needs no OAuth scope, so the same link still serves it.
    assert link.status(COPILOT).usable
    assert link.denied_message() == sources.message


def test_implied_scopes_count_and_an_unrecorded_grant_is_said_plainly(
    github: dict[str, Any],
) -> None:
    github["grant"].update(access_token=OAUTH_TOKEN, scope="repo,admin:org")
    assert _link(github).status(AGENT_GH).usable

    github["grant"].pop("scope")
    github["grant"]["access_token"] = "gho_" + "c" * 36
    github["now"][0] += 1  # the newer link is the one in use
    unrecorded = _link(github).status(SOURCES)
    assert (unrecorded.usable, unrecorded.reason) == (False, "github_access_unrecorded")


def test_an_expired_link_is_reported_not_used(github: dict[str, Any]) -> None:
    github["grant"].pop("refresh_token")
    github["grant"]["expires_in"] = 60
    link = _link(github)
    github["now"][0] += 120
    status = link.status(SOURCES)
    assert (status.usable, status.reason) == (False, "github_link_expired")


def test_a_host_gh_token_is_reported_for_the_agents_gh(
    github: dict[str, Any], monkeypatch: pytest.MonkeyPatch
) -> None:
    link = _link(github)
    monkeypatch.setenv("GITHUB_TOKEN", "host-token")
    status = link.status(AGENT_GH)
    assert (status.usable, status.reason) == (False, "github_cli_host_token")
    assert "GITHUB_TOKEN" in status.message
    assert link.status(SOURCES).usable


def test_the_agents_gh_account_follows_the_link(github: dict[str, Any]) -> None:
    gh_root: Path = github["gh_root"]
    assert sync_agent_gh(GitHubLink.of(github["service"]), refresh_within=600).reason == (
        "github_not_linked"
    )
    assert github_cli_account.linked_config_dir() is None

    link = _link(github)
    assert sync_agent_gh(link, refresh_within=600).usable
    hosts = (gh_root / "hosts.yml").read_text(encoding="utf-8")
    assert f'oauth_token: "{APP_TOKEN}"' in hosts
    assert "ghr_private" not in hosts  # never the refresh token
    assert (gh_root / "config.yml").read_text(encoding="utf-8") == 'version: "1"\n'
    assert github_cli_account.linked_config_dir() == gh_root

    service = github["service"]
    service.auth.sign_out(service.principal, service.store.clio_id, "github")
    assert sync_agent_gh(link, refresh_within=600).reason == "github_not_linked"
    assert not (gh_root / "hosts.yml").exists()
    assert github_cli_account.linked_config_dir() is None


def test_an_oauth_link_lacking_scopes_is_not_given_to_the_agents_gh(
    github: dict[str, Any],
) -> None:
    github["grant"].update(access_token=OAUTH_TOKEN, scope="repo")
    status = sync_agent_gh(_link(github), refresh_within=600)
    assert (status.reason, status.missing_access) == ("github_access_missing", ("read:org",))
    assert github_cli_account.linked_config_dir() is None


def test_the_gh_hosts_file_only_holds_github_token_formats() -> None:
    with pytest.raises(ValueError, match="token format"):
        github_cli_account.hosts_document('x"\n  injected: true')
    with pytest.raises(ValueError, match="GitHub login"):
        github_cli_account.hosts_document(APP_TOKEN, "user@example.org")
    assert 'user: "octo-cat"' in github_cli_account.hosts_document(APP_TOKEN, "octo-cat")


def test_the_device_grant_records_the_scope_github_returned() -> None:
    assert github_oauth.token_bundle({"access_token": OAUTH_TOKEN, "scope": "repo"})["scope"] == (
        "repo"
    )
    assert "scope" not in github_oauth.token_bundle({"access_token": APP_TOKEN})
