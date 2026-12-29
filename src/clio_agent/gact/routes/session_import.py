"""``POST /v1/sessions/import``: a new conversation from an export.

The file's messages come back as finished ones. Whatever the import could not keep is named
in the answer's ``import_report``, each row with a typed reason:

* ``dropped_metadata``: keys only the server sets
  (:data:`~clio_agent.gact.unattended.RESERVED_METADATA_KEYS`). They describe the run that
  made the file: whether nobody was watching, its settings, its limits, what it trusted. An
  imported conversation is a new one, so none of them carries over;
* ``skipped_messages`` and ``skipped_context_files``: rows that could not be read;
* ``workspace``: the file named one this server does not have, and the default was used.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field, ValidationError

from clio_agent.gact.metrics_counters import conversation_count
from clio_agent.gact.off_loop import run_off_loop
from clio_agent.gact.protocol_v3 import project_for_request, session_to_v3
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Message, Session
from clio_agent.gact.unattended import reserved_keys
from clio_agent.gact.usage import reported_cost_total

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps

DEFAULT_WORKSPACE = "ws_default"
RESERVED = "metadata_reserved"
MESSAGE_UNREADABLE = "message_unreadable"
CONTEXT_FILE_UNREADABLE = "context_file_unreadable"
WORKSPACE_UNKNOWN = "workspace_unknown"


class ImportReport(BaseModel):
    """What an import left out or replaced, and why; empty lists when nothing was."""

    dropped_metadata: list[dict[str, str]] = Field(default_factory=list)
    skipped_messages: list[dict[str, Any]] = Field(default_factory=list)
    skipped_context_files: list[dict[str, Any]] = Field(default_factory=list)
    workspace: dict[str, str] | None = None


class ImportedSession(Session):
    """The new session, with what the import could not keep."""

    import_report: ImportReport


def _section(blob: Mapping[str, Any], key: str, kind: type) -> Any:
    """``blob[key]``, empty when it is missing; 422 when it is not a ``kind``."""

    value = blob.get(key)
    if value is None:
        return kind()
    if isinstance(value, kind):
        return value
    raise HTTPException(
        status_code=422,
        detail=ErrorEnvelope(
            error=ErrorInfo(
                error="import_invalid",
                message=(
                    f"'{key}' must be {'an object' if kind is dict else 'a list'}; send what "
                    "GET /v1/sessions/{sid}/export returned"
                ),
                details={"field": key},
                recoverable=True,
            )
        ).model_dump(exclude_none=True),
    )


def _workspace(app: Any, blob: Mapping[str, Any], report: ImportReport) -> str:
    named = str(_section(blob, "workspace", dict).get("id") or "")
    if named and app.state.workspaces.get(named) is not None:
        return named
    if named:
        report.workspace = {
            "requested": named,
            "used": DEFAULT_WORKSPACE,
            "reason": WORKSPACE_UNKNOWN,
        }
    return DEFAULT_WORKSPACE


def _metadata(session: Mapping[str, Any], report: ImportReport) -> dict[str, Any]:
    metadata = _section(session, "metadata", dict)
    binding = metadata.get("external_agent")
    if isinstance(binding, Mapping) and "command_profile" in binding:
        raise HTTPException(
            status_code=422,
            detail=ErrorEnvelope(
                error=ErrorInfo(
                    error="command_profile_not_portable",
                    message="Remove command_profile and register permissions in the new session.",
                    recoverable=True,
                )
            ).model_dump(exclude_none=True),
        )
    dropped = reserved_keys(metadata)
    report.dropped_metadata = [{"key": key, "reason": RESERVED} for key in dropped]
    return {key: value for key, value in metadata.items() if key not in dropped}


def _messages(rows: list[Any], report: ImportReport) -> list[Message]:
    kept: list[Message] = []
    for index, row in enumerate(rows):
        try:
            kept.append(Message.model_validate({**row, "session_id": ""}))
        except (TypeError, ValidationError) as exc:
            what = (
                "; ".join(
                    f"{'.'.join(map(str, error['loc']))}: {error['msg']}"
                    for error in exc.errors()[:3]
                )
                if isinstance(exc, ValidationError)
                else "it is not an object"
            )
            identity = str(row.get("id") or "") if isinstance(row, Mapping) else ""
            report.skipped_messages.append(
                {"index": index, "id": identity, "reason": MESSAGE_UNREADABLE, "message": what}
            )
    return kept


def _context_files(rows: list[Any], report: ImportReport) -> dict[str, dict[str, Any]]:
    kept: dict[str, dict[str, Any]] = {}
    for index, row in enumerate(rows):
        path = str(row.get("path") or "").strip() if isinstance(row, Mapping) else ""
        if path:
            kept[path] = dict(row)
        else:
            report.skipped_context_files.append(
                {"index": index, "reason": CONTEXT_FILE_UNREADABLE, "message": "it has no path"}
            )
    return kept


def import_transcript(
    app: FastAPI, deps: GactDeps, blob: Mapping[str, Any]
) -> tuple[Any, ImportReport]:
    """Create the session ``blob`` describes; the stored session and what was left out."""

    report = ImportReport()
    described = _section(blob, "session", dict)
    messages = _messages(_section(blob, "messages", list), report)
    context_files = _context_files(_section(blob, "context_files", list), report)
    made = app.state.sessions.create(
        workspace_id=_workspace(app, blob, report),
        title=str(described.get("title") or "imported"),
        metadata=_metadata(described, report),
    )
    for message in messages:
        message.session_id = made.id
    deps.replace_session_messages(app, made.id, messages)
    if context_files:
        app.state.context_files[made.id] = context_files
    app.state.sessions.update(
        made.id,
        message_count=conversation_count(messages),
        add_tokens_input=sum(message.tokens.input for message in messages),
        add_tokens_output=sum(message.tokens.output for message in messages),
        add_cost_usd=reported_cost_total([{"cost_usd": m.cost_usd} for m in messages]),
    )
    return app.state.sessions.get(made.id), report


def register_session_import_route(app: FastAPI, deps: GactDeps) -> None:
    """Register ``POST /v1/sessions/import``."""

    @app.post("/v1/sessions/import", response_model=ImportedSession)
    async def import_session(
        blob: dict[str, Any], request: Request
    ) -> ImportedSession | JSONResponse:
        """A new conversation from an export blob, and what of it could not be kept."""

        session, report = await run_off_loop(import_transcript, app, deps, blob)
        return project_for_request(
            request,
            v3=lambda: JSONResponse(
                content={**session_to_v3(session), "import_report": report.model_dump()}
            ),
            v2=lambda: ImportedSession(**session.to_wire(), import_report=report),
        )


__all__ = ["ImportReport", "ImportedSession", "register_session_import_route"]
