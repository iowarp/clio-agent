"""Whether an ACP program can start here, and how: its command or its plugin's launcher."""

from __future__ import annotations

import asyncio
import importlib
import os
import platform as std_platform
import shutil
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from clio_agent.gact.external_agents import coder_provider
from clio_agent.gact.external_agents.peer_process import has_write_fence
from clio_agent.gact.external_agents.types import (
    ExternalAgentAvailability,
    ExternalAgentDeclaration,
    ExternalAgentError,
    ExternalAgentLauncher,
    ExternalAgentLaunchPlan,
    as_mapping,
    coerce_availability,
    coerce_launch_plan,
)
from clio_agent.plugins.person_peers import PEER_MARKETPLACE
from clio_agent.plugins.records import SCRIPT_MARKETPLACE
from clio_agent.runtime.command_environment import without_own


def current_platform_name() -> str:
    sys_name = std_platform.system().strip().lower()
    if sys_name == "darwin":
        return "darwin"
    if sys_name == "windows" or sys.platform == "win32":
        return "windows"
    return "linux"


def service_refusal(declaration: ExternalAgentDeclaration) -> ExternalAgentAvailability | None:
    """Check declared host services against the active fence before provisioning a peer."""
    if not (declaration.model_proxy or declaration.mcp_bridge) or coder_provider.first_party(
        declaration
    ):
        return None
    from clio_agent.runtime import sandbox

    state = sandbox.current_state()
    if state is None or not state.active:
        return None
    isolated = as_mapping(state.details.get("codex_net")).get("isolated") is True
    if not isolated and state.details.get("clio_port_fence") != "kernel":
        return None
    services = []
    if declaration.model_proxy:
        services.append("model proxy")
    if declaration.mcp_bridge:
        services.append("MCP bridge")
    return ExternalAgentAvailability(
        available=False,
        reason="peer_services_isolated",
        message=f"The active sandbox prevents this agent from reaching CLIO's {' and '.join(services)}.",
        fix="Use a supported host where the confined worker can reach these services.",
        route="unavailable",
        details={"mechanism": state.mechanism, "services": services},
    )


def check_command_availability(command: str) -> ExternalAgentAvailability:
    """Check a plain ACP command against the live host fence, not a cached plugin verdict."""
    cmd = command.strip()
    if not cmd:
        return ExternalAgentAvailability(
            available=False,
            reason="command_missing",
            message="ACP agent command is not configured",
            route="unavailable",
        )
    resolved = cmd if Path(cmd).is_file() else shutil.which(cmd)
    if not resolved:
        return ExternalAgentAvailability(
            available=False,
            reason="command_not_found",
            message=f"Needs {cmd} installed on PATH",
            route="unavailable",
        )
    return _require_host_fence(
        ExternalAgentAvailability(available=True, route="local", details={"binary": resolved})
    )


def _require_host_fence(result: ExternalAgentAvailability) -> ExternalAgentAvailability:
    """Apply the live host prerequisite without changing a ready launcher's result."""
    from clio_agent.gact.sandbox_setup import REASON_SETUP_IN_PROGRESS, setup_in_progress
    from clio_agent.runtime import sandbox
    from clio_agent.runtime.sandbox_doctor import probe_sandbox

    # Startup publishes the new fence before releasing the setup lock.
    checking = setup_in_progress()
    state = sandbox.current_state()
    if state is not None and has_write_fence(state):
        return result
    if state is None or checking:
        return ExternalAgentAvailability(
            available=False,
            reason=REASON_SETUP_IN_PROGRESS if checking else sandbox.REASON_NOT_INSTALLED,
            message="Protected execution hasn't been verified yet. Retry when the check finishes.",
            route="unavailable",
        )
    return ExternalAgentAvailability(
        available=False,
        reason=state.reason or "sandbox_inactive",
        message="This local agent requires OS write protection. Check protected execution on this host.",
        fix=probe_sandbox(state=state).next_action,
        route="unavailable",
    )


