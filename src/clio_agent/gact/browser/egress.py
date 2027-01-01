"""Chromium's subresource egress in a deny-mode workspace: through CLIO's chokepoint.

The browser's own requests are not the kernel's, so they do not pass the kernel's fence.
Top-level navigation is gated per host (:mod:`.host_gate`). When the workspace that starts
a profile's browser runs deny-mode egress, Chromium is launched with a per-child channel of
:mod:`clio_agent.runtime.net_chokepoint` as its proxy, so subresources meet the same
chokepoint and the same egress records. The channel is attributed to that workspace; a
profile later shared by a session of another workspace keeps it (BR24). Each launch and
each agent call records the conversation driving the browser, so its asks reach that
conversation (:func:`drives`). A run with a network list of its own
(:mod:`clio_agent.gact.run_network`) starts its browser the same way. Otherwise subresources
load as in any browser.
"""

from __future__ import annotations

import uuid
from typing import Any

from clio_agent.runtime import trace

__all__ = ["close_channel", "drives", "proxy_for"]


def _workspace(app: Any, session_id: str) -> tuple[str, str]:
    sessions = getattr(getattr(app, "state", None), "sessions", None)
    session = sessions.get(session_id) if sessions is not None else None
    workspace_id = str(getattr(session, "workspace_id", "") or "")
    workspaces = getattr(app.state, "workspaces", None) if app is not None else None
    workspace = workspaces.get(workspace_id) if workspaces is not None and workspace_id else None
    return workspace_id, str(getattr(workspace, "root_path", "") or "")


def proxy_for(app: Any, session_id: str) -> tuple[dict[str, str] | None, str]:
    """``(proxy, channel_id)`` for a launch: a chokepoint channel in deny mode or for a run
    with a network list, else none.

    Raises:
        BrowserError: ``browser_egress_unavailable`` when a channel is needed and none could
            be opened (the browser never runs unproxied then).
    """
    if app is None:
        return None, ""
    from clio_agent.gact.run_network import allowed_hosts  # noqa: PLC0415
    from clio_agent.gact.runtime.grants import workspace_deny_mode  # noqa: PLC0415

    workspace_id, root = _workspace(app, session_id)
    if not workspace_deny_mode(app, workspace_id) and allowed_hosts(app, session_id) is None:
        return None, ""
    from clio_agent.gact.browser.settings import BrowserError  # noqa: PLC0415
    from clio_agent.runtime import net_chokepoint  # noqa: PLC0415

    channel = f"browser_{uuid.uuid4().hex[:12]}"
    port = net_chokepoint.open_child_channel(
        channel, mechanism=net_chokepoint.MECHANISM_ENV_COOPERATIVE, workspace_root=root
    )
    if not port:
        raise BrowserError(
            "browser_egress_unavailable",
            "this conversation may reach only some hosts and CLIO could not open the proxy "
            "that holds the browser to them",
        )
    trace.event("BROWSER", "browser egress through chokepoint channel=%s port=%s", channel, port)
    from clio_agent.tools.caller_scope import active_caller  # noqa: PLC0415

    caller = active_caller()
    drives(app, channel, session_id, caller if caller[0] == session_id else ("", ""))
    # Chromium bypasses the proxy for loopback unless told not to.
    user, secret = net_chokepoint.channel_credentials(channel)
    proxy = {"server": f"http://127.0.0.1:{port}", "bypass": "<-loopback>"}
    return {**proxy, "username": user, "password": secret}, channel


def drives(app: Any, channel: str, session_id: str, caller: tuple[str, str] = ("", "")) -> None:
    """Record that ``session_id`` drives the browser on ``channel`` now.

    The profile's pages serve several conversations, so its egress outside any call is
    attributed to the conversation that drove the browser last; ``caller`` is the calling
    ``(session, root)`` when known (:mod:`clio_agent.runtime.egress_origin`).
    """
    if not channel:
        return
    from clio_agent.runtime import egress_origin  # noqa: PLC0415

    session, root = caller if caller[0] else (session_id, "")
    if session and not root:
        from clio_agent.gact.runtime.tool_session import _tree_root  # noqa: PLC0415

        root = _tree_root(app, session)
    egress_origin.opened(channel, session, root)


def close_channel(channel: str) -> None:
    """Close a profile's chokepoint channel when its browser closes."""
    from clio_agent.runtime import net_chokepoint  # noqa: PLC0415

    net_chokepoint.close_child_channel(channel)
