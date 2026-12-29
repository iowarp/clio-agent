"""Shared menu and execution boundary for a trusted session launcher's commands."""

from __future__ import annotations

import ipaddress
import logging
import os
import shlex
import subprocess
from collections.abc import Awaitable, Callable, Iterator, Mapping
from contextlib import AsyncExitStack, contextmanager
from dataclasses import replace
from pathlib import Path
from typing import Any

from clio_agent.gact.auth import has_valid_bearer, is_loopback_address, peer_address_from_scope
from clio_agent.gact.external_agents.acp import AcpExternalAgent
from clio_agent.gact.external_agents.script_peers import is_script_binding
from clio_agent.gact.external_agents.types import ExternalAgentError, ExternalAgentTurnOutcome
from clio_agent.gact.off_loop import join_cleanup, run_off_loop
from clio_agent.gact.peer_user import loopback_peer_is_server_user
from clio_agent.gact.runtime.command_table import command_cwd_for_request, command_row
from clio_agent.gact.turn_runner import TurnAdmissionError
from clio_agent.runtime import sandbox
from clio_agent.tools.execution import tool_workspace_context
from clio_agent.tools.file_policy import FileAccessPolicy, FilePolicyError

logger = logging.getLogger(__name__)


def _owner(manager: Any, binding: Mapping[str, Any]) -> tuple[AcpExternalAgent, Any]:
    agent = manager.get_agent(binding["id"])
    if not isinstance(agent, AcpExternalAgent) or (
        not agent.declaration.trusted or binding.get("plugin_id") != agent.declaration.plugin_id
    ):
        raise ExternalAgentError(
            "The trusted owner of this connection changed", reason="external_agent_plugin_changed"
        )
    return agent, agent._get_launcher()


def _specs(
    agent: AcpExternalAgent, launcher: Any, binding: Mapping[str, Any]
) -> Mapping[str, Mapping[str, Any]]:
    commands = getattr(launcher, "session_commands", None)
    if not callable(commands) or not callable(getattr(launcher, "run_session_command", None)):
        return {}
    specs = commands(binding, model_proxy=agent.declaration.model_proxy)
    if not isinstance(specs, Mapping) or not all(
        isinstance(name, str) and isinstance(spec, Mapping) for name, spec in specs.items()
    ):
        raise ExternalAgentError("Invalid command catalog", reason="launcher_invalid_response")
    return specs


def command_rows(app: Any, sid: str) -> list[dict[str, Any]]:
    """Only a trusted, installed launcher can supply handlers, never command files."""
    manager = getattr(app.state, "external_agents", None)
    if manager is None or not (binding := manager.session_binding(sid)):
        return []
    # A script's own peer has no launcher, so no commands.
    if binding.get("protocol") != "acp" or is_script_binding(binding):
        return []
    try:
        agent, launcher = _owner(manager, binding)
        specs = _specs(agent, launcher, binding)
    except ExternalAgentError as exc:
        logger.warning("external_commands_unavailable session=%s reason=%s", sid, exc.reason)
        return []
    rows = []
    for name, spec in specs.items():
        reason = spec.get("disabled_reason", "")
        rows.append(
            command_row(
                name,
                spec.get("qualifier") or agent.declaration.plugin_id,
                kind="builtin",
                plugin=agent.declaration.plugin_id,
                source="external_agent",
                external_agent_id=agent.id,
                handler=name,
                description=spec["description"],
                argument_hint=spec["argument_hint"],
                enabled=not reason,
                status="disabled" if reason else "available",
                disabled_reason=reason,
                disabled_detail=spec.get("disabled_detail", ""),
            )
        )
    return rows


def _authorize(request: Any, state: Any) -> None:
    """Require a bearer or the server account, even on a tokenless network bind."""
    token = getattr(state, "bearer_token", None)
    if has_valid_bearer(request.scope, token):
        return
    address = getattr(state, "peer_address_getter", peer_address_from_scope)(request.scope)
    try:
        ipaddress.ip_address(address or "")
    except ValueError:
        if token is None:  # An in-process ASGI client has no network peer.
            return
    if is_loopback_address(address) and not getattr(state, "loopback_requires_token", False):
        if getattr(state, "peer_user_check", loopback_peer_is_server_user)(request.scope):
            return
    if token is None and not is_loopback_address(address):
        raise ExternalAgentError(
            "Remote commands require a bearer token",
            reason="remote_code_requires_token",
            http_status=403,
        )
    raise ExternalAgentError(
        "Commands require an authenticated connection",
        reason="authentication_required",
        http_status=401,
    )


def _run_confined(
    executable: Path, args: list[str], *, home: Path, cwd: Path, env: Mapping[str, str]
) -> str:
    """Run the installed command without network, inherited credentials or workspace writes."""
    plan = sandbox.wrap_confined(
        str(executable),
        args,
        write_roots=[home],
        cwd=cwd,
        profile=sandbox.PROFILE_SHELL,
        net_policy=sandbox.NET_DENY,
    )
    try:
        if not plan.result.active:
            raise ExternalAgentError(
                "This operation requires confinement", reason="external_command_unconfined"
            )
        result = subprocess.run(
            [plan.command, *plan.args],
            cwd=cwd,
            timeout=30,
            capture_output=True,
            stdin=subprocess.DEVNULL,
            env=plan.launch_env(
                {
                    **{k: os.environ[k] for k in ("PATH", "SYSTEMROOT") if k in os.environ},
                    "HOME": str(home.parent),
                    "PYTHONSAFEPATH": "1",
                    "PYTHONDONTWRITEBYTECODE": "1",
                    **env,
                },
            ),
            **plan.popen_kwargs,
        )
    finally:
        plan.release()
    if result.returncode:
        raise ExternalAgentError(
            f"Native command failed (exit {result.returncode})", reason="external_command_failed"
        )
    return result.stdout.decode().strip()


