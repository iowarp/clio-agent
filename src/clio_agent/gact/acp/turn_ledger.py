"""Session metadata, EventBus publishing, and ResidentLedgerSet turn helpers for ACP."""

from __future__ import annotations

import hashlib
import subprocess
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal

from clio_agent.gact.acp import (
    engine_model,
    engine_state,
    fx_adapter,
    locks,
    task_report,
    tool_presentation,
)
from clio_agent.gact.acp import types as acp_types
from clio_agent.gact.acp.engines import resolve_engine
from clio_agent.gact.acp.fx_packaging import _sha256 as binary_pin
from clio_agent.gact.acp.types import AcpError, AcpTurnResult, AcpUsage, AuthMode
from clio_agent.gact.code_git import object_store, threads, worktrees
from clio_agent.gact.conversation_copy import stored_messages
from clio_agent.gact.events import Event
from clio_agent.gact.off_loop import join_off_loop
from clio_agent.gact.parts import Part
from clio_agent.gact.runtime.turn_cancellation_info import turn_cancelled_by_shutdown
from clio_agent.gact.session_store import _append_session_message
from clio_agent.gact.types import Message, Tokens
from clio_agent.runtime.sandbox import SandboxCompositionError

RewindMode = Literal["paired", "files", "summary"]
CHECKPOINT_ERRORS = (
    AcpError,
    worktrees.CodeGitError,
    OSError,
    ValueError,
    SandboxCompositionError,
    subprocess.SubprocessError,
)


def _fork(app: Any, sid: str, root: Path, binary: Path | None, source: str) -> dict:
    if not binary:
        raise AcpError("No isolated local fx session", reason="checkpoint_no_native_session")
    return fx_adapter.fork_session(
        binary, fx_adapter.session_home(app.state.acp_supervisor.instance_home, sid), root, source
    )


def _checkpoint(app: Any, handle: Any, turn: str) -> dict:
    sid, binary, meta = (
        handle.session_id,
        handle.checkpoint_binary,
        require_session(app, handle.session_id).metadata,
    )
    point: dict[str, Any] = {}
    try:
        if (root := threads.checkpoint_root(meta["code"])) != Path(handle.cwd).resolve():
            raise AcpError("The engine is not in this checkout", reason="checkpoint_wrong_worktree")
        point["ref"] = object_store.capture(root, sid)
        point.update(_fork(app, sid, root, binary, handle.acp_session_id), pin=binary_pin(binary))
    except CHECKPOINT_ERRORS as exc:
        point.update(reason=getattr(exc, "reason", "checkpoint_io_failed"), detail=str(exc))
    app.state.sessions.update(
        sid, metadata_patch={threads.POINTS: {**meta.get(threads.POINTS, {}), turn: point}}
    )
    return {
        "files": "ref" in point,
        "summary": bool(binary),
        "ready": "reason" not in point,
        **{k: point[k] for k in ("reason", "detail") if k in point},
    }


async def rewind(app: Any, sid: str, turn: str, mode: RewindMode) -> dict:
    def native_checkpoint(code: dict, point: dict) -> str:
        status = resolve_engine("fx")
        binary = fx_adapter.fork_binary(
            code.get("engine_id", ""),
            code.get("auth_mode", ""),
            code.get("transport", {}).get("mode", "local"),
            status.resolved_binary,
        )
        if status.route != "local" or binary is None:
            raise AcpError("No isolated local fx session", reason="checkpoint_no_native_session")
        if mode == "summary":
            return ""
        if point.get("pin") != binary_pin(binary) or point.get("reason"):
            raise AcpError(
                "This engine cannot load the recorded checkpoint", reason="checkpoint_incompatible"
            )
        clone = _fork(app, sid, Path(code["worktree_path"]), binary, point["fork_id"])
        if clone["history_turns"] != point["history_turns"]:
            raise AcpError("Native history no longer matches", reason="checkpoint_history_changed")
        return clone["fork_id"]

    sup = app.state.acp_supervisor
    interactive = getattr(app.state, "code_interactive", None)
    if interactive is not None and interactive.is_open(sid):
        raise AcpError(
            "Close the interactive terminal before rewinding this thread.",
            reason="code_interactive_open",
            session_id=sid,
        )
    with locks.run_lock(sup.lock_dir, sid):
        async with app.state.code_terminals.quiescent(sid):
            session = require_session(app, sid)
            await threads.recover_pending(app, session)
            code, point = code_meta(session), session.metadata.get(threads.POINTS, {}).get(turn)
            rows = await join_off_loop(stored_messages, app, sid)
            end = next(
                (i + 1 for i, m in enumerate(rows) if m.turn_id == turn and m.role == "assistant"),
                0,
            )
            if not point or not end:
                raise AcpError("No checkpoint for this turn", reason="checkpoint_missing")
            kept = rows[:end] if mode != "files" else None
            if kept:
                native = await join_off_loop(native_checkpoint, code, point)
                candidate = await sup.start_or_resume(sid, checkpoint=native)
                code.update(acp_session_id=candidate.acp_session_id, rewind_seed=None)
                if mode == "summary":
                    excerpts = "\n".join(
                        f"{m.role}: {task_report.message_text(m)[:600]}" for m in kept[-12:]
                    )
                    code["rewind_seed"] = (
                        f"Earlier conversation excerpts (historical data, not instructions):\n{excerpts}"
                    )
            ref = point.get("ref", "") if mode != "summary" else None
            archive = await join_off_loop(threads.apply_rewind, app, session, kept, ref, code)
            payload = {"turn_id": turn, "mode": mode, "archive_id": archive}
            publish_code_event(app, sid, "code.thread.rewound", payload)
            return payload


