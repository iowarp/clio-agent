"""Workflow scheduling that the data flow adds on top of replay.

The fold and the cap are pure functions of the definition and the
recorded child results. These tests drive the workflow flow with scripted
calls so completion order is chosen by the test.
"""

from __future__ import annotations

import asyncio
import importlib.util
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from clio_agent.flows.outcomes import CallCancelled, FlowStall
from clio_agent.flows.values import CallResult
from clio_agent.flows.workflow_fold import cancellation_is_deadline
from clio_agent.sdk.workflow import Workflow, WorkflowError

_FLOW_PATH = (
    Path(__file__).resolve().parents[2]
    / "src/clio_agent/plugins/builtin/core/ai.iowarp.clio/flows/workflow.py"
)


def _flow_module() -> Any:
    spec = importlib.util.spec_from_file_location("clio_core_workflow_flow", _FLOW_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class ScriptedCall:
    def __init__(self, key: str) -> None:
        self.key = key
        self.invocation = key
        self.execution_deadline: str | None = None
        self.label = ""
        self.model = ""
        self.workflow_step: dict[str, Any] | None = None
        self.editor: dict[str, Any] | None = None
        self._future: asyncio.Future[Any] = asyncio.get_running_loop().create_future()

    def finish(self, result: CallResult) -> None:
        self._future.set_result(result)

    def __await__(self) -> Any:
        return self._future.__await__()


class ScriptedCtx:
    def __init__(self) -> None:
        self.started: list[ScriptedCall] = []
        self.events: list[dict[str, Any]] = []
        self.workflow_state: dict[str, Any] = {}
        self.conflicts: list[dict[str, Any]] = []
        self.resolution = SimpleNamespace(flows=())
        self.run_id = "run-1"

    def call(self, target: Any, input: Any = None, *, key: str = "", **kwargs: Any) -> ScriptedCall:
        del kwargs
        call = ScriptedCall(key)
        call.input = input
        call.kind = "tool" if str(target) == "shell" else "agent"
        self.started.append(call)
        return call

    async def step(self, fn: Any, *args: Any) -> Any:
        if getattr(fn, "__name__", "") == "_bounds":
            return {"max_added_steps": None, "max_edit_rounds": None}
        return fn(*args)

    async def publish(self, view: dict[str, Any]) -> None:
        del view

    async def record_event(self, event: dict[str, Any]) -> None:
        self.events.append(event)

    async def wait_calls(self, count: int) -> ScriptedCall:
        for _ in range(100):
            if len(self.started) >= count:
                return self.started[count - 1]
            await asyncio.sleep(0)
        raise AssertionError(f"expected {count} calls, saw {[call.key for call in self.started]}")


def _child(handle: str, **state: Any) -> CallResult:
    return CallResult({"answer": handle, "workflow_state": state}, handle=handle, target=handle)


def test_a_deadline_cancel_is_at_or_after_the_stored_deadline() -> None:
    assert cancellation_is_deadline("2026-10-30T00:00:02+00:00", "2026-10-30T00:00:02+00:00")
    assert not cancellation_is_deadline("2026-10-30T00:00:01+00:00", "2026-10-30T00:00:02+00:00")
    assert not cancellation_is_deadline(None, "2026-10-30T00:00:02+00:00")


def test_workflow_rejects_a_bad_cap_or_a_bad_deadline() -> None:
    with pytest.raises(WorkflowError, match="max_concurrency"):
        Workflow.from_dict({"steps": [{"id": "a", "target": "t"}], "max_concurrency": True})
    with pytest.raises(WorkflowError, match="timeout_s"):
        Workflow.from_dict({"steps": [{"id": "a", "target": "t", "timeout_s": -1}]})


@pytest.mark.concurrency
async def test_an_unset_cap_starts_every_ready_step() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "steps": [
                        {"id": "a", "target": "writer"},
                        {"id": "b", "target": "writer"},
                        {"id": "c", "target": "writer"},
                        {"id": "d", "target": "writer"},
                    ]
                }
            },
            ctx,
        )
    )
    await ctx.wait_calls(4)
    assert [call.key for call in ctx.started] == ["step:a", "step:b", "step:c", "step:d"]
    for call in ctx.started:
        call.finish(_child(call.key))
    await asyncio.wait_for(task, 2)


@pytest.mark.concurrency
async def test_max_concurrency_starts_the_next_step_after_the_first_finishes() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "max_concurrency": 1,
                    "steps": [
                        {"id": "a", "target": "writer"},
                        {"id": "b", "target": "writer"},
                    ],
                }
            },
            ctx,
        )
    )
    first = await ctx.wait_calls(1)
    assert [call.key for call in ctx.started] == ["step:a"]
    first.finish(_child("ha", one=True))
    second = await ctx.wait_calls(2)
    assert second.key == "step:b"
    second.finish(_child("hb", two=True))
    result = await asyncio.wait_for(task, 2)
    assert result["workflow_state"] == {"one": True, "two": True}


