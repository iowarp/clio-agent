"""A command the person types runs as a turn of the conversation.

A user or plugin command (a Markdown recipe) is the person asking for that
procedure, so it is admitted exactly like a message they sent: their
transcript shows what they typed (``/new-paper a workshop paper ...``), while
the model receives the command's rendered recipe. A file's ``agent:`` summons that
subagent on the recipe instead, through the same path as ``@<subagent>``. As a turn
it streams, can
ask the person questions and can be stopped, like any other.
"""

from __future__ import annotations

import asyncio
import threading
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from fastapi import HTTPException

from clio.hooks import On
from clio.hooks.events import PromptExpansionEvent
from clio_agent.gact.message_submission import accept_message_async
from clio_agent.gact.messaging import raise_on_reserved_metadata
from clio_agent.gact.parts import Part
from clio_agent.gact.runtime.command_table import command_cwd_for_request
from clio_agent.gact.types import PostMessageRequest
from clio_agent.hooks import HookOutcome, engine
from clio_agent.hooks._conversation import HOOK_DENIED, HookRefused, in_conversation, name_of
from clio_agent.hooks.prompt_source import PROMPT_KEY
from clio_agent.hooks.user_prompt import Judged, expanded

if TYPE_CHECKING:
    from fastapi import FastAPI

    from clio_agent.gact.routes.deps import GactDeps


def _expanded(app: "FastAPI", event: PromptExpansionEvent) -> tuple[HookOutcome, str]:
    """Fire the expansion hooks: what came of it, and what they ask the person.

    Raises:
        HookRefused: One refused, or asks and nobody is there.
    """

    with in_conversation(app, event.session_id):
        outcome = engine.fire(On.prompt_expansion, event, threading.Event())
    if outcome.denied is not None:
        raise HookRefused(outcome.denied.reason, name_of(outcome.ended))
    return outcome, expanded(app, event.session_id, outcome)


def _refused(cmd_id: str, sid: str, refused: HookRefused) -> dict[str, Any]:
    """The answer of a command that a behavior stopped."""

    result = {
        "type": "refused",
        "reason": HOOK_DENIED,
        "message": refused.reason,
        "behavior": refused.by,
    }
    return {"command": cmd_id, "session_id": sid, "result": result}


async def submit_user_command(
    app: "FastAPI",
    deps: "GactDeps",
    sid: str,
    *,
    cmd_id: str,
    user_input: str,
    rendered: str,
    command_meta: dict[str, Any],
    parts: list[Part] | None = None,
    metadata: dict[str, Any] | None = None,
    client_metadata: Mapping[str, Any] | None = None,
) -> dict[str, Any]:
    """Admit ``cmd_id`` as the person's message whose model text is ``rendered``.

    ``prompt_expansion`` hooks see the expansion first, under Claude Code's
    command name (``plugin:command``): a refusal stops the command with the hook's
    reason, a change is the prompt the model gets, context a hook adds reaches the
    model with the command, and a question waits for the person before the turn. Then the
    ``prompt_submit`` hooks see what was typed, as with any message.
    ``client_metadata`` carries optional caller transport metadata (such as
    ``a2uiClientCapabilities``) through the same validation and normalization
    path as ``POST /v1/sessions/{sid}/messages``; ``metadata`` remains strictly
    server-owned command metadata applied on top.
    """

    forwarded_metadata = dict(client_metadata) if client_metadata else {}
    raise_on_reserved_metadata(sid, forwarded_metadata)
    plugin = str(command_meta.get("plugin") or "")
    bare = cmd_id.lstrip("/")
    try:
        expansion, question = await asyncio.to_thread(
            _expanded,
            app,
            PromptExpansionEvent(
                session_id=sid,
                cwd=str(command_cwd_for_request(app, sid) or ""),
                prompt=rendered,
                command_name=f"{plugin}:{bare}" if plugin else bare,
                command_args=user_input,
            ),
        )
    except HookRefused as refused:
        return _refused(cmd_id, sid, refused)
    rendered = expansion.event.prompt or rendered
    if added := expansion.added():
        rendered = f"{rendered}\n\n{added}"
    waits = {PROMPT_KEY: Judged(rendered, rendered, question=question).to_json()}
    typed = f"{cmd_id} {user_input}".strip()
    parts = [Part(type="text", text=typed), *(parts or [])]
    # ``agent:`` and ``workflow:`` summon their target as ``@<name>`` does: the agent
    # reads the rendered recipe and writes the brief for it.
    for kind, key in (("subagent", "agent"), ("workflow", "workflow")):
        if str(command_meta.get(key) or "").strip():
            parts.append(Part(type="summon", target_kind=kind, target=str(command_meta[key])))
    server_metadata = {
        "command": cmd_id,
        "command_source": str(command_meta.get("source") or ""),
        "command_kind": str(command_meta.get("kind") or ""),
        **({"plugin": str(command_meta["plugin"])} if command_meta.get("plugin") else {}),
        **({"loaded_skill": str(command_meta["skill_id"])} if command_meta.get("skill_id") else {}),
        **(metadata or {}),
        **(waits if question else {}),
    }
    try:
        acknowledgement, _status = await accept_message_async(
            app,
            deps,
            sid,
            PostMessageRequest(parts=parts, metadata=forwarded_metadata),
            internal_model_text=rendered,
            server_metadata=server_metadata,
        )
    except HTTPException as error:
        if isinstance(error.__cause__, HookRefused):
            return _refused(cmd_id, sid, error.__cause__)
        raise
    return {
        "command": cmd_id,
        "session_id": sid,
        "result": {
            "type": "turn",
            "message_id": acknowledgement.message_id,
            "delivery": acknowledgement.delivery,
            "state": acknowledgement.state,
        },
    }


__all__ = ["submit_user_command"]