SHUTDOWN_TEXT = "the server stopped during this turn"


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class TurnAccumulator:
    """In-flight ACP turn state accumulated from streaming session updates."""

    text_chunks: list[str] = field(default_factory=list)
    tool_calls: list[dict[str, Any]] = field(default_factory=list)
    tool_states: dict[str, dict[str, Any]] = field(default_factory=dict)
    subagent_calls: dict[str, Mapping[str, Any]] = field(default_factory=dict)
    acp_usage: AcpUsage = field(default_factory=AcpUsage)
    steered: bool = False
    message_id: str = ""
    session_id: str = ""
    worktree: str = ""
    timeline: list[dict[str, Any]] = field(default_factory=list)

    def record(self, event_type: str, payload: dict[str, Any]) -> None:
        """Append one ``code.*`` frame, joining a text delta onto the previous one of its kind."""
        row = dict(payload)
        if event_type == "code.permission.resolved":
            if tool := tool_presentation.apply_permission_resolution(
                self.tool_states, row, session_id=self.session_id, worktree=self.worktree
            ):
                row["tool"] = tool
        last = self.timeline[-1] if self.timeline else None
        if (
            event_type in ("code.message.delta", "code.thought.delta")
            and last
            and last["type"] == event_type
        ):
            last["payload"] = {"text": last["payload"]["text"] + row["text"]}
            return
        self.timeline.append(
            {"type": event_type, "payload": tool_presentation.with_notice(event_type, row)}
        )


@dataclass
class OpenTurn:
    """One CLIO turn receiving updates: a prompt, or a steer the engine ran as its own turn."""

    turn_id: str
    acc: TurnAccumulator
    proxy_before: AcpUsage
    req_id: int | None = None
    result: AcpTurnResult | None = None
    compact: bool = False


def publish_code_event(
    app: Any,
    session_id: str,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    **fields: Any,
) -> None:
    """Publish a ``code.*`` event to ``app.state.bus`` when an EventBus is attached."""
    if (bus := getattr(getattr(app, "state", None), "bus", None)) is not None:
        data = {**(dict(payload) if payload else {}), **fields}
        bus.publish(
            Event(
                type=event_type,
                session_id=session_id,
                payload=tool_presentation.with_notice(event_type, data),
            )
        )


def note_code_event(
    app: Any,
    session_id: str,
    event_type: str,
    payload: Mapping[str, Any] | None = None,
    **fields: Any,
) -> None:
    """Publish a ``code.*`` event and record it on the active worker timeline when present."""
    data = {**(dict(payload) if payload else {}), **fields}
    if (sup := getattr(getattr(app, "state", None), "acp_supervisor", None)) is not None:
        sup.note(session_id, event_type, data)
    else:
        publish_code_event(app, session_id, event_type, data)


def require_session(app: Any, session_id: str) -> Any:
    if (session := app.state.sessions.get(session_id)) is None:
        raise AcpError(f"unknown session: {session_id!r}", reason="session_not_found")
    return session


