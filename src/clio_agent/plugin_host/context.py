"""``host.context``: the conversation as the model reads it, over the context store."""

from __future__ import annotations

import threading
from collections.abc import Mapping, Sequence
from typing import Any

from clio.hooks.calls import ContextSize
from clio.hooks.view import (
    MediaKind,
    MediaPart,
    ModelView,
    TextPart,
    ThinkingPart,
    ToolCallPart,
    ToolResultPart,
    ViewError,
    ViewMessage,
    ViewPart,
    ViewRole,
)
from clio.host import HostError, HostReason
from clio_agent.gact.off_loop import join_off_loop, run_off_loop
from clio_agent.plugin_host._scope import HostScope


class HostContext:
    """:class:`clio.host.Context` over the segments of the agent's scope."""

    def __init__(self, scope: HostScope) -> None:
        self._scope = scope

    async def size(self) -> ContextSize:
        """:meth:`clio.host.Context.size`."""

        def read() -> ContextSize:
            arc, sid, where = self._place()
            usage = (self._scope.session(sid).metadata or {}).get("context_usage_by_scope") or {}
            told = usage.get(where) or {}
            tokens = int(told.get("used_tokens") or 0)
            tokens = tokens or sum(arc.segment_tokens_by_kind(sid, where).values())
            return ContextSize(tokens=tokens, limit=int(told.get("window_tokens") or 0))

        return await run_off_loop(read)

    async def view(self) -> ModelView:
        """:meth:`clio.host.Context.view`."""

        def read() -> ModelView:
            arc, sid, where = self._place()
            segments = self._readable(arc.render_segments(sid, where), sid, where)
            from clio_agent.gact.compaction import _system_prompt_in_force  # noqa: PLC0415

            try:
                messages = view_messages(segments)
                return ModelView(messages, system=_system_prompt_in_force(sid, where))
            except ViewError as exc:  # a call of the step that runs has no result yet
                raise HostError(HostReason.context_unknown, str(exc)) from exc

        return await run_off_loop(read)

    async def retire(self, ids: Sequence[str]) -> None:
        """:meth:`clio.host.Context.retire`."""

        def write() -> None:
            arc, sid, where = self._place()
            live = list(arc.render_segments(sid, where))
            gone = {segment.id for name in ids for segment in [_named(live, name)]}
            calls = {
                str(segment.content.get("id" if segment.kind == "tool_call" else "call_id") or "")
                for segment in live
                if segment.id in gone and segment.kind in ("tool_call", "observation")
            }
            gone |= {
                segment.id
                for segment in live
                if segment.kind in ("tool_call", "observation")
                and str(segment.content.get("id") or segment.content.get("call_id")) in calls
            }
            self._still_folds([segment for segment in live if segment.id not in gone])
            arc.delete_segments(sid, where, sorted(gone))
            self._changed()

        await join_off_loop(write)

    async def replace(self, id: str, text: str) -> None:  # noqa: A002
        """:meth:`clio.host.Context.replace`."""

        def write() -> None:
            arc, sid, where = self._place()
            if not text.strip():
                raise HostError(HostReason.invalid, "give the text to put there, or retire it")
            segment = _named(list(arc.render_segments(sid, where)), id)
            if segment.kind == "tool_call":
                raise HostError(HostReason.invalid, "a call has no text: replace its result")
            kept = {
                "observation": ("call_id", "is_error", "call_ref"),
                "user": ("actor", "source"),
            }.get(segment.kind, ())
            content = {name: segment.content[name] for name in kept if name in segment.content}
            from clio_agent.gact.runtime.context_tokens import (  # noqa: PLC0415
                _estimate_text_tokens,
            )

            arc.replace_segment(
                sid,
                where,
                segment.id,
                {**content, "text": text},
                kind="user" if segment.kind == "recipient_input" else segment.kind,
                token_count=_estimate_text_tokens(text),
            )
            self._changed()

        await join_off_loop(write)

    async def compact(self, focus: str = "") -> None:
        """:meth:`clio.host.Context.compact`."""

        sid = self._scope.require_conversation()
        if self._scope.state.turn_runner.busy(sid):
            ask_for_compaction(self._scope.app, sid, focus)
            return

        await join_off_loop(_compacted, self._scope.app, sid, focus)

    # ---- where it is ----------------------------------------------------------------

    def _place(self) -> tuple[Any, str, str]:
        """``(the store, the conversation, the agent's scope in it)``."""

        from clio_agent.arc.history_plane import plane_for  # noqa: PLC0415
        from clio_agent.gact.agents.clio_react_record import arc_scope  # noqa: PLC0415

        sid = self._scope.require_conversation()
        running, session, where = arc_scope()
        if running is not None and session == sid:
            return running, sid, where
        arc = plane_for(self._scope.app)
        found = sorted(
            name
            for name in (arc.list_segment_scopes(sid) if arc is not None else ())
            if not name.startswith("_")
        )
        if not found:
            raise HostError(HostReason.context_unknown, "this conversation has no context yet")
        # Several agents may have answered here: the one that was measured last.
        usage = (self._scope.session(sid).metadata or {}).get("context_usage_by_scope") or {}
        return (
            arc,
            sid,
            max(found, key=lambda name: str((usage.get(name) or {}).get("recorded_at"))),
        )

    def _readable(self, segments: Sequence[Any], sid: str, where: str) -> list[Any]:
        from clio_agent.gact.agents.context_errors import ContextReadError  # noqa: PLC0415
        from clio_agent.gact.agents.context_reader import model_context_segments  # noqa: PLC0415

        try:
            return model_context_segments(segments, self._scope.history, sid, where)
        except ContextReadError as exc:
            raise HostError(HostReason.context_unknown, str(exc)) from exc

    @staticmethod
    def _still_folds(segments: Sequence[Any]) -> None:
        from clio_agent.gact.agents.clio_react_record import fold_steps  # noqa: PLC0415
        from clio_agent.gact.agents.context_errors import ContextFoldError  # noqa: PLC0415

        try:
            fold_steps(segments)
        except ContextFoldError as exc:
            raise HostError(HostReason.invalid, f"the context cannot lose these: {exc}") from exc

    @staticmethod
    def _changed() -> None:
        """A provider that keeps the conversation is sent it again."""

        from clio_agent.providers.stateful_common import (  # noqa: PLC0415
            note_prefix_reset_for_active_scope,
        )

        note_prefix_reset_for_active_scope("ops_reset")


