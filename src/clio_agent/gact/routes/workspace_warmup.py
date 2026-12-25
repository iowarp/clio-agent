"""Session-free MCP preparation for the temporary entry composer."""

from pathlib import Path

from fastapi import FastAPI, HTTPException

from clio_agent.gact.agents.resolution import SessionAgentUnavailable
from clio_agent.gact.mcp_user_configuration import McpUserConfigurationError
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.workspace_warmup import WarmupStatus, start_workspace_warmup_async


def register_workspace_warmup_route(app: FastAPI) -> None:
    """Register an idempotent, nonblocking request to prepare a workspace fleet."""

    def registered_root(wid: str) -> str:
        workspace = app.state.workspaces.get(wid)
        if workspace is None:
            raise HTTPException(status_code=404, detail=f"workspace not found: {wid}")
        root = workspace.root_path
        if not root or not Path(root).is_dir():
            raise HTTPException(status_code=409, detail="workspace root is unavailable")
        return root

    @app.post("/v1/workspaces/{wid}/warmup", status_code=202)
    async def warmup_workspace(wid: str) -> dict[str, WarmupStatus]:
        """Warm the registered root on this service, including remote services."""
        root = await run_off_loop(registered_root, wid)
        try:
            status = await start_workspace_warmup_async(app, root, workspace_id=wid)
        except SessionAgentUnavailable as exc:
            from clio_agent.gact.routes.session_creation import (  # noqa: PLC0415
                agent_unavailable_envelope,
            )

            raise HTTPException(status_code=422, detail=agent_unavailable_envelope(exc)) from exc
        except McpUserConfigurationError as exc:
            raise HTTPException(
                status_code=409, detail="Cannot read the saved MCP configuration."
            ) from exc
        return {"status": status}