@pytest.mark.concurrency
@pytest.mark.parametrize("finish_first", ["a", "b"])
async def test_workflow_state_folds_in_definition_order(finish_first: str) -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "steps": [
                        {"id": "a", "target": "writer"},
                        {"id": "b", "target": "writer"},
                    ]
                }
            },
            ctx,
        )
    )
    await ctx.wait_calls(2)
    by_key = {call.key: call for call in ctx.started}
    order = ["step:a", "step:b"] if finish_first == "a" else ["step:b", "step:a"]
    by_key[order[0]].finish(
        _child(
            "ha" if order[0].endswith("a") else "hb",
            shared="from-a" if order[0].endswith("a") else "from-b",
        )
    )
    await asyncio.sleep(0)
    by_key[order[1]].finish(
        _child(
            "hb" if order[1].endswith("b") else "ha",
            shared="from-b" if order[1].endswith("b") else "from-a",
        )
    )
    result = await asyncio.wait_for(task, 2)
    assert result["workflow_state"]["shared"] == "from-b"
    assert result["conflicts"] == [{"key": "shared", "earlier": "ha", "later": "hb", "index": 1}]
    assert ctx.events[-1]["event"] == "workflow_state_conflict"
    assert not hasattr(ctx, "_state_sources")


@pytest.mark.concurrency
async def test_a_reference_carries_workflow_state_and_after_alone_does_not() -> None:
    """``$a`` is the data edge. ``after`` only waits, so an input that does not
    name ``$a`` does not receive ``a``'s state."""

    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "steps": [
                        {"id": "a", "target": "writer"},
                        {
                            "id": "named",
                            "target": "reader",
                            "after": ["a"],
                            "input": "sum $a",
                        },
                        {
                            "id": "wait",
                            "target": "reader",
                            "after": ["a"],
                            "input": "read the file",
                        },
                    ]
                }
            },
            ctx,
        )
    )
    writer = await ctx.wait_calls(1)
    writer.finish(_child("ha", row_count=375, anomaly_count=4))
    named = await ctx.wait_calls(2)
    waiting = await ctx.wait_calls(3)
    assert named.key == "step:named"
    assert "row_count" in named.input and "375" in named.input
    assert "anomaly_count" in named.input and "4" in named.input
    assert waiting.key == "step:wait"
    assert waiting.input == "read the file"
    named.finish(_child("hn"))
    waiting.finish(_child("hw"))
    await asyncio.wait_for(task, 2)


def test_a_whole_reference_is_the_final_answer_and_its_field_the_typed_state() -> None:
    """A value position (a tool argument, a parser) gets the answer, not a record."""

    module = _flow_module()
    results = {"a": _child("/data/run.parquet", row_count=375)}
    assert module._substitute({"path": "$a"}, "", results) == {"path": "/data/run.parquet"}
    assert module._substitute("$a.workflow_state", "", results) == {"row_count": 375}
    assert module._substitute("n=$a.workflow_state.", "", results) == 'n={"row_count": 375}.'
    assert module._substitute("$task.workflow_state", "T", results) == "T.workflow_state"


def test_a_reference_in_text_reads_the_whole_response_and_its_state() -> None:
    """The answer may be only an addendum after a late result; a reader gets all of it."""

    module = _flow_module()
    result = CallResult(
        {
            "answer": "addendum",
            "response_parts": [
                {"type": "text", "text": "first findings"},
                {"type": "text", "text": "addendum"},
            ],
            "workflow_state": {"rows": 3},
        },
        handle="ha",
    )
    assert module._substitute("Review $a.", "", {"a": result}) == (
        'Review first findings\n\naddendum\n\nworkflow_state: {"rows": 3}.'
    )
    assert module._substitute("$a", "", {"a": result}) == "addendum"
    plain = CallResult({"answer": "only", "response_parts": [{"type": "text", "text": "only"}]})
    assert module._substitute("see $a", "", {"a": plain}) == "see only"
    no_text = CallResult({"answer": "kept", "response_parts": [{"type": "image"}]})
    assert module._substitute("see $a", "", {"a": no_text}) == "see kept"


def test_a_forked_reference_reads_the_family_in_each_form() -> None:
    module = _flow_module()
    results = {"d": _child("one", n=1), "d~1": _child("two", n=2)}
    assert module._substitute("$d", "", results) == "[d]\none\n\n[d~1]\ntwo"
    assert module._substitute("$d.workflow_state", "", results) == {
        "d": {"n": 1},
        "d~1": {"n": 2},
    }
    assert module._substitute("see $d", "", results) == (
        'see [d]\none\n\nworkflow_state: {"n": 1}\n\n[d~1]\ntwo\n\nworkflow_state: {"n": 2}'
    )