def _named(segments: Sequence[Any], name: str) -> Any:
    """The record with an id of a view. A confirmed input shows as parts of one record."""

    for wanted in (name, name.rpartition(":")[0]):
        found = next((segment for segment in segments if segment.id == wanted), None)
        if found is not None and wanted:
            return found
    raise HostError(HostReason.context_unknown, f"the context has no record {name}")


# ---- segments as a view ---------------------------------------------------------------


def view_messages(segments: Sequence[Any]) -> tuple[ViewMessage, ...]:
    """The segments of a scope as the messages a model reads, each part with its record's id.

    The same grouping as :func:`~clio_agent.gact.agents.clio_react_codec.fold_steps`: a thought
    and its calls are one reply, their results the message after it.
    """

    from clio_agent.gact.agents.clio_react_codec import (  # noqa: PLC0415
        _NON_CONTEXT_KINDS,
        user_from_record,
    )

    messages: list[ViewMessage] = []
    step = _Step()

    def close() -> None:
        nonlocal step
        messages.extend(step.messages())
        step = _Step()

    for segment in segments:
        content: Mapping[str, Any] = segment.content
        if segment.kind in _NON_CONTEXT_KINDS:
            continue
        if segment.kind == "thought":
            close()
            step = _Step(segment)
        elif segment.kind == "tool_call":
            if step.results and not step.same(segment):
                close()
            step.add(segment)
        elif segment.kind == "observation":
            name = str(content.get("call_id") or "")
            step.results[name] = ToolResultPart(
                id=segment.id,
                call_id=name,
                tool=step.tools.get(name, ""),
                content=(
                    TextPart(segment.id, _said(content.get("text"))),
                    *_media(segment.id, content.get("media")),
                ),
                is_error=bool(content.get("is_error")),
            )
        else:
            close()
            if segment.kind == "summary":
                role, said = ViewRole.developer, f"[earlier context]\n{_said(content.get('text'))}"
            else:
                message = user_from_record(content)
                role = ViewRole(str(message.role))
                said = "".join(getattr(part, "text", "") for part in message.parts)
            parts: tuple[ViewPart, ...] = (
                TextPart(segment.id, said),
                *_media(segment.id, content.get("media")),
            )
            if role is ViewRole.developer and messages and messages[-1].role is role:
                messages[-1] = ViewMessage(role, (*messages[-1].parts, *parts))
            else:
                messages.append(ViewMessage(role, parts))
    close()
    return tuple(messages)


