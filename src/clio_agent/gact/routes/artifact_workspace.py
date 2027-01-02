"""Registration facade for artifacts and their document experiences."""

from __future__ import annotations

from typing import TYPE_CHECKING

from fastapi import FastAPI

from clio_agent.gact.routes.artifacts import register_artifacts_routes
from clio_agent.gact.routes.comments import register_comment_routes
from clio_agent.gact.routes.documents import register_document_routes
from clio_agent.gact.routes.file_previews import register_file_preview_routes
from clio_agent.gact.routes.latex import register_latex_routes
from clio_agent.gact.routes.modern_copies import register_modern_copy_routes

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def register_artifact_workspace_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register artifact registry routes and document-specific extensions."""

    register_artifacts_routes(app, deps)
    register_document_routes(app, deps)
    register_file_preview_routes(app, deps)
    register_modern_copy_routes(app, deps)
    register_comment_routes(app, deps)
    register_latex_routes(app, deps)


__all__ = ["register_artifact_workspace_routes"]
