"""Start flows and workflows as owned work."""

from clio import Plugin, native_tool

from .flows.arena import Arena
from .flows.council import Council


class Orchestration(Plugin):
    """Flows the model can start as owned work: run_workflow and run_flow, plus the council and
    arena flows."""

    version = "1.0.0"
    author = "IoWarp Team"
    license = "BSD-3-Clause"
    keywords = ["orchestration", "flows", "workflows"]
    requires = ["delegation"]
    flows = [Arena, Council]
    tools = [
        # Listed directly whenever orchestration is active: orchestration.flows and study
        # skills name run_workflow and run_flow in the prompt alongside spawn_agents_parallel.
        native_tool("run_flow", defer=False),
        native_tool("run_workflow", defer=False),
    ]
