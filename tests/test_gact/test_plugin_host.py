"""``PluginHost``: one suite against ``FakeHost``, the server's host and the one a plugin's own
process has, and a small plugin written against nothing else."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import sys
import threading
from collections.abc import Iterator
from datetime import UTC, datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from clio_schemas.vault import ApiKey, Credential, SignedInOrigin, Upkeep
from fastapi.testclient import TestClient

from clio._host_rules import HostAccess
from clio.host import (
    OWN_GROUP,
    AnsweredBy,
    ArtifactEdge,
    CallStatus,
    Capability,
    CapabilityNotGranted,
    ConversationOrigin,
    HostError,
    HostReason,
    NewRecord,
    PluginHost,
    RecordLink,
    RecordScope,
    TaskSort,
    TaskState,
    ViewRows,
)
from clio_agent.gact.app import build_app
from clio_agent.gact.storage.ndp_endpoint_models import EndpointConnection
from clio_agent.plugins.builtin_records import BUILTIN_MARKETPLACE
from clio_agent.plugins.card import SignInLine, card
from clio_agent.plugins.class_reader import PluginClassReader
from clio_agent.plugins.declaration import SignInPart
from clio_agent.plugins.loader import tree_digests
from clio_agent.plugins.plugin_secrets import set_plugin_secret
from clio_agent.plugins.source import PluginSource
from clio_agent.vault import get_vault
from tests.fixtures.protected_service import protected_service, shelf_plugin

from ._host_worlds import HEADERS, PLUGIN, FakeWorld, ServerWorld, WorkerWorld, declaration

pytestmark = pytest.mark.timeout(600)  # a real server and clio-core on a shared machine

World = FakeWorld | ServerWorld
FIXTURES = Path(__file__).parents[1] / "fixtures"


@pytest.fixture(params=["fake", "server", "worker"])
def world(request: pytest.FixtureRequest, tmp_path: Path) -> Iterator[World]:
    folder = tmp_path / "bench"
    folder.mkdir()
    if request.param == "fake":
        yield FakeWorld(folder)
        return
    app = build_app(sessions_path=tmp_path / "sessions.json", agent=None)
    with TestClient(app) as client:
        kind = ServerWorld if request.param == "server" else WorkerWorld
        yield kind(app, client, folder)


async def refused(reason: HostReason, use: Any) -> HostError:
    with pytest.raises(HostError) as raised:
        await use
    assert raised.value.reason is reason, raised.value
    return raised.value


# ---- what a host offers ---------------------------------------------------------------


async def test_a_host_offers_what_the_class_lists_and_a_data_function_only_reads(
    world: World,
) -> None:
    host = await world.host(capabilities=[Capability.records])
    assert isinstance(host, PluginHost)
    await host.records.append("note", {"text": "a"})
    with pytest.raises(CapabilityNotGranted) as missing:
        await host.calls.query()
    assert missing.value.capability is Capability.calls
    assert "Capability.calls" in str(missing.value)
    with pytest.raises(CapabilityNotGranted):
        assert host.session.id

    data = await world.host(access=HostAccess.data, capabilities=[])
    assert len(await data.records.query("note")) == 1  # its own, which it need not list
    with pytest.raises(CapabilityNotGranted):  # the card says what is read beyond that
        await data.calls.query()
    with pytest.raises(CapabilityNotGranted):
        assert data.session.id
    await refused(HostReason.read_only, data.records.append("note", {}))
    with pytest.raises(HostError) as never:
        await data.models.complete("summary", "x")
    assert never.value.reason is HostReason.read_only

    reads = await world.host(access=HostAccess.read_only)
    assert await reads.settings.get("limit") == 20
    await refused(HostReason.read_only, reads.records.append("note", {}))
    await refused(HostReason.read_only, reads.artifacts.create("a.txt", "a"))


# ---- records --------------------------------------------------------------------------


async def test_records_are_found_by_kind_body_link_and_page(world: World) -> None:
    host = await world.host()
    first = await host.records.append("note", {"text": "a", "at": {"place": "left"}})
    second = await host.records.append(
        "note", {"text": "b", "at": {"place": "right"}}, links=[RecordLink("after", first.id)]
    )
    await host.records.append("mark", {"text": "c"})

    page = await host.records.query("note")
    assert [row.body["text"] for row in page] == ["a", "b"]
    assert page.records[0].conversation == world.main
    assert len(await host.records.query()) == 3
    assert len(await host.records.query(["note", "mark"])) == 3
    right = await host.records.query(where={"at.place": "right"})
    assert [row.id for row in right] == [second.id]
    assert [row.id for row in await host.records.query(links_to=first.id)] == [second.id]
    one = await host.records.query("note", limit=1)
    assert one.next and one.revision == page.revision
    rest = await host.records.query("note", limit=1, after=one.next)
    assert [row.id for row in rest] == [second.id] and not rest.next
    assert [row.id for row in await host.records.tail("note")] == [second.id]
    assert (await host.records.get(first.id)).body == first.body
    await refused(HostReason.record_unknown, host.records.get("r_none"))
    await refused(
        HostReason.record_unknown,
        host.records.append("note", {}, links=[RecordLink("after", "r_none")]),
    )
    await refused(HostReason.invalid, host.records.append("note", {"when": object()}))


async def test_records_are_in_append_order_and_those_of_one_step_in_the_order_of_its_calls(
    world: World,
) -> None:
    host = await world.host()
    await host.records.append("note", {"text": "before"})
    # The agent made two calls at once, and the code of the second one wrote first.
    refs = [world.call(world.main, "take_note") for _ in range(2)]
    pair = [await world.host(call=ref, step=("s1", at)) for at, ref in enumerate(refs)]
    for at in (1, 0):
        await pair[at].records.append("note", {"text": f"call {at}"})
        await pair[at].records.append("note", {"text": f"call {at} again"})
    await host.records.append("note", {"text": "after"})
    page = await host.records.query("note")
    kept = ["before", "call 0", "call 0 again", "call 1", "call 1 again", "after"]
    assert [row.body["text"] for row in page] == kept


async def test_a_plugin_has_no_way_to_another_plugins_records(world: World) -> None:
    host = await world.host()
    mine = await host.records.append("note", {"text": "mine"}, group=OWN_GROUP)
    other = await world.host(plugin="other")
    for scope in RecordScope:
        assert not len(await other.records.query(scope=scope))
    assert not len(await other.records.query(group=mine.id))
    assert not await other.records.groups()
    await refused(HostReason.record_unknown, other.records.get(mine.id))
    await refused(
        HostReason.record_unknown,
        other.records.append("note", {}, links=[RecordLink("of", mine.id)]),
    )


async def test_the_same_key_or_the_same_call_writes_one_record(world: World) -> None:
    host = await world.host()
    once = await host.records.append("state", {"n": 1}, key="now")
    assert (await host.records.append("state", {"n": 2}, key="now")) == once

    call = world.call(world.main, "note_it", {"ok": True})
    ids = []
    for _ in range(2):  # the call is run again, as after a restart
        during = await world.host(call=call)
        rows = [await during.records.append("line", {"n": n}) for n in (1, 2)]
        assert rows[0].call == call
        ids.append([row.id for row in rows])
    assert ids[0] == ids[1] and len(set(ids[0])) == 2
    assert len(await host.records.query("line")) == 2


async def test_append_all_writes_all_or_none(world: World) -> None:
    host = await world.host()
    made = await host.records.append_all(
        [
            NewRecord("board", {"title": "b"}, group=OWN_GROUP, key="board"),
            NewRecord("card", {"n": 1}, (RecordLink("on", "board"),), group="board"),
        ]
    )
    assert made[1].links == (RecordLink("on", made[0].id),)
    assert made[1].group == made[0].id == made[0].group
    await refused(
        HostReason.record_unknown,
        host.records.append_all(
            [NewRecord("card", {"n": 2}), NewRecord("card", {}, (RecordLink("on", "r_none"),))]
        ),
    )
    assert len(await host.records.query("card")) == 1


async def test_a_decision_on_records_that_changed_is_not_written(world: World) -> None:
    host = await world.host()
    root = await host.records.append("budget", {"amount": 3}, group=OWN_GROUP)
    branch = await world.host(world.branch(world.main))
    seen = await host.records.query("spent", group=root.id)
    await branch.records.append("note", {"text": "no cost"}, group=root.id)
    await host.records.append("spent", {"n": 1}, group=root.id, revision=seen.revision)
    await refused(
        HostReason.records_changed,
        branch.records.append("spent", {"n": 1}, group=root.id, revision=seen.revision),
    )
    again = await branch.records.query("spent", group=root.id)
    await branch.records.append("spent", {"n": 2}, group=root.id, revision=again.revision)
    assert len(await host.records.query("spent", group=root.id)) == 2
    await refused(HostReason.invalid, host.records.append("spent", {}, revision="nonsense"))


async def test_records_have_the_scope_of_a_conversation_its_tree_or_the_workspace(
    world: World,
) -> None:
    main = await world.host()
    child_id, branch_id = world.child(world.main), world.branch(world.main)
    child, branch = await world.host(child_id), await world.host(branch_id)
    await main.records.append("note", {"by": "main"})
    await child.records.append("note", {"by": "child"})
    root = await branch.records.append("note", {"by": "branch"}, group=OWN_GROUP)

    async def by(host: PluginHost, **asked: Any) -> list[str]:
        return [row.body["by"] for row in await host.records.query(**asked)]

    assert await by(main) == ["main"]
    assert await by(main, scope=RecordScope.tree) == ["main", "child"]
    assert await by(child, scope=RecordScope.tree) == ["main", "child"]
    assert await by(branch, scope=RecordScope.tree) == ["branch"]
    assert await by(main, scope=RecordScope.workspace) == ["main", "child", "branch"]
    assert await by(main, conversation=branch_id) == ["branch"]
    await refused(HostReason.scope_unavailable, main.records.query(conversation="sess_none"))

    (group,) = await main.records.groups()
    assert (group.id, group.size, group.conversations) == (root.id, 1, (branch_id,))
    assert await main.records.groups("other") == ()
    assert await main.records.groups(conversation=world.main) == ()

    outside = await world.host("")  # a view opened outside a conversation has the workspace
    assert await by(outside) == ["main", "child", "branch"]
    await refused(HostReason.no_conversation, outside.records.append("note", {}))


async def test_what_the_person_rewound_takes_its_records_and_what_rests_on_them(
    world: World,
) -> None:
    start = world.call(world.main, "start", {})
    host = await world.host(call=start)
    root = await host.records.append("study", {"q": "?"}, group=OWN_GROUP)
    measure = world.call(world.main, "measure", {"value": 3})
    during = await world.host(call=measure)
    reading = await during.records.append("reading", {"v": 3}, group=root.id, key="r")
    branch = await world.host(world.branch(world.main))
    claim = await branch.records.append(
        "claim", {}, links=[RecordLink("rests_on", reading.id)], group=root.id
    )
    assert len(await host.records.query(group=root.id)) == 3

    world.rewind(world.main, measure)
    later = await world.host()
    assert [row.id for row in await later.records.query(group=root.id)] == [root.id]
    everything = await later.records.query(group=root.id, undone=True)
    assert {row.id: row.undone for row in everything} == {
        root.id: False,
        reading.id: True,
        claim.id: True,
    }
    await refused(HostReason.record_unknown, later.records.get(reading.id))
    assert await later.session.rewound_at()
    # The same key names a new record: the first is as if it was never written.
    again = await later.records.append("reading", {"v": 4}, group=root.id, key="r")
    assert again.id != reading.id

    world.clear(world.main)
    assert not len(await (await world.host()).records.query(scope=RecordScope.workspace))


# ---- calls ----------------------------------------------------------------------------


async def test_calls_are_read_with_their_values_and_only_from_below(world: World) -> None:
    ref = world.call(
        world.main,
        "measure",
        {"readings": [{"value": 3.1}], "ok": True},
        arguments={"length": 2},
        view_rows=ViewRows("sweep", ({"x": 1},), key="a"),
    )
    host = await world.host()
    found = await host.calls.resolve(ref)
    assert (found.ref, found.tool, found.status) == (ref, "measure", CallStatus.completed)
    assert found.arguments == found.original == {"length": 2}
    assert found.result["ok"] is True and found.sha256 and found.started_at
    assert (await host.calls.resolve(ref.rpartition("/")[2])).ref == ref
    for path in ("readings.0.value", "/readings/0/value", "readings[0].value"):
        assert await host.calls.field(ref, path) == 3.1
    missing = await refused(HostReason.field_unknown, host.calls.field(ref, "reading.0"))
    assert "readings" in str(missing)
    await refused(HostReason.call_unknown, host.calls.resolve("call_none"))
    assert [call.ref for call in await host.calls.query(tool="measure")] == [ref]
    assert await host.calls.query(since="2999-01-01T00:00:00+00:00") == ()
    (rows,) = await host.calls.view_rows("sweep")
    assert rows.rows == ({"x": 1},) and rows.call == ref

    child, branch = world.child(world.main), world.branch(world.main)
    theirs = world.call(child, "measure", {"value": 1})
    outside = world.call(branch, "measure", {"value": 2})
    assert await host.calls.field(theirs, "value") == 1
    await refused(HostReason.call_outside, host.calls.resolve(outside))
    await refused(HostReason.scope_unavailable, host.calls.query(conversation=branch))
    await (await world.host(branch)).records.append("note", {})
    assert outside in [call.ref for call in await host.calls.query(conversation=branch)]


# ---- questions ------------------------------------------------------------------------


async def test_a_question_is_answered_with_no_turn_running_and_asked_once_for_a_key(
    world: World,
) -> None:
    host = await world.host()
    reading = await host.records.append("reading", {})
    world.answer("Yes")
    answer = await host.questions.ask("Keep it?", about=[reading.id], key="keep")
    assert (answer.choice, answer.approved, answer.answered_by) == ("Yes", True, AnsweredBy.person)
    assert await host.questions.ask("Keep it?", about=[reading.id], key="keep") == answer
    (task,) = await host.tasks.query(sort=TaskSort.question)
    assert (task.question, task.about, task.options) == ("Keep it?", (reading.id,), ("Yes", "No"))
    assert task.state is TaskState.completed

    world.answer("blue")
    chosen = await host.questions.ask("Which?", options=["red", "blue"])
    assert (chosen.choice, chosen.approved) == ("blue", False)  # no option means yes
    await refused(HostReason.invalid, host.questions.ask("?", options=["a"], approves=["b"]))


# ---- artifacts ------------------------------------------------------------------------


async def test_artifacts_are_kept_by_version_with_the_call_that_made_them(world: World) -> None:
    call = world.call(world.main, "plot", {"ok": True})
    host = await world.host()
    source = await host.artifacts.create("data/in.csv", "a,b\n1,2\n", kind="dataset")
    assert source.kind == "dataset" and source.conversation == world.main
    out = world.folder / "out.txt"
    out.write_text("one")
    first = await host.artifacts.register("out.txt", role="figure", produced_by=call)
    out.write_text("two")
    second = await host.artifacts.register(str(out))
    assert (first.version, second.version, first.role) == (1, 2, "figure")
    assert (await host.artifacts.get(f"artifact:{first.id}")).version == 2
    assert (await host.artifacts.get(first.ref)).sha256 == first.sha256
    assert await host.artifacts.read(second.ref) == b"two"
    assert [row.version for row in await host.artifacts.query(path="out.txt")] == [1, 2]
    names = [row.name for row in await host.artifacts.query(conversation=world.main)]
    assert sorted(names) == ["data/in.csv", "out.txt"]
    await host.records.append("figure", {}, links=[RecordLink("shows", first.ref)])

    await host.artifacts.transform([source.ref], [second.ref], call=call)
    uses = (await host.calls.resolve(call)).artifacts
    assert {(use.edge, use.sha256) for use in uses} == {
        (ArtifactEdge.used, source.sha256),
        (ArtifactEdge.generated, first.sha256),
        (ArtifactEdge.generated, second.sha256),
    }
    await refused(HostReason.artifact_unknown, host.artifacts.get("artifact:none@1"))
    await refused(HostReason.path_outside, host.artifacts.create("../out.txt", "x"))


# ---- work beside the turn -------------------------------------------------------------


async def test_work_goes_on_beside_the_turn_says_how_far_it_is_and_can_be_stopped(
    world: World,
) -> None:
    host = await world.host()
    go, told = asyncio.Event(), []
    here = asyncio.get_running_loop()

    async def work() -> dict[str, int]:
        await host.tasks.progress("halfway")
        here.call_soon_threadsafe(told.append, True)
        while not go.is_set():
            await asyncio.sleep(0.02)
        return {"rows": 3}

    task = await host.tasks.background("count", work)
    assert (task.sort, task.name) == (TaskSort.plugin, "count")
    assert (await host.tasks.background("count", work)).id == task.id
    while not told:
        await asyncio.sleep(0.02)
    assert (await host.tasks.observe(task)).progress == "halfway"
    assert [row.id for row in await host.tasks.query(running=True)] == [task.id]
    assert not (await host.tasks.wait(task, timeout=0.05)).state.ended
    go.set()
    done = await host.tasks.wait(task, timeout=60)
    assert (done.state, done.result) == (TaskState.completed, {"rows": 3})
    assert await host.tasks.query(running=True) == ()

    async def fails() -> None:
        raise ValueError("no rows")

    failed = await host.tasks.wait(await host.tasks.background("fail", fails), timeout=60)
    assert (failed.state, failed.error) == (TaskState.failed, "no rows")

    stopped = asyncio.Event()

    async def forever() -> None:
        try:
            await asyncio.sleep(600)
        finally:
            here.call_soon_threadsafe(stopped.set)

    endless = await host.tasks.background("endless", forever)
    await asyncio.sleep(0.1)
    assert (await host.tasks.cancel(endless)).state is TaskState.cancelled
    await asyncio.wait_for(stopped.wait(), 30)
    await refused(HostReason.task_unknown, host.tasks.observe("task_none"))
    await refused(HostReason.task_unknown, host.tasks.progress("nowhere"))
    await refused(HostReason.subagent_unknown, host.tasks.start_subagent("nobody", "x"))


# ---- programs -------------------------------------------------------------------------


async def test_programs_run_with_a_clean_environment_and_can_be_talked_to(
    world: World, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("LAB_API_TOKEN", "do-not-show")
    host = await world.host()
    (world.folder / "sub").mkdir()
    code = (
        "import os,sys; print(os.path.basename(os.getcwd()), os.environ.get('LAB_API_TOKEN'),"
        " os.environ['UNIT'], sys.stdin.read()); print('bad', file=sys.stderr); sys.exit(3)"
    )
    ran = await host.processes.run(
        [sys.executable, "-c", code], cwd="sub", env={"UNIT": "mm"}, stdin="in"
    )
    assert (ran.exit_code, ran.ok) == (3, False)
    assert ran.stdout.split() == ["sub", "None", "mm", "in"]
    # Before it, Codex notes that this test keeps its home in the temporary folder.
    assert ran.stderr.splitlines()[-1] == "bad"

    echo = "import sys\nfor line in sys.stdin: print('>' + line.strip(), flush=True)"
    running = await host.processes.start([sys.executable, "-c", echo])
    assert running.pid
    await running.write("one\n")
    assert await running.read_line() == ">one"
    await refused(HostReason.process_timed_out, running.wait(timeout=0.05))
    await running.stop()
    assert await running.read_line() == ""

    await refused(HostReason.invalid, host.processes.run([]))
    sleep = [sys.executable, "-c", "import time; time.sleep(60)"]
    await refused(HostReason.process_timed_out, host.processes.run(sleep, timeout=0.3))

    # ---- the rest -------------------------------------------------------------------------
    if isinstance(world, ServerWorld):  # it ends with its conversation
        left = await host.processes.start(sleep)
        gone = await asyncio.to_thread(
            world.client.delete, f"/v1/sessions/{world.main}", headers=HEADERS
        )
        assert gone.is_success, gone.text
        async with asyncio.timeout(20):
            assert await left.wait() != 0


async def test_the_session_says_which_conversation_this_is(world: World) -> None:
    host = await world.host()
    here = host.session
    assert (here.id, here.root_id, here.parent_id, here.fork_origin) == (
        world.main,
        world.main,
        "",
        "",
    )
    assert Path(here.workspace) == world.folder and here.folder == here.workspace
    assert here.mode == "science" and not here.is_unattended
    assert await here.plan() is None and await here.rewound_at() == ""

    child, branch = world.child(world.main), world.branch(world.main)
    inside = (await world.host(child)).session
    assert (inside.root_id, inside.parent_id) == (world.main, world.main)
    forked = (await world.host(branch)).session
    assert (forked.root_id, forked.parent_id, forked.fork_origin) == (branch, "", world.main)
    assert (await here.about(child)).origin is ConversationOrigin.subagent
    await refused(HostReason.scope_unavailable, here.about(branch))
    await (await world.host(branch)).records.append("note", {})
    told = await here.about(branch)
    assert (told.origin, told.parent) == (ConversationOrigin.branch, world.main)
    await here.status("3 of 5 readings")
    outside = await world.host("")
    assert outside.session.id == ""
    await refused(HostReason.no_conversation, outside.session.status("x"))


async def test_settings_folders_and_the_open_file(world: World) -> None:
    host = await world.host()
    assert await host.settings.get("unit") == "mm"
    await refused(HostReason.setting_unknown, host.settings.get("none"))
    scratch, data = await host.paths.scratch(), await host.paths.data()
    assert scratch.is_dir() and data.is_dir() and scratch != data
    assert await (await world.host(plugin="other")).paths.data() != data

    reads = await world.host(access=HostAccess.data)
    assert (await reads.file.info()).size == 10
    assert [row.name for row in await reads.file.companions()] == ["map.idx"]
    assert await reads.file.read(2, 3) == b"234"
    assert await reads.file.read(8) == b"89"
    assert await reads.file.read(name="map.idx") == b"index"
    assert (await reads.file.path()).read_bytes() == b"0123456789"
    await refused(HostReason.file_unavailable, reads.file.read(name="../other"))


async def test_what_needs_a_turn_or_a_model_says_so(world: World) -> None:
    host = await world.host()
    await refused(HostReason.tool_unknown, host.tools.call("no_such_tool"))
    await refused(HostReason.tool_unknown, host.tools.original({}))
    await refused(HostReason.role_unknown, host.models.complete("none", "x"))
    await refused(HostReason.context_unknown, host.context.view())


# ---- the web --------------------------------------------------------------------------


class _Echo(BaseHTTPRequestHandler):
    """Says back what it was asked, the sign-in too, and redirects where it is told to."""

    def do_GET(self) -> None:
        if self.path.startswith("/to?"):
            self.send_response(302)
            self.send_header("Location", self.path.partition("?")[2])
            self.end_headers()
            return
        body = json.dumps(
            {"path": self.path, "key": self.headers.get("X-Key"), "own": self.headers.get("X-Own")}
        ).encode()
        self.send_response(200 if self.path != "/none" else 404)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


@pytest.fixture
def echo() -> Iterator[str]:
    """A service on this computer, as a plugin declares it."""

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Echo)
    thread = threading.Thread(target=server.serve_forever)
    thread.start()
    yield f"127.0.0.1:{server.server_port}"
    server.shutdown()
    thread.join()
    server.server_close()


def _saved(provider: str, key: str) -> Credential:
    return Credential(
        id=f"{provider}/default",
        provider=provider,
        kind="api_key",
        account="default",
        secret=ApiKey(key=key),
        upkeep=Upkeep.NOTHING,
        origin=SignedInOrigin(),
        updated_at=datetime.now(UTC),
    )


@pytest.mark.parametrize("world", ["server", "worker"], indirect=True)
async def test_a_request_goes_to_a_declared_host_with_a_sign_in_the_plugin_never_has(
    world: ServerWorld, echo: str, monkeypatch: pytest.MonkeyPatch
) -> None:

    signed = SignInPart(name="lab", title="Lab key", hosts=(echo,), header="X-Key", scheme="Key")
    person = SignInPart(name="ndp", connection="ndp", hosts=(echo,), header="X-Key", scheme="")
    world.declares = {"network": (echo, "localhost"), "sign_ins": (signed, person)}
    host = await world.host()
    plain = await host.web.request(f"http://{echo}/a?b=1", headers={"X-Own": "1"})
    assert plain.ok and plain.json() == {"path": "/a?b=1", "key": None, "own": "1"}
    assert (await host.web.request(f"http://{echo}/none")).status == 404

    world.permission("deny")  # the person is asked for it, and does not give it now
    await refused(HostReason.sign_in_missing, host.web.request(f"http://{echo}/", sign_in="lab"))
    set_plugin_secret(BUILTIN_MARKETPLACE, PLUGIN, "lab", "s3cr3t-value")
    seen: list[str] = []
    monkeypatch.setattr(_Echo, "log_request", lambda self, *_: seen.append(self.headers["X-Key"]))
    answer = await host.web.request(f"http://{echo}/a", sign_in="lab")
    assert seen == ["Key s3cr3t-value"]  # it was sent, and what comes back does not have it
    assert answer.json()["key"] == "Key [sign-in]" and b"s3cr3t" not in answer.body
    moved = await host.web.request(f"http://{echo}/to?http://{echo}/b", sign_in="lab")
    assert moved.json()["path"] == "/b" and moved.url.endswith("/b")

    # A connection the person saved goes out the same way, and the card says so.
    get_vault().put(_saved("ndp", "ndp-t0ken-value"))
    saved = await host.web.request(f"http://{echo}/a", sign_in="ndp")
    assert seen[-1] == "ndp-t0ken-value" and saved.json()["key"] == "[sign-in]"
    lines = card(declaration(PLUGIN, **world.declares)).lines
    shown = {line.name: line for line in lines if isinstance(line, SignInLine)}
    assert (shown["ndp"].connection, shown["ndp"].hosts) == ("ndp", (echo,))
    assert "t0ken" not in str(lines) and "s3cr3t" not in str(lines)

    await refused(HostReason.sign_in_unknown, host.web.request(f"http://{echo}/", sign_in="other"))
    await refused(HostReason.sign_in_unknown, host.web.request("http://localhost/", sign_in="lab"))
    await refused(
        HostReason.invalid,
        host.web.request(f"http://{echo}/", sign_in="lab", headers={"x-key": "mine"}),
    )
    monkeypatch.setattr("clio_agent.server_port.claimed_port", lambda: 17999)
    own = "127.0.0.1:17999"
    await refused(HostReason.host_not_allowed, host.web.request(f"http://{own}/v1/sessions"))
    await refused(HostReason.host_not_allowed, host.web.request(f"http://{echo}/to?http://{own}/"))
    await refused(HostReason.invalid, host.web.request("http://data.example.org/"))
    await refused(HostReason.invalid, host.web.request("file:///etc/passwd"))
    # The vault keeps it for this plugin alone.
    other = await world.host(plugin="other")
    world.permission("allow")  # a yes with no key given is no key
    await refused(HostReason.sign_in_missing, other.web.request(f"http://{echo}/", sign_in="lab"))


@pytest.mark.parametrize("world", ["server"], indirect=True)
async def test_a_host_nobody_declared_is_asked_about_and_a_yes_is_kept(
    world: ServerWorld, echo: str
) -> None:
    host = await world.host()
    outside = await world.host("")  # nobody can be asked there
    await refused(HostReason.host_not_allowed, outside.web.request(f"http://{echo}/"))

    world.permission("deny")
    await refused(HostReason.host_not_allowed, host.web.request(f"http://{echo}/"))
    # The person said no: it is not asked again in this conversation.
    await refused(HostReason.host_not_allowed, host.web.request(f"http://{echo}/"))
    branch = world.branch(world.main)
    world.main = branch
    world.permission("allow")
    allowed = await world.host(branch)
    assert (await allowed.web.request(f"http://{echo}/")).ok
    assert (await allowed.web.request(f"http://{echo}/again")).ok  # kept with the plugin's trust


@pytest.mark.parametrize("world", ["server", "worker"], indirect=True)
async def test_a_data_function_reads_from_a_sign_ins_own_hosts_and_no_further(
    world: ServerWorld, tmp_path: Path
) -> None:
    get_vault().put(_saved("ndp", "ndp-t0ken-value"))
    token = "Bearer ndp-t0ken-value"
    with protected_service(authorization=token) as service, protected_service() as declared:
        root = shelf_plugin(FIXTURES / "plugins" / "shelf", tmp_path, service.host)
        shelf = PluginClassReader().read(PluginSource.at(root))
        world.declares = {"network": (declared.host,), "sign_ins": shelf.of(SignInPart)}
        reads: dict[str, Any] = {"access": HostAccess.data, "capabilities": shelf.capabilities}
        code = _loaded(root / "ai.iowarp.clio" / "data" / "listing.py")

        shown = await code.listing.function({}, await world.host(**reads))
        assert shown == {"status": 200, "items": ["a book"]}
        assert [headers["authorization"] for _, headers in service.asked] == [token]

        # Beyond that a person is asked, and this conversation refuses with nobody there.
        world.refuses_alone()
        host = await world.host(**reads)
        there = f"http://{service.host}/items"
        await refused(
            HostReason.method_not_allowed, host.web.request(there, method="POST", body="{}")
        )
        await refused(HostReason.host_not_allowed, host.web.request("https://data.example.org/"))
        assert len(service.asked) == 1
        # The card names the hosts of ``network`` too, and accepting it approved them.
        assert (await host.web.request(f"http://{declared.host}/")).ok
        # Without the capability on the card, a page's data function has none of it.
        unlisted = await world.host(access=HostAccess.data, capabilities=[Capability.calls])
        with pytest.raises(CapabilityNotGranted):
            await unlisted.web.request(there)
        reader = await world.host(access=HostAccess.read_only, capabilities=shelf.capabilities)
        assert (await reader.web.request(there, sign_in="reader")).ok
        await refused(HostReason.method_not_allowed, reader.web.request(there, method="DELETE"))


@pytest.mark.parametrize("world", ["server"], indirect=True)
async def test_a_providers_sign_in_goes_to_the_provider_alone(
    world: ServerWorld, echo: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The reader refuses such a plugin. Should one get by, the request does too."""

    seen: list[str] = []
    monkeypatch.setattr(_Echo, "log_request", lambda self, *_: seen.append(self.path))
    get_vault().put(_saved("anthropic", "sk-ant-of-the-person"))
    get_vault().put(_saved("ndp", "ndp-t0ken-value"))
    world.declares = {
        "sign_ins": (
            SignInPart(name="model", connection="anthropic", hosts=(echo,)),
            SignInPart(name="ndp", connection="ndp", hosts=(echo,)),
        )
    }
    host = await world.host()
    said = await refused(
        HostReason.host_not_allowed, host.web.request(f"http://{echo}/", sign_in="model")
    )
    assert "api.anthropic.com" in str(said) and "host.models" in str(said) and not seen

    # Accepting the card approved the endpoint it names. Where nobody read it, that is asked
    # about until the person connects the endpoint.
    assert (await host.web.request(f"http://{echo}/a", sign_in="ndp")).ok
    monkeypatch.setattr("clio_agent.plugins.seen_cards.was_seen", lambda *_: False)
    world.refuses_alone()
    await refused(HostReason.host_not_allowed, host.web.request(f"http://{echo}/", sign_in="ndp"))
    connected = EndpointConnection(
        id="own",
        name="Mine",
        url=f"http://{echo}",
        workspace_id=world.app.state.sessions.get(world.main).workspace_id,
        principal=world.app.state.connected_storage.principal,
        schema_document={},
        observed_at="2026-01-01T00:00:00Z",
    )
    row = connected.model_copy(update={"authentication": "ndp"})
    monkeypatch.setattr(
        world.app.state.connected_storage.ndp_endpoints.store, "list", lambda *_: [row]
    )
    assert (await host.web.request(f"http://{echo}/b", sign_in="ndp")).ok
    assert seen == ["/a", "/b"]


