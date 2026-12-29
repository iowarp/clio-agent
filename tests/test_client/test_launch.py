"""Launch settings from a script: which server gets them, and which refuses them."""

from __future__ import annotations

import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest

from clio.marketplace.default import StandardAgent
from clio_agent.client import ClioClient, ClioOptions
from clio_agent.client import connection as conn
from clio_agent.client.connection import SettingRefused
from clio_agent.client.deploy import Local, Telemetry
from clio_agent.client.inprocess import StreamingASGITransport
from clio_agent.client.secret import Secret
from clio_agent.gact import attached_clients


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"linger": 60, "isolated": True}, "leave linger= out"),
        ({"linger": 60, "in_process": True}, "leave linger= out"),
        ({"linger": 60, "launch": False}, "leave launch=False out"),
        ({"linger": 0}, "more than 0"),
        ({"settings": {"gact.port": 1}}, "port="),
        (
            {"settings": {"telemetry.enabled": False}, "telemetry": Telemetry("https://o.example")},
            "different values",
        ),
    ],
)
def test_a_contradiction_fails_where_it_is_written(kwargs: dict[str, Any], message: str) -> None:
    with pytest.raises(ValueError, match=message):
        Local(**kwargs)


def test_targets_are_one_server_when_their_launch_settings_are_the_same() -> None:
    fast = Local(settings={"limits.lm_call_s": 60})
    assert fast == Local(settings={"limits.lm_call_s": 60}) and hash(fast) == hash(
        Local(settings={"limits.lm_call_s": 60})
    )
    assert fast != Local(settings={"limits.lm_call_s": 90}) and fast != Local()
    traced = Local(telemetry=Telemetry("https://o.example", headers={"x-key": "sk-hidden"}))
    assert traced != Local(telemetry=Telemetry("https://o.example", headers={"x-key": "other"}))
    assert "sk-hidden" not in repr(traced)
    # Neither goes to the person's own server on CLIO's port.
    client = ClioClient(on=fast)
    other = ClioClient(on=Local(settings={"limits.lm_call_s": 90}))
    default = ClioClient(on=Local())
    assert len({c.options.base_url for c in (client, other, default)}) == 3
    for made in (client, other, default):
        made.close()
    with pytest.raises(TypeError, match="Secret"):
        Local(settings={"lm.api_key": Secret("sk-hidden")})


@pytest.fixture()
def running(
    transport: StreamingASGITransport, monkeypatch: pytest.MonkeyPatch
) -> Iterator[httpx.Client]:
    """The real application, on a port this script did not start it on."""

    monkeypatch.setattr(conn, "_answers", lambda *_a: True)
    with httpx.Client(base_url="http://127.0.0.1:9", transport=transport) as http:
        yield http


def _attach(http: httpx.Client, settings: dict[str, Any]) -> conn.Connection:
    options = ClioOptions(url="http://127.0.0.1:9")
    return conn.open_connection(options, http, on=Local(port=9, settings=settings))


def test_a_server_this_script_did_not_start_refuses_what_it_does_not_have(
    running: httpx.Client,
) -> None:
    rows = running.get("/v1/settings/runtime").json()["settings"]
    held = next(row for row in rows if row["kind"] == "integer")
    connection = _attach(running, {held["key"]: held["value"]})  # it has that value already
    conn.close_connection(connection, running)

    with pytest.raises(SettingRefused) as other:
        _attach(running, {held["key"]: held["value"] + 1})
    assert f"its {held['key']} is {held['value']!r}" in str(other.value)
    with pytest.raises(SettingRefused, match="cannot be read"):
        _attach(running, {"no.route.shows.this": 1})
    # A refused script leaves nothing behind.
    assert running.get("/v1/server/clients").json()["attached"] == 0


def test_an_agents_refusal_names_the_agent_and_its_setting(
    transport: StreamingASGITransport, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.client import client as client_module
    from clio_agent.client import launch
    from clio_agent.client.deploy import Remote

    monkeypatch.setattr(conn, "_answers", lambda *_a: True)
    monkeypatch.setattr(launch, "_value_on", lambda *_a: (True, True))  # its fence is on
    make = httpx.Client
    monkeypatch.setattr(
        client_module.httpx, "Client", lambda **kwargs: make(**{**kwargs, "transport": transport})
    )

    class Builder(StandardAgent):
        """Builds things."""

    builder = Builder(on=Remote("http://127.0.0.1:9"), sandbox=False)
    with pytest.raises(SettingRefused) as refused:
        builder.run("Build it.")
    text = str(refused.value)
    assert text.startswith("Builder asks for sandbox=False. The CLIO server at http://127.0.0.1:9")
    assert "its sandbox is on" in text and "on=Local()" in text


def test_a_lingering_server_waits_for_the_next_script_then_stops(
    running: httpx.Client, app: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.gact import desktop_lifecycle

    stops: list[str] = []
    monkeypatch.setattr(
        desktop_lifecycle, "request_managed_shutdown", lambda _app, why: stops.append(why)
    )
    monkeypatch.setenv(attached_clients.STOP_WITH_LAST_CLIENT_ENV, "1")
    monkeypatch.setenv(attached_clients.LINGER_ENV, "1")

    first = _attach(running, {})
    assert first.script_started  # what a later script learns of it
    assert conn.close_connection(first, running)["lingers_s"] == 1
    second = _attach(running, {})
    time.sleep(1.5)
    assert stops == []  # a client came back in time
    running.post("/v1/server/clients", json={"kind": "desktop"})
    assert running.get("/v1/server/clients").json()["script_started"] is False
    for row in running.get("/v1/server/clients").json()["clients"]:
        running.delete(f"/v1/server/clients/{row['client_id']}")
    second.client_id = None
    time.sleep(1.5)
    assert stops == ["serve"]


def test_a_client_on_another_machine_is_counted_while_it_renews_its_lease(
    running: httpx.Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(attached_clients, "LEASE_S", 1.0)
    monkeypatch.setattr(attached_clients, "PRUNE_INTERVAL_S", 0.1)

    here = _attach(running, {})  # this process: watched by its id, it holds no lease
    remote = running.post("/v1/server/clients", json={"kind": "sdk"}).json()
    assert remote["lease_s"] == 1.0
    renew = f"/v1/server/clients/{remote['client_id']}/renew"
    for _ in range(4):
        time.sleep(0.4)
        assert running.post(renew).json() == {"lease_s": 1.0}
    assert running.get("/v1/server/clients").json()["attached"] == 2

    time.sleep(1.5)  # it vanished
    left = running.get("/v1/server/clients").json()
    assert [row["client_id"] for row in left["clients"]] == [here.client_id]
    assert running.post(renew).status_code == 404

    # The client renews it by itself, for as long as it is open.
    held = conn.Connection("http://127.0.0.1:9", started=False)
    conn.hold(held, running, running.post("/v1/server/clients", json={"kind": "sdk"}).json())
    time.sleep(2.5)
    assert running.get("/v1/server/clients").json()["attached"] == 2
    conn.close_connection(held, running)
    assert running.get("/v1/server/clients").json()["attached"] == 1
    conn.close_connection(here, running)
