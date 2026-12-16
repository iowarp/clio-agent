"""Explicit port publication for a Code thread's Browser tab."""

from typing import Annotated

from fastapi import FastAPI, Path
from pydantic import BaseModel, ConfigDict, Field

from clio_agent.gact.browser.preview import PublishedPreview
from clio_agent.gact.browser.settings import BrowserError
from clio_agent.gact.code_terminal import CodeTerminal
from clio_agent.gact.routes.code_git import _error_http
from clio_agent.gact.routes.code_sessions import _get_code_session


class PublishPreview(BaseModel):
    model_config = ConfigDict(extra="forbid")
    port: Annotated[int, Field(strict=True, ge=1, le=65535)]


def register_code_preview_routes(app: FastAPI) -> None:
    def terminal(sid: str) -> CodeTerminal:
        _get_code_session(app, sid)
        term = app.state.code_terminals.get(sid)
        if term is None or not term.running:
            raise _error_http(409, "terminal_not_open", "Open the session terminal first.")
        return term

    @app.post("/v1/code/sessions/{sid}/previews")
    async def publish_preview(sid: str, body: PublishPreview) -> PublishedPreview:
        term = terminal(sid)
        try:
            return await term.previews.publish(app, term, body.port)
        except BrowserError as exc:
            raise _error_http(409, exc.reason, exc.message) from exc

    @app.delete("/v1/code/sessions/{sid}/previews/{port}", status_code=204)
    async def unpublish_preview(sid: str, port: Annotated[int, Path(ge=1, le=65535)]) -> None:
        try:
            await terminal(sid).previews.unpublish(port)
        except BrowserError as exc:
            raise _error_http(404, exc.reason, exc.message) from exc