def test_another_host_or_connection_in_a_manifest_is_asked_about_again(tmp_path: Path) -> None:
    """A manifest's text may change under a person's trust, and what the code reaches not."""

    root = shelf_plugin(FIXTURES / "plugins" / "shelf", tmp_path, "127.0.0.1:8811")
    manifest = root / "plugin.json"
    text = manifest.read_text(encoding="utf-8")

    def executable(changed: str) -> str:
        manifest.write_text(changed, encoding="utf-8")
        return tree_digests(root)[0]

    before = executable(text)
    assert executable(text.replace("Shows the shelf", "Lists the shelf")) == before
    for old, new in (
        ("127.0.0.1:8811", "example.org"),
        ('"ndp"', '"github"'),
        ('"web"', '"tools"'),
    ):
        assert executable(text.replace(old, new)) != before


# ---- enough for a plugin of one's own -------------------------------------------------


def _loaded(path: Path) -> Any:
    spec = importlib.util.spec_from_file_location(f"{path.parent.name}_{path.stem}", path)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module  # where the types of its functions are looked up
    spec.loader.exec_module(module)
    return module


async def test_a_lab_notebook_is_built_on_the_host_alone(world: World) -> None:
    book = _loaded(FIXTURES / "plugins" / "lab-notebook" / "plugin.py")
    listed = book.LabNotebook.capabilities

    async def host(conversation: str = "", call: str = "", **kind: Any) -> PluginHost:
        return await world.host(conversation or world.main, call=call, capabilities=listed, **kind)

    started = await book.start_experiment("Does it bend?", 10, await host())
    one = world.call(world.main, "measure", {"bend": {"mm": 1.5}})
    first = await book.note_reading(one, "bend.mm", 4, await host(call=one))
    assert first["value"] == 1.5

    # Another branch goes on with the same experiment, and with what is left of its budget.
    other = world.branch(world.main)
    two = world.call(other, "measure", {"bend": {"mm": 2.5}})
    second = await book.note_reading(two, "bend.mm", 4, await host(other, two))
    three = world.call(world.main, "measure", {"bend": {"mm": 9.0}})
    with pytest.raises(ValueError, match="2 minutes are left"):
        await book.note_reading(three, "bend.mm", 4, await host())
    # Two branches that spend the rest at once: one of them does.
    spent = await asyncio.gather(
        book.note_reading(three, "bend.mm", 2, await host()),
        book.note_reading(two, "bend.mm", 2, await host(other)),
        return_exceptions=True,
    )
    assert [isinstance(row, ValueError) for row in spent].count(True) == 1, spent

    world.answer("Yes")
    claim = await book.conclude("It bends", [first["id"], second["id"]], await host())
    assert claim["answered_by"] == "person"
    reads = {"access": HostAccess.data}
    shown = await book.notebook({}, await host(**reads))
    assert shown["left"] == 0 and len(shown["branches"]) == 2
    kinds = [row["kind"] for row in shown["entries"]]
    assert kinds == ["experiment", "reading", "reading", "reading", "conclusion"]

    # Rewound past the first reading: it goes, and the conclusion that rests on it.
    world.rewind(world.main, one)
    after = await book.notebook({"experiment": started["id"]}, await host(other, **reads))
    ids = [row["id"] for row in after["entries"]]
    assert first["id"] not in ids and claim["id"] not in ids and second["id"] in ids


