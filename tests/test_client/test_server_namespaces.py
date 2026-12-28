"""The client's namespaces against the real application: what a script reads back.

Each namespace is a class that takes a client, so these drive the classes themselves.
"""

from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

import pytest

from clio_agent.client import (
    ClioClient,
    ConflictError,
    InvalidRequestError,
    NotFoundError,
    Secret,
    TaskOrder,
)
from clio_agent.client.api import request
from clio_agent.client.api.auth import Auth
from clio_agent.client.api.models import Models
from clio_agent.client.api.plugins import Agents, Marketplaces, Plugins
from clio_agent.client.api.schedules import Schedules
from clio_agent.client.api.sessions import Sessions
from clio_agent.client.api.sources import Sources
from clio_agent.client.api.tasks import TaskRefused, Tasks

pytestmark = pytest.mark.usefixtures("host_agent_executor")


def _settled(tasks: Tasks, session_id: str) -> Any:
    """The session's first turn, once it has ended."""

    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        found = tasks.query(session_id)
        if found:
            assert tasks.wait(session_id, found[0].handle, timeout=30).timed_out is False
            return tasks.query(session_id)[0]
        time.sleep(0.05)
    raise TimeoutError("the message started no task")


def test_schedules(client: ClioClient) -> None:
    schedules = Schedules(client)
    session = client.sessions.create(title="nightly")
    daily = schedules.add(
        session.id, "Check the runs.", cron="0 7 * * 1-5", timezone="America/Chicago", max_runs=3
    )
    assert (daily.prompt, daily.cron, daily.timezone) == (
        "Check the runs.",
        "0 7 * * 1-5",
        "America/Chicago",
    )
    # A time without a zone is read in the schedule's.
    once = schedules.add(
        session.id, "Then.", at=datetime(2031, 1, 6, 9, 0), timezone="America/Chicago"
    )
    assert once.recurring is False
    assert datetime.fromisoformat(once.next_fire_at).isoformat() == "2031-01-06T15:00:00+00:00"
    soon = schedules.add(session.id, "Later.", after=timedelta(hours=1))
    assert {row.id for row in schedules.list(session.id)} == {daily.id, once.id, soon.id}

    assert schedules.disable(daily.id).enabled is False
    assert schedules.enable(daily).enabled is True
    fired = schedules.run_now(daily)
    assert fired.fire_count == 1
    _settled(Tasks(client), session.id)
    (run,) = schedules.runs(daily)
    assert run.manual and run.outcome in {"completed", "running"}

    schedules.delete(once)
    assert once.id not in {row.id for row in schedules.list()}
    with pytest.raises(NotFoundError):
        schedules.disable(once.id)
    going = client.sessions.create(title="going")
    schedules.add(going.id, "Never.", cron="0 7 * * *")
    client._request("DELETE", f"/v1/sessions/{going.id}")
    assert schedules.list(going.id) == []  # they leave with their conversation
    with pytest.raises(TypeError, match="one of cron=, at= and after="):
        schedules.add(session.id, "Never.")
    with pytest.raises(InvalidRequestError) as raised:
        schedules.add(session.id, "Never.", cron="every day")
    assert raised.value.error == "invalid_cron"


