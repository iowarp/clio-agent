"""Folders granted to a run with nobody there, for as long as the run lasts.

Where nobody is asked about the folder a tool needs, the run's setting accepts it
(:mod:`clio_agent.gact.unattended_trust`, ``gact/unattended.py::grant_folders``).
The folder joins the workspace's permitted folders as a person's "Allow for workspace" does,
so the shell, the file tools and the workspace's MCP servers all have it, and it leaves
them when the run ends: no turn of the run's session tree is running any more.

The grant is held in this process only and never written to the workspace's record. A
server that stops takes it back too; a run resumed after a restart is granted it again
when a tool asks again.
"""

from __future__ import annotations

import logging
import threading
from pathlib import Path
from typing import Any

from clio_agent.gact.run_end import when_ended

logger = logging.getLogger(__name__)

_LOCK = threading.RLock()
#: Per granted ``(workspace root, folder)``, the runs (root session ids) that hold it.
_HELD: dict[tuple[str, str], set[str]] = {}


def grant(app: Any, session_id: str, row: dict[str, Any], folder: str) -> dict[str, Any]:
    """Grant ``folder`` to the run ``session_id`` belongs to, until it ends.

    Args:
        app: The running application.
        session_id: The session whose tool asked.
        row: The folder-access request.
        folder: The folder, resolved.
    """

    from clio_agent.gact.runtime import grants  # noqa: PLC0415
    from clio_agent.gact.unattended import run_root  # noqa: PLC0415
    from clio_agent.runtime import sandbox_roots  # noqa: PLC0415

    workspace_id = str(row["workspace_id"])
    workspace = app.state.workspaces.get(workspace_id)
    workspace_root = str(getattr(workspace, "root_path", "") or "")
    root = run_root(app, session_id)
    run = str(root.id if root is not None else session_id)
    with _LOCK:
        holders = _HELD.get((workspace_root, folder))
        had = Path(folder) in sandbox_roots.granted_write_roots(workspace_root)
        if holders is not None:
            holders.add(run)
        elif not had:
            _HELD[workspace_root, folder] = {run}
            sandbox_roots.register_write_root_grant(workspace_root, folder)
    when_ended(app, run, "clio-run-folders", end)
    if had:  # another run holds it, or the workspace has it for good
        return {"granted": True, "pattern": folder, "reason": grants.REASON_GRANT_LIVE}
    reason = grants.applied_reason(app, workspace_root, Path(folder))
    grants.emit_boundary_granted(
        app,
        kind=grants.KIND_ROOT,
        scope=grants.SCOPE_SESSION,
        grantor=grants.GRANTOR_POLICY,
        pattern=folder,
        workspace_id=workspace_id,
        session_id=run,
        created_from_permission_id=str(row["id"]),
        reason=reason,
    )
    return {
        "granted": reason != grants.REASON_GRANT_ROOT_MISSING,
        "pattern": folder,
        "reason": reason,
        "restart_deferred": reason == grants.REASON_GRANT_DEFERRED_BUSY,
    }


def end(app: Any, run: str) -> None:
    """Take back every folder only ``run`` holds."""

    from clio_agent.gact.runtime import grants  # noqa: PLC0415
    from clio_agent.gact.runtime.egress_workspace import _workspace_id_for_root  # noqa: PLC0415
    from clio_agent.runtime import sandbox_roots  # noqa: PLC0415

    over: list[tuple[str, str]] = []
    with _LOCK:
        for (workspace_root, folder), holders in list(_HELD.items()):
            holders.discard(run)
            if holders:
                continue
            del _HELD[workspace_root, folder]
            if not grants.workspace_keeps(app, workspace_root, Path(folder)):
                sandbox_roots.revoke_write_root_grant(workspace_root, folder)
                over.append((workspace_root, folder))
    for workspace_root, folder in over:
        restart = grants._request_fleet_restart(app, workspace_root, widened=True)
        logger.info(
            "run folder grant ended run=%s folder=%s servers=%s reason=run_ended",
            run,
            folder,
            restart,
        )
        grants.emit_boundary_revoked(
            app,
            kind=grants.KIND_ROOT,
            scope=grants.SCOPE_SESSION,
            grantor=grants.GRANTOR_POLICY,
            pattern=folder,
            workspace_id=_workspace_id_for_root(app, workspace_root),
            session_id=run,
        )


__all__ = ["end", "grant"]
