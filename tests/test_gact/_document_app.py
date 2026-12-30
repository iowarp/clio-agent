"""The document routes over one workspace, without the rest of a server."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

from fastapi import FastAPI

from clio_agent.gact.routes.documents import register_document_routes
from clio_agent.gact.routes.file_previews import register_file_preview_routes
from clio_agent.gact.sessions import SessionStore


def document_app(folder: Path) -> FastAPI:
    """An app with the workspace ``ws1`` at ``state.root`` and one conversation in it."""
    app = FastAPI()
    app.state.sessions = SessionStore(path=folder / "sessions.json")
    app.state.session = app.state.sessions.create(workspace_id="ws1", title="t")
    app.state.arc = SimpleNamespace(record_semantic_event=lambda event: event)
    app.state.root = folder / "work"
    app.state.root.mkdir()
    workspace = SimpleNamespace(root_path=str(app.state.root))
    app.state.workspaces = SimpleNamespace(get=lambda wid: workspace if wid == "ws1" else None)
    app.state.semantic_event_sink = object()
    app.state.semantic_trace_detail_level = "semantic"
    app.state.semantic_trace_backend = None
    app.state.artifact_registry = None
    register_document_routes(app, SimpleNamespace())  # type: ignore[arg-type]
    register_file_preview_routes(app, SimpleNamespace())  # type: ignore[arg-type]
    return app
