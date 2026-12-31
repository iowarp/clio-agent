"""Start flows and workflows as owned work, and name a flow with ``@``."""

from clio import Capability, Mention, Plugin, PluginHost, native_tool, view_data

from .flows.arena import Arena
from .flows.council import Council


@view_data("find-flows")
async def find_flows(request: dict, host: PluginHost) -> list[dict]:
    """The flows of the conversation's agent whose name or description has the typed text in it,
    names first."""
    typed = request["text"].strip().casefold()
    flows = [
        flow
        for flow in await host.session.flows()
        if typed in f"{flow.id} {flow.description}".casefold()
    ]
    flows.sort(key=lambda flow: typed not in flow.id.casefold())
    return [{"id": flow.id, "detail": " ".join(flow.description.split())[:400]} for flow in flows]


@view_data("describe-flow")
async def describe_flow(request: dict, host: PluginHost) -> dict:
    """What a flow is for, its steps, and what starts it."""
    flow = next((flow for flow in await host.session.flows() if flow.id == request["id"]), None)
    if flow is None:
        raise LookupError(f"this conversation has no flow {request['id']!r}")
    said = [f"The flow {flow.id}, of the {flow.plugin} plugin. {flow.description}".strip()]
    if flow.shape:
        said.append(f"Its steps:\n{flow.shape}")
    said.append(
        f'To run it, call run_flow with flow="{flow.id}" and an input written from this message '
        "and the conversation, with any options and model the work needs."
    )
    return {"text": "\n".join(said)}


class Orchestration(Plugin):
    """Flows the model can start as owned work: run_workflow and run_flow, plus the council and
    arena flows."""

    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["orchestration", "flows", "workflows"]
    requires = ["delegation"]
    flows = [Arena, Council]
    mentions = [
        Mention(
            "flow",
            title="Flows",
            titles={"es": "Flujos", "el": "Ροές", "ja": "フロー"},
            icon="workflow",
            find=find_flows,
            describe=describe_flow,
        )
    ]
    data = [find_flows, describe_flow]
    capabilities = [Capability.session]
    tools = [
        # Listed directly whenever orchestration is active: orchestration.flows and study
        # skills name run_workflow and run_flow in the prompt alongside spawn_agents_parallel.
        native_tool("run_flow", defer=False),
        native_tool("run_workflow", defer=False),
    ]
