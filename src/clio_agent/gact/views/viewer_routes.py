"""The routes that say which viewers open a file, and keep what the person picks."""

from __future__ import annotations

import asyncio
from typing import Annotated, Any

from fastapi import FastAPI, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, RootModel

from clio_agent.gact.agents.resolution import plugin_service
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo
from clio_agent.gact.views.catalog import viewer_list, viewer_refs, viewers_for
from clio_agent.gact.views.contract import FileSource, ViewOpeningRefusal
from clio_agent.gact.views.made_viewers import release
from clio_agent.gact.views.page_source import PageSourceError
from clio_agent.gact.views.protocol import ViewProtocolError, read_model
from clio_agent.gact.views.selection import CLIO_VIEWER, TEXT_VIEWER, file_type_key
from clio_agent.gact.views.viewer_choices import ChoiceNotSaved, set_viewer_choice

__all__ = ["register_viewer_routes"]


class _File(RootModel[FileSource]):
    """The file a query names."""


class ViewerChoice(BaseModel):
    """What the person picked for a type of file."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    #: As ``file_type`` of the viewers of a file: ``.step``, ``.tar.gz``, ``makefile``.
    file_type: Annotated[str, Field(min_length=1, max_length=255)]
    #: A viewer id, ``clio`` or ``text``; null goes back to what CLIO opens by itself.
    viewer: Annotated[str, Field(min_length=1)] | None


def _error(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(
        status_code=status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=code, message=message, recoverable=False)
        ).model_dump(exclude_none=True),
    )


def _read[Model: BaseModel](model: type[Model], what: str, value: Any) -> Model:
    try:
        return read_model(model, what, value)
    except ViewProtocolError as exc:
        raise _error(422, exc.reason.value, str(exc)) from exc


def register_viewer_routes(app: FastAPI) -> None:
    """Register the list of viewers and the person's choice."""

    def require_workspace(workspace: str) -> None:
        if app.state.workspaces.get(workspace) is None:
            raise _error(404, "not_found", f"workspace not found: {workspace}")

    @app.get("/v1/workspaces/{workspace}/views/viewers")
    async def list_viewers(
        workspace: str,
        path: str | None = None,
        artifact: str | None = None,
        version: int | None = None,
        resource: str | None = None,
        clio_viewer: bool = False,
        declined: Annotated[list[str] | None, Query()] = None,
        session_id: str = "",
    ) -> dict[str, Any]:
        require_workspace(workspace)
        named = [
            {"kind": "workspace_file", "path": path} if path is not None else None,
            {"kind": "artifact", "id": artifact, "version": version}
            if artifact is not None or version is not None
            else None,
            {"kind": "resource", "id": resource} if resource is not None else None,
        ]
        files = [row for row in named if row is not None]
        if len(files) > 1:
            raise _error(
                422,
                "invalid_request",
                "Name one file: path, artifact with version, or resource.",
            )
        if not files:
            return (await asyncio.to_thread(viewer_list, app, workspace, session_id)).encode()
        file = _read(_File, "file", files[0]).root
        try:
            found = await viewers_for(
                app,
                workspace,
                file,
                clio_viewer=clio_viewer,
                declined=declined or (),
                session_id=session_id,
            )
        except PageSourceError as exc:
            raise _error(404, exc.reason.value, str(exc)) from exc
        return found.encode()

    @app.put("/v1/workspaces/{workspace}/views/viewers/choice")
    async def choose_viewer(
        workspace: str, request: Request, session_id: str = ""
    ) -> dict[str, Any]:
        require_workspace(workspace)
        try:
            body = await request.json()
        except ValueError as exc:
            raise _error(422, "invalid_request", "The body is not JSON.") from exc
        choice = _read(ViewerChoice, "choice", body)
        if file_type_key(choice.file_type) != choice.file_type:
            raise _error(
                422,
                "invalid_request",
                f"{choice.file_type} is not a type of file. Write it as .step, or as the whole "
                "name of a file without an extension, in lowercase.",
            )
        listed = await asyncio.to_thread(viewer_list, app, workspace, session_id)
        if choice.viewer is not None and listed.choices.get(choice.file_type) == choice.viewer:
            return listed.encode()  # as it is: a plugin's own pick stays where the plugin applies
        known = {CLIO_VIEWER, TEXT_VIEWER, None}
        if choice.viewer not in known:
            if choice.viewer not in {row.id for row in listed.viewers}:
                raise _error(
                    404,
                    ViewOpeningRefusal.view_not_found.value,
                    f"No installed and trusted plugin has a viewer {choice.viewer}.",
                )
        refs = await asyncio.to_thread(viewer_refs, app, workspace)
        here = {refs[row.plugin] for row in listed.viewers}
        try:
            await asyncio.to_thread(set_viewer_choice, choice.file_type, choice.viewer)
            await asyncio.to_thread(release, plugin_service(app).store, here, choice.file_type)
        except ChoiceNotSaved as exc:
            raise _error(500, "viewer_choice_not_saved", str(exc)) from exc
        return (await asyncio.to_thread(viewer_list, app, workspace, session_id)).encode()