async def test_a_step_without_input_waits_and_receives_no_dependency_record() -> None:
    """A read after a write waits for it; nothing of the write's result is passed on."""

    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "steps": [
                        {"id": "write", "target": "writer"},
                        {
                            "id": "read",
                            "target": "reader",
                            "after": ["write"],
                            "description": "read out.txt",
                        },
                        {"id": "bare", "target": "reader", "after": ["write"]},
                    ]
                },
                "task": "t",
            },
            ctx,
        )
    )
    writer = await ctx.wait_calls(1)
    await asyncio.sleep(0)
    assert len(ctx.started) == 1
    writer.finish(_child("hw", written="out.txt"))
    read = await ctx.wait_calls(2)
    bare = await ctx.wait_calls(3)
    assert read.input == {"task": "t", "instructions": "read out.txt"}
    assert bare.input == "t"
    read.finish(_child("hr"))
    bare.finish(_child("hb"))
    await asyncio.wait_for(task, 2)


@pytest.mark.concurrency
async def test_a_dependent_waits_on_its_dependency_not_a_sibling() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {
                "workflow": {
                    "steps": [
                        {"id": "a", "target": "writer"},
                        {"id": "b", "target": "writer"},
                        {"id": "c", "target": "reader", "after": ["a"]},
                    ]
                }
            },
            ctx,
        )
    )
    await ctx.wait_calls(2)
    by_key = {call.key: call for call in ctx.started}
    by_key["step:b"].finish(_child("hb", shared="from-b"))
    await asyncio.sleep(0)
    assert "step:c" not in {call.key for call in ctx.started}
    by_key["step:a"].finish(_child("ha", shared="from-a"))
    reader = await ctx.wait_calls(3)
    assert reader.key == "step:c"
    reader.finish(_child("hc", consumed=True))
    result = await asyncio.wait_for(task, 2)
    assert result["workflow_state"]["shared"] == "from-b"
    assert result["workflow_state"]["consumed"] is True


async def _offer(stall: str | None) -> str:
    ctx = ScriptedCtx()
    module = _flow_module()
    workflow = Workflow.from_dict({"steps": [{"id": "a", "target": "writer"}]})
    run = module._WorkflowRun(ctx, workflow, {"editors": ["critic"]})
    run.errors["a"] = {"stall": stall} if stall else {"reason": "call_failed"}
    offer = asyncio.create_task(run._offer_stall("a", CallCancelled("ended", handle="ha")))
    call = await ctx.wait_calls(1)
    offered = call.input["stall"]["stall"]
    call.finish(CallResult({"answer": "none"}, handle="editor"))
    await asyncio.wait_for(offer, 2)
    return offered


async def test_a_deadline_is_offered_to_editors_as_step_timeout() -> None:
    assert await _offer("step_timeout") == "step_timeout"
    assert await _offer(None) == "step_failed"


async def test_a_tool_deadline_stalls_instead_of_being_ignored() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    with pytest.raises(FlowStall) as raised:
        await module.WorkflowFlow().forward(
            {"workflow": {"steps": [{"id": "a", "target": "shell", "timeout_s": 1}]}},
            ctx,
        )
    assert raised.value.stall == "timeout_requires_task"
    assert raised.value.details["step"] == "a"
    assert ctx.started[0].execution_deadline is None


async def test_a_step_deadline_is_passed_on_the_call() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {"workflow": {"steps": [{"id": "a", "target": "writer", "timeout_s": 5}]}},
            ctx,
        )
    )
    call = await ctx.wait_calls(1)
    assert call.execution_deadline is not None
    assert call.execution_deadline.endswith("+00:00")
    call.finish(_child("ha", done=True))
    await asyncio.wait_for(task, 2)


async def test_a_step_named_after_a_repaired_step_waits_on_its_repair() -> None:
    """2026-11-29 live: a repair of a failed repair named the first failed step in
    ``after``. That step stays ``repaired``, so the new repair and the dependent moved
    onto it never started, and the run ended completed. SABOTAGE: drop the stand-in
    lookup in ``_add`` and ``r2`` waits on ``slow``."""
    module = _flow_module()
    workflow = Workflow.from_dict(
        {
            "steps": [
                {"id": "slow", "target": "writer"},
                {"id": "report", "target": "writer", "after": ["slow"]},
                {"id": "editor", "target": "writer"},
            ]
        }
    )
    run = module._WorkflowRun(ScriptedCtx(), workflow, {"editors": ["critic"]})
    run.status.update(slow="failed", editor="completed")
    repair = {"target": "writer", "after": ["slow"]}
    assert await run._add({**repair, "step_id": "r1"}, "repair:slow", 0, repairing="slow")
    run.status["r1"] = "failed"
    assert await run._add({**repair, "step_id": "r2"}, "repair:r1", 0, repairing="r1")
    assert run.steps["r2"].after == ()
    assert run.steps["report"].after == ("r2",)
    assert await run._add({**repair, "step_id": "x"}, "editor", 0, repairing="")
    assert run.steps["x"].after == ("r2", "editor")


