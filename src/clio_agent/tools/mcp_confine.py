"""Confine a stdio MCP server's spawn in the fleet fence (#975).

:func:`clio_agent.tools.mcp_config.transport_for` resolves a server's launcher and
environment; this puts the final argv in the shared confinement owner, gives it the same
route out as a fenced shell, and registers its egress channel for its namespace.
"""

from __future__ import annotations

import logging
import os
from collections.abc import Sequence
from dataclasses import replace
from functools import partial
from pathlib import Path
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
    served: str = "",
    source: str = "",
    handed: Sequence[str] = (),
    kit: bool = False,
    packages: Path | None = None,
) -> tuple[Any, dict[str, str]]:
    """``(confined, env)``: the fenced spawn of ``command`` and the environment it runs with.

    A fenced server's ssh, scp, sftp and Git over SSH take the same route out as a fenced
    shell's (through the CONNECT helper and the chokepoint's network policy), and its temp
    folder leaves room for a unix socket path. ``cwd`` is preserved independently of grants,
    with the existing ``pdeathsig=False`` lifetime. ``source`` is where the server is
    declared (``plugin:<id>``, ``user``, ``workspace``), which decides which launches are
    the same server for its loopback listeners (``fence_ownership.server_identity``).
    ``handed`` are the closed folders only this server reads
    (:mod:`clio_agent.runtime.clear_secrets`); the data folder of its plugin it also writes.
    ``served`` is what the person is asked by about what it is given, where it is no plugin's own
    (:func:`clio_agent.connectors.shared_sandbox.served`). ``kit`` says that it is declared as a server of ``clio-kit``'s.
    ``packages`` is the folder of its plugin's npm packages, for it to read.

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
            from clio_agent.runtime import sandbox_outside  # noqa: PLC0415

            unconfined = sandbox_outside.spawn(command, args, outside_sandbox.REASON_ALLOWED)
            return unconfined, dict(env)
    from clio_agent.connectors import shared_sandbox  # noqa: PLC0415 - import cycle
    from clio_agent.plugins import shared_sign_ins  # noqa: PLC0415 - import cycle
    from clio_agent.runtime import windows_containers  # noqa: PLC0415 - import cycle
    from clio_agent.runtime.clear_secrets import plugin_data_root  # noqa: PLC0415
    from clio_agent.runtime.fence_loopback_agent import VARIABLE  # noqa: PLC0415
    from clio_agent.runtime.fence_ssh import fence_ssh_environment  # noqa: PLC0415
    from clio_agent.runtime.session_scratch import socket_safe_temp  # noqa: PLC0415
    from clio_agent.runtime.windows_containers import Containers  # noqa: PLC0415

    env = {**env, **fence_ssh_environment(env), **socket_safe_temp(env)}
    lineage, identity = _lineage(name, connector, cwd, source)
    plugin = source.removeprefix("plugin:") if source.startswith("plugin:") else ""
    sharing = partial(shared_sign_ins.check, plugin, name) if plugin else None
    if served:
        sharing = partial(shared_sandbox.check, served)
    own = [Path(folder) for folder in handed]
    data = [folder for folder in own if folder.is_relative_to(plugin_data_root())]
    container = _container(command, args, env, cwd, source, data, kit, packages)

    def fenced(inside: Any) -> tuple[Any, str]:
        """Its spawn, in a container where ``inside`` says what it has there."""
        started = command, list(args)
        if inside is not None:
            started = windows_containers.started_by_python(command, args)
        program, rest, token = _publishing(
            lineage, identity, *started, env, contained=inside is not None
        )
        spawn = sandbox.wrap_confined(
            program,
            rest,
            write_roots=(
                *sandbox.effective_write_roots(sandbox.PROFILE_FLEET, workspace_root=cwd),
                *data,
            ),
            net_policy=sandbox.NET_ALLOW_RECORD,
            profile=sandbox.PROFILE_FLEET,
            pdeathsig=False,
            cwd=cwd if cwd is not None else os.getcwd(),
            egress_root=cwd,
            handed=own,
            runs_from=[
                *([Path(env["PLUGIN_ROOT"])] if env.get("PLUGIN_ROOT") else ()),
                *([packages] if packages is not None else ()),
            ],
            of_plugin=source.startswith("plugin:"),
            before_sharing=sharing,
            container=inside,
            ports=_loopback_ports(env) if inside is not None else (),
            cache=data[0] / ".cache" if inside is not None and data else None,
        )
        return spawn, token

    confined, loopback_token = fenced(container)
    found = confined.result.details
    if container is not None and found.get("container") != Containers.usable:
        # Its program does not work in one. In Codex's fence it shares the computer's loopback.
        confined.release()
        env.pop(VARIABLE, None)
        why = {key: found[key] for key in ("container", "container_detail") if key in found}
        confined, loopback_token = fenced(None)
        result = confined.result
        confined = replace(confined, result=replace(result, details={**result.details, **why}))
    confined, loopback_token = _publishing_outside(lineage, identity, confined, env, loopback_token)
    _label(loopback_token, confined, identity)
    return confined, env


def _container(
    command: str,
    args: Sequence[str],
    env: dict[str, str],
    cwd: str | None,
    source: str,
    data: Sequence[Path],
    kit: bool,
    packages: Path | None,
) -> Any:
    """What a plugin's server has in a Windows container of its own; None where there are none."""
    from clio_agent.runtime import sandbox, windows_containers  # noqa: PLC0415 - import cycle

    state = sandbox.current_state()
    if state is None or not source.startswith("plugin:"):
        return None
    if not windows_containers.usable(state.details):
        return None
    from clio_agent.runtime.read_profiles import plugin_server_profile  # noqa: PLC0415
    from clio_agent.tools.prepared_launch import packages_of  # noqa: PLC0415 - import cycle

    root = Path(env["PLUGIN_ROOT"]) if env.get("PLUGIN_ROOT") else None
    return plugin_server_profile(
        root,
        command,
        args,
        workspace=cwd or os.getcwd(),
        own=data,
        kit=kit,
        prepared=tuple(
            folder for folder in (packages_of(command, args), packages) if folder is not None
        ),
    )


