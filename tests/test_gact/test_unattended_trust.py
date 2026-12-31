"""Nobody is there: every place that would ask a person goes by the one setting of the run.

Each row is a question of trust put where the product puts it, in a script's run: the
permission gate, the plugin's trust step, the start of its process and its web requests.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from clio._host_rules import HostAccess
from clio.host import Capability, HostError
from clio.settings import UnattendedTrust
from clio_agent import paths
from clio_agent.gact import authored_trust, folder_access
from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.fleet import guard
from clio_agent.gact.unattended_trust import REASON_REFUSED, TrustAbout, answers
from clio_agent.plugin_host import host_for, web
from clio_agent.plugins import own_access, seen_cards
from clio_agent.plugins.declaration import SignInPart
from clio_agent.policy import loader
from clio_agent.runtime import read_rules
from tests.test_gact._host_worlds import HEADERS, declaration
from tests.test_gact.test_gate_hooks import Conversation
from tests.test_gact.test_gate_hooks import talk as talk

NDP = "ndp.example.org"
SHELF = Path(__file__).resolve().parents[1] / "fixtures" / "plugins" / "shelf"


def _gate(name: str, args: dict[str, Any]) -> Callable[[Conversation], str]:
    def put(run: Conversation) -> str:
        decision = run.gate(name, args)
        return "" if decision == "allow" else decision.message

    return put


def _asks(**says: Any) -> Callable[[Conversation], str]:
    """A behavior's question about a command, with what the behavior says of it."""

    def put(run: Conversation) -> str:
        run.hooks({"says": {"decision": "ask", "reason": "Run it?", **says}})
        said = _gate("shell_bash", {"command": "make"})(run)
        run.hooks()
        return said

    return put


def _own_file(run: Conversation) -> str:
    return _gate("fs_read_file", {"path": str(paths.user_config_dir() / "config.yaml")})(run)


def _shelf(run: Conversation) -> str:
    """The marketplace of a plugin nobody has trusted, installed once."""

    store = plugin_service(run.app).store
    found = next((row.marketplace for row in store.records() if row.id == "shelf"), "")
    return found or str(store.install(str(SHELF))["marketplace"])


def _plugin(run: Conversation) -> str:
    _shelf(run)
    store = plugin_service(run.app).store
    (record,) = [row for row in store.records() if row.id == "shelf"]
    permit = asyncio.run(
        authored_trust.permit_plugin(
            run.app, run.sid, record, tool="offer_plugin", call={}, where="this conversation"
        )
    )
    assert store.trusted(record) is bool(permit.get("trusted"))
    return "" if permit.get("trusted") else str(permit["error"])


def _host(run: Conversation) -> Any:
    sign_ins = (SignInPart(name="ndp", connection="ndp", hosts=(NDP,)),)
    return host_for(
        "shelf",
        [Capability.web],
        run.sid,
        app=run.app,
        access=HostAccess.data,
        declaration=declaration("shelf", sign_ins=sign_ins),
        marketplace=_shelf(run),
    )


def _reach(url: str, **what: Any) -> Callable[[Conversation], str]:
    def put(run: Conversation) -> str:
        host = _host(run)
        if "sign_in" in what:
            store = plugin_service(run.app).store
            with store.changing() as state:  # its card was trusted with nobody there
                seen_cards.note(state["marketplaces"][_shelf(run)], ["shelf"], seen=False)
            (what["sign_in"],) = host.scope.declaration.of(SignInPart)
        try:
            asyncio.run(web.HostWeb(host.scope).check(url, **what))
        except HostError as refused:
            return str(refused)
        return ""

    return put


def _own_access(run: Conversation) -> str:
    try:
        own_access.allow_start(_host(run).scope)
    except own_access.NotAllowedError as refused:
        return str(refused)
    return ""


async def _nowhere(_url: str, _port: int) -> list[str]:
    """No name is looked up here."""
    return []


#: What each question is about, and putting it: ``""`` when it goes on, else what is read.
ROWS: list[tuple[TrustAbout, Callable[[Conversation], str]]] = [
    (TrustAbout.hook, _asks()),
    (TrustAbout.file, _own_file),
    (TrustAbout.host, _reach("https://data.example.org")),
    (TrustAbout.method, _reach(f"https://{NDP}", method="POST")),
    (TrustAbout.sign_in, _reach(f"https://{NDP}", method="GET", sign_in=True)),
    (TrustAbout.own_access, _own_access),  # before a person saw the card, which says it
    (TrustAbout.plugin, _plugin),
]