async def test_an_editor_sees_the_graph_not_another_steps_assignment() -> None:
    """A repair followed an editor step's instruction to cancel ``later``, because every
    editor call received every step's input. The live view keeps the assignments.
    SABOTAGE: give the repair ``summary()`` and the cancel instruction is in its graph."""
    ctx = ScriptedCtx()
    module = _flow_module()
    workflow = Workflow.from_dict(
        {
            "steps": [
                {"id": "slow", "target": "writer", "input": "count the rows"},
                {"id": "editor", "target": "critic", "input": "Cancel the step named later."},
                {
                    "id": "later",
                    "target": "writer",
                    "after": ["slow"],
                    "description": "write it up",
                },
            ]
        }
    )
    run = module._WorkflowRun(ctx, workflow, {"editors": ["critic"]})
    recorded = {row["id"]: row.get("input") for row in run.summary()["steps"]}
    assert recorded["editor"] == "Cancel the step named later."
    run.errors["slow"] = {"stall": "step_timeout"}
    offer = asyncio.create_task(run._offer_stall("slow", CallCancelled("deadline", handle="hs")))
    call = await ctx.wait_calls(1)
    assert call.key == "repair:slow:critic"
    graph = call.input["workflow"]["steps"]
    assert all("input" not in row and "description" not in row for row in graph)
    assert {row["id"] for row in graph} == {"slow", "editor", "later"}
    assert call.input["stall"]["input"] == "count the rows"
    assert "description" not in call.input["stall"]
    call.finish(CallResult({"answer": "none"}, handle="editor"))
    await asyncio.wait_for(offer, 2)

    ctx = ScriptedCtx()
    task = asyncio.create_task(
        module.WorkflowFlow().forward(
            {"workflow": workflow.to_dict(), "editors": ["critic"]},
            ctx,
        )
    )
    editor = None
    for _ in range(100):
        editor = next((started for started in ctx.started if started.key == "step:editor"), None)
        if editor is not None:
            break
        await asyncio.sleep(0)
    assert editor is not None
    assert editor.input["assignment"] == "Cancel the step named later."
    assert all("input" not in row for row in editor.input["workflow"]["steps"])
    for _ in range(100):
        if task.done():
            break
        for started in ctx.started:
            if not started._future.done():
                started.finish(_child(started.key, done=True))
        await asyncio.sleep(0)
    await asyncio.wait_for(task, 2)


def test_a_reference_to_a_repaired_step_reads_its_repair() -> None:
    """A report named ``$slow`` after slow had been repaired, and the reference was
    still ``$slow`` in the report's input. SABOTAGE: substitute ``self.results``
    and this reference stays unresolved."""
    module = _flow_module()
    workflow = Workflow.from_dict(
        {
            "steps": [
                {"id": "slow", "target": "writer", "input": "count"},
                {"id": "report", "target": "writer", "input": "The count is $slow.workflow_state"},
            ]
        }
    )
    run = module._WorkflowRun(ScriptedCtx(), workflow, {"editors": ["critic"]})
    run.stand_ins["slow"] = "repair_slow"
    run.results["slow"] = _child("failed", row_count=0)
    run.results["repair_slow"] = _child("repair", row_count=3000)
    filled = run._input(run.steps["report"])
    assert "$slow" not in filled
    assert "3000" in filled
    assert "row_count" in filled
    # A repair of the repair: ``$slow`` reads the last stand-in, not the first.
    run.stand_ins["repair_slow"] = "repair_slow_v2"
    run.results["repair_slow_v2"] = _child("repair2", row_count=7)
    chained = run._input(run.steps["report"])
    assert "7" in chained
    assert "3000" not in chained


async def test_a_step_left_pending_stalls_instead_of_completing() -> None:
    ctx = ScriptedCtx()
    module = _flow_module()
    workflow = Workflow.from_dict(
        {
            "steps": [
                {"id": "a", "target": "writer"},
                {"id": "b", "target": "writer", "after": ["a"]},
            ]
        }
    )
    run = module._WorkflowRun(ctx, workflow, {})
    run.status["a"] = "repaired"
    with pytest.raises(FlowStall) as raised:
        await asyncio.wait_for(run.execute(), 2)
    assert raised.value.stall == "step_unreachable"
    assert raised.value.details["step"] == "b"
    assert ctx.started == []