def _loopback_ports(env: dict[str, str]) -> tuple[int, ...]:
    """The port of CLIO's loopback publisher, which a server in a container reaches by a pipe."""
    from clio_agent.runtime.fence_loopback_agent import VARIABLE  # noqa: PLC0415

    port = env.get(VARIABLE, "").partition(":")[0]
    return (int(port),) if port.isdigit() else ()


def confine_spec_server(
    name: str,
    command: str,
    args: Sequence[str],
    env: dict[str, str],
    *,
    given: Sequence[str] = (),
) -> Any:
    """The fenced spawn of a stored-spec stdio server (``transport_from_spec``).

    It dies with the clio server (``pdeathsig``) and its loopback listeners are published
    like :func:`confine_stdio_server`'s; ``env`` gains the variables its launch needs. ``given``
    names the values its caller gave it. Who installs a server through the API gives them there
    and then, with no conversation to ask in, so that the others can read them is recorded.
    """
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle
    from clio_agent.tools.execution import get_active_tool_workspace_root  # noqa: PLC0415

    cwd = os.getcwd()
    lineage, identity = _lineage(name, "", cwd, "")
    command, args, loopback_token = _publishing(lineage, identity, command, args, env)
    confined = sandbox.wrap_confined(
        command,
        list(args),
        write_roots=sandbox.effective_write_roots(sandbox.PROFILE_FLEET),
        net_policy=sandbox.NET_ALLOW_RECORD,
        profile=sandbox.PROFILE_FLEET,
        pdeathsig=True,
        cwd=cwd,
        belongs_to=get_active_tool_workspace_root(),  # else it is for no workspace at all
        before_sharing=lambda: [f"{name}/{variable}" for variable in given],
    )
    confined, loopback_token = _publishing_outside(
        lineage, identity, confined, env, loopback_token, pdeathsig=True
    )
    _label(loopback_token, confined, identity)
    return confined