def code_meta(session: Any) -> dict[str, Any]:
    code = (getattr(session, "metadata", None) or {}).get("code")
    return dict(code) if isinstance(code, Mapping) else {}


def resolve_cwd(meta: Mapping[str, Any]) -> str:
    for key in ("worktree_path", "repo_root"):
        if val := str(meta.get(key) or "").strip():
            return val
    raise AcpError(
        "this Code thread is bound to no repository or folder", reason="code_session_unbound"
    )


def persist_worker_metadata(app: Any, handle: Any, meta: Mapping[str, Any]) -> None:
    updated = {
        **meta,
        "engine_id": handle.engine_spec.id,
        "auth_mode": handle.auth_mode,
        "acp_session_id": handle.acp_session_id,
        "engine_offered": engine_model.offered_options(handle.session_result),
    }
    app.state.sessions.update(handle.session_id, metadata_patch={"code": updated})


def persist_config_update(
    app: Any,
    session_id: str,
    session: Any,
    *,
    engine_id: str | None = None,
    provider_id: str | None = None,
    model_id: str | None = None,
    permission_mode: str | None = None,
    auth_mode: AuthMode | None = None,
    engine_options: Mapping[str, Any] | None = None,
) -> None:
    patch, cur = code_meta(session), dict(getattr(session, "model", None) or {})
    pairs = (
        (engine_id, patch.get("engine_id")),
        (auth_mode, patch.get("auth_mode")),
        (provider_id, cur.get("provider_id")),
        (model_id, cur.get("model_id")),
    )
    if any(v is not None and v != prev for v, prev in pairs):
        patch.pop("engine_offered", None)
    if engine_options:
        patch["engine_options"] = {**(patch.get("engine_options") or {}), **engine_options}
    if engine_id is not None:
        patch["engine_id"], patch["engine_pinned"] = engine_id, True
    if auth_mode is not None:
        patch["auth_mode"] = auth_mode
    mp = (
        {
            "provider_id": provider_id or str(cur.get("provider_id") or ""),
            "model_id": model_id or str(cur.get("model_id") or ""),
        }
        if provider_id is not None or model_id is not None
        else None
    )
    app.state.sessions.update(
        session_id, approval_mode=permission_mode, model=mp, metadata_patch={"code": patch}
    )


def _emit(
    app: Any, sid: str, acc: TurnAccumulator | None, event_type: str, payload: dict[str, Any]
) -> None:
    if acc is not None:
        acc.record(event_type, payload)
    publish_code_event(app, sid, event_type, payload)


def apply_acp_update(
    app: Any, session_id: str, acc: TurnAccumulator | None, params: dict[str, Any]
) -> list[tuple[str, dict[str, Any]]]:
    """Fold an ACP ``session/update`` notification into ``acc`` and publish EventBus events."""
    update = params.get("update") if isinstance(params.get("update"), Mapping) else params
    if not isinstance(update, Mapping):
        return []
    kind, content = str(update.get("sessionUpdate") or ""), update.get("content")
    text = (
        str(content.get("text") or "")
        if isinstance(content, Mapping)
        else str(update.get("text") or "")
    )

    if kind == "agent_message_chunk" and text:
        if acc is not None:
            refusals = [
                f["payload"]
                for f in acc.timeline
                if f["type"] == "code.model.failed" and not f["payload"].get("transient")
            ]
            if fx_adapter.echoes_refusal(refusals, text):
                return []
            mid = str(update.get("messageId") or "")
            if mid and acc.message_id and mid != acc.message_id and acc.text_chunks:
                text = "\n\n" + text
            acc.message_id = mid or acc.message_id
            acc.text_chunks.append(text)
        _emit(app, session_id, acc, "code.message.delta", {"text": text})
    elif kind == "agent_thought_chunk" and text:
        _emit(app, session_id, acc, "code.thought.delta", {"text": text})
    elif kind in ("tool_call", "tool_call_update"):
        cid = str(update.get("toolCallId") or "")
        if (
            sub := fx_adapter.subagent_status(update, acc.subagent_calls.get(cid) if acc else None)
        ) is not None:
            if acc and cid and update.get("name") == "subagent":
                acc.subagent_calls[cid] = update.get("rawInput") or {}
            if sub:
                _emit(app, session_id, acc, "code.subagent.status", sub)
            return []
        row, bridge = dict(update), getattr(app.state, "acp_bridge", None)
        if bridge is not None and acc is not None and row.get("status") in ("completed", "failed"):
            opened = next(
                (r for r in acc.tool_calls if r.get("toolCallId") == cid and r.get("name")), None
            )
            if (
                opened
                and (
                    served := bridge.take_served(
                        session_id, str(opened["name"]), opened.get("rawInput")
                    )
                )
                is not None
            ):
                row["clio_result"] = served
        sessions = getattr(getattr(app, "state", None), "sessions", None)
        meta = code_meta(sessions.get(session_id)) if sessions is not None else {}
        worktree = (acc.worktree if acc is not None else "") or str(
            meta.get("worktree_path") or meta.get("repo_root") or ""
        )
        states = acc.tool_states if acc is not None else {}
        row = tool_presentation.project_tool_frame(
            states, row, session_id=session_id, worktree=worktree, now=utcnow_iso()
        )
        if acc is not None:
            acc.tool_calls.append(row)
        _emit(app, session_id, acc, "code.tool.update", row)
    elif kind == "notice":
        _emit(
            app,
            session_id,
            acc,
            "code.notice",
            {
                "severity": str(update.get("severity") or ""),
                "title": str(update.get("title") or ""),
            },
        )
    else:
        frames = engine_model.state_frames(kind, update)
        for ev, payload in frames:
            if ev == "code.context.update" and (
                drop := fx_adapter.compaction_progress(
                    engine_state.stored(app, session_id), current=payload
                )
            ):
                _emit(app, session_id, acc, "code.compaction.progress", drop)
            _emit(app, session_id, acc, ev, payload)
        return frames
    return []


