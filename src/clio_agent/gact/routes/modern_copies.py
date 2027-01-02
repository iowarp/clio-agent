"""A modern copy of an old workspace file, for the person who wants to change it."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI, Request
from pydantic import BaseModel, Field

from clio_agent.gact.documents.comment_targets import CommentTargetError, resolve_workspace_file
from clio_agent.gact.documents.modern_copy import ModernCopyError, copy_for_person
from clio_agent.gact.routes.documents import _error, run_while_connected
from clio_agent.runtime.document_helper_contract import DocumentHelperReason

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

__all__ = ["CreateModernCopyRequest", "register_modern_copy_routes"]

#: The status of a refusal; what the file itself is refused for is 422.
_STATUS = {
    "no_modern_copy": 415,
    "policy_denied": 403,
    "outside_allowed_roots": 403,
    DocumentHelperReason.HELPER_MISSING.value: 501,
}


class CreateModernCopyRequest(BaseModel):
    """An old file to copy, by workspace-relative or absolute path."""

    path: str = Field(min_length=1)
    #: The conversation the file is open in.
    session_id: str = ""


def register_modern_copy_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register the copy a person makes of an old file."""

    del deps

    @app.post("/v1/workspaces/{workspace_id}/modern-copies")
    async def create_modern_copy(
        workspace_id: str, request: CreateModernCopyRequest, http: Request
    ) -> dict[str, object]:
        try:
            made = await run_while_connected(
                http, lambda: copy_for_person(app, workspace_id, request.path, request.session_id)
            )
            root, path = resolve_workspace_file(app, workspace_id, str(made.path))
        except CommentTargetError as exc:
            raise _error(exc.status, exc.code, str(exc), path=request.path) from exc
        except ModernCopyError as exc:
            raise _error(
                _STATUS.get(exc.reason, 422),
                "modern_copy_failed",
                str(exc),
                path=request.path,
                reason=exc.reason,
            ) from exc
        return {
            **made.to_json(),
            "workspace_id": workspace_id,
            "path": path.relative_to(root).as_posix(),
            "name": path.name,
            "source": made.source.relative_to(root).as_posix(),
        }
