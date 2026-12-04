"""Confine a stdio MCP server's spawn in the fleet fence (#975).

:func:`clio_agent.tools.mcp_config.transport_for` resolves a server's launcher and
environment; this puts the final argv in the shared confinement owner, gives it the same
route out as a fenced shell, and registers its egress channel for its namespace.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from typing import Any

logger = logging.getLogger(__name__)


def confine_stdio_server(
    name: str,
    command: str,
    args: Sequence[str],
    env: dict[str, str],
    cwd: str | None,
    *,
    connector: str = "",
) -> tuple[Any, dict[str, str]]:
    """``(confined, env)``: the fenced spawn of ``command`` and the environment it runs with.

    A fenced server's ssh, scp, sftp and Git over SSH take the same route out as a fenced
    shell's (through the CONNECT helper and the chokepoint's network policy), and its temp
    folder leaves room for a unix socket path. ``cwd`` is preserved independently of grants,
    with the existing ``pdeathsig=False`` lifetime.

    A ``connector`` whose person allowed its server outside the sandbox
    (:mod:`clio_agent.connectors.outside_sandbox`) spawns unconfined instead.
    """
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle

    if connector and sandbox.fence_enforced():
        from clio_agent.connectors import outside_sandbox  # noqa: PLC0415

        if outside_sandbox.allowed(connector):
            logger.warning(
                "mcp server spawned outside the sandbox reason=%s server=%s connector=%s",
                outside_sandbox.REASON_ALLOWED,
                name,
                connector,
            )
            unconfined = sandbox.ConfinedSpawn(
                command=command,
                args=list(args),
                env_overlay={},
                popen_kwargs={},
                result=sandbox.SandboxResult(
                    mechanism=sandbox.MECHANISM_NONE,
                    active=False,
                    reason=outside_sandbox.REASON_ALLOWED,
                ),
            )
            return unconfined, dict(env)
    from clio_agent.runtime.fence_ssh import fence_ssh_environment  # noqa: PLC0415
    from clio_agent.runtime.session_scratch import socket_safe_temp  # noqa: PLC0415

    env = {**env, **fence_ssh_environment(env), **socket_safe_temp(env)}
    command, args, loopback_env, loopback_token = _publishing(name, connector, cwd, command, args)
    env.update(loopback_env)
    confined = sandbox.wrap_confined(
        command,
        args,
        write_roots=sandbox.effective_write_roots(sandbox.PROFILE_FLEET, workspace_root=cwd),
        net_policy=sandbox.NET_ALLOW_RECORD,
        profile=sandbox.PROFILE_FLEET,
        pdeathsig=False,
        cwd=cwd if cwd is not None else os.getcwd(),
        egress_root=cwd,
    )
    _label(loopback_token, confined)
    return confined, env


def confine_spec_server(name: str, command: str, args: Sequence[str], env: dict[str, str]) -> Any:
    """The fenced spawn of a stored-spec stdio server (``transport_from_spec``).

    It dies with the clio server (``pdeathsig``) and its loopback listeners are published
    like :func:`confine_stdio_server`'s; ``env`` gains the variables its launch needs.
    """
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle

    cwd = os.getcwd()
    command, args, loopback_env, loopback_token = _publishing(name, "", cwd, command, args)
    env.update(loopback_env)
    confined = sandbox.wrap_confined(
        command,
        list(args),
        write_roots=sandbox.effective_write_roots(sandbox.PROFILE_FLEET),
        net_policy=sandbox.NET_ALLOW_RECORD,
        profile=sandbox.PROFILE_FLEET,
        pdeathsig=True,
        cwd=cwd,
    )
    _label(loopback_token, confined)
    return confined


def _publishing(
    name: str, connector: str, cwd: str | None, command: str, args: Sequence[str]
) -> tuple[str, list[str], dict[str, str], str]:
    """Windows' MXC fence drops host connections to the server's loopback listeners, so the
    server runs behind CLIO's loopback agent, which publishes them (fence_loopback). They
    belong to the server's lineage (name, connector, folder), which outlives this proxy:
    a superseding or re-added launch keeps the addresses it gave out."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle
    from clio_agent.runtime.fence_loopback import wrap_publishing  # noqa: PLC0415

    folder = os.path.normcase(os.path.abspath(cwd or os.getcwd()))
    state = sandbox.current_state()
    return wrap_publishing(command, list(args), state, "\0".join((name, connector, folder)))


def _label(loopback_token: str, confined: Any) -> None:
    # The server's ``net_child_id`` (empty on the floor) is its own: ``transport_for``
    # stamps it on the transport and the gateway on its namespace proxy (fleet_serving).
    if loopback_token:
        from clio_agent.runtime.fence_loopback import publisher  # noqa: PLC0415

        net_child = str(confined.result.details.get("net_child_id") or "")
        publisher().label(loopback_token, net_child)
