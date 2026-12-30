"""The hooks around a compaction: ``pre_compact`` shapes or refuses it, ``post_compact`` follows.

:func:`before` fires once the compaction of one agent scope is planned and before anything is
written or sent. What a hook changes is part of the plan: what the summary is about, which
records stay word for word, or the summary itself. :func:`after` fires when it ended, also when
it failed; what a hook adds there is read by the agent next.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from typing import Any

from clio.hooks import On
from clio.hooks.calls import ContextSize
from clio.hooks.events import HookEvent, PostCompactEvent, PreCompactEvent
from clio.hooks.words import CompactReason
from clio_agent.hooks import _waiting, engine
from clio_agent.tools.harness_notes import HOOK_MARKER


@dataclass(frozen=True)
class Shaped:
    """What hooks made of a compaction.

    Attributes:
        focus: What the summary should be about.
        keep: The records that stay word for word; ``None``: as the policy has it.
        summary: The summary a hook gave; empty: the model writes one.
        added: What the agent reads with the summary.
        refusal: Why it does not happen; ``None``: it does.
    """

    focus: str = ""
    keep: tuple[str, ...] | None = None
    summary: str = ""
    added: str = ""
    refusal: str | None = None


def due(point: On, session_id: str) -> bool:
    """Whether any hook of the conversation runs at ``point``."""

    dispatcher = engine.installed()
    return dispatcher is not None and dispatcher.runs_on(point, session_id)


def before(
    *,
    session_id: str,
    turn_id: str,
    cwd: str,
    segments: Sequence[Any],
    transcript: str,
    keep: tuple[str, ...],
    focus: str,
    reason: CompactReason,
    keeps: Callable[[tuple[str, ...]], Any],
) -> Shaped:
    """Fire ``pre_compact`` for a planned compaction.

    Args:
        session_id: The conversation.
        turn_id: The turn that runs; empty between turns.
        cwd: Its folder.
        segments: The context records the summary will stand for.
        transcript: Their text.
        keep: The records that stay word for word.
        focus: What was asked for already.
        reason: Why it happens. One for ``overflow`` cannot be refused.
        keeps: Raises ``ValueError`` for records that cannot be kept.
    """

    if not due(On.pre_compact, session_id):
        return Shaped(focus=focus)
    from clio_agent.gact.runtime.context_tokens import (  # noqa: PLC0415 - app layer
        _estimate_text_tokens,
    )
    from clio_agent.lm.model_said import raise_if_stopped  # noqa: PLC0415
    from clio_agent.plugin_host.context import view_messages  # noqa: PLC0415

    def check(event: HookEvent) -> None:
        if isinstance(event, PreCompactEvent) and event.keep != keep:
            keeps(event.keep)

    earlier = [str(s.content.get("text") or "") for s in segments if s.kind == "summary"]
    outcome = engine.fire(
        On.pre_compact,
        PreCompactEvent(
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
            messages=view_messages([s for s in segments if s.kind != "summary"]),
            previous_summary="\n\n".join(filter(None, earlier)),
            tokens=_estimate_text_tokens(transcript),
            reason=reason,
            focus=focus,
            keep=keep,
        ),
        check=check,
    )
    raise_if_stopped(outcome)
    event = outcome.event
    assert isinstance(event, PreCompactEvent)
    added = outcome.added()
    return Shaped(
        focus=event.focus,
        keep=event.keep if event.keep != keep else None,
        summary=event.summary.strip(),
        added=f"{HOOK_MARKER}{added}" if added else "",
        refusal=outcome.denied.reason if outcome.denied is not None else None,
    )


def after(
    app: Any,
    *,
    session_id: str,
    turn_id: str,
    cwd: str,
    reason: CompactReason,
    sizes: tuple[ContextSize, ContextSize],
    summary: str = "",
    error: str = "",
) -> None:
    """Fire ``post_compact``. The agent reads what is added before its next request."""

    if not due(On.post_compact, session_id):
        return
    outcome = engine.fire(
        On.post_compact,
        PostCompactEvent(
            session_id=session_id,
            turn_id=turn_id,
            cwd=cwd,
            reason=reason,
            error=error,
            summary=summary,
            before=sizes[0],
            after=sizes[1],
        ),
    )
    if outcome.stopped or not (added := outcome.added()):
        return
    from clio_agent.gact.agents.clio_react import active_loop  # noqa: PLC0415 - app layer

    loop = active_loop()
    if loop is not None and loop.session == session_id:
        loop.recorder.injections(_waiting.as_injection(added))
    else:
        _waiting.add_context(app.state.sessions, session_id, added)


def size_of(app: Any, session_id: str, scope: str) -> ContextSize:
    """How full the context of ``scope`` is, by its records."""

    session = app.state.sessions.get(session_id)
    usage = (getattr(session, "metadata", None) or {}).get("context_usage_by_scope") or {}
    told = usage.get(scope) or {}
    tokens = sum(app.state.arc.segment_tokens_by_kind(session_id, scope).values())
    return ContextSize(tokens=tokens, limit=int(told.get("window_tokens") or 0))


__all__ = ["Shaped", "after", "before", "due", "size_of"]