# ---- the Science log's own entries ----------------------------------------------------


@pytest.mark.parametrize("world", ["server"], indirect=True)
async def test_what_the_science_log_wrote_is_read_as_records_of_its_plugin(
    world: ServerWorld,
) -> None:
    from tests._science_events import science_entry

    call = world.call(world.main, "log_entry", {})
    name = call.rpartition("/")[2]
    question = science_entry(world.app, world.main, "question", {"statement": "Why?"}, name)
    study_id = question["id"]
    idea = science_entry(
        world.app,
        world.main,
        "hypothesis",
        {"claim": "Because", "refuting_prediction": "Not"},
        "call_idea",
        links={"question": study_id},
        study=study_id,
    )
    refuted = {"entry": idea["id"], "status": "refuted", "reason": "It did not"}
    science_entry(world.app, world.main, "status", refuted, "call_status", study=study_id)

    host = await world.host(world.branch(world.main), plugin="science-log")
    (study,) = await host.records.groups("question")
    assert (study.id, study.conversations, study.size) == (question["id"], (world.main,), 3)
    page = await host.records.query(group=study.id)
    asked, claimed, changed = page.records
    assert (asked.kind, asked.body["statement"], asked.call) == ("question", "Why?", call)
    assert claimed.links == (RecordLink("question", asked.id),)
    assert (changed.kind, changed.body["entry"]) == ("status", idea["id"])
    # The plugin goes on with the study a person has, on what was there.
    await host.records.append(
        "note", {}, links=[RecordLink("on", idea["id"])], group=study.id, revision=page.revision
    )
    assert len(await host.records.query(group=study.id)) == 4
    world.rewind(world.main, call)
    assert not len(await (await world.host(plugin="science-log")).records.query(group=study.id))