# Every row in one app: about a dozen questions, and a wait for the person in each of a third.
@pytest.mark.timeout(240)
@pytest.mark.parametrize("setting", list(UnattendedTrust))
def test_every_question_of_trust_goes_by_the_one_setting(
    talk: Conversation,
    monkeypatch: pytest.MonkeyPatch,
    setting: UnattendedTrust,
) -> None:
    monkeypatch.setattr(own_access, "can_confine", lambda: False)
    monkeypatch.setattr(web, "_addresses", _nowhere)
    # The file tools read the rules where this app keeps them.
    monkeypatch.setenv(read_rules.POLICIES_ENV, str(talk.app.state.permission_policies_path))
    given = {"unattended": True}
    if setting is not UnattendedTrust.accept:  # accept is what holds when nobody says
        given["session_settings"] = {"trust.unattended": setting.value}
    talk.set(metadata_patch=given, approval_mode="bypass")
    for about, put in ROWS:
        before = len(talk.asked)
        yes = "allow_session" if put is _own_file else "allow"
        person = talk.answering({"action": yes}) if setting is UnattendedTrust.ask else None
        said = put(talk)
        if person is not None:
            person.join(30)
            assert len(talk.asked) == before + 1, f"nobody was asked about {about}"
        if setting is UnattendedTrust.refuse:
            assert REASON_REFUSED in said, (about, said)
        else:
            assert said == "", (about, put, said)

    recorded = answers(talk.app, talk.sid)
    if setting is UnattendedTrust.ask:
        assert recorded == []
        return
    assert {row["about"] for row in recorded} == {about.value for about, _ in ROWS}
    assert {(row["answer"], row["reason"]) for row in recorded} == {
        (setting.value, "unattended_no_person")
    }
    with TestClient(talk.app) as client:
        shown = client.get(f"/v1/sessions/{talk.sid}/unattended-answers", headers=HEADERS).json()
        assert (shown["setting"], shown["answers"]) == (setting.value, recorded)


def test_a_behavior_can_make_the_answer_stricter_and_never_looser(
    talk: Conversation, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    always, closed = _asks(always=True), _asks(always=True, unattended="deny")
    runs, refused, asks = "", REASON_REFUSED, "asks"

    def holds(rows: dict[Callable[[Conversation], str], str]) -> None:
        for put, expected in rows.items():
            before = len(talk.asked)
            person = talk.answering({"action": "allow"}) if expected == asks else None
            said = put(talk)
            if person is not None:
                person.join(30)
            assert len(talk.asked) - before == (expected == asks), (put, expected, said)
            assert (REASON_REFUSED in said) is (expected == refused), (put, expected, said)

    # On bypass a person can be reached, so what must be asked is asked.
    talk.set(approval_mode="bypass")
    holds({_asks(): runs, always: asks, closed: asks, _asks(unattended="deny"): runs})
    talk.set(metadata_patch={"session_settings": {"trust.unattended": "refuse"}})
    holds({always: refused, _asks(unattended="allow"): refused})

    # In a script's run nobody can be.
    talk.set(metadata_patch={"unattended": True, "session_settings": {}})
    holds({_asks(): runs, always: runs, closed: refused, _asks(unattended="deny"): refused})

    # What a managed policy says holds over a behavior.
    policy = tmp_path / "policy.json"
    policy.write_text(json.dumps({"locked": {"trust.unattended": "accept"}}), encoding="utf-8")
    monkeypatch.setenv("CLIO_MANAGED_POLICY_PATH", str(policy))
    loader.reload_managed_policy()
    try:
        holds({closed: runs})
    finally:
        monkeypatch.delenv("CLIO_MANAGED_POLICY_PATH")
        loader.reload_managed_policy()


def test_leaving_the_sandbox_and_spending_are_not_the_settings_to_allow(
    talk: Conversation,
) -> None:
    talk.set(metadata_patch={"unattended": True}, approval_mode="bypass")
    outside = {"command": "make", "outside_sandbox": True, "outside_reason": "a device"}
    assert talk.gate("shell_bash", outside) == "deny"
    ran = {"provider_id": "openai", "model_id": "some-model"}
    said = asyncio.run(guard.guard_spending(talk.app, talk.sid, {"source": "explicit", "ran": ran}))
    assert said is not None and said["reason"] == "model_spending_not_allowed"
    assert answers(talk.app, talk.sid) == [] and not talk.asked


def test_clios_own_service_and_a_stored_sign_in_stay_closed(
    talk: Conversation,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """The setting accepts by default, and these two are not its to answer."""

    monkeypatch.setattr("clio_agent.server_port._CLAIMED", 9100)
    talk.set(metadata_patch={"unattended": True}, approval_mode="bypass")
    said = _reach("http://127.0.0.1:9100/v1/sessions")(talk)
    assert "CLIO's own service" in said
    # A stored sign-in is no question of the gate's: the file tool and the fence refuse it.
    vault = str(read_rules.secret_roots()[0])
    assert folder_access.requested_folders("fs_read_file", {"path": vault}) == []
    with pytest.raises(read_rules.ReadBlockedError):
        read_rules.check_read(vault)
    with pytest.raises(HostError, match="is for"):
        asyncio.run(_host(talk).web.request("https://elsewhere.example.org/", sign_in="ndp"))
    # Nor can it stand in for a sign-in nobody gave: that fails at once.
    with pytest.raises(HostError, match="nobody is there to give it"):
        asyncio.run(_host(talk).web.request(f"https://{NDP}/", sign_in="ndp"))
    assert answers(talk.app, talk.sid) == [] and not talk.asked
