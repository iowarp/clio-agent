"""Start flows and workflows as owned work."""

from clio_agent.sdk import native_tool

# Listed directly whenever orchestration is active: orchestration.flows and study
# skills name run_workflow and run_flow in the prompt alongside spawn_agents_parallel.
run_flow = native_tool("run_flow", defer=False)
run_workflow = native_tool("run_workflow", defer=False)
