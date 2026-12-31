"""Slash-command routes: list a session's command table and run one of its rows.

* ``GET /v1/commands`` returns :func:`command_table` for a session (or, without
  one, the workspace's built-ins and command files).
* ``POST /v1/sessions/{sid}/commands/{cmd}`` looks ``cmd`` up in the same table.
  A built-in runs its handler and leaves a result message; a command file becomes
  the person's message through :func:`submit_user_command`; a plugin's ``@command``
  function says which of the two it is, or gives a draft
  (:mod:`clio_agent.gact.plugin_commands`). An ambiguous bare name
  is refused with ``command_ambiguous`` and the qualified names that run each row.
"""

from __future__ import annotations

import uuid
from collections.abc import Mapping
from datetime import datetime, timezone
from functools import partial
from typing import TYPE_CHECKING, Annotated, Any, NoReturn, Optional

from fastapi import FastAPI, HTTPException, Query, Request

from clio.commands import CommandDraft, CommandNote, CommandPrompt
from clio_agent.gact.events import Event
from clio_agent.gact.message_submission import _apply_a2ui_client_metadata_guards
from clio_agent.gact.messaging import raise_on_reserved_metadata
from clio_agent.gact.off_loop import emit_semantic_event_async, join_cleanup, run_off_loop
from clio_agent.gact.plugin_commands import CommandFailed, run_function
from clio_agent.gact.routes._body import json_body
from clio_agent.gact.routes.transcript_change import transcript_change
from clio_agent.gact.runtime.command_handlers import HANDLERS
from clio_agent.gact.runtime.command_table import (
    DraftAgent,
    command_table,
    render_command,
    required_arguments,
    split_words,
)
from clio_agent.gact.runtime.globals import _active_semantic_turn_id
from clio_agent.gact.types import ErrorEnvelope, ErrorInfo, Message, Tokens
from clio_agent.gact.user_command_turn import submit_user_command

if TYPE_CHECKING:
    from clio_agent.gact.routes.deps import GactDeps


def _refuse(http_status: int, error: str, message: str, **details: Any) -> NoReturn:
    raise HTTPException(
        status_code=http_status,
        detail=ErrorEnvelope(
            error=ErrorInfo(error=error, message=message, details=details, recoverable=True)
        ).model_dump(exclude_none=True),
    )


def _user_input(body: dict[str, Any]) -> str:
    text = body.get("input") or body.get("text") or body.get("prompt") or ""
    if not text and isinstance(body.get("args"), str):
        text = body["args"]
    return str(text).strip()


def _client_metadata(body: Mapping[str, Any]) -> dict[str, Any]:
    raw = body.get("metadata")
    if raw is None:
        return {}
    if not isinstance(raw, Mapping):
        _refuse(
            422,
            "validation_error",
            "command metadata must be a JSON object",
            field="metadata",
        )
    return dict(raw)


