"""Provider definitions and account lifecycle shared by workspace source connections."""

from __future__ import annotations

from typing import Any, Awaitable, Callable

from fastapi import FastAPI, HTTPException, Request

from clio_agent.gact.routes.storage_inputs import CompleteSignIn, StartSignIn
from clio_agent.gact.storage.auth import application
from clio_agent.gact.storage.github_link import GitHubLink
from clio_agent.gact.storage.github_oauth import account_url
from clio_agent.gact.storage.models import SourceRecord
from clio_agent.gact.storage.ndp_oauth import configuration as ndp_configuration
from clio_agent.gact.storage.service import StorageService, provider_capabilities

Action = Callable[[Callable[[], Any]], Awaitable[Any]]


def register_storage_account_routes(
    app: FastAPI,
    service: StorageService,
    run: Action,
    change_access: Action,
    start_browser_auth: Callable[[Request, SourceRecord, StartSignIn | None], dict[str, Any]],
) -> None:
    """Register reusable provider logins independently of selected workspace data."""

    @app.get("/v1/storage/providers")
    async def providers() -> dict[str, Any]:
        """Return reusable provider definitions, including honest setup prerequisites."""
        definitions = []
        for identifier, label, logo in [
            ("local", "Files on this CLIO", "folder"),
            ("obsidian", "Obsidian", "obsidian"),
            ("sftp", "SSH / SFTP", "ssh"),
            ("google_drive", "Google Drive", "google-drive"),
            ("globus", "Globus", "globus"),
            ("github", "GitHub", "github"),
            ("ndp", "National Data Platform", "ndp"),
            ("s3", "Amazon S3", "s3"),
        ]:
            browser = identifier in {"google_drive", "globus", "github", "ndp"}
            config = application(identifier) if browser and identifier != "ndp" else None
            configured = (
                bool(ndp_configuration()[1])
                if identifier == "ndp"
                else not config or bool(config.client_id and config.redirect_uri)
            )
            if browser:
                authenticated, cred_loc = service.auth.account_credential_status(
                    service.principal, service.store.clio_id, identifier
                )
            elif identifier == "obsidian":
                authenticated = bool(service.obsidian_account.status().get("authenticated"))
                cred_loc = service.obsidian_account.credential_location()
            else:
                authenticated = False
                cred_loc = None
            definitions.append(
                {
                    "id": identifier,
                    **(
                        {
                            "account_url": account_url(),
                            "github_link": GitHubLink.of(service).wire(),
                        }
                        if identifier == "github"
                        else {}
                    ),
                    "name": label,
                    "account_name": service.auth.account_name(
                        service.principal, service.store.clio_id, identifier
                    ),
                    "logo": logo,
                    "authentication": "browser"
                    if browser
                    else "ssh_profile"
                    if identifier == "sftp"
                    else "none",
                    "configured": configured,
                    "authenticated": authenticated,
                    **(
                        {
                            "credential_location": cred_loc.model_dump(mode="json"),
                        }
                        if cred_loc is not None
                        else {}
                    ),
                    "capabilities": provider_capabilities(identifier).model_dump(),
                    "setup_requirement": None
                    if configured
                    else "Sign-in is not available in this build. No account setup is needed from you.",
                }
            )
        return {"clio_id": service.store.clio_id, "host_id": "local", "providers": definitions}

    @app.delete("/v1/storage/accounts/{provider}")
    async def sign_out_account(provider: str) -> dict[str, Any]:
        """Sign this user out of a provider on this CLIO, across workspaces."""
        if provider not in {"google_drive", "globus", "github", "ndp"}:
            raise HTTPException(404, "Connected account not found")
        from clio_agent.auth.engine import get_auth_engine  # noqa: PLC0415
        from clio_agent.auth.types import AuthError  # noqa: PLC0415

        def _require_idle() -> None:
            for record in service.store.list("source", SourceRecord):
                if record.principal == service.principal and record.source.provider == provider:
                    service.require_idle(record)

        await run(_require_idle)
        try:
            snap = await get_auth_engine(app).sign_out(f"storage:{provider}:default")
        except AuthError as exc:
            raise HTTPException(exc.status_code, exc.message) from exc
        return {"signed_out": True, "state": snap.state, "revocation": []}

    @app.post("/v1/storage/accounts/{provider}/auth/start")
    async def start_account_auth(
        provider: str, request: Request, body: StartSignIn | None = None
    ) -> dict[str, Any]:
        """Start a reusable login independently of connecting a folder."""
        if provider in {"google_drive", "globus", "github", "ndp"}:
            from clio_agent.auth.engine import get_auth_engine  # noqa: PLC0415
            from clio_agent.auth.types import AuthError  # noqa: PLC0415

            params: dict[str, Any] = {}
            if body is not None:
                if getattr(body, "desktop_redirect", None):
                    params["desktop_redirect"] = body.desktop_redirect
                if getattr(body, "local_browser", False):
                    params["local_browser"] = True
            try:
                snap = await get_auth_engine(app).start_sign_in(
                    f"storage:{provider}:default",
                    redirect_uri=params.get("desktop_redirect"),
                    params=params,
                )
            except AuthError as exc:
                raise HTTPException(exc.status_code, exc.message) from exc
            pf = snap.pending_flow
            out: dict[str, Any] = {
                "flow_id": pf.flow_id if pf else "",
                "subject_id": snap.subject_id,
                "state": snap.state,
                "authorization_url": ((pf.authorization_url or pf.verification_url) if pf else ""),
            }
            if pf and pf.user_code:
                out["user_code"] = pf.user_code
                out["interval"] = pf.interval_s
            return out
        return await run(
            lambda: start_browser_auth(
                request,
                service.auth.account_login(service.principal, service.store.clio_id, provider),
                body,
            )
        )

    @app.post("/v1/storage/accounts/{provider}/auth/complete")
    async def complete_account_auth(provider: str, body: CompleteSignIn) -> dict[str, Any]:
        """Finish provider sign-in without creating a source or workspace attachment."""
        if provider in {"google_drive", "globus", "github", "ndp"}:
            from clio_agent.auth.engine import get_auth_engine  # noqa: PLC0415
            from clio_agent.auth.types import AuthError  # noqa: PLC0415

            try:
                snap = await get_auth_engine(app).complete_sign_in(
                    f"storage:{provider}:default",
                    flow_id=body.flow_id,
                    input_data={"callback_url": body.callback_url},
                    await_probe=False,
                )
            except AuthError as exc:
                raise HTTPException(exc.status_code, exc.message) from exc
            return {
                "authenticated": snap.state in ("checking", "ready"),
                "state": snap.state,
                "subject_id": snap.subject_id,
            }
        completed = await change_access(
            lambda: service.auth.complete(
                service.auth.account_login(service.principal, service.store.clio_id, provider),
                body.flow_id,
                body.callback_url,
            )
        )
        if completed and provider == "github":
            service.github.clear()
        return {"authenticated": completed}