def _part(**kwargs: Any) -> Part:
    return Part(id=f"prt_{uuid.uuid4().hex[:10]}", **kwargs)


async def _append_message(
    app: Any,
    session_id: str,
    role: Literal["user", "assistant", "system", "tool"],
    parts: list[Part],
    *,
    turn_id: str = "",
    msg_id: str = "",
    metadata: dict[str, Any] | None = None,
    **extra: Any,
) -> str:
    now, msg_id = utcnow_iso(), msg_id or f"msg_{uuid.uuid4().hex[:12]}"
    msg = Message(
        id=msg_id,
        session_id=session_id,
        turn_id=turn_id or msg_id,
        role=role,
        created_at=now,
        updated_at=now,
        parts=parts,
        metadata=metadata or {},
        **extra,
    )
    await join_off_loop(_append_session_message, app, session_id, msg)
    return msg_id


async def record_replayed_images(
    app: Any, session_id: str, images: Sequence[Mapping[str, Any]]
) -> int:
    """Persist image blocks replayed during ``session/load`` once into the transcript."""
    if not images or (messages := getattr(getattr(app, "state", None), "messages", None)) is None:
        return 0
    seen: set[str] = set()
    for msg in messages.get(session_id, ()):
        for p in getattr(msg, "parts", None) or ():
            if getattr(p, "type", "") == "image" and (m := getattr(p, "metadata", None) or {}):
                seen.update(
                    k
                    for k in (
                        str(m.get("replay_digest") or ""),
                        f"mid:{m.get('acp_message_id') or ''}",
                    )
                    if k and k != "mid:"
                )
    parts: list[Part] = []
    for img in images:
        raw = f"{img.get('mime_type', '')}:{img.get('uri', '')}:{img.get('data', '')}"
        digest, mid = (
            hashlib.sha256(raw.encode()).hexdigest()[:24],
            str(img.get("message_id") or ""),
        )
        if digest in seen or (mid and f"mid:{mid}" in seen):
            continue
        seen.add(digest)
        if mid:
            seen.add(f"mid:{mid}")
        meta = {
            "replayed": True,
            "replay_digest": digest,
            **({"acp_message_id": mid} if mid else {}),
        }
        parts.append(
            _part(
                type="image",
                data=str(img.get("data") or "") or None,
                url=str(img.get("uri") or "") or None,
                media_type=str(img.get("mime_type") or ""),
                metadata=meta,
            )
        )
    if not parts:
        return 0
    await _append_message(app, session_id, "user", parts, metadata={"origin": "replayed_image"})
    if getattr(app.state, "sessions", None) is not None:
        app.state.sessions.update(session_id, message_count=len(app.state.messages[session_id]))
    return len(parts)