def _lineage(name: str, connector: str, cwd: str | None, source: str) -> tuple[str, str]:
    """The server's loopback ``(lineage, identity)``. The lineage (name, connector, folder)
    outlives one proxy: a superseding or re-added launch keeps the addresses it gave out. The
    identity is the server whose launches' fences its listeners may be in (fence_loopback)."""
    from clio_agent.runtime.fence_ownership import server_identity  # noqa: PLC0415

    folder = os.path.normcase(os.path.abspath(cwd or os.getcwd()))
    lineage = "\0".join((name, connector, folder))
    return lineage, server_identity(source, name, connector, folder)


def _publishing(
    lineage: str,
    identity: str,
    command: str,
    args: Sequence[str],
    env: dict[str, str],
    *,
    contained: bool = False,
) -> tuple[str, list[str], str]:
    """A Windows container drops host connections to the server's loopback listeners, so the
    server runs behind CLIO's loopback agent inside the container, which publishes them. On
    Linux the agent goes around the fenced argv instead (:func:`_publishing_outside`)."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle
    from clio_agent.runtime.fence_loopback import AGENT_OUTSIDE, wrap_publishing  # noqa: PLC0415
    from clio_agent.runtime.windows_container_launch import own_python  # noqa: PLC0415
    from clio_agent.runtime.windows_containers import Containers  # noqa: PLC0415

    if AGENT_OUTSIDE:
        return command, list(args), ""
    state = sandbox.current_state()
    if contained and state is not None:
        state = replace(state, details={**state.details, "container": Containers.usable})
    command, wrapped, loopback_env, token = wrap_publishing(
        command, list(args), state, lineage, identity
    )
    env.update(loopback_env)
    if contained and token:
        command = own_python()  # CLIO's agent runs there, which needs no environment
    return command, wrapped, token


def _publishing_outside(
    lineage: str,
    identity: str,
    confined: Any,
    env: dict[str, str],
    token: str,
    *,
    pdeathsig: bool = False,
) -> tuple[Any, str]:
    """Linux's fence gives the server a network namespace of its own, out of the host's reach,
    so CLIO's loopback agent runs outside it, around the whole fenced argv; the publisher
    dials the server's listeners by joining that namespace. ``pdeathsig`` is reapplied
    outermost, so the agent dies with CLIO and the fence with the agent."""
    from clio_agent.runtime import sandbox  # noqa: PLC0415 - avoid import cycle
    from clio_agent.runtime.fence_loopback import AGENT_OUTSIDE, wrap_publishing  # noqa: PLC0415

    if not AGENT_OUTSIDE or not confined.result.active:
        return confined, token
    command, args, loopback_env, token = wrap_publishing(
        confined.command, confined.args, sandbox.current_state(), lineage, identity
    )
    if not token:
        return confined, token
    if pdeathsig:
        from clio_agent.tools.mcp_config import pdeathsig_wrapped_command  # noqa: PLC0415

        command, args = pdeathsig_wrapped_command(command, args)
    env.update(loopback_env)
    return replace(confined, command=command, args=args), token


def _label(loopback_token: str, confined: Any, identity: str) -> None:
    # The server's ``net_child_id`` (empty on the floor) is its own: ``transport_for``
    # stamps it on the transport and the gateway on its namespace proxy (fleet_serving).
    # A launch outside any turn borrows the conversation of another launch of the server.
    from clio_agent.runtime import egress_origin  # noqa: PLC0415

    net_child = str(confined.result.details.get("net_child_id") or "")
    egress_origin.serves(net_child, identity)
    if loopback_token:
        from clio_agent.runtime.fence_loopback import publisher  # noqa: PLC0415

        publisher().label(loopback_token, net_child)