def register_command_routes(app: FastAPI, deps: "GactDeps") -> None:
    """Register ``GET /v1/commands`` and the command dispatch route on ``app``."""

    @app.get("/v1/commands")
    def list_commands(
        session_id: Optional[str] = None,
        workspace_id: Optional[str] = None,
        agent_ref: str = "",
        add: Annotated[list[str], Query()] = [],  # noqa: B006 - FastAPI reads the default
        remove: Annotated[list[str], Query()] = [],  # noqa: B006
    ) -> dict[str, Any]:
        """The command table, in FastAPI's worker pool (command files are read from disk).

        For a new conversation, without ``session_id``, ``agent_ref`` is the agent chosen for
        it, and ``add`` and ``remove`` the plugins the person changed on it.
        """

        draft = DraftAgent(agent_ref, tuple(add), tuple(remove))
        table = command_table(app, session_id or "", workspace_id or "", draft=draft)
        return {"commands": table.wire(), "ambiguous": table.ambiguous}

    @app.get("/v1/sessions/{sid}/summon-targets")
    def list_summon_targets(sid: str) -> dict[str, Any]:
        """The subagents and MCP servers a person can ``@``-summon in this conversation."""

        from clio_agent.gact.summon import summon_targets  # noqa: PLC0415

        if app.state.sessions.get(sid) is None:
            _refuse(404, "not_found", f"session not found: {sid}")
        return summon_targets(app, sid)

    @app.post("/v1/sessions/{sid}/commands/{cmd}")
    async def dispatch_command(sid: str, cmd: str, request: Request) -> dict[str, Any]:
        """Run one row of the session's command table."""

        sess = app.state.sessions.get(sid)
        if sess is None:
            _refuse(404, "not_found", f"session not found: {sid}")
        cmd_id = cmd if cmd.startswith("/") else f"/{cmd}"
        # Off the loop: the table reads command files and lists MCP prompts over the
        # agent's connections, whose executor answers on this loop.
        table = await run_off_loop(command_table, app, sid)
        if cmd_id in table.ambiguous:
            _refuse(
                409,
                "command_ambiguous",
                f"{cmd_id} names more than one command; use a qualified name",
                command=cmd_id,
                qualified=table.ambiguous[cmd_id],
            )
        row = table.lookup(cmd_id)
        if row is None:
            _refuse(404, "command_unknown", f"unknown command: {cmd_id}", command=cmd_id)
        if not row["enabled"]:
            _refuse(
                409,
                row["disabled_reason"] or "command_unavailable",
                f"{cmd_id} cannot run: {row['disabled_detail'] or row['disabled_reason']}",
                command=cmd_id,
                status=row["status"],
            )
        body = await json_body(request, route="POST /v1/sessions/{sid}/commands/{cmd}")
        client_metadata = _client_metadata(body)
        raise_on_reserved_metadata(sid, client_metadata)
        if row["kind"] == "builtin":
            return await _run_builtin(sid, row, body, request, client_metadata)
        user_input = _user_input(body)
        if row["kind"] == "skill":
            from clio_agent.gact.skill_commands import load_skill_for_person  # noqa: PLC0415

            loaded = await run_off_loop(load_skill_for_person, app, sid, row["skill_id"])
            return await submit_user_command(
                app,
                deps,
                sid,
                cmd_id=row["name"],
                user_input=user_input,
                rendered=f"{user_input}\n\n{loaded}" if user_input else loaded,
                command_meta=row,
                client_metadata=client_metadata,
            )
        if row["kind"] == "mcp_prompt":
            return await _run_prompt(sid, row, user_input, client_metadata)
        if row["function"]:
            return await _run_function(sid, row, user_input, client_metadata)
        required = required_arguments(row)
        missing = required[len(split_words(user_input)) :]
        if missing:
            _refuse(
                422,
                "invalid_arguments",
                f"{cmd_id} is missing required arguments: {', '.join(missing)}",
                command=cmd_id,
                missing=missing,
                argument_hint=row["argument_hint"],
            )
        return await submit_user_command(
            app,
            deps,
            sid,
            cmd_id=row["name"],
            user_input=user_input,
            rendered=render_command(row["prompt_template"], user_input),
            command_meta=row,
            client_metadata=client_metadata,
        )

    async def _run_prompt(
        sid: str, row: dict[str, Any], user_input: str, client_metadata: dict[str, Any]
    ) -> dict[str, Any]:
        from clio_agent.gact import mcp_prompt_commands as prompts  # noqa: PLC0415

        values, missing = prompts.map_arguments(row["arguments"], split_words(user_input))
        if missing:
            _refuse(
                422,
                "invalid_arguments",
                f"{row['name']} needs {', '.join(missing)}",
                command=row["name"],
                missing=missing,
                argument_hint=row["argument_hint"],
            )
        result = await run_off_loop(prompts.fetch_prompt, app, sid, row, values)
        text, images = prompts.prompt_message(result)
        return await submit_user_command(
            app,
            deps,
            sid,
            cmd_id=row["name"],
            user_input=user_input,
            rendered=text or row["name"],
            command_meta=row,
            parts=images,
            metadata={
                "mcp_prompt": {
                    "server": row["server"],
                    "prompt": row["prompt"],
                    "arguments": values,
                    "text": text,
                }
            },
            client_metadata=client_metadata,
        )

    async def _run_function(
        sid: str, row: dict[str, Any], user_input: str, client_metadata: dict[str, Any]
    ) -> dict[str, Any]:
        """Run a plugin's function, and do with its answer what it says."""

        cmd_id = row["name"]
        try:
            answer = await run_function(app, sid, row, user_input)
        except CommandFailed as failed:
            _refuse(
                502,
                failed.reason,
                f"{cmd_id} of the plugin {row['plugin']} did not finish: {failed}",
                command=cmd_id,
                plugin=row["plugin"],
                **({"at": failed.where} if failed.where else {}),
            )
        if isinstance(answer, CommandPrompt):
            return await submit_user_command(
                app,
                deps,
                sid,
                cmd_id=cmd_id,
                user_input=user_input,
                rendered=answer.text,
                command_meta=row,
                client_metadata=client_metadata,
            )
        result: dict[str, Any] = {"type": "done"}
        if isinstance(answer, CommandDraft):
            result = {"type": "draft", "text": answer.text}
        elif isinstance(answer, CommandNote):
            async with transcript_change(app, sid, require_idle=False):
                await join_cleanup(_record_result(sid, row, answer.text))
            result = {"type": "system_message", "text": answer.text}
        return {"command": cmd_id, "session_id": sid, "result": result}

    async def _run_builtin(
        sid: str,
        row: dict[str, Any],
        body: dict[str, Any],
        request: Request,
        client_metadata: dict[str, Any],
    ) -> dict[str, Any]:
        cmd_id = row["name"]
        if row["source"] == "external_agent":
            from clio_agent.gact.external_agents.commands import run_command  # noqa: PLC0415
            from clio_agent.gact.external_agents.types import ExternalAgentError  # noqa: PLC0415

            user_input = _user_input(body)
            try:
                result = await run_command(
                    app,
                    deps,
                    request,
                    sid,
                    row,
                    user_input,
                    record=partial(_record_result, sid, row),
                )
            except ExternalAgentError as exc:
                _refuse(exc.details.pop("http_status", 409), exc.reason, str(exc), **exc.details)
            if "prompt" in result:
                return await submit_user_command(
                    app,
                    deps,
                    sid,
                    cmd_id=cmd_id,
                    user_input=user_input,
                    rendered=result["prompt"],
                    command_meta=row,
                    metadata={"external_command_receipt": result["receipt"]},
                    client_metadata=client_metadata,
                )
            if client_metadata:
                await run_off_loop(_apply_a2ui_client_metadata_guards, app, sid, client_metadata)
            text = result["text"]
        else:
            handler = HANDLERS.get(row["handler"])
            if handler is None:
                _refuse(
                    501,
                    "command_handler_unknown",
                    f"{cmd_id} names handler {row['handler']!r}, which this server does not register",
                    command=cmd_id,
                )

            message: Message | None = None

            async def commit(current: Any) -> str:
                nonlocal message
                if client_metadata:
                    await run_off_loop(
                        _apply_a2ui_client_metadata_guards, app, sid, client_metadata
                    )
                text = await handler.run(app, deps, current, body)
                message = await _record_result(sid, row, text)
                return text

            try:
                async with transcript_change(
                    app, sid, require_idle=row["handler"] == "clear"
                ) as sess:
                    text = await join_cleanup(commit(sess))
            finally:
                # A committed goal still needs its wake if the caller cancelled mid-write.
                if message is not None and handler.after is not None:
                    await handler.after(app, sid, message)
        return {
            "command": cmd_id,
            "session_id": sid,
            "result": {"type": "system_message", "text": text},
        }

    async def _record_result(sid: str, row: dict[str, Any], text: str) -> Message:
        from clio_agent.gact.command_presentation import command_result_part  # noqa: PLC0415

        cmd_id = row["name"]
        now = datetime.now(timezone.utc).isoformat()
        message = Message(
            id=f"msg_cmd_{uuid.uuid4().hex[:10]}",
            turn_id=_active_semantic_turn_id(),
            session_id=sid,
            role="assistant",
            created_at=now,
            updated_at=now,
            parts=[command_result_part(app, sid, cmd_id, text)],
            tokens=Tokens(input=0, output=0, cache_read=0, cache_write=0),
            cost_usd=None,
            stop_reason="end_turn",
            metadata={"synthetic": "command_result", "command": cmd_id},
        )
        await emit_semantic_event_async(
            app,
            sid,
            "command.invocation.completed",
            status="completed",
            summary=f"Command {cmd_id} completed.",
            actor={"caller_type": "user"},
            subject={"command": cmd_id, "message_id": message.id},
            payload={"command": cmd_id, "result": text, "handler": row["handler"]},
        )
        await run_off_loop(deps.append_session_message, app, sid, message)
        app.state.bus.publish(
            Event(type="message.created", session_id=sid, payload=message.to_wire())
        )
        return message


__all__ = ["register_command_routes"]
