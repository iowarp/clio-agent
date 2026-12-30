"""Whether something an agent started runs, or just ran, outside CLIO's sandbox.

"Keep applying my changes" rests on the sandbox keeping an agent's commands away from the
plugin files. While a command or a server runs outside it, a change to a file may not be the
person's, so that change is asked about.
"""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

from clio_agent.gact.runtime.app_state import per_app_dict
from clio_agent.runtime import sandbox, sandbox_outside


def ran_outside(app: Any) -> bool:
    """Whether a command or a server was outside the sandbox since the last time this was asked.

    A command counts while the conversation it was allowed in is on a turn, too. Without a
    sandbox everything runs outside it.
    """

    looks = per_app_dict("outside_fence_looks", app=app)
    last, looks["at"] = str(looks.get("at") or ""), datetime.now(UTC).isoformat()
    return not sandbox.fence_enforced() or _command(app, last) or _server(app)


def _command(app: Any, last: str) -> bool:
    from clio_agent.gact.runtime.permission_actions import allows  # noqa: PLC0415
    from clio_agent.gact.session_settings_change import turn_running  # noqa: PLC0415

    for row in list(app.state.permissions.values()):
        call = row.get("tool_call") or {}
        given = call.get("input")
        if not isinstance(given, dict) or not allows(row.get("action")):
            continue
        if not sandbox_outside.requested(str(call.get("tool_name") or ""), given):
            continue
        if str(row.get("resolved_at") or "") >= last or turn_running(
            app, str(row.get("session_id") or "")
        ):
            return True
    return False


def _server(app: Any) -> bool:
    from clio_agent.connectors import outside_sandbox  # noqa: PLC0415
    from clio_agent.gact.connector_rebind import _executors  # noqa: PLC0415

    agent = getattr(app.state, "agent", None)
    connectors = {
        str(getattr(spec, "connector", "") or "")
        for _root, executor in (_executors(agent) if agent is not None else ())
        for spec in (getattr(executor, "_clio_namespace_specs", None) or {}).values()
    }
    return any(outside_sandbox.allowed(connector) for connector in connectors - {""})


__all__ = ["ran_outside"]
