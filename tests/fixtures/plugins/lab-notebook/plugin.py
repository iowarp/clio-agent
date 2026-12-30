"""A small lab notebook: experiments, the readings under them, and what was concluded.

It has what a record of a study needs and nothing of the server but ``PluginHost``: entries of
its own types, linked to each other and to the calls they came from; one experiment read and
written from every branch of a conversation; a budget that holds when two branches spend at
once; and entries that go when the person rewinds past them.
"""

from __future__ import annotations

from typing import Any

from clio import Capability, Plugin, tool, view_data
from clio.host import (
    OWN_GROUP,
    CallStatus,
    HostError,
    HostReason,
    PluginHost,
    Record,
    RecordLink,
    RecordPage,
)


async def _experiment(host: PluginHost) -> str:
    """The experiment this conversation works on: its own, else the one it came from."""

    here = host.session
    for conversation in (here.id, here.root_id, here.fork_origin):
        if conversation and (found := await host.records.groups(conversation=conversation)):
            return found[0].id
    raise ValueError("start an experiment first")


def _left(page: RecordPage) -> float:
    """What is left of the budget, by the experiment and its readings."""

    budget = next(row.body["budget"] for row in page if row.kind == "experiment")
    return budget - sum(row.body["cost"] for row in page if row.kind == "reading")


def _shown(record: Record) -> dict[str, Any]:
    return {"id": record.id, **record.body}


@tool
async def start_experiment(question: str, budget: float, host: PluginHost) -> dict[str, Any]:
    """Start an experiment with a budget in minutes."""

    return _shown(
        await host.records.append(
            "experiment", {"question": question, "budget": budget}, group=OWN_GROUP
        )
    )


@tool
async def note_reading(call: str, field: str, cost: float, host: PluginHost) -> dict[str, Any]:
    """Note a value a call measured. The value is read from the call, never typed."""

    made = await host.calls.resolve(call)
    if made.status is CallStatus.running:
        raise ValueError(f"{call} still runs")
    value = await host.calls.field(call, field)
    group = await _experiment(host)
    while True:
        page = await host.records.query(group=group)
        if cost > (left := _left(page)):
            raise ValueError(f"{left:g} minutes are left, and this costs {cost:g}")
        try:
            return _shown(
                await host.records.append(
                    "reading",
                    {"tool": made.tool, "field": field, "value": value, "cost": cost},
                    links=[RecordLink("of", group), RecordLink("from", made.ref)],
                    group=group,
                    revision=page.revision,
                )
            )
        except HostError as changed:
            if changed.reason is not HostReason.records_changed:
                raise


@tool
async def conclude(text: str, readings: list[str], host: PluginHost) -> dict[str, Any]:
    """Say what the readings show. The person is asked before it stands."""

    group = await _experiment(host)
    answer = await host.questions.ask(f"Conclude: {text}?", about=readings, key=f"conclude:{text}")
    if not answer.approved:
        return {"accepted": False, "answered_by": answer.answered_by}
    links = [RecordLink("rests_on", reading) for reading in readings]
    body = {"text": text, "answered_by": answer.answered_by}
    return _shown(await host.records.append("conclusion", body, links=links, group=group))


@view_data("notebook")
async def notebook(request: dict[str, Any], host: PluginHost) -> dict[str, Any]:
    """An experiment from every branch, for the notebook's page."""

    page = await host.records.query(group=request.get("experiment") or await _experiment(host))
    branches = dict.fromkeys(row.conversation for row in page)
    return {
        "left": _left(page),
        "entries": [
            {**_shown(row), "kind": row.kind, "branch": row.conversation, "at": row.created_at}
            for row in page
        ],
        "branches": [(await host.session.about(branch)).title for branch in branches],
    }


class LabNotebook(Plugin):
    """Keeps experiments, their readings and what they show."""

    title = "Lab notebook"
    tools = [start_experiment, note_reading, conclude]
    data = [notebook]
    capabilities = [
        Capability.session,
        Capability.records,
        Capability.calls,
        Capability.questions,
    ]
