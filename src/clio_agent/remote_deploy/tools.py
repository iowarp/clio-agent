"""Presented native tools for site-agnostic remote CLIO deployment over ``clio-relay`` + JARVIS.

Follows ``docs/tool-result-presentation.md``: every tool defines a compact
action/subject row and structured human-readable blocks; raw JSON remains in
Technical details.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from clio_agent.gact.agents.tool_instrumentation import native_tool
from clio_agent.remote_deploy.orchestrator import (
    DEFAULT_APPROVAL_WAIT_S,
    DEFAULT_TURN_TIMEOUT_S,
    DEFAULT_WALLTIME_S,
    RemoteDeployError,
    get_remote_deploy_manager,
)

REMOTE_DEPLOY_TOOLS = (
    "deploy_remote_clio",
    "run_remote_clio_turn",
    "stop_remote_clio",
)


async def deploy_remote_clio(
    site: str,
    providers: list[str],
    reason: str = "",
    ttl_s: int = 3600,
    grant_id: str | None = None,
    wait_for_approval_s: float = DEFAULT_APPROVAL_WAIT_S,
    clio_python: str | None = None,
    workspace_dir: str | None = None,
    queue: str | None = None,
    walltime_s: int = DEFAULT_WALLTIME_S,
) -> dict[str, Any]:
    """Deploy an ephemeral, tmpfs-isolated CLIO agent on ``site`` via ``clio-relay`` + JARVIS."""
    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    if app is None:
        return {
            "error": "no_active_app",
            "message": "Remote CLIO deployment requires an active GACT server context.",
        }
    try:
        return await get_remote_deploy_manager().deploy(
            app,
            site=site,
            providers=providers,
            ttl_s=ttl_s,
            reason=reason,
            grant_id=grant_id,
            wait_for_approval_s=wait_for_approval_s,
            clio_python=clio_python,
            workspace_dir=workspace_dir,
            queue=queue,
            walltime_s=walltime_s,
        )
    except RemoteDeployError as exc:
        return exc.to_dict()


async def run_remote_clio_turn(
    deployment_id: str,
    prompt: str,
    provider_id: str | None = None,
    model_id: str | None = None,
    new_session: bool = False,
    timeout_s: float = DEFAULT_TURN_TIMEOUT_S,
) -> dict[str, Any]:
    """Send a prompt to a deployed remote CLIO agent and return its reply."""
    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    try:
        return await get_remote_deploy_manager().run_remote_turn(
            deployment_id=deployment_id,
            prompt=prompt,
            provider_id=provider_id,
            model_id=model_id,
            new_session=new_session,
            timeout_s=timeout_s,
            app=app,
        )
    except RemoteDeployError as exc:
        return exc.to_dict()


async def stop_remote_clio(
    deployment_id: str,
    revoke_grant: bool = True,
    reason: str = "Remote CLIO deployment stopped",
) -> dict[str, Any]:
    """Stop a deployed remote CLIO agent, tear down its tmpfs root, and close its relay stream."""
    from clio_agent.gact import context  # noqa: PLC0415

    app = context.active_app()
    try:
        return await get_remote_deploy_manager().stop_deployment(
            app,
            deployment_id=deployment_id,
            revoke_grant=revoke_grant,
            reason=reason,
        )
    except RemoteDeployError as exc:
        return exc.to_dict()


def _present_deploy(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = structured if isinstance(structured, Mapping) else result
    row = row if isinstance(row, Mapping) else {}
    site = str(row.get("site") or args.get("site") or "remote site")
    blocks: list[dict[str, Any]] = []
    if row.get("error"):
        blocks.append(
            {
                "id": "outcome",
                "type": "text",
                "label": "Deployment failed",
                "severity": "error",
                "text": str(row.get("message") or row["error"]),
                "detail": str(row["error"]),
            }
        )
        return {
            "action": "Deploy CLIO",
            "subject": site,
            "status": "failed",
            "summary": str(row.get("message") or row["error"]),
            "blocks": blocks,
        }
    status = str(row.get("status") or "ready")
    providers = row.get("providers") or args.get("providers") or []
    prov_text = (
        ", ".join(str(p) for p in providers) if isinstance(providers, list) else str(providers)
    )
    if status == "awaiting_approval":
        blocks.append(
            {
                "id": "approval",
                "type": "text",
                "label": "Awaiting grant approval",
                "text": (
                    f"Approve request {row.get('request_id', '')} in the CLIO UI for "
                    f"{prov_text} on {site}."
                ),
            }
        )
        return {
            "action": "Deploy CLIO",
            "subject": site,
            "status": "pending",
            "summary": str(row.get("message") or f"Awaiting approval for {site}"),
            "blocks": blocks,
        }
    blocks.append(
        {
            "id": "endpoint",
            "type": "text",
            "label": "Remote endpoint",
            "text": (
                f"{row.get('remote_url', '')} (deployment {row.get('deployment_id', '')}, "
                f"grant {row.get('grant_id', '')})"
            ),
        }
    )
    if prov_text:
        blocks.append(
            {
                "id": "providers",
                "type": "text",
                "label": "Leased providers",
                "text": prov_text,
            }
        )
    placement = row.get("placement")
    if isinstance(placement, Mapping) and placement:
        lines = [f"{k}: {v}" for k, v in sorted(placement.items())]
        blocks.append(
            {
                "id": "placement",
                "type": "text",
                "label": "Credential placement",
                "text": "\n".join(lines),
            }
        )
    return {
        "action": "Deploy CLIO",
        "subject": site,
        "summary": f"Remote CLIO ready on {site} ({prov_text}).",
        "blocks": blocks,
    }


def _present_turn(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = structured if isinstance(structured, Mapping) else result
    row = row if isinstance(row, Mapping) else {}
    site = str(row.get("site") or args.get("deployment_id") or "remote CLIO")
    model_label = ""
    if row.get("provider_id") and row.get("model_id"):
        model_label = f" ({row['provider_id']}/{row['model_id']})"
    blocks: list[dict[str, Any]] = []
    if row.get("error") or not row.get("ok", True):
        err = row.get("error")
        err_text = (
            str(err.get("message") or err.get("error") or err)
            if isinstance(err, Mapping)
            else str(row.get("message") or err or "Remote turn failed")
        )
        blocks.append(
            {
                "id": "error",
                "type": "text",
                "label": "Remote turn error",
                "severity": "error",
                "text": err_text,
            }
        )
        return {
            "action": "Run remote turn",
            "subject": f"{site}{model_label}",
            "status": "failed",
            "summary": err_text,
            "blocks": blocks,
        }
    text = str(row.get("text") or "").strip()
    blocks.append(
        {
            "id": "reply",
            "type": "markdown",
            "label": f"Reply from {site}{model_label}",
            "text": text or "(empty response)",
        }
    )
    return {
        "action": "Run remote turn",
        "subject": f"{site}{model_label}",
        "summary": (text[:140] + "...") if len(text) > 140 else (text or "Remote turn completed."),
        "blocks": blocks,
    }


def _present_stop(args: Mapping[str, Any], result: Any, structured: Any) -> dict[str, Any]:
    row = structured if isinstance(structured, Mapping) else result
    row = row if isinstance(row, Mapping) else {}
    target = str(row.get("site") or args.get("deployment_id") or "remote CLIO")
    if row.get("error"):
        return {
            "action": "Stop remote CLIO",
            "subject": target,
            "status": "failed",
            "summary": str(row.get("message") or row["error"]),
            "blocks": [
                {
                    "id": "outcome",
                    "type": "text",
                    "label": "Stop failed",
                    "severity": "error",
                    "text": str(row.get("message") or row["error"]),
                }
            ],
        }
    revoked_msg = "Grant revoked" if row.get("grant_revoked") else "Grant kept active"
    return {
        "action": "Stop remote CLIO",
        "subject": target,
        "summary": f"Stopped {row.get('deployment_id', target)} ({revoked_msg}).",
        "blocks": [
            {
                "id": "outcome",
                "type": "text",
                "label": "Teardown",
                "text": f"Service stopped and relay stream closed on {target}. {revoked_msg}.",
            }
        ],
    }


def build_deploy_remote_clio_tool() -> Any:
    return native_tool(
        deploy_remote_clio,
        name="deploy_remote_clio",
        domain="tasks",
        title="Deploy remote CLIO",
        outside=False,
        desc=(
            "Deploy an ephemeral, tmpfs-isolated CLIO agent on any configured clio-relay "
            "compute site (e.g. Ares, CHPC) via JARVIS with one unified user-approved "
            "credential grant covering both inference (copilot, codex, claude_code, openai, "
            "anthropic) and data (ndp, globus, github) providers. Long-lived API keys stay on "
            "the workstation via gateway_proxy; zero secrets persist on the remote site."
        ),
        args={
            "site": {
                "type": "string",
                "description": (
                    "Target clio-relay site id (from describe/sites.yaml, e.g. 'ares' or 'chpc')."
                ),
            },
            "providers": {
                "type": "array",
                "items": {"type": "string"},
                "description": (
                    "List of provider ids to lease in one unified grant approval "
                    "(e.g. ['copilot', 'codex', 'claude_code', 'globus', 'ndp'])."
                ),
            },
            "reason": {
                "type": "string",
                "description": "Short explanation shown in the user's grant approval sheet.",
            },
            "ttl_s": {
                "type": "integer",
                "description": "Grant lifetime in seconds (default 3600).",
            },
            "grant_id": {
                "type": "string",
                "description": "Optional already-approved grant_id to reuse.",
            },
            "wait_for_approval_s": {
                "type": "number",
                "description": "Seconds to wait for the person to approve the grant in the UI.",
            },
            "clio_python": {
                "type": "string",
                "description": (
                    "Optional absolute Python path on the site with clio-agent installed."
                ),
            },
            "workspace_dir": {
                "type": "string",
                "description": "Optional working directory on the site for data analysis.",
            },
            "queue": {
                "type": "string",
                "description": (
                    "Optional scheduler queue/partition (defaults to the site's resource graph)."
                ),
            },
            "walltime_s": {
                "type": "integer",
                "description": "Pilot job walltime in seconds (default 1200).",
            },
        },
        presentation=_present_deploy,
    )


def build_run_remote_clio_turn_tool() -> Any:
    return native_tool(
        run_remote_clio_turn,
        name="run_remote_clio_turn",
        domain="tasks",
        title="Run remote CLIO turn",
        outside=False,
        desc=(
            "Send a prompt to a running remote CLIO deployment (created by deploy_remote_clio), "
            "optionally selecting a specific leased model provider (provider_id + model_id), "
            "and return the remote agent's answer or typed error."
        ),
        args={
            "deployment_id": {
                "type": "string",
                "description": "Deployment id returned by deploy_remote_clio.",
            },
            "prompt": {
                "type": "string",
                "description": "Instruction or analysis task to run on the remote CLIO agent.",
            },
            "provider_id": {
                "type": "string",
                "description": (
                    "Optional model provider id (e.g. 'copilot', 'codex', 'claude_code', 'openai')."
                ),
            },
            "model_id": {
                "type": "string",
                "description": "Optional model id for that provider (e.g. 'gpt-6.2-sol').",
            },
            "new_session": {
                "type": "boolean",
                "description": "Start a fresh remote session instead of continuing the existing one.",
            },
            "timeout_s": {
                "type": "number",
                "description": "Maximum seconds to wait for the remote turn to finish.",
            },
        },
        presentation=_present_turn,
    )


def build_stop_remote_clio_tool() -> Any:
    return native_tool(
        stop_remote_clio,
        name="stop_remote_clio",
        domain="tasks",
        title="Stop remote CLIO",
        outside=False,
        desc=(
            "Stop a deployed remote CLIO JARVIS service, wipe its ephemeral tmpfs runtime, "
            "close the clio-relay issuer stream, and optionally revoke its grant."
        ),
        args={
            "deployment_id": {
                "type": "string",
                "description": "Deployment id returned by deploy_remote_clio.",
            },
            "revoke_grant": {
                "type": "boolean",
                "description": "Revoke the deployment's credential grant before stopping (default true).",
            },
            "reason": {
                "type": "string",
                "description": "Audit reason recorded for grant revocation.",
            },
        },
        presentation=_present_stop,
    )


BUILDERS = {
    "deploy_remote_clio": build_deploy_remote_clio_tool,
    "run_remote_clio_turn": build_run_remote_clio_turn_tool,
    "stop_remote_clio": build_stop_remote_clio_tool,
}