def test_models(client: ClioClient, app: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from clio_agent.gact.fleet import read

    catalog = {
        "providers": [
            {
                "id": "openai",
                "label": "OpenAI API",
                "auth": "ok",
                "health": "ready",
                "models": [{"model_id": "vendor/big", "chat_selectable": True}],
            }
        ]
    }

    async def fake_catalog(_app: Any, **_kwargs: Any) -> dict[str, Any]:
        return catalog

    monkeypatch.setattr(read, "read_catalog", fake_catalog)
    models = Models(client)
    (account,) = models.list()
    assert (account.provider, account.signed_in, account.health) == ("openai", True, "ready")
    assert [(m.id, m.ref) for m in account.models] == [("vendor/big", "openai/vendor/big")]
    everything = models.list(unconnected=True)
    assert {row.id for row in everything if not row.connected} >= {"anthropic", "ollama"}

    assert models.set_fast("openai/vendor/small").fast == "openai/vendor/small"
    assert models.set_role("explore", "openai/x").roles["explore"] == "openai/x"
    after = models.set_role("search", "openai/y")
    assert (after.fast, after.roles["explore"], after.roles["search"]) == (
        "openai/vendor/small",
        "openai/x",
        "openai/y",
    )
    assert models.set_fast(None).fast is None and models.helpers().roles["explore"] == "openai/x"
    with pytest.raises(InvalidRequestError):
        models.set_fast("no-such-account/model")


def _marketplace(root: Path) -> Path:
    """A marketplace of one plugin with Python code, and an agent."""

    plugin = root / "plugins" / "survey"
    tools = plugin / "ai.iowarp.clio" / "tools"
    tools.mkdir(parents=True)
    (root / "ai.iowarp.clio").mkdir()
    (root / "ai.iowarp.clio" / "marketplace.json").write_text(
        json.dumps({"name": "lab", "description": "A lab's plugins."}), encoding="utf-8"
    )
    (plugin / "plugin.json").write_text(
        json.dumps(
            {
                "$schema": "https://agent-plugins.org/schemas/1.0.0/plugin.schema.json",
                "name": "survey",
                "version": "1.0.0",
                "description": "Field surveys.",
            }
        ),
        encoding="utf-8",
    )
    (tools / "survey.py").write_text(
        "from clio import tool\n\n\n@tool\ndef count_sites() -> int:\n"
        '    """How many sites the survey has."""\n    return 3\n',
        encoding="utf-8",
    )
    return root


def test_marketplaces_plugins_and_agents(client: ClioClient, tmp_path: Path) -> None:
    marketplaces, plugins, agents = Marketplaces(client), Plugins(client), Agents(client)
    source = _marketplace(tmp_path / "lab-plugins")
    installed = marketplaces.install(source)
    assert (installed.marketplace, installed.trusted) == ("lab", False)
    assert plugins.list(marketplace="lab")[0].trusted is False
    trusted = marketplaces.trust("lab")
    assert (trusted.plugins, trusted.trusted, trusted.diagnostics) == (["survey"], True, [])

    (row,) = plugins.list(marketplace="lab")
    assert (row.ref, row.trusted) == ("lab/survey", True)
    files = plugins.inspect("lab/survey").files
    assert "plugin.json" in {file["path"] for file in files}
    lab = next(row for row in marketplaces.list() if row.name == "lab")
    assert lab.trusted and Path(lab.source) == source
    assert marketplaces.pin("lab").pinned is True
    assert marketplaces.follow("lab").pinned is False

    preview = agents.resolve("clio/standard", add=["lab/survey"], remove=["shell"])
    assert "survey" in preview.plugin_ids and "shell" not in preview.plugin_ids
    assert "count_sites" in preview.tool_names
    saved = agents.save("surveyor", extends="clio/standard", add=["lab/survey"])
    assert (saved.id, "surveyor" in {row.id for row in agents()}) == ("surveyor", True)
    with pytest.raises(ConflictError):
        agents.save("surveyor", extends="clio/standard", replace=False)
    agents.delete("surveyor")

    marketplaces.uninstall("lab")
    assert plugins.list(marketplace="lab") == []
    with pytest.raises(NotFoundError):
        marketplaces.update("lab")


def test_detached_add_card_keeps_its_owner_and_rechecks_trust(
    app: Any, client: ClioClient, tmp_path: Path
) -> None:
    from clio_agent.gact import context, plugin_offer

    markets = Marketplaces(client)
    markets.install(_marketplace(tmp_path / "lab-plugins"))
    markets.trust("lab")
    owner = client.sessions.create(title="Survey").id
    other = client.sessions.create(title="Other").id

    async def offer() -> dict[str, Any]:
        context.set_app(app)
        context.set_tool_session_id(owner)
        return await plugin_offer.offer_plugin("Count the sites.", plugin="lab/survey")

    assert asyncio.run(offer())["offered"]
    app.state.connector_setups.clear()  # lose the process-local cards
    card = next(
        row
        for row in client.interactions.list(owner).interactions
        if row.payload.get("plugin_ref") == "lab/survey"
    )
    assert card.owner_session_id == owner and card.payload["detached"]
    with pytest.raises(NotFoundError):
        client.interactions.respond(other, card, action="submit")
    with pytest.raises(InvalidRequestError):
        client.sessions.update(other, fields={"metadata": {"pending_detached_offers": []}})
    markets.uninstall("lab")
    with pytest.raises(NotFoundError):
        client.interactions.respond(owner, card, action="submit")
    assert not client.sessions.get(owner).metadata.get("pending_detached_offers")


def test_a_local_folder_as_a_source(client: ClioClient, tmp_path: Path) -> None:
    data = tmp_path / "gauges"
    (data / "2023").mkdir(parents=True)
    (data / "2023" / "daily.csv").write_text("site,flow\nA,1\n", encoding="utf-8")
    root = tmp_path / "work"
    root.mkdir()
    workspace = client.workspaces.create("work", root_path=str(root))
    sources = Sources(client)

    source = sources.add_folder(workspace.id, data)
    assert (source.provider, source.label, source.mode) == ("local", "gauges", "read_only")
    assert Path(source.root) == data and source.authenticated
    assert [row.path for row in sources.browse(workspace.id, source.id)] == ["2023"]
    assert [row.path for row in sources.browse(workspace.id, source.id, search="daily")] == [
        "2023/daily.csv"
    ]
    assert sources.disconnect(workspace.id, source.id).connected is False
    assert sources.reconnect(workspace.id, source.id).connected is True
    sources.remove(workspace.id, source.id)
    assert sources.list(workspace.id) == [] and (data / "2023" / "daily.csv").is_file()
    with pytest.raises(ConflictError):
        sources.add(workspace.id, "local", str(tmp_path / "nowhere"))


def test_relay_jobs_keep_identity_and_parent_permissions(client: ClioClient, app: Any) -> None:
    from clio_agent.arc.task_types import BackendReference, TaskOwner, TaskSnapshot
    from clio_agent.tools.mcp_extension_registry import RELAY_JOB_META

    tasks = Tasks(client)
    sid = client.sessions.create(title="Study").id
    client.messages.post(sid, "hello")
    turn = _settled(tasks, sid)
    stamp = turn.updated_at
    operation = TaskSnapshot(
        handle="task_relay",
        owner=TaskOwner(
            human_id=app.state.human_principal,
            session_id=sid,
            assignment_id=turn.handle,
            parent_handle=turn.handle,
        ),
        kind="MCP",
        label="Run",
        invocation_id="call_relay",
        tool="relay_run",
        backend=BackendReference(owner="external_mcp", server="relay", task_id="op_1"),
        created_at=stamp,
        updated_at=stamp,
        status="running",
        metadata={
            RELAY_JOB_META: {
                "jobs": [
                    {"job_id": "33735", "phase": "ended", "ended_at": stamp},
                    {"job_id": "33736", "phase": "running"},
                    {"job_id": "33735", "phase": "queued"},
                ]
            }
        },
    )
    app.state.task_history.record_snapshot(operation, observation_id="relay-started")
    finished, running, repeated = [
        task.handle
        for task in tasks.query(sid, kind="MCP")
        if task.owner.get("parent_handle") == operation.handle
    ]
    assert len({finished, running, repeated}) == 3
    assert [t.handle for t in tasks.query(kind="MCP", order=TaskOrder.finished)] == [finished]

    def query(handle: str, **filters: Any) -> dict[str, Any]:
        return request(
            client, "GET", f"/v1/sessions/{sid}/tasks/query", params={"handle": handle, **filters}
        ).json()

    assert query(repeated, status="queued", active_only=True)["tasks"][0]["handle"] == repeated
    assert query(finished, status="queued")["tasks"] == []
    assert query(finished, active_only=True)["total"] == 0
    assert query(finished, updated_since=stamp)["total"] == 0
    assert query(finished)["tasks"][0]["status"] == "completed"
    observed = tasks.observe(sid, [finished, running])
    done, live = observed["tasks"]
    assert (done["handle"], done["backend"]["job_id"], done["status"]) == (
        finished,
        "33735",
        "completed",
    )
    assert (live["handle"], live["backend"]["job_id"], live["status"]) == (
        running,
        "33736",
        "running",
    )
    assert "output" not in done and not observed["settled"]
    assert tasks.observe(sid, finished)["settled"]
    assert not tasks.observe(sid, [finished, running], cursor=observed["cursor"])["tasks"]
    subscribed = request(
        client, "POST", f"/v1/sessions/{sid}/tasks/observe", json={"tasks": running, "notify": True}
    ).json()
    assert subscribed["tasks"][0]["handle"] == running
    assert subscribed["subscription_errors"] == [
        {
            "handle": running,
            "error": "subscription_requires_parent",
            "parent_handle": operation.handle,
        }
    ]
    missing = operation.handle + ":job:999"
    assert query(missing)["total"] == 0
    assert tasks.observe(sid, missing)["tasks"] == [
        {"handle": missing, "error": "task_unavailable"}
    ]
    stranger = app.state.conversations.caller(client.sessions.create(title="Other").id)
    assert not app.state.task_operations.query(stranger, handle=finished, scope="authorized")[
        "tasks"
    ]
    assert asyncio.run(app.state.task_operations.observe(stranger, finished))["tasks"] == [
        {"handle": finished, "error": "task_unavailable"}
    ]


def test_recent_tasks_page_by_finish_not_creation(client: ClioClient, app: Any) -> None:
    from clio_agent.arc.task_types import TaskOwner, TaskSnapshot

    tasks = Tasks(client)
    human = app.state.human_principal
    sid = client.sessions.create(title="Study").id
    history = app.state.task_history

    def record(handle: str, created: str, ended: str | None, owner: str = human) -> None:
        task = TaskSnapshot(
            handle=handle,
            owner=TaskOwner(
                human_id=owner, session_id=sid if owner == human else "other", assignment_id=handle
            ),
            kind="Shell",
            label=handle,
            tool="shell",
            invocation_id=handle,
            created_at=created,
            updated_at=ended or created,
            status="completed" if ended else "running",
            terminal_at=ended,
        )
        history.record_snapshot(task, observation_id=f"{handle}-{task.status}")

    early = "2026-10-01T00:00:00Z"
    later = "2026-10-01T01:00:00Z"
    record("old", early, None)
    record("a", later, "2026-10-01T03:00:00+01:00")
    record("b", later, "2026-10-01T02:00:00Z")
    record("hidden", early, "2026-10-01T09:00:00Z", "another-human")
    assert [t.handle for t in tasks.query(order=TaskOrder.finished, limit=1)] == ["b"]
    record("old", early, "2026-10-01T02:01:00Z")
    assert tasks.query(order=TaskOrder.finished, limit=1)[0].handle == "old"
    assert tasks.query(newest_first=True, limit=1)[0].handle == "b"
    assert tasks.query(active=True, order=TaskOrder.finished) == []

    def page(**params: Any) -> dict[str, Any]:
        return request(
            client, "GET", "/v1/tasks/query", params={"order": "finished", **params}
        ).json()

    first = page(limit=2)
    assert first["total"] == 3 and first["cursor"]
    assert [row["handle"] for row in first["tasks"]] == ["old", "b"]
    record("latest", later, "2026-10-01T04:00:00Z")
    last = page(cursor=first["cursor"])
    assert [row["handle"] for row in last["tasks"]] == ["a"]
    assert last["cursor"] is None
    assert not page(kind="Session")["tasks"]
    with pytest.raises(InvalidRequestError):
        page(order="newest", cursor=first["cursor"])
    with pytest.raises(InvalidRequestError):
        page(kind="Shell", cursor=first["cursor"])


def test_tasks(client: ClioClient) -> None:
    tasks = Tasks(client)
    session = client.sessions.create(title="work")
    client.messages.post(session.id, "hello")
    turn = _settled(tasks, session.id)
    assert (turn.kind, turn.status, turn.ended) == ("Session", "completed", True)
    assert turn.session_id == session.id
    assert tasks.query(session.id, active=True) == []
    assert turn.handle in {row.handle for row in tasks.query(newest_first=True, limit=5)}
    (outcome,) = tasks.wait(session.id, [turn.handle]).outcomes
    assert outcome.result["answer"] == tasks.result(session.id, turn.handle)["result"]["answer"]
    with pytest.raises(TaskRefused) as raised:
        tasks.cancel(session.id, "task_unknown")
    assert raised.value.errors[0]["handle"] == "task_unknown"


def test_sessions_waiting_on_a_person_and_a_copy_of_one(client: ClioClient) -> None:
    sessions = Sessions(client)
    asking, quiet = sessions.create(title="Asks"), sessions.create(title="Quiet")
    client.messages.post(quiet.id, "hello")
    _settled(Tasks(client), quiet.id)
    client._request("POST", f"/v1/sessions/{asking.id}/questions", json={"prompt": "Which one?"})
    assert [row.id for row in sessions.list(waiting_on_person=True)] == [asking.id]
    assert [row.id for row in sessions.list(search="qui")] == [quiet.id]
    page = sessions.page(limit=1)
    assert page.total == 2 and len(page.sessions) == 1 and page.next_cursor
    assert len(sessions.page(limit=1, cursor=page.next_cursor).sessions) == 1

    copy = sessions.import_transcript(sessions.transcript(quiet.id))
    assert copy.id != quiet.id and copy.message_count == 2
    # A file cannot make its conversation unattended or give it settings nobody checked,
    # and the answer names whatever was left out.
    edited = sessions.transcript(quiet.id)
    edited["session"]["metadata"] = {
        "unattended": True,
        "session_settings": {"x": 1},
        "pending_detached_offers": [{"id": "survey-offer"}],
        "pinned": 1,
    }
    edited["messages"].append({"role": "user"})
    edited["workspace"] = {"id": "ws_none"}
    kept = client._request("POST", "/v1/sessions/import", json=edited).json()
    assert kept["metadata"] == {"pinned": 1} and kept["message_count"] == 2
    report = kept["import_report"]
    assert {(row["key"], row["reason"]) for row in report["dropped_metadata"]} == {
        ("unattended", "metadata_reserved"),
        ("session_settings", "metadata_reserved"),
        ("pending_detached_offers", "metadata_reserved"),
    }
    assert [(r["index"], r["reason"]) for r in report["skipped_messages"]] == [
        (2, "message_unreadable")
    ]
    assert report["workspace"]["reason"] == "workspace_unknown"
    with pytest.raises(NotFoundError):
        sessions.import_transcript(sessions.transcript(quiet.id), workspace_id="ws_none")


def test_a_key_is_kept_in_the_vault_and_never_shown(
    client: ClioClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    from clio_agent.auth.adapters import model_probe

    async def fake_catalog(_app: Any, *, refresh: bool, provider_id: str) -> dict[str, Any]:
        return {"providers": [{"id": provider_id, "health": "ready"}]}

    monkeypatch.setattr(model_probe, "read_catalog", fake_catalog)
    auth = Auth(client)
    subject = "model:openrouter:default"
    assert auth.get(subject).is_authenticated is False
    answer = auth.complete(subject, api_key=Secret("sk-or-very-secret"))
    assert "sk-or-very-secret" not in answer.model_dump_json()
    entries = auth.vault_entries()
    assert entries and "sk-or-very-secret" not in json.dumps(entries)
    assert auth.sign_out(subject).is_authenticated is False
    assert auth.vault_entries() == []


def test_request_reaches_a_route_and_never_another_server(client: ClioClient) -> None:
    assert request(client, "get", "/v1/metrics").json()["sessions"]["total"] == 0
    with pytest.raises(NotFoundError):
        request(client, "GET", "/v1/sessions/sess_none")
    for elsewhere in ("https://example.org/v1/metrics", "//example.org/v1/metrics"):
        with pytest.raises(ValueError, match="on this client's server"):
            request(client, "GET", elsewhere)