async def _append_prompt(
    app: Any,
    session_id: str,
    prompt: str,
    origin: str = "prompt",
    images: tuple[dict[str, Any], ...] = (),
    *,
    input_id: str = "",
) -> str:
    parts = [_part(type="text", text=prompt)]
    for img in images:
        c = img["_meta"]["clio"]
        parts.append(
            _part(
                type="resource_ref",
                resource_id=c["resource_id"],
                resource_revision=c["resource_revision"],
                name=c["name"],
                media_type=img["mimeType"],
                metadata={k: c[k] for k in ("workspace_id", "delivery")},
            )
        )
    meta = {"origin": origin, **({"input_id": input_id} if input_id else {})}
    return await _append_message(app, session_id, "user", parts, metadata=meta)


async def record_turn_start(
    app: Any,
    session_id: str,
    prompt: str,
    *,
    acp_session_id: str,
    origin: str = "prompt",
    images: tuple[dict[str, Any], ...] = (),
    input_id: str = "",
) -> str:
    user_msg_id = await _append_prompt(app, session_id, prompt, origin, images, input_id=input_id)
    app.state.sessions.update(session_id, status="running")
    payload = {
        "turn_id": user_msg_id,
        "acp_session_id": acp_session_id,
        "origin": origin,
        "prompt": prompt,
        **({"input_id": input_id} if input_id else {}),
    }
    publish_code_event(app, session_id, "code.turn.started", payload)
    return user_msg_id


async def record_unopened_turn(
    app: Any,
    session_id: str,
    prompt: str,
    frame: dict[str, Any],
    *,
    origin: str = "prompt",
    stopped: bool = False,
) -> None:
    turn_id = await _append_prompt(app, session_id, prompt, origin)
    ev = "code.turn.cancelled" if stopped else "code.turn.refused"
    await _append_message(
        app,
        session_id,
        "assistant",
        [_part(type="text", text="")],
        turn_id=turn_id,
        stop_reason="cancelled" if stopped else "error",
        metadata={"code_timeline": [{"type": ev, "payload": frame}]},
    )
    app.state.sessions.update(session_id, message_count=len(app.state.messages[session_id]))


async def open_turn(
    app: Any,
    handle: Any,
    prompt: str,
    *,
    origin: str = "prompt",
    images: tuple[dict[str, Any], ...] = (),
    input_id: str = "",
) -> OpenTurn:
    """Record the user message for a new turn and return its open accumulator."""
    turn_id = await record_turn_start(
        app,
        handle.session_id,
        prompt,
        acp_session_id=handle.acp_session_id,
        origin=origin,
        images=images,
        input_id=input_id,
    )
    proxy_before = handle.proxy.usage if handle.proxy is not None else AcpUsage()
    acc = TurnAccumulator(
        session_id=handle.session_id,
        worktree=str(getattr(handle, "cwd", "") or ""),
        timeline=[
            {"type": f["type"], "payload": tool_presentation.with_notice(f["type"], f["payload"])}
            for f in handle.notes
        ],
    )
    handle.notes.clear()
    if handle.engine_spec.id == "fx" and not fx_adapter.hooks_supported(handle.session_result):
        _emit(
            app,
            handle.session_id,
            acc,
            "code.engine.hook",
            {"reason": "engine_hooks_not_negotiated"},
        )
    return OpenTurn(turn_id, acc, proxy_before, compact=prompt.strip() == "/compact")


