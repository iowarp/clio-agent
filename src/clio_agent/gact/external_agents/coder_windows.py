"""Qualify the installed coding guest from the protected Windows worker context."""

from __future__ import annotations

import json
import os
import subprocess
from dataclasses import replace

from clio_agent import paths
from clio_agent.gact.external_agents.types import ExternalAgentAvailability, as_mapping
from clio_agent.runtime import sandbox
from clio_agent.runtime.sandbox_doctor import probe_sandbox
from clio_agent.runtime.status import IntegrationState


def _probe(executable: str, distro: str) -> subprocess.CompletedProcess[bytes]:
    """Use the ACP shell profile with only disposable storage and no provider credentials."""
    root = paths.user_cache_dir() / "coder-wsl-probe"
    root.mkdir(parents=True, exist_ok=True)
    plan = sandbox.wrap_confined(
        executable,
        ["check-wsl", f"--distro={distro}"],
        write_roots=[root, paths.workspace_cache_dir(root)],
        profile=sandbox.PROFILE_SHELL,
        pdeathsig=True,
        cwd=root,
    )
    try:
        if not plan.result.active or plan.result.mechanism == sandbox.MECHANISM_NONE:
            raise sandbox.SandboxCompositionError(plan.result.reason)
        env = {
            key: os.environ[key]
            for key in ("PATH", "SystemRoot", "USERPROFILE", "APPDATA", "LOCALAPPDATA")
            if key in os.environ
        }
        return subprocess.run(
            [plan.command, *plan.args],
            cwd=root,
            env={**env, "PYTHONSAFEPATH": "1", "PYTHONDONTWRITEBYTECODE": "1", **plan.env_overlay},
            stdin=subprocess.DEVNULL,
            capture_output=True,
            timeout=30,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
            **plan.popen_kwargs,
        )
    finally:
        plan.release()


def check_protected_guest(guest: ExternalAgentAvailability) -> ExternalAgentAvailability:
    """A guest registered for the server may be inaccessible to the Windows sandbox."""
    host = probe_sandbox()
    details = {
        **guest.details,
        "guest_available": True,
        "host_protection_ready": host.state is IntegrationState.READY,
    }
    if host.state is not IntegrationState.READY:
        return ExternalAgentAvailability(
            available=False,
            reason=host.details["reason"],
            message="The WSL2 guest is ready, but Windows protected execution is not ready.",
            fix=host.next_action,
            route="unavailable",
            details=details,
        )

    details["host_implementation"] = as_mapping(host.details.get("codex")).get("implementation")
    message = "The protected Windows worker could not verify the selected WSL2 guest."
    reason = "wsl_protected_probe_failed"
    try:
        result = _probe(details["binary"], details["distro"])
        details["probe_exit"] = result.returncode
        report = as_mapping(json.loads(result.stdout))
    except (OSError, subprocess.TimeoutExpired, sandbox.SandboxCompositionError, ValueError) as exc:
        details["probe_error"] = type(exc).__name__
    else:
        if (
            result.returncode == 0
            and report.get("available") is True
            and report.get("distro") == details["distro"]
            and report.get("fence") == details["fence"]
        ):
            return replace(guest, details={**details, "protected_guest_available": True})
        if report.get("reason"):
            details["guest_reason"] = report["reason"]
            if report["reason"] == "wsl_access_denied":
                reason = "wsl_protected_access_denied"
                message = "Windows denied the protected worker access to WSL2 (Wsl/E_ACCESSDENIED)."
    return ExternalAgentAvailability(
        available=False,
        reason=reason,
        message=message,
        fix="Use a CLIO host where the protected worker can access the same WSL2 distribution.",
        route="unavailable",
        details={**details, "protected_guest_available": False},
    )