def check_launcher_availability(
    declaration: ExternalAgentDeclaration, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """Check the launcher's declared prerequisites without preparing a session."""
    result = coerce_availability(launcher.check_availability())
    if not result.available:
        return result
    if result.route == "wsl2" and coder_provider.first_party(declaration):
        from clio_agent.gact.external_agents.coder_windows import check_protected_guest

        return check_protected_guest(result, launcher)
    if result.details.get("requires_host_fence") is True:
        return _require_host_fence(result)
    return result


async def check_launcher_availability_async(
    declaration: ExternalAgentDeclaration, launcher: ExternalAgentLauncher
) -> ExternalAgentAvailability:
    """Async counterpart to :func:`check_launcher_availability` with cancellable probing."""
    result = coerce_availability(await asyncio.to_thread(launcher.check_availability))
    if not result.available:
        return result
    if result.route == "wsl2" and coder_provider.first_party(declaration):
        from clio_agent.gact.external_agents.coder_windows import check_protected_guest_async

        return await check_protected_guest_async(result, launcher)
    if result.details.get("requires_host_fence") is True:
        return await asyncio.to_thread(_require_host_fence, result)
    return result


def load_launcher(declaration: ExternalAgentDeclaration) -> ExternalAgentLauncher | None:
    """Dynamically load a trusted plugin's declared launcher without core imports."""
    if not declaration.launcher_module:
        return None
    if not declaration.trusted:
        raise ExternalAgentError(
            f"External agent {declaration.id!r} launcher requires a trusted plugin",
            reason="plugin_not_trusted",
            plugin_id=declaration.plugin_id,
        )
    try:
        module = declaration.launcher_module
        if module.endswith(".py"):
            from clio_agent.plugins.loader import import_plugin_module

            parts = module.removesuffix(".py").split("/")
            if not declaration.plugin_root or not all(part.isidentifier() for part in parts):
                raise ValueError("Expected a plugin-relative Python launcher")
            root = Path(declaration.plugin_root)
            namespace = (root / "ai.iowarp.clio").resolve()
            if not (namespace / module).resolve(strict=True).is_relative_to(namespace):
                raise ValueError("Launcher is outside the plugin")
            mod = import_plugin_module(root, module)
        else:
            mod = importlib.import_module(module)
        obj = getattr(mod, declaration.launcher_attr or "launcher")
        if isinstance(obj, type):
            launcher = obj()
        elif callable(obj) and not hasattr(obj, "prepare_launch"):
            launcher = obj()
        else:
            launcher = obj
    except Exception as exc:  # noqa: BLE001
        raise ExternalAgentError(
            f"Failed to load launcher {declaration.launcher_module}: {exc}",
            reason="launcher_load_failed",
            module=declaration.launcher_module,
        ) from exc
    if not isinstance(launcher, ExternalAgentLauncher):
        raise ExternalAgentError(
            f"Launcher {declaration.launcher_module} does not satisfy ExternalAgentLauncher",
            reason="launcher_invalid",
        )
    return launcher


def build_launch_plan(
    declaration: ExternalAgentDeclaration,
    launcher: ExternalAgentLauncher | None,
    *,
    session_id: str,
    cwd: str,
    instance_home: str,
    proxy_url: str | None,
    proxy_token: str | None,
    proxy_token_env: str,
    model_id: str,
    model_protocol: str,
    model_metadata: Mapping[str, Any] | None,
    mcp_servers: Sequence[Mapping[str, Any]],
    metadata: Mapping[str, Any] | None,
) -> ExternalAgentLaunchPlan:
    """Have the launcher say how a session starts, or start the declared command itself."""
    if launcher is not None:
        try:
            raw_plan = launcher.prepare_launch(
                session_id=session_id,
                cwd=cwd,
                instance_home=instance_home,
                proxy_url=proxy_url,
                proxy_token=proxy_token,
                proxy_token_env=proxy_token_env,
                model_id=model_id,
                protocol=model_protocol,
                model_metadata=model_metadata,
                mcp_servers=mcp_servers,
                extra_env=declaration.env,
                metadata=metadata,
            )
        except ExternalAgentError:
            raise
        except Exception as exc:  # noqa: BLE001
            err_details: dict[str, Any] = {}
            raw_details = getattr(exc, "details", None)
            if isinstance(raw_details, Mapping):
                err_details.update(dict(raw_details))
            fix = str(getattr(exc, "fix", "") or "").strip()
            if fix and "fix" not in err_details:
                err_details["fix"] = fix
            raise ExternalAgentError(
                str(exc),
                reason=str(getattr(exc, "reason", "launcher_prepare_failed")),
                agent_id=declaration.id,
                **err_details,
            ) from exc
        return coerce_launch_plan(raw_plan)
    argv = (declaration.command, *declaration.args)
    # A program a script or a person named never passed a plugin's trust step, so it is
    # not given CLIO's own credentials, other scripts' tokens among them.
    named_by_plugin = declaration.marketplace not in {SCRIPT_MARKETPLACE, PEER_MARKETPLACE}
    env = {**os.environ, **declaration.env}
    if not named_by_plugin:
        env = without_own(env)
    if proxy_token:
        env[proxy_token_env] = proxy_token
    if proxy_url:
        env.setdefault("CLIO_MODEL_PROXY_URL", proxy_url)
    return ExternalAgentLaunchPlan(
        argv=argv,
        cwd=cwd,
        agent_cwd=cwd,
        env=env,
        route="local",
        mcp_servers=tuple(dict(row) for row in mcp_servers),
        metadata={} if named_by_plugin else {"inherit_env": False},
    )