class _Step:
    """One reply of the model with its calls and their results."""

    def __init__(self, thought: Any = None) -> None:
        self.parts: list[ViewPart] = []
        self.tools: dict[str, str] = {}
        self.results: dict[str, ToolResultPart] = {}
        self.span = str(getattr(thought, "run_span_id", "") or "")
        if thought is not None:
            for row in thought.content.get("thinking") or ():
                text = str(row.get("text") or "")
                signed = bool(row.get("continuation"))
                self.parts.append(ThinkingPart(thought.id, text, signed))
            if said := _said(thought.content.get("text")):
                self.parts.append(TextPart(thought.id, said))

    def same(self, segment: Any) -> bool:
        return bool(self.span) and getattr(segment, "run_span_id", "") == self.span

    def add(self, segment: Any) -> None:
        name = str(segment.content.get("id") or "")
        self.span = self.span or str(getattr(segment, "run_span_id", "") or "")
        self.tools[name] = str(segment.content.get("name") or "")
        arguments = dict(segment.content.get("args") or {})
        self.parts.append(ToolCallPart(segment.id, name, self.tools[name], arguments))

    def messages(self) -> list[ViewMessage]:
        found = [ViewMessage(ViewRole.assistant, tuple(self.parts))] if self.parts else []
        if self.results:
            order = [name for name in self.tools if name in self.results]
            found.append(ViewMessage(ViewRole.tool, tuple(self.results[name] for name in order)))
        return found


def _said(value: Any) -> str:
    return value if isinstance(value, str) else str(value if value is not None else "")


def _media(identity: str, rows: Any) -> list[MediaPart]:
    return [
        MediaPart(
            id=identity,
            media=MediaKind.image if row.get("type") == "image" else MediaKind.document,
            media_type=str(row.get("media_type") or ""),
            name=str(row.get("name") or ""),
        )
        for row in rows or ()
        if isinstance(row, Mapping)
    ]


# ---- compacting while a turn runs -----------------------------------------------------

_ASKED_LOCK = threading.Lock()


def ask_for_compaction(app: Any, sid: str, focus: str) -> None:
    """Have the turn that runs compact between two of its steps (:func:`take_asked_compaction`)."""

    with _ASKED_LOCK:
        asked = getattr(app.state, "plugin_compactions", None)
        if asked is None:
            asked = app.state.plugin_compactions = {}
        asked[sid] = focus


def take_asked_compaction(app: Any, sid: str) -> str | None:
    """The focus of the compaction a plugin asked for while the turn runs; ``None`` for none.

    The loop takes it between two steps, where it compacts a context that is too full: a
    turn's context can change only there.
    """

    with _ASKED_LOCK:
        asked = getattr(app.state, "plugin_compactions", None) or {}
        focus: str | None = asked.pop(sid, None)
        return focus


def _compacted(app: Any, sid: str, focus: str) -> None:
    from clio_agent.gact.compaction import (  # noqa: PLC0415
        CompactionError,
        compact_session_context,
    )

    try:
        compact_session_context(app, sid, trigger="manual", focus=focus)
    except CompactionError as exc:
        raise HostError(HostReason.compaction_failed, exc.message) from exc


__all__ = ["HostContext", "ask_for_compaction", "take_asked_compaction", "view_messages"]