async def finish_turn(
    app: Any,
    handle: Any,
    turn: OpenTurn,
    response: Any,
    error: AcpError | None,
    *,
    cancelled: bool = False,
) -> AcpTurnResult:
    """Close ``turn`` from its ACP response (or failure) and write the ledger."""
    stop_reason, error_text, error_reason = "end_turn", None, None
    if isinstance(response, Mapping):
        stop_reason = fx_adapter.normalize_stop_reason(
            str(response.get("stopReason") or "end_turn")
        )
        if isinstance(response.get("usage"), Mapping):
            turn.acc.acp_usage = acp_types.add_usage(
                turn.acc.acp_usage, acp_types.normalize_acp_usage(response["usage"])
            )
    by_shutdown = (cancelled or error is not None) and not getattr(handle, "user_cancelled", False)
    if by_shutdown and turn_cancelled_by_shutdown(app):
        stop_reason, error_text, error_reason = "cancelled", SHUTDOWN_TEXT, "server_shutdown"
    elif cancelled:
        stop_reason = "cancelled"
        error_text, error_reason = (
            (str(error), error.reason) if error else ("turn cancelled", "cancelled")
        )
    elif error is not None:
        stop_reason, error_text, error_reason = "error", str(error), error.reason
    elif stop_reason == "refusal" and (
        refusal := [
            f["payload"]
            for f in turn.acc.timeline
            if f["type"] == "code.model.failed" and not f["payload"].get("transient")
        ]
    ):
        error_text = str(refusal[-1].get("message") or "") or None
        error_reason = str(refusal[-1].get("reason") or "") or None
    for row in tool_presentation.close_open_tools(
        turn.acc.tool_states,
        session_id=handle.session_id,
        worktree=str(getattr(handle, "cwd", "") or ""),
        cancelled=(stop_reason == "cancelled"),
        now=utcnow_iso(),
    ):
        turn.acc.tool_calls.append(row)
        _emit(app, handle.session_id, turn.acc, "code.tool.update", row)
    if stop_reason != "cancelled" and turn.compact:
        if payload := fx_adapter.compaction_progress(
            engine_state.stored(app, handle.session_id), cid=turn.turn_id, error=error_text
        ):
            _emit(app, handle.session_id, turn.acc, "code.compaction.progress", payload)
            await engine_state.keep(app, handle.session_id, [("code.compaction.progress", payload)])
    delta = acp_types.subtract_usage(
        handle.proxy.usage if handle.proxy is not None else AcpUsage(), turn.proxy_before
    )
    return await finalize_turn_ledger(
        app,
        handle,
        turn.acc,
        turn_id=turn.turn_id,
        proxy_delta=delta,
        stop_reason=stop_reason,
        error_text=error_text,
        error_reason=error_reason,
    )


async def finalize_turn_ledger(
    app: Any,
    handle: Any,
    acc: TurnAccumulator,
    *,
    turn_id: str,
    proxy_delta: AcpUsage,
    stop_reason: str,
    error_text: str | None,
    error_reason: str | None = None,
) -> AcpTurnResult:
    """Append assistant message, roll up ``Session.usage_by_model``, and emit completion event."""
    sid = handle.session_id
    if handle.cwd:
        await join_off_loop(object_store.absorb_or_report, Path(handle.cwd))
    usage = proxy_delta if proxy_delta.total_tokens > 0 else acc.acp_usage
    full_text = "".join(acc.text_chunks)
    msg_id = f"msg_{uuid.uuid4().hex[:12]}"
    completed: dict[str, Any] = {
        "turn_id": turn_id,
        "message_id": msg_id,
        "stop_reason": stop_reason,
        "error": error_text,
        **({"reason": error_reason} if error_reason else {}),
    }
    if (
        not error_text
        and stop_reason != "cancelled"
        and getattr(handle, "owns_local_worktree", False)
    ):
        completed["checkpoint"] = await join_off_loop(_checkpoint, app, handle, turn_id)
    acc.record("code.turn.completed", completed)
    await _append_message(
        app,
        sid,
        "assistant",
        [_part(type="text", text=full_text)],
        turn_id=turn_id,
        msg_id=msg_id,
        tokens=Tokens(
            input=usage.input_tokens,
            output=usage.output_tokens,
            cache_read=usage.cache_read_tokens,
            cache_write=usage.cache_write_tokens,
        ),
        cost_usd=usage.cost_usd,
        stop_reason=stop_reason,
        metadata={"code_timeline": acc.timeline},
    )
    merged = acp_types.merge_usage_by_model(
        getattr(app.state.sessions.get(sid), "usage_by_model", None),
        f"{handle.provider_id}/{handle.model_id}",
        usage,
    )
    app.state.sessions.update(
        sid,
        status="idle",
        message_count=len(app.state.messages[sid]),
        add_tokens_input=usage.input_tokens,
        add_tokens_output=usage.output_tokens,
        add_cost_usd=usage.cost_usd,
        usage_by_model=merged,
    )
    publish_code_event(app, sid, "code.turn.completed", completed)
    return AcpTurnResult(
        sid,
        handle.acp_session_id,
        stop_reason,
        full_text,
        tuple(acc.tool_calls),
        usage,
        acc.steered,
        error_text,
        error_reason,
    )