async def run_command(
    app: Any,
    deps: Any,
    request: Any,
    sid: str,
    row: Mapping[str, Any],
    text: str,
    *,
    record: Callable[[str], Awaitable[Any]],
) -> dict[str, Any]:
    """Hold the turn and launch gates through publication, not through prompt dispatch."""
    _authorize(request, app.state)
    manager = app.state.external_agents
    runner = app.state.turn_runner
    await runner.settle_admission(sid)
    async with AsyncExitStack() as gates:
        with _command_errors():
            gates.enter_context(runner.session_change(sid))
            await gates.enter_async_context(
                manager._registry.session(sid, row["external_agent_id"])
            )
            session = app.state.sessions.get(sid)
            binding = manager.session_binding(sid) or {}
            if (
                not session
                or binding.get("id") != row["external_agent_id"]
                or binding.get("plugin_id") != row["plugin"]
                or binding.get("pending_rewind")
                or session.status in {"running", "stopping", "waiting_permission", "waiting_user"}
            ):
                raise ExternalAgentError(
                    "Command requires an idle bound session", reason="session_busy"
                )
            agent, launcher = _owner(manager, binding)
            command = row["handler"]
            spec = _specs(agent, launcher, binding).get(command)
            if not spec or spec.get("disabled_reason"):
                raise ExternalAgentError("Command is unavailable", reason="command_unavailable")
            if len(text.encode()) > 32768:
                raise ValueError("Command input exceeds 32 KiB.")
            words = shlex.split(text) or ["list"]
            modifying = words[0] not in spec.get("read_only", ())
            if modifying:
                action = spec.get("mutations", {}).get(words[0])
                if not action:
                    raise ValueError(spec["argument_hint"])
                deps.guard_direct_destructive_action(
                    app,
                    session_id=sid,
                    workspace_id=session.workspace_id,
                    tool_name=action,
                    args={"session_id": sid},
                    summary=f"Change /{command} in this thread",
                    reason=spec["change_reason"],
                )
                await join_cleanup(agent.stop_worker(sid))
                await manager._release_grants(sid)
            cwd = Path(binding["cwd"]).resolve()
            workspace = command_cwd_for_request(app, sid)

        def folder(path: str) -> str:
            target = cwd / path
            with tool_workspace_context(
                cwd if target.resolve().is_relative_to(cwd) else workspace or cwd
            ):
                return str(FileAccessPolicy.from_env().validate_read_directory(str(target)))

        async def finish() -> dict[str, Any]:
            with _command_errors():
                result = await run_off_loop(
                    launcher.run_session_command,
                    command,
                    words,
                    binding=binding,
                    instance_home=Path(manager._instance_home(agent.id, sid)),
                    folder=folder,
                    run_confined=_run_confined,
                )
                if not isinstance(result, dict) or (
                    not modifying and ("profile" in result or "prompt" in result)
                ):
                    raise ExternalAgentError(
                        "Unexpected command result", reason="launcher_invalid_response"
                    )
                if "profile" in result:
                    await run_off_loop(
                        manager._persist_binding,
                        sid,
                        binding={**binding, "command_profile": result["profile"]},
                    )
            if "prompt" not in result:
                await record(result["text"])
            return result

        return await join_cleanup(finish())


@contextmanager
def _command_errors() -> Iterator[None]:
    """Map launcher failures, never failures from recording a successful command."""
    try:
        yield
    except TurnAdmissionError as exc:
        raise ExternalAgentError("Command requires an idle session", reason="session_busy") from exc
    except FilePolicyError as exc:
        raise ExternalAgentError(
            str(exc), reason="folder_refused", cause=exc.code, http_status=403
        ) from exc
    except (FileNotFoundError, FileExistsError, NotADirectoryError, ValueError) as exc:
        raise ExternalAgentError(
            str(exc), reason="invalid_engine_command", http_status=422
        ) from exc
    except ExternalAgentError:
        raise
    except subprocess.TimeoutExpired as exc:
        raise ExternalAgentError(
            "Native command timed out", reason="external_command_timeout"
        ) from exc
    except (OSError, RuntimeError, subprocess.SubprocessError) as exc:
        raise ExternalAgentError(
            str(exc), reason=getattr(exc, "reason", "external_command_unavailable")
        ) from exc


async def settle_command(
    agent: Any, sid: str, user_message: Any, outcome: ExternalAgentTurnOutcome, ledger: Any
) -> ExternalAgentTurnOutcome:
    """Verify a command submitted as a turn against the peer's actual completed calls."""
    receipt = user_message.metadata.get("external_command_receipt")
    if receipt is None or not isinstance(agent, AcpExternalAgent):
        return outcome
    try:
        if not outcome.ok:
            return outcome
        verify = getattr(agent._get_launcher(), "session_command_receipt", None)
        if not callable(verify):
            raise ExternalAgentError(
                "Missing command receipt verifier", reason="command_unavailable"
            )
        try:
            text = verify(receipt, outcome.tool_calls)
            if not isinstance(text, str):
                raise ExternalAgentError(
                    "Invalid command receipt", reason="launcher_invalid_response"
                )
        except RuntimeError as exc:
            text = str(exc)
            reason = getattr(exc, "reason", "external_command_failed")
            outcome = replace(
                outcome,
                status="failed",
                stop_reason=reason,
                error=ExternalAgentError(text, reason=reason).to_error_dict(),
            )
        ledger.close_open_text()
        ledger.append_text_delta(agent.id, "answer", text)
        return replace(outcome, reply_text=text)
    finally:
        await join_cleanup(agent.stop_worker(sid))
